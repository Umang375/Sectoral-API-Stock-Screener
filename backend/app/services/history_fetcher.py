"""Historical price fetcher using Yahoo Finance.

Automatically backfills 2 years of daily price snapshots for newly added stocks,
ensuring multi-period returns (1w, 1m, 3m, 6m, 1y, 2y) and 52W high drawdown
are immediately available across the dashboard and stocks views.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import logging
from typing import Any

import httpx
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.market_clock import market_day, market_now
from app.models.returns import WeeklyReturns
from app.services.market_calendar import get_anchor_trading_date, get_prior_trading_day, is_trading_day, week_boundary
from app.database import async_session_factory
from app.models.intelligence import MarketPrice
from app.models.screener import Screener
from app.models.stock import DailySnapshot, Stock

logger = logging.getLogger(__name__)


async def complete_imported_weeks(session, stock_id):
    """Populate the full imported range without touching unrelated stocks."""
    p = MarketPrice
    prices = dict((await session.exec(select(p.price_date, p.close).where(
        p.stock_id == stock_id, p.close > 0, p.close < float("inf")))).all())
    if not prices:
        return
    w = WeeklyReturns
    previous = {row.week_start: row for row in (await session.exec(
        select(w).where(w.stock_id == stock_id))).all()}
    now = market_now()
    through = now.date() - timedelta(days=int(now.hour < 16))
    first = min(prices)
    monday = first - timedelta(days=first.weekday())
    last = max(prices)
    while week_boundary(monday) <= through and monday <= last:
        end = week_boundary(monday)
        opening = prices.get(get_prior_trading_day(monday, inclusive=False))
        closing = prices.get(get_prior_trading_day(end))
        if opening and closing:
            row = previous.get(monday) or w(stock_id=stock_id, week_start=monday)
            row.week_end, row.open_ltp, row.close_ltp = end, opening, closing
            row.return_pct = round((closing - opening) / opening * 100, 4)
            session.add(row)
        monday += timedelta(days=7)


def apply_ohlc(snapshot: DailySnapshot, point: dict) -> bool:
    """Repair a missing or placeholder candle without changing the screener LTP."""
    op, high, low, close = (point.get(k) for k in ("open", "high", "low", "close"))
    if None in (op, high, low, close) or not (
        0 < low <= min(op, close) <= max(op, close) <= high < float("inf")
    ):
        return False
    if (snapshot.raw_data or {}).get("archive_ohlc"):
        return False
    current = (snapshot.open, snapshot.high, snapshot.low, snapshot.close)
    if (None not in current and 0 < snapshot.low < snapshot.high
            and snapshot.low <= snapshot.open <= snapshot.high
            and snapshot.low <= snapshot.close <= snapshot.high):
        return False
    if current == (op, high, low, close):
        return False
    snapshot.open, snapshot.high, snapshot.low, snapshot.close = op, high, low, close
    if not snapshot.volume and point.get("volume"):
        snapshot.volume = point["volume"]
    return True


class HistoryFetcher:
    """Fetches historical daily close prices for Indian stocks from Yahoo Finance."""

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/126.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json",
    }

    def __init__(self, timeout: float = 15.0) -> None:
        self._timeout = timeout

    async def fetch_history(
        self, symbol: str, range_str: str = "2y"
    ) -> list[dict[str, Any]]:
        """Fetch daily closing prices for an equity symbol.

        Tries NSE ({symbol}.NS) first, then BSE ({symbol}.BO) as fallback.
        Returns a list of dicts:
            [{"date": date, "ltp": float, "volume": int | None, "change_pct": float | None}, ...]
        sorted chronologically.
        """
        clean_symbol = symbol.strip().upper()
        # Candidates to try on Yahoo Finance
        candidates = [f"{clean_symbol}.NS", f"{clean_symbol}.BO", clean_symbol]

        async with httpx.AsyncClient(headers=self.HEADERS, timeout=self._timeout) as client:
            for ticker in candidates:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={range_str}&interval=1d"
                try:
                    resp = await client.get(url)
                    if resp.status_code != 200:
                        continue

                    data = resp.json()
                    chart = data.get("chart", {})
                    result = chart.get("result")
                    if not result or not isinstance(result, list):
                        continue

                    series = result[0]
                    timestamps = series.get("timestamp", [])
                    indicators = series.get("indicators", {}).get("quote", [{}])[0]
                    opens = indicators.get("open", [])
                    highs = indicators.get("high", [])
                    lows = indicators.get("low", [])
                    closes = indicators.get("close", [])
                    volumes = indicators.get("volume", [])

                    if not timestamps or not closes:
                        continue

                    points: list[dict[str, Any]] = []
                    prev_close: float | None = None

                    open_list = opens if len(opens) == len(timestamps) else [None] * len(timestamps)
                    high_list = highs if len(highs) == len(timestamps) else [None] * len(timestamps)
                    low_list = lows if len(lows) == len(timestamps) else [None] * len(timestamps)
                    vol_list = volumes if len(volumes) == len(timestamps) else [None] * len(timestamps)

                    for ts, close, op, hi, lo, vol in zip(timestamps, closes, open_list, high_list, low_list, vol_list, strict=False):
                        if close is None:
                            continue

                        pt_date = datetime.fromtimestamp(ts, tz=timezone.utc).date()
                        if vol == 0 or not is_trading_day(pt_date):
                            continue
                        close_rounded = round(float(close), 2)
                        open_rounded = round(float(op), 2) if op is not None else None
                        high_rounded = round(float(hi), 2) if hi is not None else None
                        low_rounded = round(float(lo), 2) if lo is not None else None

                        change_pct: float | None = None
                        if (prev_close and prev_close > 0 and points[-1]["date"] ==
                                get_prior_trading_day(pt_date, inclusive=False)):
                            change_pct = round(
                                ((close_rounded - prev_close) / prev_close) * 100, 2
                            )
                        prev_close = close_rounded

                        points.append(
                            {
                                "date": pt_date,
                                "ltp": close_rounded,
                                "open": open_rounded,
                                "high": high_rounded,
                                "low": low_rounded,
                                "close": close_rounded,
                                "volume": int(vol) if vol is not None else None,
                                "change_pct": change_pct,
                            }
                        )

                    if points:
                        logger.info(
                            "Fetched %d historical price points for %s via %s",
                            len(points),
                            clean_symbol,
                            ticker,
                        )
                        return points

                except Exception as e:
                    logger.debug("Attempt to fetch history for %s via %s failed: %s", clean_symbol, ticker, e)

        logger.warning("Could not fetch historical data for symbol: %s from Yahoo Finance", clean_symbol)
        return []

    async def backfill_stock(
        self,
        stock_id: int,
        symbol: str,
        session: AsyncSession,
        screener_id: int | None = None,
        range_str: str = "2y",
    ) -> int:
        """Fetch history, compute 2-year return, and insert 1-year DailySnapshot records."""
        points = await self.fetch_history(symbol, range_str=range_str)
        if not points:
            return 0

        resolved_screener_id = screener_id
        if resolved_screener_id is None:
            screener_stmt = select(Screener.id).order_by(Screener.id.asc()).limit(1)
            resolved_screener_id = (await session.exec(screener_stmt)).first()

        # Compute 2Y return with respect to latest 1D date if 2y data is available
        ret_2y: float | None = None
        if len(points) >= 2:
            latest_pt = points[-1]
            latest_close = latest_pt.get("close") or latest_pt.get("ltp")
            latest_date = latest_pt["date"]
            target = get_anchor_trading_date(latest_date, 730)
            base = next((p.get("close") for p in points if p["date"] == target), None)
            if base and base > 0 and latest_close and latest_close > 0:
                ret_2y = round((latest_close / base - 1) * 100, 2)

        # Update stock's return_2y on master record
        stock_updated = False
        if ret_2y is not None:
            stock = await session.get(Stock, stock_id)
            if stock and stock.return_2y != ret_2y:
                stock.return_2y = ret_2y
                session.add(stock)
                stock_updated = True

        # PRESERVE ONLY TILL 1 YR (365 days) in DailySnapshot
        cutoff_1y = market_day() - timedelta(days=365)
        filtered_points = [pt for pt in points if pt["date"] >= cutoff_1y]

        # Query existing snapshots to update flat legacy rows and avoid duplicates.
        # MarketPrice is maintained separately so historical Yahoo data can
        # measure a screener signal without masquerading as a screener result.
        existing_stmt = select(DailySnapshot).where(
            DailySnapshot.stock_id == stock_id
        )
        existing_res = await session.exec(existing_stmt)
        existing_map = defaultdict(list)
        for snapshot in existing_res.all():
            existing_map[snapshot.snapshot_date].append(snapshot)
        market_price_stmt = select(MarketPrice.price_date).where(
            MarketPrice.stock_id == stock_id
        )
        market_price_res = await session.exec(market_price_stmt)
        market_price_dates = set(market_price_res.all())

        new_snapshots: list[DailySnapshot] = []
        new_market_prices: list[MarketPrice] = []
        updated_count = 0

        for pt in points:
            if pt["date"] not in market_price_dates:
                market_price_dates.add(pt["date"])
                new_market_prices.append(
                    MarketPrice(
                        stock_id=stock_id,
                        price_date=pt["date"],
                        close=pt.get("close", pt["ltp"]),
                        volume=pt["volume"],
                        change_pct=pt["change_pct"],
                        source="yahoo_finance",
                    )
                )

        for pt in filtered_points:
            d = pt["date"]
            if d in existing_map:
                for curr in existing_map[d]:
                    if apply_ohlc(curr, pt):
                        updated_count += 1
                continue

            existing_map[d] = []
            if resolved_screener_id is not None:
                new_snapshots.append(
                    DailySnapshot(
                        stock_id=stock_id,
                        screener_id=resolved_screener_id,
                        ltp=pt["ltp"],
                        open=pt.get("open"),
                        high=pt.get("high"),
                        low=pt.get("low"),
                        close=pt.get("close", pt["ltp"]),
                        volume=pt["volume"],
                        change_pct=pt.get("change_pct"),
                        snapshot_date=pt["date"],
                        raw_data={"source": "yahoo_finance_backfill"},
                        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                    )
                )

        try:
            if new_snapshots:
                session.add_all(new_snapshots)
            if new_market_prices:
                session.add_all(new_market_prices)
            if new_snapshots or new_market_prices or updated_count > 0 or stock_updated:
                if new_market_prices:
                    await session.flush()
                    await complete_imported_weeks(session, stock_id)
                await session.commit()
                logger.info(
                    "Backfilled %d snapshots, %d market prices, and updated %d snapshots for %s (stock_id=%d, return_2y=%s%%)",
                    len(new_snapshots),
                    len(new_market_prices),
                    updated_count,
                    symbol,
                    stock_id,
                    ret_2y,
                )
        except Exception:
            await session.rollback()
            logger.exception("Failed to commit backfill for %s", symbol)
            raise

        return len(new_snapshots) + len(new_market_prices) + updated_count


async def backfill_stocks_in_background(
    stocks_to_backfill: list[tuple[int, str]], screener_id: int
) -> None:
    """Background worker function to backfill 2-year history for newly discovered stocks.

    Args:
        stocks_to_backfill: List of (stock_id, symbol)
        screener_id: Screener to associate provenance with
    """
    if not stocks_to_backfill:
        return

    logger.info("Starting background history backfill for %d new stocks", len(stocks_to_backfill))
    fetcher = HistoryFetcher()

    async with async_session_factory() as session:
        for stock_id, symbol in stocks_to_backfill:
            try:
                await fetcher.backfill_stock(
                    stock_id=stock_id,
                    symbol=symbol,
                    screener_id=screener_id,
                    session=session,
                )
            except Exception:
                logger.exception("Background history backfill failed for %s", symbol)

    logger.info("Completed background history backfill for %d new stocks", len(stocks_to_backfill))
