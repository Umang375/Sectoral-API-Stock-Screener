from datetime import date, datetime, timedelta, timezone
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from sqlmodel import Session, create_engine

from app.models.screener import ScreenerRun
from app.routers.dashboard import dashboard_alerts
from app.services.screener_activity import classify, record_run, summarize


class ActivityTests(IsolatedAsyncioTestCase):
    def test_labels(self):
        for indices, expected in [
            ([0], "Fresh Entry"), ([0, 6], "Re-entry"), ([0, 5], "Recurring"),
            ([0, 1, 2, 3, 4], "Persistent"), ([1], "Dropped Today"),
            ([2], "Off Radar"), ([14], "Off Radar"), ([15], "Dormant"),
        ]:
            self.assertEqual(classify(indices), expected)

    def test_persistence_skips_holidays_weekends_partial_and_missing_runs(self):
        end = date(2026, 12, 24)
        days = [end - timedelta(days=i) for i in range(36)]
        days = [d for d in days if d.weekday() < 5]
        runs = [(1, d, [1, 2]) for d in days if d != days[2]]
        runs += [(2, d, [1]) for d in days if d not in days[2:4]]
        runs.append((1, date(2026, 12, 19), [3]))
        with patch("app.services.market_calendar._HOLIDAY_CACHE", {days[1]}):
            result = summarize(runs, {1: "A", 2: "B", 3: "C"}, end)
        self.assertEqual(result["dates"][-2:], [days[4], end])
        self.assertEqual(len(result["items"]), 2)
        self.assertEqual(result["items"][0]["hits"], "1" * 20)

    async def test_repeat_and_empty_runs(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        ScreenerRun.__table__.create(engine)
        with Session(engine) as db:
            async def execute(stmt):
                return db.execute(stmt)
            self.execute = execute
            day = date(2026, 12, 24)
            await record_run(self, 1, day, [2, 2])
            await record_run(self, 1, day, [])
            self.assertEqual(db.get(ScreenerRun, (1, day)).stock_ids, [])

    async def test_dashboard_alert_day_starts_at_ist_midnight(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with Session(engine) as db:
            sql = db.connection().exec_driver_sql
            sql("CREATE TABLE stocks(id INTEGER, symbol TEXT)")
            sql("CREATE TABLE webhook_alerts(id INTEGER, stock_id INTEGER, alert_type TEXT, triggered_at DATETIME)")
            sql("INSERT INTO stocks VALUES (1,'TEST')")
            sql("INSERT INTO webhook_alerts VALUES (1,1,'hit','2026-12-23 18:29:59.000000'),"
                "(2,1,'hit','2026-12-23 18:30:00.000000')")
            async def query(stmt):
                return db.exec(stmt)
            self.exec = query
            with patch("app.routers.dashboard.datetime") as clock:
                clock.now.return_value = datetime(2026, 12, 24, 12, tzinfo=timezone(timedelta(hours=5, minutes=30)))
                total, rows = await dashboard_alerts(self)
            self.assertEqual(total, 1)
            self.assertEqual(rows[0].time, "24 Dec 00:00")
