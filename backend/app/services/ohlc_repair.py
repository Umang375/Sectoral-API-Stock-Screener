"""Repair existing screener snapshots from one NSE archive per session."""

import csv
import logging
from datetime import date

import httpx
from sqlalchemy import or_
from sqlmodel import select

from app.models.stock import DailySnapshot, Stock
from app.services.history_fetcher import apply_ohlc
from app.services.market_calendar import trading_holiday_dates
from app.services.price_repair import ARCHIVE, parse_closes

logger = logging.getLogger(__name__)


async def repair_ohlc(session, *, start: date | None = None, end: date, apply: bool):
    s = DailySnapshot
    gap = or_(s.open.is_(None), s.high.is_(None), s.low.is_(None),
              s.close.is_(None), s.high == s.low, s.low <= 0,
              s.open < s.low, s.open > s.high, s.close < s.low, s.close > s.high)
    query = select(s.snapshot_date).where(
        gap, s.snapshot_date <= end, s.snapshot_date.not_in(trading_holiday_dates())
    ).distinct()
    if start:
        query = query.where(s.snapshot_date >= start)
    dates = (await session.exec(query.order_by(s.snapshot_date.desc()))).all()
    report = []
    async with httpx.AsyncClient(timeout=15, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for day in dates:
            stmt = select(s, Stock.symbol).join(Stock, Stock.id == s.stock_id).where(
                s.snapshot_date == day, gap
            )
            rows = (await session.exec(stmt)).all()
            symbols = {symbol: row.stock_id for row, symbol in rows}
            quotes = {}
            for url in (ARCHIVE, ARCHIVE.replace("nsearchives.", "archives.")):
                try:
                    response = await client.get(url.format(day))
                    response.raise_for_status()
                    quotes = {q["stock_id"]: q for q in parse_closes(
                        response.content, day, symbols, require_ohlc=True
                    )}
                    break
                except (httpx.HTTPError, ValueError, csv.Error) as exc:
                    logger.warning("NSE OHLC unavailable for %s: %s", day, exc)
            updated = 0
            missing = set()
            for row, symbol in rows:
                quote = quotes.get(row.stock_id)
                if quote is None:
                    missing.add(symbol)
                elif apply_ohlc(row, quote):
                    updated += 1
            if apply:
                await session.commit()
            else:
                await session.rollback()
            report.append(dict(day=day, checked=len(rows), updated=updated, missing=sorted(missing)))
    return report
