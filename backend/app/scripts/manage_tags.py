"""Review reversible tag operations locally. Only --apply commits changes."""

import argparse
import asyncio

from sqlmodel import select

from app.database import async_session_factory
from app.models.tag import Tag, TagState
from app.services.tag_policy import ALIASES, PLACEHOLDERS, catalog, market_day, refresh_inactivity


async def review(session, action: str, label: str, target: str | None = None):
    # Serialize review decisions to prevent simultaneous reciprocal merges.
    await session.exec(select(Tag.id).order_by(Tag.id).with_for_update())
    entries = {item["label"]: item for item in await catalog(session)}
    item = entries.get(label)
    if not item or (label in ALIASES and ALIASES[label] in entries):
        raise ValueError("Choose an existing canonical label")
    state = await session.get(TagState, item["id"]) or TagState(tag_id=item["id"])
    if action == "restore":
        state.archived = False
        state.merged_into_id = None
        state.empty_since = None
    elif action == "archive":
        if item["merged_into"]:
            raise ValueError("Restore the source before archiving")
        state.archived = True
    elif action == "merge":
        destination = entries.get(target)
        if (not destination or label == target or target in PLACEHOLDERS
                or destination["merged_into"] or destination["manual_archive"]
                or item["manual_archive"] or item["merged_into"]
                or any(t["merged_into"] == label and ALIASES.get(t["label"]) != label
                       for t in entries.values())):
            raise ValueError("Use two distinct canonical tags without manual redirects or archives")
        state.merged_into_id = destination["id"]
    else:
        raise ValueError("Unknown operation")
    session.add(state)
    await session.flush()
    await refresh_inactivity(session, market_day())
    await session.flush()
    return [row for row in await catalog(session) if row["label"] in (label, target)]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("archive", "restore", "merge"))
    parser.add_argument("label")
    parser.add_argument("target", nargs="?")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if bool(args.target) != (args.action == "merge"):
        parser.error("Only merge requires a second label")
    async with async_session_factory() as session:
        try:
            rows = await review(session, args.action, args.label.lower(),
                                args.target.lower() if args.target else None)
        except ValueError as exc:
            parser.error(str(exc))
        for row in rows:
            print(row["label"], row["status"], row["stock_count"], row["merged_into"] or "")
        if args.apply:
            await session.commit()
            print("Saved")
        else:
            await session.rollback()
            print("Preview only. Use --apply to save.")


if __name__ == "__main__":
    asyncio.run(main())
