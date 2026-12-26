"""Exchange-local time, independent of the server time zone."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def market_now() -> datetime:
    return datetime.now(IST)


def market_day() -> date:
    return market_now().date()
