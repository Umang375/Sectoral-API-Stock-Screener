from datetime import date, timedelta
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, MagicMock

from app.models.stock import DailySnapshot, Stock
from app.routers.stocks import list_stocks
from app.services.stock_metrics import stock_metrics


class StockMetricsTests(TestCase):
    def test_windows_and_stale_quote(self):
        day = date(2026, 12, 24)

        def row(age, price, high=None):
            return DailySnapshot(stock_id=1, screener_id=1, snapshot_date=day - timedelta(days=age),
                                 ltp=price, high=high, change_pct=2.0)

        rows = [row(0, 110), row(7, 100, 125), row(30, 0), row(730, 55, 300)]
        current = stock_metrics(rows, day, None)
        self.assertEqual(current["ret_1w"], 10)
        self.assertIsNone(current["ret_1m"])
        self.assertEqual(current["ret_2y"], 100)
        self.assertEqual(current["drawdown_52w"], -12)
        self.assertEqual(current["change_pct"], 2)
        stale = stock_metrics(rows, day + timedelta(days=1), 0)
        self.assertIsNone(stale["change_pct"])
        self.assertEqual(stale["ret_2y"], 0)


class StockListTests(IsolatedAsyncioTestCase):
    async def test_inactive_stock_without_snapshots(self):
        stock = Stock(id=1, symbol="ABC", name="Example", is_active=False)
        session = AsyncMock()
        session.exec.side_effect = [
            MagicMock(all=lambda: [stock]), MagicMock(all=lambda: []),
            MagicMock(all=lambda: []), MagicMock(one=lambda: None),
        ]
        items = await list_stocks(session, sector=None, include_inactive=True, skip=0, limit=10)
        self.assertFalse(items[0].is_active)
        self.assertIsNone(items[0].ltp)
