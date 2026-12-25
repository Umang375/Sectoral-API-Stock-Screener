"""Forecast a single exchange week from equal-weight daily tag returns."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from zoneinfo import ZoneInfo

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import func, select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import Settings
from app.models.intelligence import MarketPrice, TagForecast
from app.models.stock import DailySnapshot
from app.models.tag import Tag
from app.services.forecasting import ForecastProvider, get_forecast_provider, predict_batch
from app.services.market_calendar import covers_forecast_weeks, get_prior_trading_day, is_trading_day
from app.services.market_quotes import NSE_SOURCE, daily_quotes, valid_price
from app.services.tag_policy import PLACEHOLDERS, active_counts, memberships

IST = ZoneInfo("Asia/Kolkata")
PREOPEN = time(9)
CLOSE = time(15, 30)
MAX_TAGS = 2000


def trading_week(day: date) -> list[date]:
    monday = day - timedelta(days=day.weekday())
    days = [monday + timedelta(days=i) for i in range(5)]
    return [d for d in days if is_trading_day(d)]


def next_week(day: date) -> list[date]:
    current = trading_week(day)
    if not current or current[-1] != day:
        return []
    return trading_week(day + timedelta(days=7))


def context_dates(day: date, length: int) -> list[date]:
    dates = []
    for _ in range(length):
        dates.append(day)
        day = get_prior_trading_day(day, inclusive=False)
    return dates[::-1]


def log_context(dates: list[date], returns: dict[date, float]) -> list[float]:
    """Use only a continuous suffix. Never bridge a gap or substitute a zero."""
    values = []
    for day in reversed(dates):
        value = returns.get(day)
        if value is None or not math.isfinite(value) or value <= -100:
            break
        values.append(math.log1p(value / 100))
    return values[::-1]


def tag_series_query(dates: list[date], minimum: int, *, diagnostics: bool = False):
    # Legacy daily aggregates can include backfilled, pre-assignment prices.
    # Recompute from dated memberships, picking just one quote per stock/day.
    latest = daily_quotes(dates).subquery()
    links = memberships()
    counts = active_counts()
    quotes = latest.c
    query = (
        select(links.c.tag_id, quotes.snapshot_date, func.avg(quotes.change_pct))
        .select_from(latest)
        .join(links, links.c.stock_id == quotes.stock_id)
        .join(counts, counts.c.tag_id == links.c.tag_id)
        .join(Tag, Tag.id == links.c.tag_id)
        .where(links.c.tagged_on <= quotes.snapshot_date,
               counts.c.stock_count >= minimum,
               Tag.label.not_in(sorted(PLACEHOLDERS)))
        .group_by(links.c.tag_id, quotes.snapshot_date)
    )
    if diagnostics:
        return query.add_columns(func.count(quotes.change_pct))
    return query.having(func.count(quotes.change_pct) >= minimum)


def closing_quote(day: date):
    s, p = DailySnapshot, MarketPrice
    # A validated exchange file can confirm the close even if the screener failed.
    return select(s.id).where(
        s.snapshot_date == day, *valid_price(s.ltp, s.change_pct),
        func.coalesce(s.raw_data["source"].as_string(), "") != "yahoo_finance_backfill",
    ).union_all(select(p.id).where(
        p.price_date == day, p.source == NSE_SOURCE, *valid_price(p.close, p.change_pct),
    )).limit(1)


def market_now() -> datetime:
    return datetime.now(IST)


def closing_day(now: datetime, retry: bool) -> date:
    """Manual recovery is limited to the immediately preceding exchange close."""
    if not retry:
        return now.date()
    return get_prior_trading_day(now.date(), inclusive=now.time() >= CLOSE)


def publication_open(day: date, target: list[date], now: datetime) -> bool:
    return bool(target and datetime.combine(day, CLOSE, IST) <= now
                < datetime.combine(target[0], PREOPEN, IST))


async def forecast_eligibility(session: AsyncSession, settings: Settings, items: list[dict]) -> dict:
    """Explain the latest completed exchange week using the worker's minimum window."""
    now = market_now()
    day = closing_day(now, retry=True)
    if not next_week(day):
        day = get_prior_trading_day(day - timedelta(days=day.weekday()), inclusive=False)
    target = next_week(day)
    length = settings.TIMESFM_MIN_CONTEXT
    minimum = settings.TIMESFM_MIN_CONTRIBUTORS
    dates = context_dates(day, length)
    enabled = settings.TIMESFM_EXTERNAL_ENABLED or settings.TIMESFM_ENABLED
    if not target or not covers_forecast_weeks(day, settings.TIMESFM_VERIFIED_CALENDAR_YEARS):
        return {}
    saved = dict((await session.exec(select(TagForecast.tag_id, TagForecast.observations).where(
        TagForecast.week_start == target[0], TagForecast.model_version == settings.TIMESFM_MODEL_ID
    ))).all())
    close_ready = (await session.exec(closing_quote(day))).first() is not None
    counts = defaultdict(dict)
    returns = defaultdict(dict)
    query = tag_series_query(dates, minimum, diagnostics=True)
    for key, observed, value, count in (await session.exec(query)).all():
        counts[key][observed] = count
        if count >= minimum:
            returns[key][observed] = value
    for item in items:
        key = item["id"]
        if key in saved:
            detail = dict(status="Published", sessions=saved[key])
        elif item["merged_into"] or item["status"] == "Archived":
            detail = dict(status=item["status"])
        elif item["label"] in PLACEHOLDERS:
            detail = dict(status="Unclassified")
        elif item["stock_count"] < minimum:
            detail = dict(status="Too few stocks")
        else:
            streak = len(log_context(dates, returns[key]))
            if streak < length:
                gap = dates[-1 - streak]
                detail = dict(status="Coverage gap", sessions=streak, gap=gap,
                              contributors=counts[key].get(gap, 0))
            else:
                detail = dict(status="Eligible", sessions=length)
        item["forecast"] = detail
    return dict(as_of=day, week_start=target[0], week_end=target[-1], min_sessions=length,
                min_contributors=minimum, enabled=enabled, close_ready=close_ready,
                publication_open=publication_open(day, target, now))


@dataclass
class ForecastBatch:
    status: str
    day: date
    target: list[date]
    model: str
    context_length: int
    series: dict[int, list[float]] = field(default_factory=dict, repr=False)
    saved: set[int] = field(default_factory=set)

    def identity(self) -> dict:
        return dict(as_of_date=self.day.isoformat(), target_sessions=[d.isoformat() for d in self.target],
                    model_version=self.model, context_length=self.context_length)

    def digest(self) -> str:
        # Ignore last-bit variation from parallel floating-point SQL averages.
        stable = [(k, [round(x, 15) for x in values]) for k, values in sorted(self.series.items())]
        data = json.dumps([self.identity(), stable],
                          separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(data.encode()).hexdigest()

    def payload(self) -> dict:
        return dict(**self.identity(), status=self.status, digest=self.digest(),
                    already_saved=len(self.saved),
                    items=[dict(tag_id=k, log_returns=v) for k, v in sorted(self.series.items())])


async def prepare_week(session: AsyncSession, day: date, settings: Settings, model: str,
                       *, replay: set[int] | None = None) -> ForecastBatch:
    """Rebuild requested IDs too, so a lost response can be retried safely."""
    target = next_week(day)
    batch = ForecastBatch("non_final_session", day, target, model, settings.TIMESFM_CONTEXT_LENGTH)
    if not covers_forecast_weeks(day, settings.TIMESFM_VERIFIED_CALENDAR_YEARS):
        batch.status = "calendar_unavailable"
        return batch
    if not target:
        return batch
    if (await session.exec(closing_quote(day))).first() is None:
        batch.status = "data_not_ready"
        return batch
    batch.saved = set((await session.exec(select(TagForecast.tag_id).where(
        TagForecast.week_start == target[0], TagForecast.model_version == model
    ))).all())
    dates = context_dates(day, batch.context_length)
    series = defaultdict(dict)
    query = tag_series_query(dates, settings.TIMESFM_MIN_CONTRIBUTORS)
    for tag_id, observed, value in (await session.exec(query)).all():
        if tag_id not in batch.saved or (replay and tag_id in replay):
            series[tag_id][observed] = value

    for tag_id, returns in series.items():
        context = log_context(dates, returns)
        if len(context) >= settings.TIMESFM_MIN_CONTEXT:
            batch.series[tag_id] = context
    batch.status = "ready" if batch.series else (
        "already_complete" if batch.saved else "insufficient_history"
    )
    return batch


class ForecastConflict(ValueError):
    """A batch was stale, incomplete or conflicted with a published result."""


async def save_batch(session: AsyncSession, batch: ForecastBatch, predictions: dict[int, float]) -> int:
    """Caller owns the transaction. Compare even concurrent conflict winners."""
    if (batch.status != "ready" or predictions.keys() != batch.series.keys()
            or not all(math.isfinite(v) for v in predictions.values())):
        raise ForecastConflict()
    rows = [dict(tag_id=k, as_of_date=batch.day, week_start=batch.target[0],
                 week_end=batch.target[-1], sessions=len(batch.target),
                 observations=len(batch.series[k]), model_version=batch.model,
                 predicted_return_pct=predictions[k]) for k in sorted(predictions)]
    stmt = insert(TagForecast).values(rows).on_conflict_do_nothing(
        constraint="uq_tag_forecast_week").returning(TagForecast.tag_id)
    inserted = set((await session.execute(stmt)).scalars().all())
    skipped = predictions.keys() - inserted
    if skipped:
        check = select(TagForecast).where(
            TagForecast.tag_id.in_(skipped), TagForecast.week_start == batch.target[0],
            TagForecast.model_version == batch.model)
        saved = {f.tag_id: f for f in (await session.exec(check)).all()}
        for row in rows:
            key = row["tag_id"]
            if key in skipped and any(getattr(saved.get(key), col, None) != value
                                      for col, value in row.items()):
                raise ForecastConflict()
    return len(inserted)


async def forecast_week(
    session: AsyncSession, day: date, settings: Settings, provider: ForecastProvider | None = None
) -> int:
    if not settings.TIMESFM_ENABLED:
        return 0
    provider = provider or get_forecast_provider(settings)
    batch = await prepare_week(session, day, settings, provider.model_version)
    if batch.status in {"calendar_unavailable", "data_not_ready"}:
        raise RuntimeError(f"Weekly forecast preparation failed: {batch.status}")
    if batch.status != "ready":
        return 0
    await session.commit()  # Release the read transaction during local CPU inference.
    predictions = await predict_batch(provider, batch.series, len(batch.target))
    return await save_batch(session, batch, predictions)
