"""Shared close-to-close observations for tag returns and weekly forecasts."""

from datetime import date

from sqlalchemy import literal, union_all
from sqlmodel import func, select

from app.models.intelligence import MarketPrice
from app.models.stock import DailySnapshot

NSE_SOURCE = "nse_bhavcopy"


def valid_price(price, change):
    # PostgreSQL sorts NaN above Infinity. Neither can be a usable quote.
    return (price > 0, price < float("inf"), change > -100, change < float("inf"))


def daily_quotes(dates: list[date]):
    """Preserve the latest valid snapshot, filling gaps from market prices only."""
    s, p = DailySnapshot, MarketPrice
    candidates = union_all(
        select(s.stock_id, s.snapshot_date, s.change_pct, literal(0).label("priority"),
               s.created_at, s.id).where(s.snapshot_date.in_(dates), *valid_price(s.ltp, s.change_pct)),
        select(p.stock_id, p.price_date, p.change_pct, literal(1), p.captured_at, p.id)
        .where(p.price_date.in_(dates), *valid_price(p.close, p.change_pct)),
    ).subquery().c
    ranked = select(
        candidates.stock_id, candidates.snapshot_date, candidates.change_pct,
        func.row_number().over(
            partition_by=(candidates.stock_id, candidates.snapshot_date),
            order_by=(candidates.priority, candidates.created_at.desc(), candidates.id.desc()),
        ).label("rn"),
    ).subquery().c
    return select(ranked.stock_id, ranked.snapshot_date, ranked.change_pct).where(ranked.rn == 1)
