"""Run python -m scripts.rebuild_returns [--apply] from backend. Preview rolls back."""
import argparse
import asyncio
from pathlib import Path
from datetime import timedelta

import httpx
from sqlalchemy import text
from sqlmodel import select
from app.models.stock import DailySnapshot, Stock

from app.services.price_repair import ARCHIVE, archive_insert, parse_closes

from app.database import async_session_factory, engine
from app.market_clock import market_now
from app.services.market_calendar import get_prior_trading_day, is_trading_day, load_market_calendar_cache
from app.services.return_repair import refresh_returns
from app.services.scheduler import soft_delete_inactive_stocks
from app.services.tag_policy import refresh_inactivity


async def align_archive_candles(session):
    """Only rescale an isolated imported candle when both neighbors prove the same factor."""
    s = DailySnapshot
    stmt = select(s, Stock.symbol).join(Stock, Stock.id == s.stock_id).where(
        s.raw_data["source"].as_string() == "yahoo_finance_backfill",
        (s.close > s.ltp * 5) | (s.ltp > s.close * 5),
    )
    updated = 0
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for row, symbol in (await session.exec(stmt)).all():
            day = row.snapshot_date
            before = get_prior_trading_day(day, inclusive=False)
            after = day + timedelta(days=1)
            while not is_trading_day(after):
                after += timedelta(days=1)
            neighbors = dict((await session.exec(select(s.snapshot_date, s.close).where(
                s.stock_id == row.stock_id, s.snapshot_date.in_([before, after]),
                s.raw_data["source"].as_string() == "yahoo_finance_backfill",
            ))).all())
            if not neighbors.get(before) or not neighbors.get(after):
                continue
            records = []
            for trading_date in (day, after):
                response = await client.get(ARCHIVE.format(trading_date))
                response.raise_for_status()
                records.extend(parse_closes(response.content, trading_date,
                                            {symbol: row.stock_id}, require_ohlc=True))
            if len(records) != 2:
                continue
            current, following = records
            columns = ("open", "high", "low", "close")
            if any(getattr(row, k) != current[k] for k in columns):
                continue
            prior = current["close"] / (1 + current["change_pct"] / 100)
            for factor in (0.1, 10):
                if (abs(prior * factor - neighbors[before]) < 0.01 and
                        abs(following["close"] * factor - neighbors[after]) < 0.01):
                    row.raw_data = {**row.raw_data, "archive_ohlc": {k: current[k] for k in columns},
                                    "scale_factor": factor}
                    for key in columns:
                        setattr(row, key, round(current[key] * factor, 2))
                    updated += 1
                    break
    await session.flush()
    return updated


async def fill_missing_prices(session, end):
    """Complete tracked weeks from public exchange files without creating screener hits."""
    gaps = await session.execute(text("""
        WITH bounds AS (
            SELECT stock_id, min(snapshot_date) AS first_day, max(snapshot_date) AS last_day
            FROM daily_snapshots WHERE coalesce(raw_data->>'source','') NOT IN ('yahoo_finance_backfill','nse_session_backfill')
            GROUP BY stock_id
        )
        SELECT d::date, s.symbol, s.id FROM bounds b JOIN stocks s ON s.id=b.stock_id
        CROSS JOIN LATERAL generate_series(date_trunc('week',first_day)-interval '7 days',
                           date_trunc('week',last_day)+interval '4 days', interval '1 day') d
        WHERE d::date<=:end AND extract(isodow FROM d)<=5
          AND NOT EXISTS (SELECT 1 FROM market_prices p WHERE p.stock_id=s.id AND p.price_date=d::date)
          AND NOT EXISTS (SELECT 1 FROM market_holidays h WHERE h.holiday_date=d::date
                          AND h.holiday_type='TRADING_HOLIDAY')
        ORDER BY 1
    """), {"end": end})
    by_day = {}
    for day, symbol, stock_id in gaps:
        by_day.setdefault(day, {})[symbol] = stock_id
    added = 0
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for day, symbols in by_day.items():
            for url in (ARCHIVE, ARCHIVE.replace("nsearchives.", "archives.")):
                try:
                    response = await client.get(url.format(day))
                    response.raise_for_status()
                    quotes = parse_closes(response.content, day, symbols)
                    break
                except (httpx.HTTPError, ValueError):
                    if url != ARCHIVE:
                        raise
            if quotes:
                stmt = archive_insert(quotes).on_conflict_do_nothing()
                added += (await session.execute(stmt)).rowcount
    return added


async def main(apply, fill_gaps, archive_dir=None):
    engine.echo = False
    async with async_session_factory() as session:
        async with session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
            await session.execute(text("SET LOCAL lock_timeout = '8s'"))
            if archive_dir:
                from app.services.market_calendar import seed_baseline_holidays
                await seed_baseline_holidays(session, commit=False)
            await load_market_calendar_cache(session, seed=False)
            now = market_now()
            end = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
            if archive_dir:
                from scripts.session_repair import repair_sessions
                print("Session corrections:", await repair_sessions(session, archive_dir), flush=True)
            if fill_gaps:
                print("Aligned candles:", await align_archive_candles(session), flush=True)
                print("NSE prices added:", await fill_missing_prices(session, end), flush=True)
            start = (await session.execute(text("""
                SELECT least(min(price_date), (SELECT min(snapshot_date) FROM daily_snapshots),
                             (SELECT min(snapshot_date) FROM tag_daily_returns)) FROM market_prices
            """))).scalar_one()
            stats = await refresh_returns(session, start, end)
            if not stats["stock_weeks"] or not stats["sector_weeks"]:
                raise RuntimeError("Incomplete weekly rebuild")
            as_of = get_prior_trading_day(end)
            stats["deactivated"] = await soft_delete_inactive_stocks(
                session, reference_date=as_of, commit=False)
            await refresh_inactivity(session, as_of)
            print(start, end, stats, flush=True)
            if not apply:
                await session.rollback()
    await engine.dispose()
    print("Committed" if apply else "Preview rolled back")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--fill-gaps", action="store_true")
    parser.add_argument("--archive-dir", type=Path, help="Reviewed NSE files named YYYY-MM-DD.csv")
    args = parser.parse_args()
    asyncio.run(main(args.apply, args.fill_gaps, args.archive_dir))
