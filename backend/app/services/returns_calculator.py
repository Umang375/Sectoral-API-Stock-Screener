"""Weekly returns calculator for stocks and tag cohorts.

PATTERN: Batch Processor
────────────────────────
This service runs as a scheduled batch job (Monday 7 AM), not on user requests.
It reads raw data (daily_snapshots), computes derived data (weekly_returns,
tag_weekly_returns), and writes the results back.

This is the MATERIALISED VIEW pattern implemented manually:
- Compute once → serve thousands of reads.
- Without this, every /api/tags/{label}/returns request would need a
  multi-table JOIN + GROUP BY + AVG/MEDIAN — expensive under 1000 concurrent users.

WHY manual materialisation instead of Postgres MATERIALIZED VIEW?
1. We need historical rows (one per week), not just the latest snapshot.
2. We want to track stock_count, both avg AND median — hard in a single SQL view.
3. It's more portable — no Postgres-specific DDL.

FORMULA:
  return_pct = ((close_ltp - open_ltp) / open_ltp) × 100

  open_ltp  = previous trading week closing price
  close_ltp = final trading session closing price
"""

import logging
from datetime import date, timedelta
from collections import defaultdict
from statistics import mean, median

from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.models.returns import TagDailyReturns, TagWeeklyReturns, WeeklyReturns
from app.models.stock import DailySnapshot
from app.market_clock import market_day
from app.services.tag_policy import memberships
from app.services.market_quotes import daily_quotes, session_prices
from app.services.market_calendar import get_expected_trading_days, get_prior_trading_day, is_trading_day

logger = logging.getLogger(__name__)


class ReturnsCalculator:
    """Computes and stores weekly returns for stocks and tag cohorts.

    Usage:
        calculator = ReturnsCalculator()
        summary = await calculator.calculate_all(session)
        # summary = {"stocks_processed": 342, "tags_processed": 87}
    """

    async def calculate_all(
        self,
        session: AsyncSession,
        target_date: date | None = None,
    ) -> dict[str, int]:
        """Run the full weekly returns pipeline.

        Args:
            session: Async database session.
            target_date: Compute returns for the week ending on/before this date.
                         Defaults to today (typically called on Monday for last week).

        Returns:
            Summary dict with counts of stocks and tags processed.
        """
        today = target_date or market_day()
        week_start, week_end = self._get_last_trading_week(today)
        expected_days = get_expected_trading_days(week_start, week_end)

        logger.info(
            "Calculating weekly returns for %s to %s (expected trading days: %d)",
            week_start.isoformat(),
            week_end.isoformat(),
            expected_days,
        )

        stocks_count = await self._calculate_stock_returns(session, week_start, week_end)
        tags_count = await self._calculate_tag_returns(session, week_start, week_end)

        await session.commit()

        logger.info(
            "Weekly returns complete: %d stocks, %d tags processed",
            stocks_count,
            tags_count,
        )
        return {"stocks_processed": stocks_count, "tags_processed": tags_count}

    async def calculate_daily_tag_returns(
        self,
        session: AsyncSession,
        snapshot_date: date,
    ) -> int:
        """Materialize end-of-day sector performance for one market date.

        Daily snapshots can exist once per screener, so each stock is first
        de-duplicated before its return is assigned to tags.
        """
        if not is_trading_day(snapshot_date):
            return 0
        quotes = daily_quotes([snapshot_date]).subquery()
        links = memberships().c
        tag_stmt = (select(links.tag_id, quotes.c.change_pct)
                    .join(quotes, quotes.c.stock_id == links.stock_id)
                    .where(links.tagged_on <= snapshot_date))
        tag_result = await session.exec(tag_stmt)
        returns_by_tag: dict[int, list[float]] = defaultdict(list)
        for tag_id, value in tag_result.all():
            returns_by_tag[tag_id].append(value)

        history = select(TagDailyReturns).where(TagDailyReturns.snapshot_date == snapshot_date)
        previous = {row.tag_id: row for row in (await session.exec(history)).all()}
        processed = 0
        for tag_id, values in returns_by_tag.items():
            existing = previous.pop(tag_id, None)
            payload = {
                "avg_return_pct": round(mean(values), 4),
                "median_return_pct": round(median(values), 4),
                "stock_count": len(values),
                "advancing_count": sum(value > 0 for value in values),
                "declining_count": sum(value < 0 for value in values),
            }
            if existing:
                for key, value in payload.items():
                    setattr(existing, key, value)
                session.add(existing)
            else:
                session.add(
                    TagDailyReturns(
                        tag_id=tag_id,
                        snapshot_date=snapshot_date,
                        **payload,
                    )
                )
            processed += 1

        for stale in previous.values():
            await session.delete(stale)
        await session.commit()
        return processed

    async def backfill_daily_tag_returns(self, session: AsyncSession) -> int:
        """Backfill daily sector rows from snapshots already in production."""
        dates_stmt = select(DailySnapshot.snapshot_date).distinct().order_by(
            DailySnapshot.snapshot_date
        )
        dates_result = await session.exec(dates_stmt)
        existing_dates_stmt = select(TagDailyReturns.snapshot_date).distinct()
        existing_dates_result = await session.exec(existing_dates_stmt)
        existing_dates = set(existing_dates_result.all())
        processed = 0
        for snapshot_date in dates_result.all():
            if not is_trading_day(snapshot_date) or snapshot_date in existing_dates:
                continue
            processed += await self.calculate_daily_tag_returns(session, snapshot_date)
        return processed

    async def calculate_recent_completed_weeks(
        self,
        session: AsyncSession,
        weeks: int = 3,
        target_date: date | None = None,
    ) -> int:
        """Calculate available completed weeks, oldest first, idempotently."""
        reference = target_date or market_day()
        total = 0
        for offset in range(weeks, 0, -1):
            week_end = self._get_last_trading_week(reference)[1] - timedelta(days=7 * (offset - 1))
            week_start = week_end - timedelta(days=4)
            total += await self._calculate_stock_returns(session, week_start, week_end)
            await self._calculate_tag_returns(session, week_start, week_end)
            await session.commit()
        return total

    # ── Per-stock returns ────────────────────────────────────────────────

    async def _calculate_stock_returns(
        self,
        session: AsyncSession,
        week_start: date,
        week_end: date,
    ) -> int:
        """Require both exchange endpoints. Do not label a partial move as a full week."""
        prior = get_prior_trading_day(week_start, inclusive=False)
        final = get_prior_trading_day(week_end)
        prices = session_prices([prior, final])
        by_stock = defaultdict(dict)
        for row in (await session.exec(prices)).all():
            if row.price is not None:
                by_stock[row.stock_id][row.snapshot_date] = row.price

        history = select(WeeklyReturns).where(WeeklyReturns.week_start == week_start)
        previous = {row.stock_id: row for row in (await session.exec(history)).all()}
        processed = 0
        for stock_id, values in by_stock.items():
            if final < week_start or prior not in values or final not in values:
                continue
            opening, closing = values[prior], values[final]
            row = previous.pop(stock_id, None) or WeeklyReturns(stock_id=stock_id, week_start=week_start)
            row.week_end = week_end
            row.open_ltp, row.close_ltp = opening, closing
            row.return_pct = round((closing - opening) / opening * 100, 4)
            session.add(row)
            processed += 1
        for stale in previous.values():
            await session.delete(stale)
        await session.flush()
        return processed

    # ── Per-tag aggregated returns ───────────────────────────────────────

    async def _calculate_tag_returns(
        self,
        session: AsyncSession,
        week_start: date,
        week_end: date,
    ) -> int:
        """Aggregate weekly returns by tag.

        For each tag:
        1. Find all stocks linked to that tag.
        2. Get their weekly returns (computed above).
        3. Calculate avg and median return_pct.
        4. Upsert into tag_weekly_returns table.

        WHY both avg AND median?
        - One stock with +50% return skews the average.
        - Median gives the "typical" stock performance in that sector.
        """
        # Two bulk reads, even when the catalog has thousands of sparse tags.
        links = memberships().c
        observations = (
            select(links.tag_id, WeeklyReturns.return_pct)
            .join(WeeklyReturns, WeeklyReturns.stock_id == links.stock_id)
            .where(links.tagged_on <= week_end, WeeklyReturns.week_start == week_start)
        )
        by_tag = defaultdict(list)
        for tag_id, value in (await session.exec(observations)).all():
            if value is not None:
                by_tag[tag_id].append(value)

        history = select(TagWeeklyReturns).where(TagWeeklyReturns.week_start == week_start)
        previous = {row.tag_id: row for row in (await session.exec(history)).all()}
        processed = 0
        for tag_id, return_values in by_tag.items():
            avg_ret = round(mean(return_values), 4)
            med_ret = round(median(return_values), 4)

            existing = previous.pop(tag_id, None)
            if existing:
                existing.avg_return_pct = avg_ret
                existing.median_return_pct = med_ret
                existing.stock_count = len(return_values)
                session.add(existing)
            else:
                session.add(
                    TagWeeklyReturns(
                        tag_id=tag_id,
                        avg_return_pct=avg_ret,
                        median_return_pct=med_ret,
                        stock_count=len(return_values),
                        week_start=week_start,
                        week_end=week_end,
                    )
                )
            processed += 1

        for stale in previous.values():
            await session.delete(stale)
        return processed

    # ── Helpers ──────────────────────────────────────────────────────────

    @staticmethod
    def _get_last_trading_week(reference: date) -> tuple[date, date]:
        """Get the Monday-to-Friday range of the most recent complete trading week.

        If called on Monday, returns last week's Mon-Fri.
        If called on Wednesday, also returns last week's Mon-Fri
        (we only compute complete weeks).
        """
        # Find last Friday (or today if it is Friday).
        days_since_friday = (reference.weekday() - 4) % 7
        if days_since_friday == 0 and reference.weekday() != 4:
            days_since_friday = 7
        week_end = reference - timedelta(days=days_since_friday)

        # Monday of that same week.
        week_start = week_end - timedelta(days=4)

        return week_start, week_end
