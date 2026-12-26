"""Run python -m scripts.repair_ohlc [--apply] from backend."""

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

from app.database import async_session_factory, engine
from app.services.ohlc_repair import repair_ohlc


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    engine.echo = False
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    end = now.date() if now.hour >= 16 else now.date() - timedelta(days=1)
    async with async_session_factory() as session:
        report = await repair_ohlc(session, end=end, apply=args.apply)
    for row in report:
        print(row)
    print("Applied" if args.apply else "Preview", sum(row["updated"] for row in report))
    await engine.dispose()
    if any(row["missing"] for row in report):
        raise SystemExit("Some symbols or sessions were unavailable.")


if __name__ == "__main__":
    asyncio.run(main())
