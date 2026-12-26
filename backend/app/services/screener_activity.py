"""Session-based screener activity. Never changes a stock's tracking state."""

from collections import defaultdict
from datetime import date

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.screener import Screener, ScreenerRun
from app.models.stock import Stock
from app.services.market_calendar import is_trading_day
from app.services.tag_policy import market_day


async def record_run(session: AsyncSession, screener_id: int, day: date, ids: list[int]) -> None:
    """A rerun replaces that day's membership, without adding another observation."""
    if not is_trading_day(day):
        return
    stmt = insert(ScreenerRun).values(screener_id=screener_id, scan_date=day, stock_ids=sorted(set(ids)))
    await session.execute(stmt.on_conflict_do_update(
        index_elements=["screener_id", "scan_date"], set_={"stock_ids": stmt.excluded.stock_ids},
    ))


def classify(indices: list[int]) -> str:
    """Indices are newest first. Index zero is the last complete session."""
    age = indices[0]
    if age >= 15:
        return "Dormant"
    if age >= 2:
        return "Off Radar"
    if age == 1:
        return "Dropped Today"
    if len(indices) == 1:
        return "Fresh Entry"
    if indices[1] >= 6:
        return "Re-entry"
    if len(indices) >= 5 and indices[4] == 4:
        return "Persistent"
    return "Recurring"


def summarize(runs, symbols: dict[int, str], today: date) -> dict:
    """Union same-day matches, skipping dates missing a participating screen."""
    by_day = defaultdict(dict)
    starts = {}
    for screen, day, ids in runs:
        if day <= today and is_trading_day(day):
            starts[screen] = min(day, starts.get(screen, day))
            by_day[day][screen] = ids
    dates = []
    matches = defaultdict(list)
    for day, screens in sorted(by_day.items(), reverse=True):
        if any(start <= day and key not in screens for key, start in starts.items()):
            continue
        for stock in set().union(*screens.values()):
            if stock in symbols:
                matches[stock].append(len(dates))
        dates.append(day)
    rows = []
    for stock, indices in matches.items():
        prior = indices[1] if indices[0] == 0 and len(indices) > 1 else indices[0]
        recent = set(indices[:20])
        rows.append(dict(
            symbol=symbols[stock], status=classify(indices),
            previous=dates[prior] if prior else None,
            # Oldest to newest, aligned with the dates below. Keep the payload small.
            hits="".join("1" if i in recent else "0" for i in reversed(range(min(20, len(dates))))),
        ))
    return dict(dates=dates[:20][::-1], items=rows)


async def get_activity(session: AsyncSession) -> dict:
    statement = (select(ScreenerRun.screener_id, ScreenerRun.scan_date, ScreenerRun.stock_ids)
                 .join(Screener, Screener.id == ScreenerRun.screener_id)
                 .where(Screener.is_active.is_(True)))
    runs = (await session.exec(statement)).all()
    symbols = dict((await session.exec(select(Stock.id, Stock.symbol))).all())
    return summarize(runs, symbols, market_day())
