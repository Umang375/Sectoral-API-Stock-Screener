"""Independent forward observations. Never invoke inference or rewrite the trial."""
from collections import defaultdict
from datetime import timezone

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import select

from app.config import get_settings
from app.database import async_session_factory
from app.models.intelligence import TagForecast
from app.models.screener import BreakoutAlignment, BreakoutSession, ScreenerRun
from app.models.stock import Stock
from app.models.tag import Tag
from app.services.breakouts import LIMIT, MASTER, START, schedule
from app.services.market_calendar import is_trading_day
from app.services.tag_forecasting import CLOSE, market_now
from app.services.tag_policy import memberships, PLACEHOLDERS


def direction(tags):
    values = [t["pct"] for t in tags if t["pct"] is not None]
    if not values:
        return "uncovered"
    if min(values) > 0:
        return "positive"
    if max(values) < 0:
        return "negative"
    return "mixed" if any(values) else "flat"


async def record(db, now, model):
    day = now.date()
    if now.time() < CLOSE or day < START or day not in schedule()[21:21+LIMIT]:
        return 0
    signals = (await db.exec(select(BreakoutSession.signals).where(BreakoutSession.day == day))).first()
    picks = [s for s in signals or [] if s["early"] or s["strong"]]
    if not picks or (await db.exec(select(BreakoutAlignment.symbol).where(
            BreakoutAlignment.day == day).limit(1))).first() is not None:
        return 0

    # Compare current representation with five completed master scans earlier.
    stmt = (select(ScreenerRun.scan_date, ScreenerRun.stock_ids)
            .where(ScreenerRun.screener_id == MASTER, ScreenerRun.scan_date <= day)
            .order_by(ScreenerRun.scan_date.desc()).limit(20))
    scans = [(d, set(ids)) for d, ids in (await db.exec(stmt)).all() if is_trading_day(d)]
    previous = scans[5] if len(scans) >= 6 and scans[0][0] == day else None
    mapping = memberships()
    links = mapping.c
    members = (select(Stock.symbol, links.stock_id, links.tag_id, links.tagged_on, Tag.label)
               .select_from(Stock).join(mapping, Stock.id == links.stock_id)
               .join(Tag, Tag.id == links.tag_id)
               .where(links.tagged_on <= day, Tag.label.not_in(sorted(PLACEHOLDERS)))
               .order_by(links.tag_id))
    labels = defaultdict(list)
    counts = defaultdict(lambda: [0, 0])
    for symbol, stock, key, assigned, label in (await db.exec(members)).all():
        labels[symbol].append((key, label))
        if scans and scans[0][0] == day and stock in scans[0][1]:
            counts[key][0] += 1
        if previous and assigned <= previous[0] and stock in previous[1]:
            counts[key][1] += 1

    f = TagForecast
    query = select(f).where(f.model_version == model, f.as_of_date < day,
                            f.week_start <= day, f.week_end >= day)
    forecasts = {row.tag_id: row for row in (await db.exec(query)).all()}
    rows = []
    for pick in picks:
        tags = []
        for key, label in labels[pick["symbol"]]:
            forecast = forecasts.get(key)
            current, prior = counts[key]
            tags.append(dict(tag_id=key, label=label,
                             scan_count=current if scans and scans[0][0] == day else None,
                             prior_date=previous[0].isoformat() if previous else None,
                             prior_count=prior if previous else None,
                             forecast_id=forecast.id if forecast else None,
                             as_of=forecast.as_of_date.isoformat() if forecast else None,
                             week_start=forecast.week_start.isoformat() if forecast else None,
                             week_end=forecast.week_end.isoformat() if forecast else None,
                             pct=forecast.predicted_return_pct if forecast else None))
        rows.append(dict(day=day, symbol=pick["symbol"], captured_utc=now.astimezone(timezone.utc).isoformat(),
                         early=pick["early"], strong=pick["strong"], model=model,
                         direction=direction(tags), tags=tags))
    stmt = insert(BreakoutAlignment).values(rows).on_conflict_do_nothing().returning(BreakoutAlignment.symbol)
    return len((await db.execute(stmt)).scalars().all())


async def capture_alignment():
    async with async_session_factory() as db:
        count = await record(db, market_now(), get_settings().TIMESFM_MODEL_ID)
        if count:
            await db.commit()
