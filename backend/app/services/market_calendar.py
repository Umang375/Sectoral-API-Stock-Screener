"""Indian Stock Market (NSE / BSE) Trading Calendar Service.

Manages official equity market trading holidays with dynamic synchronization
from the Upstox Open API, local database persistence, and microsecond-level
in-memory caching.
"""

from datetime import date, timedelta
import logging
from typing import Any

import httpx
from sqlalchemy import extract
from sqlalchemy.dialects.postgresql import insert
from sqlmodel import select
from sqlmodel.ext.asyncio.session import AsyncSession

from app.database import async_session_factory
from app.models.calendar import MarketHoliday

logger = logging.getLogger(__name__)

UPSTOX_HOLIDAYS_URL = "https://api.upstox.com/v2/market/holidays"

# In-memory cached set of trading holidays for O(1) performance
_HOLIDAY_CACHE: set[date] = set()

# Weekday closures for regular equity sessions. Weekends are handled separately.
BASELINE_HOLIDAYS_SEED: dict[date, str] = {
    # 2024
    date(2024, 1, 22): "Special Holiday",
    date(2024, 1, 26): "Republic Day",
    date(2024, 3, 8): "Mahashivratri",
    date(2024, 3, 25): "Holi",
    date(2024, 3, 29): "Good Friday",
    date(2024, 4, 11): "Id-Ul-Fitr",
    date(2024, 4, 17): "Ram Navami",
    date(2024, 5, 1): "Maharashtra Day",
    date(2024, 5, 20): "General Elections",
    date(2024, 6, 17): "Bakri Id",
    date(2024, 7, 17): "Moharram",
    date(2024, 8, 15): "Independence Day",
    date(2024, 10, 2): "Mahatma Gandhi Jayanti",
    date(2024, 11, 1): "Diwali Laxmi Pujan",
    date(2024, 11, 15): "Gurunanak Jayanti",
    date(2024, 11, 20): "Maharashtra Assembly Elections",  # NSE/CMTR/64960
    date(2024, 12, 25): "Christmas",
    # 2025
    date(2025, 2, 26): "Mahashivratri",
    date(2025, 3, 14): "Holi",
    date(2025, 3, 31): "Id-Ul-Fitr",
    date(2025, 4, 10): "Mahavir Jayanti",
    date(2025, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2025, 4, 18): "Good Friday",
    date(2025, 5, 1): "Maharashtra Day",
    date(2025, 8, 15): "Independence Day",
    date(2025, 8, 27): "Ganesh Chaturthi",
    date(2025, 10, 2): "Mahatma Gandhi Jayanti / Dussehra",
    date(2025, 10, 22): "Diwali Balipratipada",
    date(2025, 11, 5): "Prakash Gurpurb",
    date(2025, 12, 25): "Christmas",
    # 2026 (From official Upstox Holiday Master)
    date(2026, 1, 15): "Municipal Corporation Election",
    date(2026, 1, 26): "Republic Day",
    date(2026, 3, 3): "Holi",
    date(2026, 3, 26): "Ram Navami",
    date(2026, 3, 31): "Mahavir Jayanti",
    date(2026, 4, 3): "Good Friday",
    date(2026, 4, 14): "Dr. Baba Saheb Ambedkar Jayanti",
    date(2026, 5, 1): "Maharashtra Day",
    date(2026, 5, 28): "Bakri Id / Eid-ul-Adha",
    date(2026, 6, 26): "Muharram",
    date(2026, 9, 14): "Ganesh Chaturthi",
    date(2026, 10, 2): "Gandhi Jayanti",
    date(2026, 10, 20): "Dussehra",
    date(2026, 11, 10): "Diwali-Balipratipada",
    date(2026, 11, 24): "Guru Nanak Jayanti",
    date(2026, 12, 25): "Christmas",
    # NSE/CMTR/78111, 22 December 2026. Excludes special Muhurat trading.
    # https://nsearchives.nseindia.com/content/circulars/CMTR78111.pdf
    date(2027, 1, 26): "Republic Day",
    date(2027, 3, 10): "Id-Ul-Fitr",
    date(2027, 3, 22): "Holi",
    date(2027, 3, 26): "Good Friday",
    date(2027, 4, 14): "Ambedkar Jayanti",
    date(2027, 4, 15): "Ram Navami",
    date(2027, 4, 19): "Mahavir Jayanti",
    date(2027, 5, 17): "Bakri Id",
    date(2027, 6, 16): "Muharram",
    date(2027, 10, 29): "Diwali Laxmi Pujan",
}


# NSE CMTR/65729, CMTR/65587, CMTR/72349 and dated equity bhavcopies.
# Only confirmed live sessions override closures, never mock trading.
BASELINE_SESSIONS = frozenset({
    date(2024, 11, 1), date(2025, 2, 1), date(2025, 10, 21), date(2026, 2, 1), date(2026, 11, 8),
})


SPECIAL_SESSIONS = set(BASELINE_SESSIONS)


def exchange_event(item: dict) -> str | None:
    """Use the NSE cash segment, not derivatives or settlement-only notices."""
    if item.get("holiday_type") not in ("TRADING_HOLIDAY", "SPECIAL_TIMING"):
        return None
    closed = item.get("closed_exchanges") or []
    for window in item.get("open_exchanges") or []:
        if (isinstance(window, dict) and window.get("exchange") == "NSE"
                and window.get("start_time") and window.get("end_time")
                and window["end_time"] > window["start_time"] and "NSE" not in closed):
            return "SPECIAL_SESSION"
    if "NSE" in closed and item["holiday_type"] == "TRADING_HOLIDAY":
        return "TRADING_HOLIDAY"
    return None


def week_boundary(monday: date) -> date:
    """Keep the nominal Friday label except when trading extends into the weekend."""
    for offset in (6, 5):
        day = monday + timedelta(days=offset)
        if day in SPECIAL_SESSIONS:
            return day
    return monday + timedelta(days=4)


def trading_holiday_dates():
    """Persisted closures, subject to the special-session override in trading_session."""
    return select(MarketHoliday.holiday_date).where(MarketHoliday.holiday_type == "TRADING_HOLIDAY")


def trading_session(column):
    """Filter weekend and holiday observations before ranking or pagination."""
    return column.in_(sorted(SPECIAL_SESSIONS)) | (
        extract("dow", column).between(1, 5) & column.not_in(trading_holiday_dates())
    )


def is_trading_day(d: date) -> bool:
    """Confirmed exchange sessions override the regular weekday calendar."""
    return d in SPECIAL_SESSIONS or (d.weekday() < 5 and d not in _HOLIDAY_CACHE)


def get_expected_trading_days(week_start: date, week_end: date) -> int:
    """Calculate the expected number of market trading days between week_start and week_end.

    Accounts for weekends and any intervening NSE/BSE holidays (e.g. returns 4 during
    a week with a public holiday like Good Friday or Holi).
    """
    count = 0
    curr = week_start
    while curr <= week_end:
        if is_trading_day(curr):
            count += 1
        curr += timedelta(days=1)
    return max(1, count)


def get_prior_trading_day(d: date, inclusive: bool = True) -> date:
    """Return the nearest active trading session on or before date `d`.

    If `inclusive` is False, strictly looks for trading days strictly before `d`.
    """
    curr = d if inclusive else d - timedelta(days=1)
    while not is_trading_day(curr):
        curr -= timedelta(days=1)
    return curr


def get_anchor_trading_date(ref_date: date, target_calendar_days: int) -> date:
    """Find the valid market trading day anchor for multi-period returns.

    For example, for 1W (target_calendar_days=7) or 1M (30 days):
    Computes `target = ref_date - timedelta(days=target_calendar_days)`.
    If the exchange was closed on that date (weekend or national holiday),
    steps backward to the most recent valid market trading session so returns
    are never anchored to dates when the exchange was closed.
    """
    target = ref_date - timedelta(days=target_calendar_days)
    return get_prior_trading_day(target, inclusive=True)


async def seed_baseline_holidays(session: AsyncSession, *, commit=True) -> int:
    """Add missing dates on upgrades without replacing existing exchange records."""
    rows = [
        dict(holiday_date=day, description=name, holiday_type="TRADING_HOLIDAY",
             closed_exchanges="NSE,BSE", year=day.year)
        for day, name in BASELINE_HOLIDAYS_SEED.items()
    ]
    stmt = insert(MarketHoliday).values(rows).on_conflict_do_nothing(
        index_elements=[MarketHoliday.holiday_date]
    ).returning(MarketHoliday.id)
    added = len((await session.execute(stmt)).scalars().all())
    if commit:
        await session.commit()
    return added


async def load_market_calendar_cache(session: AsyncSession, *, seed=True) -> int:
    """Load all trading holidays from database into in-memory set for O(1) checks."""

    if seed:
        await seed_baseline_holidays(session)

    stmt = trading_holiday_dates()
    res = await session.exec(stmt)
    dates = set(res.all())

    sessions = await session.exec(select(MarketHoliday.holiday_date).where(
        MarketHoliday.holiday_type == "SPECIAL_SESSION"))
    SPECIAL_SESSIONS.clear()
    SPECIAL_SESSIONS.update(BASELINE_SESSIONS, sessions.all())
    _HOLIDAY_CACHE.clear()
    _HOLIDAY_CACHE.update(dates or BASELINE_HOLIDAYS_SEED)

    logger.debug("Market calendar cache loaded with %d trading holidays", len(_HOLIDAY_CACHE))
    return len(_HOLIDAY_CACHE)


async def sync_market_holidays_from_upstox(session: AsyncSession) -> dict[str, Any]:
    """Fetch official holiday calendar from Upstox API and upsert into database.

    Filter rules:
    Include NSE cash-market closures and explicit trading windows.
    """
    logger.info("Syncing market holidays from Upstox API: %s", UPSTOX_HOLIDAYS_URL)
    new_count = 0
    updated_count = 0

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(UPSTOX_HOLIDAYS_URL)
            resp.raise_for_status()
            payload = resp.json()

        data = payload.get("data", [])
        for item in data:
            holiday_type = exchange_event(item)
            if not holiday_type:
                continue
            closed_exchanges = item.get("closed_exchanges") or []
            date_str = item.get("date")
            if not date_str:
                continue

            h_date = date.fromisoformat(date_str)
            desc = item.get("description", "Market Holiday")
            closed_str = ",".join(closed_exchanges)

            stmt = select(MarketHoliday).where(MarketHoliday.holiday_date == h_date)
            existing = (await session.exec(stmt)).first()

            if existing:
                if (existing.description != desc or existing.closed_exchanges != closed_str
                        or existing.holiday_type != holiday_type):
                    existing.holiday_type = holiday_type
                    existing.description = desc
                    existing.closed_exchanges = closed_str
                    session.add(existing)
                    updated_count += 1
            else:
                session.add(
                    MarketHoliday(
                        holiday_date=h_date,
                        description=desc,
                        holiday_type=holiday_type,
                        closed_exchanges=closed_str,
                        year=h_date.year,
                    )
                )
                new_count += 1

        await session.commit()
        await load_market_calendar_cache(session)
        logger.info(
            "Market holiday sync completed successfully: %d added, %d updated",
            new_count,
            updated_count,
        )
        return {"status": "ok", "added": new_count, "updated": updated_count}

    except Exception as e:
        logger.warning("Could not sync holidays from Upstox API: %s. Relying on cached DB/seed.", e)
        await session.rollback()
        await load_market_calendar_cache(session)
        return {"status": "error", "error": str(e)}


async def init_market_calendar() -> None:
    """Initialize calendar during application startup."""
    async with async_session_factory() as session:
        await load_market_calendar_cache(session)


def covers_forecast_weeks(day: date, verified_years: str = "") -> bool:
    """A single imported holiday cannot certify a complete exchange calendar."""
    monday = day - timedelta(days=day.weekday())
    years = {(monday + timedelta(days=n)).year for n in (*range(5), *range(7, 12))}
    confirmed = set(verified_years.replace(" ", "").split(","))
    for year in years:
        loaded = {d for d in _HOLIDAY_CACHE if d.year == year}
        baseline = {d for d in BASELINE_HOLIDAYS_SEED if d.year == year}
        if not loaded or (str(year) not in confirmed and (not baseline or not baseline <= loaded)):
            return False
    return True
