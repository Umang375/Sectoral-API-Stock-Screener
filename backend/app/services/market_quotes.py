"""Shared close-to-close observations for tag returns and weekly forecasts."""

from datetime import date

from sqlalchemy import case, literal, union_all, or_
from sqlmodel import func, select

from app.models.intelligence import MarketPrice
from app.models.stock import DailySnapshot
from app.services.market_calendar import get_prior_trading_day, is_trading_day, trading_session

NSE_SOURCE = "nse_bhavcopy"
HISTORY_SOURCES = ("yahoo_finance_backfill", "nse_session_backfill")


def genuine_snapshot():
    """Prices loaded solely to complete chart history do not count as screener hits."""
    return (func.coalesce(DailySnapshot.raw_data["source"].as_string(), "").not_in(HISTORY_SOURCES)
            & trading_session(DailySnapshot.snapshot_date))


def valid_price(price, change):
    # PostgreSQL sorts NaN above Infinity. Neither can be a usable quote.
    return (price > 0, price < float("inf"), change > -100, change < float("inf"))


def session_prices(dates: list[date]):
    """One observation per stock/session. Retain reported moves for LTP-only feeds."""
    s, p = DailySnapshot, MarketPrice
    days = [d for d in dates if is_trading_day(d)]
    actual = (s.close > 0) & (s.close < float("inf"))
    candidates = union_all(
        select(s.stock_id, s.snapshot_date, s.change_pct,
               case((actual, s.close)).label("price"), s.ltp.label("reported_price"),
               case((actual, 0), else_=1).label("priority"), s.created_at, s.id)
        .where(s.snapshot_date.in_(days), or_(actual, (s.ltp > 0) & (s.ltp < float("inf"))
               & (s.change_pct > -100) & (s.change_pct < float("inf")))),
        select(p.stock_id, p.price_date, p.change_pct, p.close, p.close,
               literal(2), p.captured_at, p.id)
        .where(p.price_date.in_(days), p.close > 0, p.close < float("inf")),
    ).subquery().c
    ranked = select(
        candidates.stock_id, candidates.snapshot_date, candidates.change_pct,
        candidates.price, candidates.reported_price,
        func.row_number().over(
            partition_by=(candidates.stock_id, candidates.snapshot_date),
            order_by=(candidates.priority, candidates.created_at.desc(), candidates.id.desc()),
        ).label("rn"),
    ).subquery().c
    return select(ranked.stock_id, ranked.snapshot_date, ranked.price,
                  ranked.reported_price, ranked.change_pct).where(ranked.rn == 1)


def daily_quotes(dates: list[date], *, include_price=False):
    """Use the preceding exchange close only. Never bridge a missing session."""
    prior = {d: get_prior_trading_day(d, inclusive=False) for d in dates if is_trading_day(d)}
    prices = session_prices(sorted(set(prior) | set(prior.values()))).cte()
    previous = prices.alias()
    current, last = prices.c, previous.c
    preceding = case(prior, value=current.snapshot_date) if prior else literal(None)
    change = case(
        ((current.price.is_not(None)) & last.price.is_not(None),
         (current.price - last.price) / last.price * 100),
        (current.price.is_(None) | (current.reported_price == current.price), current.change_pct),
    ).label("change_pct")
    rows = select(current.stock_id, current.snapshot_date, current.price, change).select_from(
        prices.outerjoin(previous, (last.stock_id == current.stock_id) & (last.snapshot_date == preceding))
    ).where(current.snapshot_date.in_(list(prior))).subquery().c
    if include_price:
        return select(rows.stock_id, rows.snapshot_date, rows.price, rows.change_pct)
    return select(rows.stock_id, rows.snapshot_date, rows.change_pct).where(
        rows.change_pct > -100, rows.change_pct < float("inf"))
