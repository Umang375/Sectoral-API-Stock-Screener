"""Seed canonical prices, signals, and outcomes from existing screener data.

Usage:
    python -m app.scripts.backfill_candidate_intelligence [--dry-run]

Only genuine screener snapshots seed signals. Legacy Yahoo backfill rows are
copied into ``MarketPrice`` but never treated as a selection event.
"""

import argparse
import asyncio
import logging

from sqlmodel import select

from app.market_clock import market_day
from app.database import async_session_factory
from app.models.stock import DailySnapshot
from app.services.candidate_intelligence import CandidateIntelligenceService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("backfill_candidate_intelligence")


async def run_backfill(*, dry_run: bool = False) -> None:
    """Seed historical data without converting Yahoo rows into signals."""
    service = CandidateIntelligenceService()
    async with async_session_factory() as session:
        stmt = select(DailySnapshot).order_by(
            DailySnapshot.stock_id,
            DailySnapshot.screener_id,
            DailySnapshot.snapshot_date,
        )
        snapshots = list((await session.exec(stmt)).all())
        logger.info("Inspecting %d legacy snapshots", len(snapshots))

        actual_count = 0
        price_count = 0
        for snapshot in snapshots:
            raw_data = snapshot.raw_data or {}
            source = raw_data.get("source") if isinstance(raw_data, dict) else None
            is_yahoo_backfill = source in ("yahoo_finance_backfill", "nse_session_backfill")

            if not dry_run:
                await service.upsert_market_price(
                    session,
                    stock_id=snapshot.stock_id,
                    price_date=snapshot.snapshot_date,
                    close=snapshot.ltp,
                    volume=snapshot.volume,
                    change_pct=snapshot.change_pct,
                    source="yahoo_finance_legacy" if is_yahoo_backfill else "chartlink_snapshot",
                )
            price_count += 1

            if is_yahoo_backfill:
                continue
            actual_count += 1
            if not dry_run:
                await service.record_signal(
                    session,
                    stock_id=snapshot.stock_id,
                    screener_id=snapshot.screener_id,
                    signal_date=snapshot.snapshot_date,
                    reference_price=snapshot.ltp,
                    source_snapshot_id=snapshot.id,
                )

        if dry_run:
            logger.info(
                "Dry run: %d prices would be copied; %d genuine snapshots would seed signals",
                price_count,
                actual_count,
            )
            return

        await session.commit()
        outcomes = await service.update_outcomes(session, as_of_date=market_day())
        scores = await service.score_active_signals(session, as_of_date=market_day())
        await session.commit()
        logger.info(
            "Backfill complete: %d price observations, %d genuine screener rows, %d outcomes, %d current scores",
            price_count,
            actual_count,
            outcomes,
            scores,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill screener candidate intelligence")
    parser.add_argument("--dry-run", action="store_true", help="Report rows without writing")
    args = parser.parse_args()
    asyncio.run(run_backfill(dry_run=args.dry_run))


if __name__ == "__main__":
    main()
