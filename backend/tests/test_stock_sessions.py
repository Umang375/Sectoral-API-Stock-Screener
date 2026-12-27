"""Exercise screener and history queries against an isolated database."""
from datetime import date
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from fastapi import BackgroundTasks, HTTPException
from app.models.intelligence import MarketPrice
from app.models.returns import WeeklyReturns
from app.services.market_quotes import daily_quotes
from app.services.returns_calculator import ReturnsCalculator
from app.services.scheduler import soft_delete_inactive_stocks
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlmodel import Session, create_engine

from app.models.calendar import MarketHoliday
from app.models.screener import Screener, ScreenerRun
from app.models.stock import DailySnapshot, Stock
from app.routers.screeners import run_screener
from app.routers.stocks import _daily_change, get_stock_history
from app.services.chartlink_scraper import ScrapedStock


@compiles(JSONB, "sqlite")
def sqlite_json(*args, **kwargs):
    return "JSON"


class StockSessionTests(IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (Stock, Screener, DailySnapshot, ScreenerRun, MarketHoliday, MarketPrice, WeeklyReturns):
            model.__table__.create(engine)
        self.db = Session(engine, expire_on_commit=False)
        self.addCleanup(self.db.close)
        self.stock = Stock(id=1, symbol="ABC", name="Test", is_active=False)
        self.db.add_all([self.stock, Screener(id=1, name="Test", scan_clause="test"),
                         Screener(id=2, name="Other", scan_clause="test")])
        self.db.commit()
        self.session = AsyncMock()
        self.session.exec.side_effect = self.db.exec
        self.session.execute.side_effect = self.db.execute
        self.session.commit.side_effect = self.db.commit
        self.session.add = self.db.add
        self.session.flush.side_effect = self.db.flush

    async def test_manual_scan_reactivates_only_once(self):
        with patch("app.routers.screeners.ChartlinkScraper") as scraper, \
                patch("app.routers.screeners.market_day") as clock:
            scraper.return_value.run_screener = AsyncMock(return_value=[ScrapedStock("ABC", "Test", 100)])
            scraper.return_value.close = AsyncMock()
            for day in (23, 24):
                clock.return_value = date(2026, 12, day)
                await run_screener(1, BackgroundTasks(), self.session)
                self.db.refresh(self.stock)
                self.assertTrue(self.stock.is_active)
                self.assertEqual(self.stock.last_activated_at, date(2026, 12, 23))

    @patch("app.routers.stocks.HistoryFetcher.backfill_stock", new_callable=AsyncMock)
    async def test_rank_before_pagination_and_use_close_outside_page(self, backfill):
        for day, price in [(23, 1013.4), (24, 1036.4)]:
            self.db.add(DailySnapshot(stock_id=1, screener_id=1, snapshot_date=date(2026, 12, day),
                                      open=1010, high=1050, low=1000, close=price,
                                      ltp=1040, change_pct=2.62))
            self.db.add(DailySnapshot(stock_id=1, screener_id=2, snapshot_date=date(2026, 12, day),
                                      ltp=1040))
        self.db.commit()
        first = await get_stock_history("ABC", self.session, 0, 1)
        second = await get_stock_history("ABC", self.session, 1, 1)
        both = await get_stock_history("ABC", self.session, 0, 2)
        self.assertEqual(first + second, both)
        self.assertEqual([row.close for row in both], [1036.4, 1013.4])
        self.assertAlmostEqual(first[0].change_pct, 2.27, places=2)
        self.assertIsNone(second[0].change_pct)

    @patch("app.services.market_calendar._HOLIDAY_CACHE", {date(2026, 12, 25)})
    def test_gap_and_holiday_weekend(self):
        previous = DailySnapshot(snapshot_date=date(2026, 12, 24), close=100)
        current = DailySnapshot(snapshot_date=date(2026, 12, 28), close=110, ltp=110, change_pct=1)
        self.assertEqual(_daily_change(current, previous), 10)
        previous.snapshot_date = date(2026, 12, 10)
        self.assertEqual(_daily_change(current, previous), 1)
        current.ltp = 109
        self.assertIsNone(_daily_change(current, previous))

    @patch("app.services.market_calendar._HOLIDAY_CACHE", {date(2026, 12, 25)})
    async def test_calendar_endpoints_and_duplicate_screeners(self):
        for day, close in [(18, 100), (23, 105), (24, 110), (25, 999)]:
            self.db.add(DailySnapshot(stock_id=1, screener_id=1, snapshot_date=date(2026, 12, day),
                                      ltp=112, close=close, change_pct=12))
        self.db.add(DailySnapshot(stock_id=1, screener_id=2, snapshot_date=date(2026, 12, 24),
                                  ltp=190, change_pct=90))
        self.db.commit()
        moves = self.db.exec(daily_quotes([date(2026, 12, 24), date(2026, 12, 25)])).all()
        self.assertEqual(len(moves), 1)
        self.assertAlmostEqual(moves[0].change_pct, 100 * 5 / 105)
        await ReturnsCalculator()._calculate_stock_returns(self.session, date(2026, 12, 21), date(2026, 12, 25))
        row = self.db.query(WeeklyReturns).one()
        self.assertEqual((row.open_ltp, row.close_ltp, row.return_pct), (100, 110, 10))

    async def test_backfilled_quote_does_not_reset_inactivity(self):
        self.stock.is_active = True
        for day, payload in [(1, None), (23, {"source": "yahoo_finance_backfill"})]:
            self.db.add(DailySnapshot(stock_id=1, screener_id=1, snapshot_date=date(2026, 12, day),
                                      ltp=110, raw_data=payload))
        self.db.commit()
        self.assertEqual(await soft_delete_inactive_stocks(
            self.session, reference_date=date(2026, 12, 24)), 1)
        self.assertFalse(self.stock.is_active)

    @patch("app.services.market_calendar._HOLIDAY_CACHE", {date(2026, 12, 25)})
    async def test_manual_scan_does_not_record_holiday(self):
        with patch("app.routers.screeners.market_day", return_value=date(2026, 12, 25)), \
                patch("app.routers.screeners.ChartlinkScraper") as scraper:
            with self.assertRaises(HTTPException) as error:
                await run_screener(1, BackgroundTasks(), self.session)
            self.assertEqual(error.exception.status_code, 409)
            scraper.assert_not_called()
