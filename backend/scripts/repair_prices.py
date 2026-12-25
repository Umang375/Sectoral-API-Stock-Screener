"""Preview a bounded historical repair. Pass --apply to commit each session."""

import argparse
import asyncio
from datetime import date, timedelta

from app.database import async_session_factory
from app.services.market_calendar import init_market_calendar
from app.services.price_repair import repair_prices
from app.services.tag_forecasting import closing_day, market_now


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    await init_market_calendar()
    span = (args.end - args.start).days
    if not 0 <= span < 45 or args.end > closing_day(market_now(), retry=True):
        parser.error("Choose up to 45 calendar days through the last completed session")
    days = [args.start + timedelta(days=i) for i in range(span + 1)]
    async with async_session_factory() as session:
        report = await repair_prices(session, days, dry_run=not args.apply)
    print("Applied" if args.apply else "Preview", report)
    if any(r.get("error") or r["missing"] != r["matched"] for r in report):
        raise SystemExit("Coverage incomplete. Check the affected sessions.")


if __name__ == "__main__":
    asyncio.run(main())
