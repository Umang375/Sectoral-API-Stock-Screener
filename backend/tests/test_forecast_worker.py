"""End-to-end worker contract on isolated SQLite. No network or ML required."""

import asyncio
from datetime import date, datetime, timedelta
import json
import math
import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.config import Settings, get_settings
from app.database import get_session
from app.models.calendar import MarketHoliday
from app.models.intelligence import TagForecast
from app.models.returns import TagDailyReturns
from app.models.tag import TagState
from app.routers import forecast_worker, intelligence
from app.services.forecasting import ForecastEstimate, ForecastUnavailable
from app.services.market_calendar import BASELINE_HOLIDAYS_SEED, covers_forecast_weeks, seed_baseline_holidays
from app.services.tag_forecasting import IST, context_dates, forecast_week, next_week
from scripts import timesfm_worker as worker

PREFIX = "/api/internal/tag-forecasts/"
PUBLIC = "/api/intelligence/tag-forecasts"
FRIDAY = date(2026, 12, 18)  # Next Friday is Christmas.


class Database:
    def __init__(self, session):
        self.db = session

    async def exec(self, stmt):
        return self.db.exec(stmt)

    async def execute(self, stmt):
        return self.db.execute(stmt)

    async def rollback(self):
        self.db.rollback()

    async def commit(self):
        self.db.commit()


def fake_provider():
    return SimpleNamespace(model_version=worker.MODEL, forecast_returns=AsyncMock(
        return_value={4: ForecastEstimate(4, 1.25)}))


class WorkerAPITests(unittest.TestCase):
    def setUp(self):
        self.token = secrets.token_urlsafe(32)
        self.settings = get_settings().model_copy(update=dict(
            TIMESFM_ENABLED=False, TIMESFM_EXTERNAL_ENABLED=True,
            TIMESFM_MODEL_ID=worker.MODEL, FORECAST_WORKER_TOKEN=SecretStr(self.token),
            TIMESFM_MIN_CONTEXT=20, TIMESFM_MIN_CONTRIBUTORS=3,
            TIMESFM_CONTEXT_LENGTH=252, TIMESFM_VERIFIED_CALENDAR_YEARS=""))
        self.enterContext(patch("app.services.market_calendar._HOLIDAY_CACHE", set(BASELINE_HOLIDAYS_SEED)))
        self.clock = self.enterContext(patch.object(forecast_worker, "market_now"))
        self.clock.return_value = datetime(2026, 12, 18, 19, 45, tzinfo=IST)
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        with engine.begin() as db:
            db.exec_driver_sql("CREATE TABLE tags(id INTEGER PRIMARY KEY, label TEXT)")
            db.exec_driver_sql("CREATE TABLE stocks(id INTEGER PRIMARY KEY, is_active BOOLEAN)")
            db.exec_driver_sql("CREATE TABLE stock_tags(tag_id INTEGER, stock_id INTEGER, tagged_on DATE)")
            db.exec_driver_sql("CREATE TABLE daily_snapshots(id INTEGER PRIMARY KEY, stock_id INTEGER, "
                               "snapshot_date DATE, created_at INTEGER, change_pct FLOAT, ltp FLOAT, raw_data JSON)")
            for model in (TagState, TagForecast, TagDailyReturns):
                model.__table__.create(db)
            db.exec_driver_sql("INSERT INTO tags VALUES (1,'example'),(2,'second')")
            db.exec_driver_sql("INSERT INTO stocks VALUES (1,1),(2,1),(3,1)")
            db.exec_driver_sql("INSERT INTO stock_tags SELECT tags.id, stocks.id, '2026-01-01' FROM tags, stocks")
            for day in context_dates(FRIDAY, 20):
                db.exec_driver_sql("INSERT INTO daily_snapshots (stock_id,snapshot_date,created_at,change_pct,ltp) "
                                   "SELECT id, ?, 1, id, 100 FROM stocks", (day.isoformat(),))
        self.db = self.enterContext(Session(engine, expire_on_commit=False))
        self.session = Database(self.db)
        app = FastAPI()
        app.include_router(forecast_worker.router)
        app.include_router(intelligence.router)
        app.dependency_overrides[get_settings] = lambda: self.settings
        app.dependency_overrides[get_session] = lambda: self.session
        self.enterContext(patch.object(intelligence, "get_settings", return_value=self.settings))
        self.client = self.enterContext(TestClient(app, base_url="https://testserver"))
        self.client.headers["authorization"] = "Bearer " + self.token

    def prepare(self, retry=False):
        response = self.client.post(PREFIX + "prepare", json={"retry": retry})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def submit(self, payload):
        return self.client.post(PREFIX + "submit", json=payload)

    def test_unauthenticated_worker_receives_no_inputs(self):
        del self.client.headers["authorization"]
        for path in ("prepare", "submit"):
            response = self.client.post(PREFIX + path, json={})
            self.assertEqual(response.status_code, 401)
            self.assertNotIn("items", response.json())

    def test_disabled_authentication_https_and_limits(self):
        for path in ("prepare", "submit"):
            url = PREFIX + path
            self.assertEqual(self.client.post(url, headers={"Authorization": "Bearer wrong"}).status_code, 401)
            self.assertEqual(self.client.post("http://testserver" + url, json={}).status_code, 400)
            self.settings.TIMESFM_EXTERNAL_ENABLED = False
            self.assertEqual(self.client.post(url, json={}).status_code, 404)
            self.settings.TIMESFM_EXTERNAL_ENABLED = True
        self.assertEqual(self.client.post(PREFIX + "submit", content=b" " * 262145,
                                          headers={"content-type": "application/json"}).status_code, 413)

    def test_modes_require_dedicated_token(self):
        for local, token in [(True, self.token), (False, ""), (False, "a" * 64)]:
            with self.assertRaises(ValidationError):
                Settings(TIMESFM_ENABLED=local, TIMESFM_EXTERNAL_ENABLED=True,
                         FORECAST_WORKER_TOKEN=token)

    def test_closed_market_and_manual_retry(self):
        self.assertEqual(self.prepare()["target_sessions"], [f"2026-12-{n}" for n in range(21, 25)])
        self.clock.return_value -= timedelta(days=1)
        self.assertEqual(self.prepare()["status"], "non_final_session")
        self.clock.return_value += timedelta(days=2)
        self.assertEqual(self.prepare()["status"], "non_final_session")
        batch = self.prepare(retry=True)
        self.assertEqual(batch["status"], "ready")
        self.clock.return_value = datetime(2026, 12, 21, 9, tzinfo=IST)
        self.assertEqual(self.submit(asyncio.run(worker.infer(batch, fake_provider()))).status_code, 409)
        self.assertNotEqual(self.prepare(retry=True)["status"], "ready")

    def test_roll_back_if_deadline_passes_during_submit(self):
        payload = asyncio.run(worker.infer(self.prepare(), fake_provider()))
        self.clock.side_effect = [datetime(2026, 12, 21, 8, 59, tzinfo=IST),
                                  datetime(2026, 12, 21, 9, tzinfo=IST)]
        self.assertEqual(self.submit(payload).status_code, 409)
        self.assertFalse(self.db.exec(select(TagForecast)).all())

    def test_calendar_across_new_year(self):
        self.clock.return_value = datetime(2026, 12, 24, 20, tzinfo=IST)
        self.assertTrue(covers_forecast_weeks(date(2026, 12, 24)))
        self.assertEqual(self.prepare()["target_sessions"][-1], "2027-01-01")
        self.assertEqual(next_week(date(2027, 3, 19)), [date(2027, 3, d) for d in (23, 24, 25)])
        with patch("app.services.market_calendar._HOLIDAY_CACHE",
                   {day for day in BASELINE_HOLIDAYS_SEED if day.year < 2027}):
            self.assertEqual(self.prepare()["status"], "calendar_unavailable")
        with patch("app.services.market_calendar._HOLIDAY_CACHE",
                   {day for day in BASELINE_HOLIDAYS_SEED if day.year < 2027} | {date(2027, 1, 1)}):
            self.settings.TIMESFM_VERIFIED_CALENDAR_YEARS = "2027"
            self.assertEqual(len(self.prepare()["target_sessions"]), 4)

    def test_calendar_upgrade_is_idempotent_and_preserves_existing_data(self):
        MarketHoliday.__table__.create(self.db.get_bind())
        self.db.add(MarketHoliday(holiday_date=date(2026, 12, 25), description="Existing", year=2026))
        self.db.commit()
        self.assertEqual(asyncio.run(seed_baseline_holidays(self.session)), len(BASELINE_HOLIDAYS_SEED) - 1)
        self.assertEqual(asyncio.run(seed_baseline_holidays(self.session)), 0)
        days = {row.holiday_date: row.description for row in self.db.exec(select(MarketHoliday))}
        self.assertEqual(days[date(2026, 12, 25)], "Existing")
        self.assertIn(date(2027, 3, 26), days)

    def test_stale_close_and_short_history(self):
        self.db.connection().exec_driver_sql("DELETE FROM daily_snapshots WHERE stock_id=1 "
                                             "AND snapshot_date < '2026-12-18'")
        self.assertEqual(self.prepare()["status"], "insufficient_history")
        self.db.connection().exec_driver_sql("DELETE FROM daily_snapshots WHERE snapshot_date='2026-12-18'")
        self.assertEqual(self.prepare()["status"], "data_not_ready")

    def test_replay_and_history_when_disabled(self):
        empty = self.client.get(PUBLIC).json()
        self.assertTrue(empty["enabled"])
        self.assertEqual(empty["items"], [])
        batch = self.prepare()
        self.assertNotIn("example", json.dumps(batch))
        self.assertEqual(set(batch["items"][0]), {"tag_id", "log_returns"})
        payload = asyncio.run(worker.infer(batch, fake_provider()))
        self.assertEqual(self.submit(payload).json(), {"inserted": 2, "already_saved": 0})
        self.assertEqual(self.submit(payload).json(), {"inserted": 0, "already_saved": 2})
        self.assertEqual(self.prepare()["status"], "already_complete")
        payload["predictions"][0]["predicted_return_pct"] = 9
        self.assertEqual(self.submit(payload).status_code, 409)
        self.settings.TIMESFM_EXTERNAL_ENABLED = False
        history = self.client.get(PUBLIC).json()
        self.assertFalse(history["enabled"])
        self.assertEqual(len(history["items"]), 2)
        self.assertEqual(history["items"][0]["predicted_return_pct"], 1.25)
        self.assertTrue(history["items"][0]["short_history"])

    def test_reject_modified_invalid_partial_or_stale_submission(self):
        payload = asyncio.run(worker.infer(self.prepare(), fake_provider()))
        first = payload["predictions"][0]
        for changes in (dict(predictions=[first, first]), dict(predictions=[first]),
                        dict(predictions=[dict(first, tag_id=99)]), dict(model_version="different"),
                        dict(target_sessions=["2026-12-22"]), dict(as_of_date="2026-12-11"),
                        dict(predictions=[dict(first, predicted_return_pct="NaN")])):
            self.assertIn(self.submit(dict(payload, **changes)).status_code, (409, 422))
        self.db.connection().exec_driver_sql("UPDATE daily_snapshots SET change_pct=5 WHERE stock_id=1")
        self.assertEqual(self.submit(payload).status_code, 409)
        self.assertFalse(self.db.exec(select(TagForecast)).all())

    def test_conflict_rolls_back_other_new_rows(self):
        payload = asyncio.run(worker.infer(self.prepare(), fake_provider()))
        self.db.add(TagForecast(tag_id=1, as_of_date=FRIDAY, week_start=date(2026, 12, 21),
                                week_end=date(2026, 12, 24), sessions=4, observations=20,
                                model_version=worker.MODEL, predicted_return_pct=99))
        self.db.commit()
        self.assertEqual(self.submit(payload).status_code, 409)
        self.assertEqual(self.db.exec(select(TagForecast.tag_id)).all(), [1])
        self.assertEqual([item["tag_id"] for item in self.prepare()["items"]], [2])

    def test_local_external_parity_and_provider_failure(self):
        external, local = fake_provider(), fake_provider()
        payload = asyncio.run(worker.infer(self.prepare(), external))
        settings = self.settings.model_copy(update={"TIMESFM_ENABLED": True, "TIMESFM_EXTERNAL_ENABLED": False})
        failed = fake_provider()
        failed.forecast_returns.side_effect = [{4: ForecastEstimate(4, 1.25)}, {}]
        with self.assertRaises(ForecastUnavailable):
            asyncio.run(forecast_week(self.session, FRIDAY, settings, failed))
        self.assertFalse(self.db.exec(select(TagForecast)).all())
        self.assertEqual(asyncio.run(forecast_week(self.session, FRIDAY, settings, local)), 2)
        self.db.commit()
        self.assertEqual(local.forecast_returns.await_args_list, external.forecast_returns.await_args_list)
        self.assertEqual(self.submit(payload).json()["already_saved"], 2)


class WorkerTests(unittest.TestCase):
    @patch.dict(os.environ, FORECAST_API_URL="https://example.org:8000",
                FORECAST_WORKER_TOKEN="dummy", FORECAST_CA_B64="invalid!")
    @patch.object(worker, "HTTPSConnection")
    def test_bad_private_issuer_never_falls_back_to_public_trust(self, connection):
        with self.assertRaises(ValueError):
            worker.post("prepare", {})
        connection.assert_not_called()

    def test_provider_compounds_once_and_reuses_loaded_model(self):
        import numpy as np

        model = MagicMock()
        daily = np.log1p(np.array([[0.02, -0.01, 0.0, 0.01]]))
        model.forecast.return_value = (daily, np.zeros((1, 4, 10)))
        module = MagicMock()
        loader = module.TimesFM_2p5_200M_torch.from_pretrained
        loader.return_value = model
        batch = dict(model_version=worker.MODEL, as_of_date="2026-12-18",
                     items=[dict(tag_id=i, log_returns=[math.log1p(0.02)] * 20) for i in (1, 2)],
                     target_sessions=list(range(4)), digest="unused", context_length=252)
        with patch.dict("sys.modules", timesfm=module):
            result = asyncio.run(worker.infer(batch))
        loader.assert_called_once_with(worker.MODEL, torch_compile=False)
        self.assertEqual(model.forecast.call_count, 2)
        self.assertEqual(model.forecast.call_args.kwargs["horizon"], 4)
        self.assertEqual(model.forecast.call_args.kwargs["inputs"][0].tolist(),
                         batch["items"][0]["log_returns"])
        self.assertAlmostEqual(result["predictions"][0]["predicted_return_pct"],
                               (1.02 * 0.99 * 1.01 - 1) * 100)

    def test_dry_run_and_missing_prediction(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "inputs.json"
            output = Path(tmp) / "output.json"
            batch = dict(model_version=worker.MODEL, items=[dict(tag_id=1, log_returns=[0.01] * 20)],
                         as_of_date="2026-12-18", target_sessions=list(range(4)), digest="x", context_length=252)
            with patch.object(worker, "post", return_value=dict(batch, status="ready", already_saved=0)) as post:
                worker.prepare(path, False)
                with patch.object(worker, "TimesFMForecastProvider", return_value=fake_provider()):
                    worker.compute(path, output, False)
                self.assertFalse(output.exists())
                post.assert_called_once_with("prepare", {"retry": False})
            for value in (float("inf"), float("nan")):
                provider = fake_provider()
                provider.forecast_returns.return_value = {4: ForecastEstimate(4, value)}
                with self.assertRaises(ForecastUnavailable):
                    asyncio.run(worker.infer(batch, provider))

    @patch.dict(os.environ, FORECAST_API_URL="https://example.org", FORECAST_WORKER_TOKEN="fake")
    @patch.object(worker.time, "sleep")
    @patch.object(worker, "HTTPSConnection")
    def test_retries_and_rejects_redirects(self, connection, sleep):
        response = MagicMock(status=200)
        connection.return_value.getresponse.return_value = response
        response.read.side_effect = [b'{"status":"data_not_ready"}', b'{"status":"ready"}']
        self.assertEqual(worker.post("prepare", {})["status"], "ready")
        sleep.assert_called_once_with(15)
        response.status = 307
        with self.assertRaises(worker.WorkerError):
            worker.post("submit", {})
        self.assertEqual(connection.call_count, 3)
        os.environ["FORECAST_API_URL"] = "http://example.org"
        with self.assertRaises(worker.WorkerError):
            worker.post("prepare", {})
