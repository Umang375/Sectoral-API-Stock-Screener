"""One-time corrections from dated NSE equity files. Run via rebuild_returns."""
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, text
from sqlmodel import select

from app.models.intelligence import MarketPrice
from app.models.stock import DailySnapshot, Stock
from app.services.market_calendar import get_anchor_trading_date, get_prior_trading_day, is_trading_day, trading_session
from app.services.price_repair import archive_insert, parse_closes


async def quarantine_placeholders(session):
    """Keep reversible copies of reviewed zero-volume provider fills before trading resumed."""
    await session.execute(text("""
        CREATE TABLE IF NOT EXISTS session_repair_archive (
            relation_name text, original_id integer, original_row jsonb NOT NULL,
            PRIMARY KEY (relation_name,original_id))
    """))
    counts = {}
    for table, day, source in (
        ("daily_snapshots", "snapshot_date", "q.raw_data->>'source'='yahoo_finance_backfill'"),
        ("market_prices", "price_date", "q.source IN ('yahoo_finance','yahoo_finance_legacy')"),
    ):
        counts[table] = (await session.execute(text(f"""
            WITH moved AS (
              DELETE FROM {table} q USING stocks s
              WHERE s.id=q.stock_id AND q.volume=0 AND {source}
              AND ((s.symbol IN ('ARIHANT','KOVAI','KENNAMET','NOVARTIND')
                    AND q.{day} BETWEEN '2026-04-13' AND '2026-04-17')
                OR (s.symbol='MBECL' AND q.close=65.4
                    AND q.{day} BETWEEN '2025-12-01' AND '2026-08-31'))
              RETURNING q.*
            )
            INSERT INTO session_repair_archive
            SELECT '{table}',id,to_jsonb(moved) FROM moved
        """))).rowcount
    return counts


async def repair_sessions(session, folder):
    stats = await quarantine_placeholders(session)
    symbols = dict((await session.exec(select(Stock.symbol, Stock.id))).all())
    p, s = MarketPrice, DailySnapshot

    def file(day, mapping):
        data = (folder / f"{day}.csv").read_bytes()
        return {r["stock_id"]: r for r in parse_closes(data, day, mapping, require_ohlc=True)}

    # Yahoo changed scale on Jan 1, not the exchange. Match the later adjusted series.
    jan = file(date(2025, 1, 1), symbols)
    dec = file(date(2024, 12, 31), symbols)
    for name in ("PARAS", "SHARDAMOTR"):
        sid = symbols[name]
        prices = {row.price_date: row for row in (await session.exec(select(p).where(
            p.stock_id == sid, p.price_date.between(date(2024, 12, 10), date(2025, 1, 1))
        ))).all()}
        last = prices[date(2024, 12, 31)]
        if last.source == "yahoo_finance_rescaled":
            continue
        if last.close != dec[sid]["close"] or prices[date(2025, 1, 1)].close * 2 != jan[sid]["close"]:
            raise ValueError(f"Unexpected scale for {name}")
        for day, row in prices.items():
            if day.year == 2024 and row.source == "yahoo_finance":
                row.close /= 2
                row.source = "yahoo_finance_rescaled"

    # The first verified trade after suspension has no adjacent traded close.
    # Do not turn a copied quote or an old exchange reference into a daily move.
    await session.execute(text("""
        UPDATE daily_snapshots q SET change_pct=NULL FROM stocks t
        WHERE q.stock_id=t.id AND
          ((t.symbol IN ('ARIHANT','KOVAI','KENNAMET','NOVARTIND') AND snapshot_date='2026-04-20')
          OR (t.symbol='MBECL' AND snapshot_date='2026-09-01'))
    """))
    await session.execute(text("""
        UPDATE market_prices q SET change_pct=NULL FROM stocks t WHERE q.stock_id=t.id AND
          ((t.symbol IN ('ARIHANT','KOVAI','KENNAMET','NOVARTIND') AND price_date='2026-04-20')
          OR (t.symbol='MBECL' AND price_date='2026-09-01'))
    """))
    await session.flush()

    # Exact anchors for each stock, including stocks with earlier final observations.
    by_day = {}
    latest = (select(Stock.symbol, func.max(s.snapshot_date)).join(s, s.stock_id == Stock.id)
              .where(trading_session(s.snapshot_date)).group_by(Stock.symbol))
    for symbol, dt in (await session.exec(latest)).all():
        target = get_anchor_trading_date(dt, 730)
        # MBECL resumed after a long suspension with a different exchange base.
        if symbol == "MBECL" and target < date(2026, 9, 1) <= dt:
            continue
        by_day.setdefault(target, {})[symbol] = symbols[symbol]
    by_day[date(2026, 7, 16)] = {"HEG": symbols["HEG"]}
    stats["anchors_and_predecessor"] = 0
    for day, mapping in by_day.items():
        quotes = file(day, mapping)
        # The first two Yahoo closes are on half the NSE scale for this series.
        if day == date(2024, 12, 13) and symbols["BANCOINDIA"] in quotes:
            sid = symbols["BANCOINDIA"]
            for neighbor in (date(2024, 12, 16), date(2024, 12, 17)):
                px = (await session.exec(select(p.close).where(
                    p.stock_id == sid, p.price_date == neighbor))).one()
                if abs(px * 2 - file(neighbor, mapping | {"BANCOINDIA": sid})[sid]["close"]) > 0.011:
                    raise ValueError("Unexpected BANCOINDIA price scale")
            quotes[sid]["close"] /= 2
            quotes[sid]["source"] = "nse_scaled"
        rows = list(quotes.values())
        if not rows:
            continue
        data = [{k: v for k, v in row.items() if k not in ("open", "low", "high")} for row in rows]
        stats["anchors_and_predecessor"] += (await session.execute(
            archive_insert(data).on_conflict_do_nothing())).rowcount

    for day in (date(2025, 2, 1), date(2025, 10, 21), date(2026, 2, 1), date(2026, 11, 8)):
        prev = get_prior_trading_day(day, inclusive=False)
        following = day + timedelta(days=1)
        while not is_trading_day(following):
            following += timedelta(days=1)
        mapping = symbols.copy()
        if day < date(2026, 9, 7):
            mapping.pop("HEGAM", None)
        candles = file(day, mapping)
        before, after = file(prev, mapping), file(following, mapping)
        if "HEGAM" not in mapping:
            for items in (candles, before, after):
                if symbols["HEG"] in items:
                    items[symbols["HEGAM"]] = dict(items[symbols["HEG"]], stock_id=symbols["HEGAM"])
        prices = {(sid, dt): px for sid, dt, px in (await session.exec(
            select(p.stock_id, p.price_date, p.close).where(p.price_date.in_([prev, day, following])))).all()}
        snaps = {(row.stock_id, row.snapshot_date): row for row in (await session.exec(
            select(s).where(s.snapshot_date.in_([prev, day, following])))).all()}
        added = 0
        for sid, row in candles.items():
            if (sid, day) in prices or (sid, day) in snaps:
                continue
            if (sid, prev) not in prices and (sid, following) not in prices:
                continue
            ratios = [prices[sid, dt] / archive[sid]["close"]
                      for dt, archive in ((prev, before), (following, after))
                      if (sid, dt) in prices and sid in archive]
            if not ratios:
                continue
            factor = ratios[0]
            if all(abs(r - 1) < 0.0001 for r in ratios):
                factor = 1
            elif len(ratios) != 2 or abs(ratios[1] / factor - 1) > 0.001:
                continue
            for key in ("open", "high", "low", "close"):
                row[key] = round(row[key] * factor, 2)
            if factor != 1:
                row["source"] = "nse_scaled"
            await session.execute(archive_insert([{k: v for k, v in row.items()
                                                   if k not in ("open", "high", "low")}]))
            added += 1
            neighbor = snaps.get((sid, prev)) or snaps.get((sid, following))
            if neighbor:
                session.add(s(stock_id=sid, screener_id=neighbor.screener_id, snapshot_date=day,
                              ltp=row["close"], created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                              raw_data={"source": "nse_session_backfill", "scale": factor},
                              **{k: row[k] for k in ("open", "high", "low", "close", "volume", "change_pct")}))
        stats[str(day)] = added
        await session.flush()
    return stats
