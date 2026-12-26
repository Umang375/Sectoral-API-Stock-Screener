from datetime import date, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from sqlmodel import Session, create_engine, select

from app.models.screener import BreakoutSession, BreakoutAlignment, ScreenerRun
from app.models.stock import Stock
from app.models.tag import Tag, TagState, StockTag
from app.models.intelligence import TagForecast
from app.services.breakout_alignment import direction, record
from app.services.market_calendar import BASELINE_HOLIDAYS_SEED
from app.services.tag_forecasting import IST


class AlignmentTests(IsolatedAsyncioTestCase):
    async def exec(self, stmt):
        return self.db.exec(stmt)

    async def execute(self, stmt):
        return self.db.execute(stmt)

    def test_direction_is_descriptive(self):
        for values, expected in [([], "uncovered"), ([None], "uncovered"), ([1, None], "positive"),
                                 ([-1, 2], "mixed"), ([0], "flat"), ([-1], "negative")]:
            self.assertEqual(direction([dict(pct=v) for v in values]), expected)

    @patch("app.services.market_calendar._HOLIDAY_CACHE", set(BASELINE_HOLIDAYS_SEED))
    async def test_forward_only_immutable_and_no_future_forecasts(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        for m in (BreakoutSession, BreakoutAlignment, ScreenerRun, Stock, Tag, TagState, StockTag, TagForecast):
            m.__table__.create(engine)
        self.db = self.enterContext(Session(engine))
        day = date(2026, 12, 28)
        now = datetime(2026, 12, 28, 20, 25, tzinfo=IST)
        picks = [dict(symbol=s, early=s != 'C', strong=s == 'A') for s in 'ABC']
        self.db.add(BreakoutSession(day=day, quotes={}, signals=picks, results={'1': {}}))
        for d in (18, 21, 22, 23, 24, 28):
            self.db.add(ScreenerRun(screener_id=1, scan_date=date(2026, 12, d), stock_ids=[1]))
        self.db.add(Stock(id=1, symbol='A', name='A'))
        for i in (1, 2, 3):
            self.db.add(Tag(id=i, label=f'tag{i}'))
            self.db.add(StockTag(stock_id=1, tag_id=i, screener_id=1,
                                 tagged_on=date(2026, 12, 29 if i == 3 else 15)))
            self.db.add(TagForecast(tag_id=i, model_version='model', predicted_return_pct=i,
                                    observations=30, sessions=5, as_of_date=date(2026, 12, 24),
                                    week_start=date(2027, 1, 4) if i == 2 else day, week_end=date(2027, 1, 8)))
        self.db.commit()
        for when in (now.replace(day=24), now.replace(hour=12), now.replace(year=2027, month=3)):
            self.assertEqual(await record(self, when, 'model'), 0)
        self.assertEqual(await record(self, now, 'model'), 2)
        self.db.commit()
        self.assertEqual(await record(self, now, 'different'), 0)
        a, b = self.db.exec(select(BreakoutAlignment).order_by(BreakoutAlignment.symbol)).all()
        self.assertTrue(a.early and a.strong)
        self.assertEqual([t['pct'] for t in a.tags], [1, None])
        self.assertEqual(a.tags[0]['prior_count'], 1)
        self.assertEqual(b.direction, 'uncovered')
        trial = self.db.get(BreakoutSession, day)
        self.assertEqual((trial.signals, trial.results), (picks, {'1': {}}))
