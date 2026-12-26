from datetime import date
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from sqlalchemy.dialects.postgresql import insert
from sqlmodel import Session, create_engine, select

from app.models.screener import BreakoutSession as Day, ScreenerRun
from app.services import breakouts as b
from app.services.market_calendar import BASELINE_HOLIDAYS_SEED


class AsyncDB:
    def __init__(self, session):
        self.session = session

    async def exec(self, statement):
        return self.session.exec(statement)

    async def get(self, model, key):
        return self.session.get(model, key)

    async def commit(self):
        self.session.commit()


class BreakoutTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch('app.services.market_calendar._HOLIDAY_CACHE', set(BASELINE_HOLIDAYS_SEED)))

    def test_strict_boundaries_and_no_lookahead(self):
        files = [{'A': [100, 100, 0]} for _ in range(20)]
        for volume, early, strong in [(150, False, False), (200, True, False), (201, True, True)]:
            result = b.classify(['A'], files + [{'A': [110, volume, 10]}])[0]
            self.assertEqual((result['early'], result['strong']), (early, strong))
        files[0]['A'][0] = 110
        files[1]['A'][2] = -100/11
        row = b.classify(['A'], files + [{'A': [110, 201, 10]}])[0]
        self.assertTrue(row['early'])
        self.assertFalse(row['strong'])
        self.assertFalse(b.classify(['B'], files + [{}])[0]['master'])

    def test_matched_dates_and_missing_outcomes(self):
        matched = [{'symbol': 'A', 'master': True, 'early': True, 'strong': True},
                   {'symbol': 'B', 'master': True, 'early': False, 'strong': False}]
        files = [{'A': [100, 1, 0], 'B': [100, 1, 0]}, {'A': [110, 1, 10], 'B': [90, 1, -10]}]
        first = b.settle(matched, files)
        del files[1]['A']
        second = b.settle(matched, files)
        report = b.summarize([(1, {'1': first}), (2, {'1': second})])['1']
        self.assertEqual(report['early']['delta'], 10)
        self.assertEqual(report['master']['avg'], -5)
        self.assertEqual(report['strong']['days'], 1)

    async def test_complete_trial_retry_and_last_exit(self):
        days = b.schedule()
        self.assertEqual(days[20:22], [date(2026, 12, 24), b.START])
        self.assertEqual(len(days), 82)
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            Day.__table__.create(conn)
            ScreenerRun.__table__.create(conn)
            conn.exec_driver_sql('CREATE TABLE stocks(id INTEGER, symbol TEXT)')
            conn.exec_driver_sql("INSERT INTO stocks VALUES (1, 'A')")
        with Session(engine, expire_on_commit=False) as session:
            for i, day in enumerate(days):
                session.execute(insert(Day).values(day=day, quotes={'A': [100+i, 100, 100/(99+i)]}, results={}))
                if i >= 20 and i != 23:
                    session.add(ScreenerRun(screener_id=1, scan_date=day, stock_ids=[1]))
            session.commit()
            db = AsyncDB(session)
            await b.evaluate(db, days, days[21])
            self.assertEqual(session.get(Day, days[21]).results, {})
            self.assertIsNone(session.get(Day, days[22]).signals)
            await b.evaluate(db, days, days[60])
            self.assertNotIn('1', session.get(Day, days[60]).results)
            self.assertEqual(session.get(Day, days[21]).results['5']['returns']['A'], round(500/122, 6))
            for _ in range(2):
                await b.evaluate(db, days, days[-1])
            self.assertEqual(len(session.exec(select(Day).where(Day.signals.is_not(None))).all()), 40)
            self.assertIsNone(session.get(Day, days[61]).signals)
            self.assertEqual(session.get(Day, days[60]).results['20']['returns']['A'], round(2000/161, 6))
            with patch.object(b, 'closing_day', return_value=days[-1]):
                report = await b.report(db)
            self.assertEqual((report['elapsed'], report['recorded']), (40, 39))
            self.assertEqual(report['stats']['20']['master']['days'], 39)
