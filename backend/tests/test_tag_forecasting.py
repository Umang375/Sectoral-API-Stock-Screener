"""Exchange calendar, point-in-time membership and forecast publication tests."""

from datetime import date
import math
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from sqlmodel import Session, create_engine

from app.models.tag import TagState
from app.models.intelligence import MarketPrice, TagForecast
from app.routers.intelligence import tag_forecasts
from app.services.forecasting import ForecastEstimate
from app.services.tag_forecasting import (
    context_dates, forecast_week, log_context, next_week, tag_series_query,
)
from app.services.market_calendar import BASELINE_HOLIDAYS_SEED
from app.services.tag_policy import normalize_tags, tag_status


class WeeklyForecastTests(unittest.IsolatedAsyncioTestCase):
    def test_visibility_and_aliases(self):
        self.assertEqual(normalize_tags([" Defense ", "defence", "ALLOY   STEELS"]),
                         ["defence", "alloy steel"])
        self.assertEqual(tag_status("uncategorised", 70), "Unclassified")
        self.assertEqual([tag_status("tech", n) for n in range(4)],
                         ["Inactive", "Emerging", "Emerging", "Active"])

    def test_holidays_on_both_sides_of_week_boundary(self):
        with patch("app.services.market_calendar._HOLIDAY_CACHE",
                   {date(2026, 12, 25), date(2026, 12, 28)}):
            self.assertFalse(next_week(date(2026, 12, 23)))
            self.assertFalse(next_week(date(2026, 12, 25)))
            self.assertEqual(next_week(date(2026, 12, 24)),
                             [date(2026, 12, d) for d in (29, 30, 31)] + [date(2027, 1, 1)])

    def test_no_gaps_or_bad_prices(self):
        dates = context_dates(date(2026, 12, 18), 4)
        for bad in (None, -100, math.inf, math.nan):
            returns = dict(zip(dates, [2, bad, 0, -1], strict=True))
            self.assertEqual(log_context(dates, returns), [0, math.log1p(-0.01)])

    def test_query_deduplicates_screeners_and_aliases_and_respects_assignment_date(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.exec_driver_sql("CREATE TABLE tags(id INTEGER, label TEXT)")
            TagState.__table__.create(db)
            MarketPrice.__table__.create(db)
            db.exec_driver_sql("CREATE TABLE stocks(id INTEGER, is_active BOOLEAN)")
            db.exec_driver_sql("CREATE TABLE stock_tags(tag_id INTEGER, stock_id INTEGER, tagged_on DATE)")
            db.exec_driver_sql("CREATE TABLE daily_snapshots(id INTEGER, stock_id INTEGER, "
                               "snapshot_date DATE, created_at INTEGER, change_pct FLOAT)")
            db.exec_driver_sql("INSERT INTO tags VALUES (1,'defence'),(2,'defense')")
            db.exec_driver_sql("INSERT INTO stocks VALUES (1,1),(2,1),(3,1)")
            db.exec_driver_sql("INSERT INTO stock_tags VALUES (1,1,'2026-10-01'),(2,1,'2026-10-02'),"
                               "(2,2,'2026-10-01'),(1,3,'2026-10-10')")
            db.exec_driver_sql("INSERT INTO daily_snapshots VALUES (1,1,'2026-10-09',1,50),"
                               "(2,1,'2026-10-09',2,3),(3,2,'2026-10-09',1,-1),(4,3,'2026-10-09',1,90)")
            db.exec_driver_sql("ALTER TABLE daily_snapshots ADD COLUMN ltp FLOAT DEFAULT 100")
            db.exec_driver_sql("ALTER TABLE daily_snapshots ADD COLUMN close FLOAT")
        with Session(engine) as session:
            day = date(2026, 10, 9)
            self.assertEqual(session.exec(tag_series_query([day], 2)).all(), [(1, day, 1.0)])
            self.assertFalse(session.exec(tag_series_query([day], 3)).all())

    @patch("app.services.market_calendar._HOLIDAY_CACHE", set(BASELINE_HOLIDAYS_SEED))
    async def test_twenty_consecutive_returns_qualify_but_nineteen_do_not(self):
        day = date(2026, 12, 11)
        settings = SimpleNamespace(TIMESFM_ENABLED=True, TIMESFM_VERIFIED_CALENDAR_YEARS="", TIMESFM_CONTEXT_LENGTH=252,
                                   TIMESFM_MIN_CONTEXT=20, TIMESFM_MIN_CONTRIBUTORS=3)
        provider = SimpleNamespace(model_version="test", forecast_returns=AsyncMock(
            return_value={5: ForecastEstimate(5, 2.4)}))
        dates = context_dates(day, 20)
        rows = [(1, d, 1.0) for d in dates] + [(2, d, 1.0) for d in dates[1:]]
        session = AsyncMock()
        session.exec.side_effect = [MagicMock(**{"all.return_value": data}) for data in [[1], [], rows]]
        session.execute.return_value = MagicMock(**{"scalars.return_value.all.return_value": [1]})
        self.assertEqual(await forecast_week(session, day, settings, provider), 1)
        provider.forecast_returns.assert_awaited_once_with([math.log1p(.01)] * 20, (5,))

    @patch("app.services.market_calendar._HOLIDAY_CACHE", set(BASELINE_HOLIDAYS_SEED))
    async def test_only_one_tag_forecast_and_skip_rerun(self):
        day = date(2026, 12, 11)
        settings = SimpleNamespace(TIMESFM_ENABLED=True, TIMESFM_VERIFIED_CALENDAR_YEARS="", TIMESFM_CONTEXT_LENGTH=60,
                                   TIMESFM_MIN_CONTEXT=60, TIMESFM_MIN_CONTRIBUTORS=5)
        provider = SimpleNamespace(model_version="test", forecast_returns=AsyncMock(
            return_value={5: ForecastEstimate(5, 2.4)}))
        dates = context_dates(day, 60)
        rows = [(1, d, 1.0) for d in dates] + [(2, d, 1.0) for d in dates[1:]]
        session = AsyncMock()
        session.exec.side_effect = [MagicMock(**{"all.return_value": data})
                                    for data in [[1], [], rows, [1], [1], rows]]
        session.execute.return_value = MagicMock(**{"scalars.return_value.all.return_value": [1]})
        self.assertEqual(await forecast_week(session, day, settings, provider), 1)
        self.assertEqual(await forecast_week(session, day, settings, provider), 0)
        provider.forecast_returns.assert_awaited_once_with([math.log1p(.01)] * 60, (5,))
        session.execute.assert_awaited_once()

    @patch("app.services.market_calendar._HOLIDAY_CACHE", {date(2026, 12, 25)})
    async def test_realised_return_requires_every_session_in_shortened_week(self):
        days = [date(2026, 12, d) for d in range(21, 25)]
        forecast = TagForecast(
            tag_id=2, as_of_date=date(2026, 12, 18), week_start=days[0], week_end=days[-1],
            sessions=4, observations=63, model_version="test", predicted_return_pct=2.1,
        )
        daily = [SimpleNamespace(tag_id=2, snapshot_date=d, avg_return_pct=1) for d in days]
        session = AsyncMock()
        for data, expected in [(daily[:-1], None), (daily, 4.0604)]:
            session.exec.side_effect = [
                MagicMock(**{"all.return_value": [(forecast, "defence")]}),
                MagicMock(**{"all.return_value": data}),
            ]
            result = await tag_forecasts(session=session, label="defence")
            self.assertEqual(result["items"][0]["realised_return_pct"], expected)
