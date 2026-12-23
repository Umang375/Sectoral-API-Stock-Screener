"""Canonical memberships, sector inference and reversible tag lifecycle."""

from collections import defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import case
from sqlalchemy.orm import aliased
from sqlmodel import func, select

from app.constants.sectors import FALLBACK_SECTOR, SECTOR_LOWERCASE_MAP
from app.models.stock import Stock
from app.models.tag import StockTag, Tag, TagState

ALIASES = {
    "defense": "defence",
    "aerospace & defense": "aerospace & defence",
    "alloy steels": "alloy steel",
    "uncategorized": "uncategorised",
}
SECTOR_VARIANTS = {
    "auto ancillaries": "Auto Ancillary",
    "specialty chemicals": "Speciality Chemicals",
    "pharmaceuticals": "Pharma",
}
PLACEHOLDERS = {"uncategorised", "uncategorized", FALLBACK_SECTOR.lower(), "unknown"}


def market_day() -> date:
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def normalize_tags(labels: list[str]) -> list[str]:
    cleaned = (" ".join(label.lower().split()) for label in labels if isinstance(label, str))
    return list(dict.fromkeys(ALIASES.get(s, s) for s in cleaned if 0 < len(s) <= 100))


def master_sector(sector: str | None, labels: list[str]) -> str | None:
    """Prefer explicit classifications. Never guess between competing parents."""
    explicit = SECTOR_LOWERCASE_MAP.get((sector or "").strip().lower())
    if explicit and explicit != FALLBACK_SECTOR:
        return explicit
    matches = {SECTOR_LOWERCASE_MAP.get(label) or SECTOR_VARIANTS.get(label)
               for label in normalize_tags(labels)} - {None, FALLBACK_SECTOR}
    return matches.pop() if len(matches) == 1 else None


def tag_status(label: str, count: int, state: TagState | None = None, today: date | None = None) -> str:
    if state and state.merged_into_id:
        return "Merged"
    if state and state.archived:
        return "Archived"
    if not count:
        days = ((today or market_day()) - state.empty_since).days if state and state.empty_since else 0
        return "Archived" if days >= 90 else "Dormant" if days >= 30 else "Inactive"
    if label in PLACEHOLDERS:
        return "Unclassified"
    return "Active" if count >= 3 else "Emerging"


def memberships():
    """Resolve spelling first, then a reviewed merge. Count each stock just once."""
    canonical = aliased(Tag)
    destination = aliased(TagState)
    target = case(ALIASES, value=Tag.label, else_=Tag.label)
    original = func.coalesce(canonical.id, Tag.id)
    tag_id = func.coalesce(TagState.merged_into_id, original)
    return (
        select(tag_id.label("tag_id"), StockTag.stock_id,
               func.min(StockTag.tagged_on).label("tagged_on"))
        .select_from(StockTag)
        .join(Tag, Tag.id == StockTag.tag_id)
        .outerjoin(canonical, canonical.label == target)
        .outerjoin(TagState, TagState.tag_id == original)
        .outerjoin(destination, destination.tag_id == tag_id)
        .where(destination.archived.is_not(True))
        .group_by(tag_id, StockTag.stock_id)
        .subquery()
    )


def active_counts():
    links = memberships().c
    return (
        select(links.tag_id, func.count(links.stock_id).label("stock_count"))
        .join(Stock, Stock.id == links.stock_id)
        .where(Stock.is_active.is_(True))
        .group_by(links.tag_id)
        .subquery()
    )


def active_ids():
    counts = active_counts().c
    return (select(counts.tag_id).join(Tag, Tag.id == counts.tag_id)
            .where(counts.stock_count >= 3, Tag.label.not_in(sorted(PLACEHOLDERS))))


async def catalog(session) -> list[dict]:
    counts = active_counts()
    size = func.coalesce(counts.c.stock_count, 0)
    query = (select(Tag.id, Tag.label, size, TagState)
             .select_from(Tag).outerjoin(counts, Tag.id == counts.c.tag_id)
             .outerjoin(TagState, Tag.id == TagState.tag_id)
             .order_by(size.desc(), Tag.id))
    rows = (await session.exec(query)).all()
    names = {row[0]: row[1] for row in rows}
    labels = set(names.values())
    items = []
    for key, label, count, state in rows:
        alias = ALIASES.get(label)
        merged = names.get(state.merged_into_id) if state else None
        if alias in labels:
            merged = alias
        items.append(dict(id=key, label=label, stock_count=count,
                          status="Merged" if merged else tag_status(label, count, state),
                          empty_since=state.empty_since if state and not count else None,
                          manual_archive=bool(state and state.archived), merged_into=merged))
    return items


async def stock_labels(session, ids=None):
    links = memberships().c
    query = select(links.stock_id, Tag.label).join(Tag, Tag.id == links.tag_id)
    if ids is not None:
        query = query.where(links.stock_id.in_(ids))
    result = defaultdict(list)
    for stock_id, label in (await session.exec(query)).all():
        result[stock_id].append(label)
    return result


async def refresh_catalog(session, today: date) -> None:
    """Record empty periods and resolve unambiguous legacy stocks without Gemini."""
    await refresh_inactivity(session, today)
    labels = defaultdict(list)
    original = select(StockTag.stock_id, Tag.label).join(Tag, Tag.id == StockTag.tag_id)
    for stock_id, label in (await session.exec(original)).all():
        labels[stock_id].append(label)
    stocks = (await session.exec(select(Stock).where(Stock.is_active.is_(True)))).all()
    for stock in stocks:
        parent = master_sector(stock.sector, labels[stock.id])
        if parent and parent != stock.sector:
            stock.sector = parent
            session.add(stock)


async def refresh_inactivity(session, today: date) -> None:
    states = {s.tag_id: s for s in (await session.exec(select(TagState))).all()}
    for item in await catalog(session):
        if item["manual_archive"] or item["merged_into"]:
            continue
        state = states.get(item["id"]) or TagState(tag_id=item["id"])
        since = None if item["stock_count"] else state.empty_since or today
        if since != state.empty_since:
            state.empty_since = since
            session.add(state)
