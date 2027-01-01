"""Stock API router — CRUD and history for tracked stocks.

PATTERN: Thin Router
────────────────────
Each endpoint does exactly 3 things:
1. Parse the request (path/query params, validated by FastAPI automatically).
2. Run a database query via the injected AsyncSession.
3. Return a Pydantic schema (FastAPI serialises it to JSON).

No business logic here — if we needed complex stock analysis, it would
live in a service.  Routers are the HTTP "skin" of the application.

WHY Depends(get_session)?
- Each request gets its own DB session (transaction isolation).
- FastAPI auto-closes the session when the response is sent.
- In tests, you override get_session to inject a test DB.
"""

from collections import defaultdict
from datetime import timedelta
import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.constants.sectors import PREDEFINED_SECTORS
from app.database import get_session
from app.models.stock import DailySnapshot, Stock
from app.models.tag import Tag
from app.market_clock import market_day
from app.services.tag_policy import memberships
from app.schemas.stock import SnapshotResponse, StockListItem, StockResponse
from app.schemas.tag import StockReturnsItem
from app.models.returns import WeeklyReturns
from app.services.history_fetcher import HistoryFetcher
from app.services.market_calendar import get_prior_trading_day, trading_session
from app.services.stock_metrics import rolling_two_year, stock_metrics
from app.services.market_quotes import daily_quotes

router = APIRouter(prefix="/api/stocks", tags=["stocks"])
logger = logging.getLogger(__name__)


class SectorSummary(BaseModel):
    """Summary of stocks classified under a predefined sector."""
    name: str
    stock_count: int



@router.get("", response_model=list[StockListItem])
async def list_stocks(
    session: AsyncSession = Depends(get_session),
    sector: str | None = Query(None, description="Filter stocks by classified sector"),
    include_inactive: bool = Query(False, description="Include soft-deleted inactive stocks"),
    skip: int = Query(0, ge=0, description="Pagination offset"),
    limit: int = Query(100, ge=1, le=1000, description="Page size"),
) -> list[StockListItem]:
    """List tracked stocks with latest LTP, tags, and multi-period performance matrix."""
    # Fetch stocks with pagination and optional sector filter.
    stmt = select(Stock)
    if not include_inactive:
        stmt = stmt.where(Stock.is_active == True)  # noqa: E712
    if sector:
        stmt = stmt.where(func.lower(Stock.sector) == sector.lower().strip())
    stmt = stmt.order_by(Stock.symbol).offset(skip).limit(limit)
    result = await session.exec(stmt)
    stocks = list(result.all())

    if not stocks:
        return []

    stock_ids = [s.id for s in stocks]

    # Fetch tags for all these stocks in one query
    links = memberships()
    tag_stmt = (
        select(links.c.stock_id, Tag.label)
        .join(Tag, Tag.id == links.c.tag_id)
        .where(links.c.stock_id.in_(stock_ids))
    )
    tag_result = await session.exec(tag_stmt)
    tags_by_stock: dict[int, list[str]] = defaultdict(list)
    for sid, lbl in tag_result.all():
        tags_by_stock[sid].append(lbl)

    # Fetch all snapshots for these stocks in one query
    snap_stmt = (
        select(DailySnapshot).where(trading_session(DailySnapshot.snapshot_date))
        .where(DailySnapshot.stock_id.in_(stock_ids))
        .order_by(DailySnapshot.snapshot_date.desc(), DailySnapshot.created_at.desc(), DailySnapshot.id.desc())
    )
    snap_res = await session.exec(snap_stmt)
    snaps_by_stock: dict[int, list[DailySnapshot]] = defaultdict(list)
    for s in snap_res.all():
        snaps_by_stock[s.stock_id].append(s)

    market_date = (await session.exec(select(func.max(DailySnapshot.snapshot_date)).where(trading_session(DailySnapshot.snapshot_date)))).one()
    items: list[StockListItem] = []
    two_year = await rolling_two_year(session, {sid: rows[0] for sid, rows in snaps_by_stock.items()})
    for stock in stocks:
        snaps = snaps_by_stock.get(stock.id, [])
        tags = tags_by_stock.get(stock.id, [])

        if not snaps:
            items.append(
                StockListItem(
                    symbol=stock.symbol,
                    name=stock.name,
                    sector=stock.sector,
                    is_active=stock.is_active,
                    tags=tags,
                )
            )
            continue

        metrics = stock_metrics(snaps, market_date, two_year.get(stock.id))
        items.append(
            StockListItem(
                symbol=stock.symbol,
                name=stock.name,
                sector=stock.sector,
                is_active=stock.is_active,
                tags=tags,
                ltp=metrics["ltp"],
                change_pct=metrics["change_pct"],
                drawdown_52w_high=metrics["drawdown_52w"],
                return_1d=metrics["change_pct"],
                return_1w=metrics["ret_1w"],
                return_1m=metrics["ret_1m"],
                return_3m=metrics["ret_3m"],
                return_6m=metrics["ret_6m"],
                return_1y=metrics["ret_1y"],
                return_2y=metrics["ret_2y"],
                volume=metrics["volume"],
            )
        )

    return items


@router.get("/sectors", response_model=list[SectorSummary])
async def list_sectors(
    session: AsyncSession = Depends(get_session),
) -> list[SectorSummary]:
    """List predefined sectors with current stock counts."""
    stmt = (
        select(Stock.sector, func.count(Stock.id))
        .where(Stock.sector.is_not(None))
        .group_by(Stock.sector)
    )
    result = await session.exec(stmt)
    counts = {s: c for s, c in result.all() if s}

    summaries = [
        SectorSummary(name=sec, stock_count=counts.get(sec, 0))
        for sec in PREDEFINED_SECTORS
    ]
    summaries.sort(key=lambda x: (-x.stock_count, x.name))
    return summaries


@router.get("/{symbol}", response_model=StockResponse)
async def get_stock(
    symbol: str,
    session: AsyncSession = Depends(get_session),
) -> StockResponse:
    """Get detailed info for a single stock, including tags and latest snapshot."""
    stmt = select(Stock).where(Stock.symbol == symbol.upper())
    result = await session.exec(stmt)
    stock = result.first()

    if not stock:
        raise HTTPException(status_code=404, detail=f"Stock '{symbol}' not found")

    # Latest snapshot.
    snap_stmt = (
        select(DailySnapshot).where(trading_session(DailySnapshot.snapshot_date))
        .where(DailySnapshot.stock_id == stock.id)
        .order_by(DailySnapshot.snapshot_date.desc(), DailySnapshot.created_at.desc(), DailySnapshot.id.desc())
        .limit(1)
    )
    snap_result = await session.exec(snap_stmt)
    latest = snap_result.first()

    # Tags.
    links = memberships()
    tag_stmt = (
        select(Tag.label)
        .join(links, links.c.tag_id == Tag.id)
        .where(links.c.stock_id == stock.id)
    )
    tag_result = await session.exec(tag_stmt)
    tags = list(tag_result.all())

    # 52-week high & drawdown over 365 calendar days
    high_52w = None
    drawdown_52w = None
    latest_price = (latest.close or latest.ltp) if latest else None
    if latest and latest_price:
        ref_date = latest.snapshot_date
        cutoff_date = ref_date - timedelta(days=365)
        high_stmt = (
            select(
                func.max(
                    func.coalesce(DailySnapshot.high, DailySnapshot.ltp)
                )
            )
            .where(
                DailySnapshot.stock_id == stock.id,
                trading_session(DailySnapshot.snapshot_date),
                DailySnapshot.snapshot_date >= cutoff_date,
                DailySnapshot.snapshot_date <= ref_date,
            )
        )
        high_res = await session.exec(high_stmt)
        high_52w = high_res.one_or_none()
        if high_52w and high_52w > 0:
            drawdown_52w = round(((latest_price - high_52w) / high_52w) * 100, 1)

    return StockResponse(
        id=stock.id,
        symbol=stock.symbol,
        name=stock.name,
        sector=stock.sector,
        is_active=stock.is_active,
        last_activated_at=stock.last_activated_at,
        tags=tags,
        high_52w=high_52w,
        drawdown_52w_high=drawdown_52w,
        latest_snapshot=(
            SnapshotResponse(
                ltp=latest_price,
                open=latest.open,
                high=latest.high,
                low=latest.low,
                close=latest.close,
                volume=latest.volume,
                change_pct=latest.change_pct,
                date=latest.snapshot_date,
            )
            if latest
            else None
        ),
    )


def _daily_change(current: DailySnapshot, previous: DailySnapshot | None) -> float | None:
    """Match the displayed close to the preceding exchange session, never a gap."""
    if (current.close is not None and previous is not None
            and previous.close is not None and previous.close > 0
            and previous.snapshot_date == get_prior_trading_day(current.snapshot_date, inclusive=False)):
        return (current.close - previous.close) / previous.close * 100
    # A screener's percentage may describe a different intraday last trade.
    if current.close is None or current.close == current.ltp:
        return current.change_pct
    return None


@router.get("/{symbol}/history", response_model=list[SnapshotResponse])
async def get_stock_history(
    symbol: str,
    session: AsyncSession = Depends(get_session),
    skip: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=1000),
) -> list[SnapshotResponse]:
    """Get daily snapshot history for a stock (newest first)."""
    stock_stmt = select(Stock).where(Stock.symbol == symbol.upper())
    stock_result = await session.exec(stock_stmt)
    stock = stock_result.first()

    if not stock:
        raise HTTPException(status_code=404, detail=f"Stock '{symbol}' not found")

    stock_id = stock.id
    stock_sym = stock.symbol

    # Count sessions, not screener hits. A long history may still lack recent candles.
    snap = DailySnapshot
    eligible = (snap.stock_id == stock_id) & trading_session(snap.snapshot_date)
    complete = (
        snap.open.is_not(None) & snap.high.is_not(None) &
        snap.low.is_not(None) & snap.close.is_not(None)
    )
    sessions = func.count(snap.snapshot_date.distinct())
    coverage = select(sessions, sessions.filter(complete), sessions.filter(snap.high > snap.low)).where(
        eligible, snap.snapshot_date >= market_day() - timedelta(days=365)
    )
    total, covered, ranged = (await session.exec(coverage)).one()
    if total < 100 or covered < total or ranged < 20:
        try:
            fetcher = HistoryFetcher()
            await fetcher.backfill_stock(
                stock_id=stock_id,
                symbol=stock_sym,
                screener_id=None,
                session=session,
                range_str="2y",
            )
        except Exception as e:
            logger.warning("Auto backfill for %s failed: %s", stock_sym, e)
            await session.rollback()

    # Multiple screeners can observe the same session. Rank before paginating.
    ranked = select(
        snap.id,
        func.row_number().over(
            partition_by=snap.snapshot_date,
            order_by=(complete.desc(), snap.created_at.desc(), snap.id.desc()),
        ).label("session_rank"),
    ).where(eligible).subquery()
    stmt = (
        select(snap)
        .join(ranked, ranked.c.id == snap.id)
        .where(ranked.c.session_rank == 1)
        .order_by(snap.snapshot_date.desc())
        .offset(skip)
        .limit(limit + 1)  # Previous close for the final visible session.
    )
    snapshots = (await session.exec(stmt)).all()

    # Sparse screener history may still have a preceding close in the market archive.
    gaps = [row.snapshot_date for i, row in enumerate(snapshots[:limit])
            if i + 1 == len(snapshots) or snapshots[i + 1].close is None or
            snapshots[i + 1].snapshot_date != get_prior_trading_day(row.snapshot_date, inclusive=False)]
    archived = {}
    if gaps:
        quotes = daily_quotes(gaps).subquery().c
        changes = select(quotes.snapshot_date, quotes.change_pct).where(quotes.stock_id == stock_id)
        archived = dict((await session.exec(changes)).all())

    return [
        SnapshotResponse(
            ltp=s.ltp,
            open=s.open,
            high=s.high,
            low=s.low,
            close=s.close,
            volume=s.volume,
            change_pct=archived.get(s.snapshot_date, _daily_change(
                s, snapshots[i + 1] if i + 1 < len(snapshots) else None)),
            date=s.snapshot_date,
        )
        for i, s in enumerate(snapshots[:limit])
    ]


@router.get("/{symbol}/returns", response_model=list[StockReturnsItem])
async def get_stock_returns(
    symbol: str,
    session: AsyncSession = Depends(get_session),
    limit: int = Query(12, ge=1, le=52, description="Number of weeks"),
) -> list[StockReturnsItem]:
    """Get weekly returns history for a stock (newest first)."""
    stock_stmt = select(Stock).where(Stock.symbol == symbol.upper())
    stock_result = await session.exec(stock_stmt)
    stock = stock_result.first()

    if not stock:
        raise HTTPException(status_code=404, detail=f"Stock '{symbol}' not found")

    stmt = (
        select(WeeklyReturns)
        .where(WeeklyReturns.stock_id == stock.id)
        .order_by(WeeklyReturns.week_start.desc())
        .limit(limit)
    )
    result = await session.exec(stmt)
    returns = list(result.all())

    return [
        StockReturnsItem(
            week_start=r.week_start,
            week_end=r.week_end,
            open_ltp=r.open_ltp,
            close_ltp=r.close_ltp,
            return_pct=r.return_pct,
        )
        for r in returns
    ]
