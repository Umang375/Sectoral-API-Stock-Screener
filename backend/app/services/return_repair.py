"""Transactional PostgreSQL refresh for the selected range of completed sessions."""
from datetime import date, timedelta

from sqlalchemy import column, insert, table, text
from sqlmodel import select

from app.models.stock import DailySnapshot, Stock
from app.services.stock_metrics import rolling_two_year
from app.services.market_calendar import is_trading_day, trading_session, week_boundary
from app.services.market_quotes import daily_quotes
from app.services.returns_calculator import ReturnsCalculator
from app.services.tag_policy import memberships


async def refresh_returns(session, start: date, end: date, *, weekly=True):
    """Stage one price per stock/session, then replace only derived observations."""
    if start > end:
        raise ValueError("Empty date range")
    await session.execute(text("SELECT pg_advisory_xact_lock(730621)"))
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    days = [day for day in days if is_trading_day(day)]
    await session.execute(text("""
        CREATE TEMP TABLE return_quotes (
            stock_id integer, day date, price double precision, pct double precision,
            PRIMARY KEY(stock_id, day)
        ) ON COMMIT DROP
    """))
    quotes = table("return_quotes", column("stock_id"), column("day"), column("price"), column("pct"))
    for offset in range(0, len(days), 60):
        stmt = daily_quotes(days[offset:offset + 60], include_price=True)
        await session.execute(insert(quotes).from_select(["stock_id", "day", "price", "pct"], stmt))

    # Preserve original intraday prices and payloads. Correct the derived percentage.
    stats = {}
    for key, statement in {
        "daily_snapshots": """
            UPDATE daily_snapshots s SET change_pct=q.pct
            FROM return_quotes q WHERE s.stock_id=q.stock_id AND s.snapshot_date=q.day
            AND s.close=q.price AND s.change_pct IS DISTINCT FROM q.pct""",
        "market_prices": """
            UPDATE market_prices p SET change_pct=q.pct, close=q.price
            FROM return_quotes q WHERE p.stock_id=q.stock_id AND p.price_date=q.day
            AND q.price IS NOT NULL AND q.pct IS NOT NULL
            AND (p.close=q.price OR p.source IN ('chartlink','chartlink_snapshot','yahoo_finance','yahoo_finance_legacy'))
            AND (p.close,p.change_pct) IS DISTINCT FROM (q.price,q.pct)""",
    }.items():
        stats[key] = (await session.execute(text(statement))).rowcount

    await session.execute(text("""
        CREATE TEMP TABLE return_members (tag_id integer, stock_id integer, tagged_on date)
        ON COMMIT DROP
    """))
    members = table("return_members", column("tag_id"), column("stock_id"), column("tagged_on"))
    links = memberships().c
    await session.execute(insert(members).from_select(
        ["tag_id", "stock_id", "tagged_on"], select(links.tag_id, links.stock_id, links.tagged_on)))
    await session.execute(text("ANALYZE return_members"))
    await session.execute(text("ANALYZE return_quotes"))
    await session.execute(text("""
        CREATE TEMP TABLE return_sectors ON COMMIT DROP AS
        SELECT m.tag_id, q.day, round(avg(q.pct)::numeric,4) AS average,
               round((percentile_cont(0.5) WITHIN GROUP (ORDER BY q.pct))::numeric,4) AS median,
               count(*) AS total, count(*) FILTER (WHERE q.pct>0) AS up,
               count(*) FILTER (WHERE q.pct<0) AS down
        FROM return_quotes q JOIN return_members m ON q.stock_id=m.stock_id AND m.tagged_on<=q.day
        WHERE q.pct > -100 AND q.pct < 'Infinity'::float
        GROUP BY m.tag_id, q.day
    """))
    stats["sector_days"] = (await session.execute(text("SELECT count(*) FROM return_sectors"))).scalar_one()
    if len(days) > 30 and not stats["sector_days"]:
        raise RuntimeError("No eligible sector history found")
    stats["obsolete_sector_days"] = (await session.execute(text("""
        DELETE FROM tag_daily_returns t WHERE t.snapshot_date BETWEEN :start AND :end
        AND NOT EXISTS (SELECT 1 FROM return_sectors v WHERE v.tag_id=t.tag_id AND v.day=t.snapshot_date)
    """), dict(start=start, end=end))).rowcount
    stats["sector_days_changed"] = (await session.execute(text("""
        INSERT INTO tag_daily_returns AS t
            (tag_id,snapshot_date,avg_return_pct,median_return_pct,stock_count,advancing_count,declining_count)
        SELECT tag_id,day,average,median,total,up,down FROM return_sectors
        ON CONFLICT (tag_id,snapshot_date) DO UPDATE SET
            avg_return_pct=excluded.avg_return_pct, median_return_pct=excluded.median_return_pct,
            stock_count=excluded.stock_count, advancing_count=excluded.advancing_count,
            declining_count=excluded.declining_count
        WHERE (t.avg_return_pct,t.median_return_pct,t.stock_count,t.advancing_count,t.declining_count)
           IS DISTINCT FROM (excluded.avg_return_pct,excluded.median_return_pct,excluded.stock_count,
                             excluded.advancing_count,excluded.declining_count)
    """))).rowcount
    latest = select(DailySnapshot).distinct(DailySnapshot.stock_id).where(
        trading_session(DailySnapshot.snapshot_date), DailySnapshot.snapshot_date <= end
    ).order_by(DailySnapshot.stock_id, DailySnapshot.snapshot_date.desc(),
               DailySnapshot.created_at.desc(), DailySnapshot.id.desc())
    rows = {s.stock_id: s for s in (await session.exec(latest)).all()}
    returns = await rolling_two_year(session, rows)
    for stock in (await session.exec(select(Stock))).all():
        stock.return_2y = returns.get(stock.id)
    stats["two_year"] = len(returns)
    if weekly:
        calculator = ReturnsCalculator()
        monday = start - timedelta(days=start.weekday())
        stats.update(stock_weeks=0, sector_weeks=0)
        while week_boundary(monday) <= end:
            boundary = week_boundary(monday)
            stats["stock_weeks"] += await calculator._calculate_stock_returns(session, monday, boundary)
            stats["sector_weeks"] += await calculator._calculate_tag_returns(session, monday, boundary)
            await session.flush()
            monday += timedelta(days=7)
    return stats
