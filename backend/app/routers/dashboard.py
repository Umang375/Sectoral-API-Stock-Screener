"""Dashboard API router — aggregated summary for the frontend homepage.

WHY a dedicated dashboard endpoint instead of making the frontend call
multiple endpoints and stitching data together?
- Fewer HTTP round-trips: 1 request vs 4 separate requests.
- The backend can optimise the queries (parallel execution, pre-computed data).
- Frontend stays dumb and fast — just renders what it receives.

This is the BFF (Backend For Frontend) pattern applied to a single endpoint.
"""

from datetime import datetime, timezone, timedelta

from fastapi import APIRouter, Depends
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.database import get_session
from app.models.intelligence import MarketPrice
from app.models.returns import TagDailyReturns, TagWeeklyReturns, WeeklyReturns
from app.services.market_calendar import trading_session
from app.services.market_quotes import genuine_snapshot
from app.models.stock import DailySnapshot, Stock
from app.models.tag import Tag
from app.market_clock import market_day
from app.services.tag_policy import active_ids, memberships
from app.models.webhook import WebhookAlert
from app.schemas.returns import (
    DashboardAlert,
    DashboardLifecycleStock,
    DashboardResponse,
    DashboardStock,
    DashboardTag,
)
from app.services.screener_activity import get_activity
from app.services.breakouts import report as breakout_report
from app.services.market_calendar import get_expected_trading_days

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


async def dashboard_alerts(session: AsyncSession):
    # ── Recent alerts ────────────────────────────────────────────────────
    ist = timezone(timedelta(hours=5, minutes=30))
    midnight = datetime.now(ist).replace(hour=0, minute=0, second=0, microsecond=0)
    # SQLModel handles the storage conversion and requires an aware instant.
    start = midnight.astimezone(timezone.utc)
    alerts_today = (await session.exec(select(func.count(WebhookAlert.id)).where(
        WebhookAlert.triggered_at >= start,
        WebhookAlert.triggered_at < start + timedelta(days=1),
    ))).one()
    alerts_stmt = (
        select(Stock.symbol, WebhookAlert.alert_type, WebhookAlert.triggered_at)
        .join(Stock, Stock.id == WebhookAlert.stock_id)
        .order_by(WebhookAlert.triggered_at.desc())
        .limit(5)
    )
    alerts_result = await session.exec(alerts_stmt)
    alerts_rows = list(alerts_result.all())

    recent_alerts = [
        DashboardAlert(
            stock=row[0],
            alert_type=row[1],
            time=(row[2] if row[2].tzinfo else row[2].replace(tzinfo=timezone.utc))
                .astimezone(ist).strftime("%d %b %H:%M"),
        )
        for row in alerts_rows
    ]

    return alerts_today, recent_alerts


@router.get("/activity")
async def activity_dashboard(session: AsyncSession = Depends(get_session)) -> dict:
    """Lightweight homepage data. The legacy summary stays available to other clients."""
    alerts_today, recent_alerts = await dashboard_alerts(session)
    activity = await get_activity(session)
    latest = (await session.exec(select(func.max(DailySnapshot.snapshot_date)).where(trading_session(DailySnapshot.snapshot_date)))).one()
    return dict(activity=activity, breakouts=await breakout_report(session),
                alerts_today=alerts_today, recent_alerts=recent_alerts,
                last_updated=latest.strftime("%d %b %Y") if latest else None)


@router.get("", response_model=DashboardResponse)
async def get_dashboard(
    session: AsyncSession = Depends(get_session),
) -> DashboardResponse:
    """Return a single aggregated dashboard summary.

    Includes:
    - Top 10 stocks by weekly return
    - Top 10 tags by average weekly return
    - 5 most recent webhook alerts
    - Total counts
    """
    # ── Top stocks TODAY (by daily change %) ──────────────────────────
    # Find the most recent snapshot date, then get the top 10 gainers.
    latest_date_stmt = select(func.max(DailySnapshot.snapshot_date)).where(trading_session(DailySnapshot.snapshot_date))
    latest_date_result = await session.exec(latest_date_stmt)
    latest_date = latest_date_result.one()

    last_updated_str = latest_date.strftime("%d %b %Y") if latest_date else None

    mapping = memberships()
    links = mapping.c
    top_stocks_today: list[DashboardStock] = []
    if latest_date:
        daily_stmt = (
            select(Stock.symbol, DailySnapshot.change_pct)
            .join(Stock, Stock.id == DailySnapshot.stock_id)
            .where(DailySnapshot.snapshot_date == latest_date)
            .where(DailySnapshot.change_pct.is_not(None))
            .order_by(DailySnapshot.change_pct.desc())
            .limit(10)
        )
        daily_result = await session.exec(daily_stmt)
        daily_rows = list(daily_result.all())

        for row in daily_rows:
            tag_stmt = (
                select(Tag.label)
                .join(mapping, links.tag_id == Tag.id)
                .join(Stock, Stock.id == links.stock_id)
                .where(Stock.symbol == row[0])
            )
            tag_result = await session.exec(tag_stmt)
            tags = list(tag_result.all())
            top_stocks_today.append(
                DashboardStock(symbol=row[0], return_pct=row[1], tags=tags)
            )

    # ── Top stocks this week (by return %) ───────────────────────────────
    top_stocks_stmt = (
        select(
            Stock.symbol,
            WeeklyReturns.stock_id,
            WeeklyReturns.return_pct,
            WeeklyReturns.week_start,
            WeeklyReturns.week_end,
        )
        .join(Stock, Stock.id == WeeklyReturns.stock_id)
        .order_by(WeeklyReturns.week_start.desc(), WeeklyReturns.return_pct.desc())
        .limit(10)
    )
    top_stocks_result = await session.exec(top_stocks_stmt)
    top_stocks_rows = list(top_stocks_result.all())

    top_stocks: list[DashboardStock] = []
    for row in top_stocks_rows:
        # Get tags for this stock.
        tag_stmt = (
            select(Tag.label)
            .join(mapping, links.tag_id == Tag.id)
            .join(Stock, Stock.id == links.stock_id)
            .where(Stock.symbol == row[0])
        )
        tag_result = await session.exec(tag_stmt)
        tags = list(tag_result.all())

        points_stmt = select(func.count(func.distinct(MarketPrice.price_date))).where(
            MarketPrice.stock_id == row[1],
            MarketPrice.price_date >= row[3],
            MarketPrice.price_date <= row[4],
        )
        points_result = await session.exec(points_stmt)
        data_points = points_result.one()

        expected_days = get_expected_trading_days(row[3], row[4])
        top_stocks.append(
            DashboardStock(
                symbol=row[0],
                return_pct=row[2],
                tags=tags,
                data_points=data_points,
                is_complete=data_points >= expected_days,
            )
        )

    # ── Top tags this week (by avg return %) ─────────────────────────────
    top_tags_stmt = (
        select(
            Tag.label,
            TagWeeklyReturns.tag_id,
            TagWeeklyReturns.avg_return_pct,
            TagWeeklyReturns.stock_count,
            TagWeeklyReturns.week_start,
            TagWeeklyReturns.week_end,
        )
        .join(Tag, Tag.id == TagWeeklyReturns.tag_id)
        .where(Tag.id.in_(active_ids()),
               TagWeeklyReturns.week_start == select(func.max(TagWeeklyReturns.week_start)).scalar_subquery())
        .order_by(
            TagWeeklyReturns.week_start.desc(),
            TagWeeklyReturns.avg_return_pct.desc(),
        )
        .limit(10)
    )
    top_tags_result = await session.exec(top_tags_stmt)
    top_tags_rows = list(top_tags_result.all())

    top_tags = []
    for row in top_tags_rows:
        points_stmt = (
            select(func.count(func.distinct(MarketPrice.price_date)))
            .join(mapping, links.stock_id == MarketPrice.stock_id)
            .where(
                links.tag_id == row[1],
                MarketPrice.price_date >= row[4],
                MarketPrice.price_date <= row[5],
            )
        )
        points_result = await session.exec(points_stmt)
        data_points = points_result.one()
        expected_days = get_expected_trading_days(row[4], row[5])
        top_tags.append(
            DashboardTag(
                tag=row[0],
                avg_return_pct=row[2],
                stock_count=row[3],
                data_points=data_points,
                is_complete=data_points >= expected_days,
            )
        )

    # ── Top sectors TODAY (end-of-day aggregate) ───────────────────────
    latest_tag_date_stmt = select(func.max(TagDailyReturns.snapshot_date)).where(trading_session(TagDailyReturns.snapshot_date))
    latest_tag_date_result = await session.exec(latest_tag_date_stmt)
    latest_tag_date = latest_tag_date_result.one()
    top_tags_today: list[DashboardTag] = []
    if latest_tag_date:
        daily_tags_stmt = (
            select(Tag.label, TagDailyReturns.avg_return_pct, TagDailyReturns.stock_count)
            .join(Tag, Tag.id == TagDailyReturns.tag_id)
            .where(TagDailyReturns.snapshot_date == latest_tag_date, Tag.id.in_(active_ids()))
            .order_by(TagDailyReturns.avg_return_pct.desc())
            .limit(10)
        )
        daily_tags_result = await session.exec(daily_tags_stmt)
        top_tags_today = [
            DashboardTag(tag=row[0], avg_return_pct=row[1], stock_count=row[2])
            for row in daily_tags_result.all()
        ]

    alerts_today, recent_alerts = await dashboard_alerts(session)

    # ── Counts ───────────────────────────────────────────────────────────
    stock_count_result = await session.exec(select(func.count(Stock.id)).where(Stock.is_active.is_(True)))
    total_stocks = stock_count_result.one()

    tag_count_result = await session.exec(select(func.count(Tag.id)))
    total_tags = tag_count_result.one()

    # ── Stock Lifecycle: Dumped & Added Stocks ───────────────────────────
    today = market_day()
    max_snap_subq = (
        select(
            DailySnapshot.stock_id,
            func.max(DailySnapshot.snapshot_date).label("latest_snap"),
        )
        .where(genuine_snapshot())
        .group_by(DailySnapshot.stock_id)
        .subquery()
    )

    # 1. Dumped Stocks (is_active == False)
    dumped_stmt = (
        select(
            Stock,
            max_snap_subq.c.latest_snap,
        )
        .outerjoin(max_snap_subq, Stock.id == max_snap_subq.c.stock_id)
        .where(Stock.is_active == False)  # noqa: E712
        .order_by(max_snap_subq.c.latest_snap.desc().nullslast())
    )
    dumped_res = await session.exec(dumped_stmt)
    dumped_rows = list(dumped_res.all())

    dumped_stock_ids = [st.id for st, _ in dumped_rows]
    dumped_ltps = {}
    if dumped_stock_ids:
        ltp_stmt = (
            select(DailySnapshot.stock_id, DailySnapshot.ltp)
            .join(
                max_snap_subq,
                (DailySnapshot.stock_id == max_snap_subq.c.stock_id)
                & (DailySnapshot.snapshot_date == max_snap_subq.c.latest_snap),
            )
            .where(DailySnapshot.stock_id.in_(dumped_stock_ids))
        )
        ltp_res = await session.exec(ltp_stmt)
        for sid, ltp in ltp_res.all():
            dumped_ltps[sid] = ltp

    dumped_stocks = [
        DashboardLifecycleStock(
            symbol=stock.symbol,
            name=stock.name,
            sector=stock.sector,
            status="dumped",
            date=last_date,
            days_inactive=(today - last_date).days if last_date else None,
            ltp=dumped_ltps.get(stock.id),
        )
        for stock, last_date in dumped_rows
    ]

    # 2. Recently Added & Reactivated Stocks (past 14 days)
    added_cutoff = today - timedelta(days=14)
    added_stmt = (
        select(Stock)
        .where(
            Stock.is_active == True,  # noqa: E712
            (Stock.last_activated_at >= added_cutoff)
            | (func.date(Stock.first_seen) >= added_cutoff),
        )
        .order_by(Stock.last_activated_at.desc(), Stock.first_seen.desc())
    )
    added_res = await session.exec(added_stmt)
    added_rows = list(added_res.all())

    added_stock_ids = [st.id for st in added_rows]
    added_ltps = {}
    if added_stock_ids:
        added_snap_stmt = (
            select(DailySnapshot.stock_id, DailySnapshot.ltp)
            .join(
                max_snap_subq,
                (DailySnapshot.stock_id == max_snap_subq.c.stock_id)
                & (DailySnapshot.snapshot_date == max_snap_subq.c.latest_snap),
            )
            .where(DailySnapshot.stock_id.in_(added_stock_ids))
        )
        added_snap_res = await session.exec(added_snap_stmt)
        for sid, ltp in added_snap_res.all():
            added_ltps[sid] = ltp

    recently_added_stocks = []
    for stock in added_rows:
        first_date = stock.first_seen.date() if isinstance(stock.first_seen, datetime) else stock.first_seen
        is_reactivated = bool(stock.last_activated_at and first_date and (stock.last_activated_at > first_date))
        status = "reactivated" if is_reactivated else "new"
        active_date = stock.last_activated_at if is_reactivated else first_date

        recently_added_stocks.append(
            DashboardLifecycleStock(
                symbol=stock.symbol,
                name=stock.name,
                sector=stock.sector,
                status=status,
                date=active_date,
                days_inactive=0,
                ltp=added_ltps.get(stock.id),
            )
        )

    return DashboardResponse(
        top_stocks_today=top_stocks_today,
        top_stocks_this_week=top_stocks,
        top_tags_this_week=top_tags,
        top_tags_today=top_tags_today,
        recent_alerts=recent_alerts,
        alerts_today=alerts_today,
        dumped_stocks=dumped_stocks,
        recently_added_stocks=recently_added_stocks,
        total_stocks_tracked=total_stocks,
        total_tags=total_tags,
        last_updated=last_updated_str,
    )

