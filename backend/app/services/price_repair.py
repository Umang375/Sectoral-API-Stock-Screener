"""Repair active-stock coverage from one public NSE file per incomplete session."""

import csv
from datetime import date
import io
import logging
import math

import httpx
from redis.exceptions import RedisError
from sqlalchemy import and_, func, not_, or_
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import select

from app.models.intelligence import MarketPrice
from app.models.stock import Stock
from app.services.market_calendar import is_trading_day
from app.services.market_quotes import NSE_SOURCE, valid_price
from app.services.returns_calculator import ReturnsCalculator

logger = logging.getLogger(__name__)
ARCHIVE = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{:%d%m%Y}.csv"


def parse_closes(content: bytes, day: date, symbols: dict[str, int], *, require_ohlc: bool = False) -> list[dict]:
    """Only exact, unambiguous equity matches with a traded close and a prior close."""
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), skipinitialspace=True)
    required = {"SYMBOL", "SERIES", "DATE1", "CLOSE_PRICE", "PREV_CLOSE", "TTL_TRD_QNTY"}
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("Unexpected NSE file format")
    found = {}
    expected = day.strftime("%d-%b-%Y").upper()
    for row in reader:
        if (row["DATE1"] or "").strip().upper() != expected:
            raise ValueError("Unexpected NSE trading date")
        symbol = row["SYMBOL"].strip()
        if symbol not in symbols or row["SERIES"].strip() not in {"EQ", "BE", "BZ", "SM", "ST"}:
            continue
        if symbol in found:
            found[symbol] = None
            continue
        found[symbol] = None
        try:
            close, prior = float(row["CLOSE_PRICE"]), float(row["PREV_CLOSE"])
            volume = int(row["TTL_TRD_QNTY"])
        except (TypeError, ValueError):
            continue
        if volume <= 0 or not all(math.isfinite(v) and v > 0 for v in (close, prior)):
            continue
        change = (close / prior - 1) * 100
        if not math.isfinite(change) or change <= -100:
            continue
        found[symbol] = dict(stock_id=symbols[symbol], price_date=day, close=close,
                             change_pct=round(change, 6), volume=volume, source=NSE_SOURCE)
        if require_ohlc:
            try:
                op, high, low = (float(row[k]) for k in ("OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE"))
            except (KeyError, TypeError, ValueError):
                found[symbol] = None
                continue
            if not (0 < low <= min(op, close) <= max(op, close) <= high < math.inf):
                found[symbol] = None
                continue
            found[symbol].update(open=op, high=high, low=low)
    return [quote for quote in found.values() if quote]


async def price_gaps(session, days: list[date]) -> dict[date, dict[str, int]]:
    active = (await session.exec(select(Stock.symbol, Stock.id).where(Stock.is_active.is_(True)))).all()
    gaps = {day: dict(active) for day in days if is_trading_day(day)}
    p = MarketPrice
    query = (select(p.price_date, Stock.symbol).join(Stock, Stock.id == p.stock_id)
             .where(p.price_date.in_(list(gaps)), *valid_price(p.close, p.change_pct)))
    for day, symbol in (await session.exec(query)).all():
        gaps[day].pop(symbol, None)
    return {day: missing for day, missing in gaps.items() if missing}


def archive_insert(rows):
    # Have the database generate capture time, avoiding naive/aware driver binding.
    return insert(MarketPrice).values([dict(row, captured_at=func.now()) for row in rows])


async def save_closes(session, day: date, rows: list[dict]) -> int:
    if not rows:
        return 0
    p = MarketPrice
    stmt = archive_insert(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[p.stock_id, p.price_date],
        set_={k: stmt.excluded[k] for k in ("close", "volume", "change_pct", "source", "captured_at")},
        where=or_(p.change_pct.is_(None), not_(and_(*valid_price(p.close, p.change_pct)))),
    ).returning(p.stock_id)
    saved = (await session.execute(stmt)).scalars().all()
    if saved:
        # This commits the new prices and their derived daily returns together.
        await ReturnsCalculator().calculate_daily_tag_returns(session, day)
    else:
        await session.commit()
    return len(saved)


async def repair_prices(session, days: list[date], *, cache=None, dry_run=False) -> list[dict]:
    """Use a dedicated session. Retry failed files, newest first. Never create screen hits."""
    gaps = await price_gaps(session, days)
    await session.rollback()  # No DB transaction during network requests.
    report = []
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for day, missing in sorted(gaps.items(), reverse=True):
            key = f"nse:unmatched:{day}"
            try:
                if cache is not None and await cache.get(key) == ",".join(sorted(missing)):
                    continue
            except RedisError:
                cache = None
            try:
                response = await client.get(ARCHIVE.format(day))
                response.raise_for_status()
                rows = parse_closes(response.content, day, missing)
            except (httpx.HTTPError, ValueError, csv.Error):
                logger.exception("NSE archive unavailable or invalid for %s", day)
                report.append(dict(day=day, error=True))
                continue
            saved = 0 if dry_run else await save_closes(session, day, rows)
            report.append(dict(day=day, missing=len(missing), matched=len(rows), saved=saved))
            matched = {r["stock_id"] for r in rows}
            remaining = sorted(s for s, i in missing.items() if i not in matched)
            if remaining and cache is not None and not dry_run:
                # Don't download a file twice a day for suspended or unlisted stocks.
                try:
                    await cache.set(key, ",".join(remaining), ex=7 * 86400)
                except RedisError:
                    cache = None
    return report
