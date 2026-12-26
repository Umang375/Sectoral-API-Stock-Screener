"""Exercise the tag catalog, local reuse and shared quota without live services."""

from datetime import timedelta
import unittest
from unittest.mock import AsyncMock, patch

from sqlmodel import Session, create_engine, select

from app.market_clock import market_day
from app.models.stock import Stock
from app.models.tag import StockTag, Tag, TagState
from app.scripts.manage_tags import review
from app.services.gemini_tagger import GeminiTagger, select_specific
from app.services.tag_policy import catalog, master_sector, refresh_catalog, tag_status
from app.utils.rate_limiter import RateLimiter


class LocalSession:
    def __init__(self, db):
        self.db = db
        self.add = db.add

    async def exec(self, stmt):
        return self.db.exec(stmt)

    async def get(self, *args):
        return self.db.get(*args)

    async def flush(self):
        self.db.flush()

    async def commit(self):
        self.db.commit()


class ManagementTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        for model in (Stock, Tag, StockTag, TagState):
            model.__table__.create(engine)
        db = Session(engine, expire_on_commit=False)
        self.addCleanup(db.close)
        self.session = LocalSession(db)
        self.stocks = [Stock(id=n, name=f"Company {n}", symbol=f"C{n}") for n in range(1, 4)]
        db.add_all(self.stocks + [Tag(id=1, label="pharmaceuticals"), Tag(id=2, label="medicines")])
        for stock_id, tag_id in [(1, 1), (2, 1), (1, 2), (3, 2)]:
            db.add(StockTag(stock_id=stock_id, tag_id=tag_id, screener_id=1, tagged_on=market_day()))
        db.commit()

    async def test_merge_deduplicates_and_restores_original_memberships(self):
        rows = await review(self.session, "merge", "medicines", "pharmaceuticals")
        self.assertEqual([(r["status"], r["stock_count"]) for r in rows],
                         [("Active", 3), ("Merged", 0)])
        with self.assertRaises(ValueError):
            await review(self.session, "merge", "pharmaceuticals", "medicines")
        await review(self.session, "restore", "medicines")
        self.assertEqual([r["stock_count"] for r in await catalog(self.session)], [2, 2])
        await review(self.session, "archive", "medicines")
        self.assertTrue((await catalog(self.session))[-1]["manual_archive"])
        self.assertEqual(len(self.session.db.exec(select(StockTag)).all()), 4)

    async def test_automatic_archive_and_return(self):
        day = market_day()
        for stock in self.stocks:
            stock.is_active = False
        await refresh_catalog(self.session, day)
        state = await self.session.get(TagState, 1)
        self.assertEqual(state.empty_since, day)
        for days, status in [(29, "Inactive"), (30, "Dormant"), (89, "Dormant"), (90, "Archived")]:
            self.assertEqual(tag_status("x", 0, state, day + timedelta(days=days)), status)
        self.stocks[0].is_active = True
        await refresh_catalog(self.session, day + timedelta(days=91))
        self.assertIsNone(state.empty_since)

    async def test_sector_reuse_and_limited_specific_tags(self):
        self.assertIsNone(master_sector(None, ["pharma", "textiles"]))
        self.assertEqual(select_specific(["pharma", "abc", "xyz"], set(), set()), ["abc"])
        self.assertEqual(select_specific(["abc", "xyz"], {"xyz"}, set()), ["xyz"])
        tagger = GeminiTagger(RateLimiter(), AsyncMock())
        tagger._call_gemini_batch = AsyncMock()
        stock = self.stocks[0]
        await tagger.generate_tags_batch([(stock, 10, 1)], "A", 1, self.session)
        await tagger.generate_tags_batch([(stock, 20, 100)], "B", 2, self.session)
        self.assertEqual(stock.sector, "Pharma")
        tagger._call_gemini_batch.assert_not_awaited()

    async def test_budget_denies_without_contacting_model(self):
        redis = AsyncMock()
        redis.eval.side_effect = [1000, 0, -1]
        limiter = RateLimiter(rpm=10, rpd=1400)
        with patch("app.utils.rate_limiter.asyncio.sleep", new_callable=AsyncMock) as sleep:
            self.assertTrue(await limiter.acquire(redis))
            sleep.assert_awaited_once_with(1)
        self.assertEqual(redis.eval.call_args.args[-2:], (20, 12250))
        with patch("app.services.gemini_tagger.genai.Client") as client:
            self.assertEqual(await GeminiTagger(limiter, redis)._call_gemini_batch(self.stocks, "X", []), {})
            client.assert_not_called()
