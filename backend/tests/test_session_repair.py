"""Regressions for session boundaries, import coverage and moving two-year dates."""
from datetime import date
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, MagicMock

from app.models.intelligence import MarketPrice
from app.models.stock import DailySnapshot
from app.services.history_fetcher import complete_imported_weeks
from app.services.market_calendar import exchange_event, get_prior_trading_day, is_trading_day
from app.services.returns_calculator import ReturnsCalculator
from app.services.stock_metrics import rolling_two_year
from app.services.tag_forecasting import trading_week


class SessionTests(TestCase):
    def test_weekend_is_both_close_and_next_week_base(self):
        sunday = date(2026, 2, 1)
        self.assertEqual(get_prior_trading_day(date(2026, 2, 2), False), sunday)
        self.assertEqual(trading_week(sunday)[-1], sunday)
        self.assertEqual(ReturnsCalculator._get_last_trading_week(sunday)[1], sunday)
        self.assertEqual(ReturnsCalculator._get_last_trading_week(date(2026, 1, 30))[1],
                         date(2026, 1, 23))
        self.assertTrue(is_trading_day(date(2025, 2, 1)))
        self.assertTrue(is_trading_day(date(2025, 10, 21)))
        self.assertTrue(is_trading_day(date(2026, 11, 8)))
        self.assertFalse(is_trading_day(date(2026, 11, 7)))

    def test_archive_timestamp_matches_postgres(self):
        self.assertTrue(MarketPrice.__table__.c.captured_at.type.timezone)
        self.assertFalse(DailySnapshot.__table__.c.created_at.type.timezone)
        self.assertIsNone(DailySnapshot().created_at.tzinfo)

    def test_cash_exchange_only(self):
        event = {"holiday_type": "TRADING_HOLIDAY", "closed_exchanges": ["CDS"],
                 "open_exchanges": [{"exchange": "NSE", "start_time": 1, "end_time": 2}]}
        self.assertEqual(exchange_event(event), "SPECIAL_SESSION")
        event["open_exchanges"][0]["exchange"] = "NFO"
        self.assertIsNone(exchange_event(event))
        event["closed_exchanges"] = ["NSE"]
        self.assertEqual(exchange_event(event), "TRADING_HOLIDAY")


def result(rows):
    response = MagicMock()
    response.all.return_value = rows
    return response


class HistoryTests(IsolatedAsyncioTestCase):
    async def test_two_year_uses_only_matching_stock_and_session(self):
        db = AsyncMock()
        db.exec.return_value = result([(1, date(2025, 1, 1), 100), (2, date(2025, 1, 1), 100)])
        rows = {1: SimpleNamespace(snapshot_date=date(2027, 1, 1), close=119),
                2: SimpleNamespace(snapshot_date=date(2026, 12, 31), close=110)}
        self.assertEqual(await rolling_two_year(db, rows), {1: 19.0})

    async def test_old_week_import_includes_special_sunday(self):
        db = AsyncMock()
        db.add = MagicMock()
        db.exec.side_effect = [result([(date(2026, 1, 23), 100), (date(2026, 1, 30), 99),
                                       (date(2026, 2, 1), 120), (date(2026, 2, 6), 132)]), result([])]
        await complete_imported_weeks(db, 7)
        self.assertEqual([(call.args[0].week_end, call.args[0].return_pct)
                          for call in db.add.call_args_list],
                         [(date(2026, 2, 1), 20), (date(2026, 2, 6), 10)])
