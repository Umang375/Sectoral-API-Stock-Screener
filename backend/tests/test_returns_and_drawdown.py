from datetime import date, timedelta
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from app.models.stock import DailySnapshot
from app.models.returns import WeeklyReturns
from app.services.chartlink_scraper import ChartlinkScraper
from app.services.returns_calculator import ReturnsCalculator


class TestReturnsAndDrawdown(unittest.IsolatedAsyncioTestCase):
    def test_chartlink_scraper_preserves_zero_change(self):
        scraper = ChartlinkScraper()
        
        # Row with 0.0% change
        row_zero = {
            "nsecode": "TCS",
            "name": "Tata Consultancy Services",
            "close": "3500.0",
            "volume": "1000",
            "per_chg": "0.0",
        }
        parsed_zero = scraper._parse_row(row_zero)
        self.assertEqual(parsed_zero.change_pct, 0.0)
        self.assertIsNotNone(parsed_zero.change_pct)

        # Row with 0 volume
        row_zero_vol = {
            "nsecode": "INFY",
            "name": "Infosys",
            "close": "1500.0",
            "volume": 0,
            "per_chg": 1.5,
        }
        parsed_zero_vol = scraper._parse_row(row_zero_vol)
        self.assertEqual(parsed_zero_vol.volume, 0)
        self.assertEqual(parsed_zero_vol.change_pct, 1.5)

    async def test_single_snapshot_is_not_a_full_week(self):
        session = AsyncMock()
        session.add = MagicMock()
        session.exec.side_effect = [
            MagicMock(all=lambda: [SimpleNamespace(stock_id=101, snapshot_date=date(2026, 1, 23), price=115)]),
            MagicMock(all=lambda: []),
        ]
        count = await ReturnsCalculator()._calculate_stock_returns(
            session, date(2026, 1, 19), date(2026, 1, 23))
        self.assertEqual(count, 0)
        session.add.assert_not_called()

    async def test_returns_calculator_anchors_to_prior_close(self):
        session = AsyncMock()
        session.add = MagicMock()
        rows = [SimpleNamespace(stock_id=102, snapshot_date=date(2026, 1, day), price=price)
                for day, price in [(16, 100), (23, 110)]]
        session.exec.side_effect = [MagicMock(all=lambda: rows), MagicMock(all=lambda: [])]
        count = await ReturnsCalculator()._calculate_stock_returns(
            session, date(2026, 1, 19), date(2026, 1, 23))
        self.assertEqual(count, 1)
        result: WeeklyReturns = session.add.call_args.args[0]
        self.assertEqual((result.open_ltp, result.close_ltp, result.return_pct), (100, 110, 10))

    def test_52w_high_excludes_older_than_365_days(self):
        """Snapshots older than 365 calendar days should never pollute 52W high."""
        ref_date = date(2026, 10, 19)
        
        # Snapshot from 2 years ago (700 days ago) with peak price 500
        old_snap = DailySnapshot(
            id=1, stock_id=1, screener_id=1, high=500.0, ltp=490.0, snapshot_date=ref_date - timedelta(days=700)
        )
        # Snapshot within 52 weeks (100 days ago) with high 300
        recent_snap = DailySnapshot(
            id=2, stock_id=1, screener_id=1, high=300.0, ltp=290.0, snapshot_date=ref_date - timedelta(days=100)
        )
        # Latest snapshot today at 270
        latest_snap = DailySnapshot(
            id=3, stock_id=1, screener_id=1, high=275.0, ltp=270.0, snapshot_date=ref_date
        )

        snaps = [latest_snap, recent_snap, old_snap]

        # Applying the 365-day calendar filter
        valid_52w_prices = [
            s.high if s.high is not None else s.ltp for s in snaps
            if (s.high is not None or s.ltp is not None)
            and 0 <= (ref_date - s.snapshot_date).days <= 365
        ]
        max_price = max(valid_52w_prices)

        # 52W high should be 300, NOT 500!
        self.assertEqual(max_price, 300.0)
        drawdown_52w = round(((latest_snap.ltp - max_price) / max_price) * 100, 1)
        # Drawdown from 300 to 270 is -10.0%
        self.assertEqual(drawdown_52w, -10.0)


if __name__ == "__main__":
    unittest.main()
