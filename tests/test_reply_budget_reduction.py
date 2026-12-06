import unittest
from datetime import timezone
from unittest.mock import AsyncMock, patch
from tests import test_hit_profile as fixtures
from zavod.autoreply import answer_comments
from zavod.config import reply_budget


class ConfigBudgetTests(unittest.TestCase):
    def test_existing_large_env_cannot_undo_owner_reduction(self):
        for value in ('', '0.30', '1.0', '0.15'):
            self.assertEqual(reply_budget(value), .15)
        self.assertEqual(reply_budget('0.04'), .04)

    def test_invalid_budget_cannot_silently_disable_limit(self):
        for value in ('0', '-1', 'nan', 'inf', 'bad'):
            with self.assertRaises(ValueError):
                reply_budget(value)


class ReplyBudgetFlowTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = fixtures.HitProfileTest.asyncSetUp
    asyncTearDown = fixtures.HitProfileTest.asyncTearDown
    fixture = fixtures.HitProfileTest.fixture

    async def test_first_reply_crosses_budget_and_second_never_generates(self):
        threads, gen = self.fixture()
        total = [.14]
        async def paid(*args, **kwargs):
            total[0] += .02
            return 'Ваш день сводится к девятке. Это символический образ решительности, не прогноз.'
        gen.write_reply.side_effect = paid
        with patch('zavod.autoreply.spent_on_replies', AsyncMock(side_effect=lambda *a: total[0])), \
             patch('zavod.autoreply.reply_targets', AsyncMock(return_value=[('target', None, 'Разговор')])), \
             patch('zavod.autoreply.conversation_context', AsyncMock(return_value='')) as memory, \
             patch('zavod.autoreply.reply_problem', return_value=None):
            n = await answer_comments(self.db, threads, gen, 30, 10, daily_usd=.15, tz=timezone.utc)
        self.assertEqual(n, 1)
        self.assertEqual(gen.write_reply.await_count, 1)
        self.assertEqual(memory.await_count, 1)

    async def test_exhausted_person_quota_never_summarizes_history(self):
        threads, gen = self.fixture()
        with patch.object(self.db, 'replies_to_author', AsyncMock(return_value=6)), \
             patch('zavod.autoreply.reply_targets', AsyncMock(return_value=[('target', None, 'Разговор')])), \
             patch('zavod.autoreply.conversation_context', AsyncMock(return_value='')) as memory:
            n = await answer_comments(self.db, threads, gen, 30, 10, daily_usd=.15, tz=timezone.utc)
        self.assertEqual(n, 0)
        memory.assert_not_awaited()
        gen.write_reply.assert_not_awaited()

    async def test_summary_spending_stops_following_reply_generation(self):
        threads, gen = self.fixture()
        total = [.14]
        async def summary(*args):
            total[0] += .02
            return 'История диалога'
        with patch('zavod.autoreply.spent_on_replies', AsyncMock(side_effect=lambda *a: total[0])), \
             patch('zavod.autoreply.reply_targets', AsyncMock(return_value=[('target', None, 'Разговор')])), \
             patch('zavod.autoreply.conversation_context', AsyncMock(side_effect=summary)):
            n = await answer_comments(self.db, threads, gen, 30, 10, daily_usd=.15, tz=timezone.utc)
        self.assertEqual(n, 0)
        gen.write_reply.assert_not_awaited()
        threads.reply.assert_not_awaited()


import os
from datetime import datetime
from zavod.storage import PgStorage


@unittest.skipUnless(os.environ.get('TEST_POSTGRES_DSN'), 'requires isolated PostgreSQL')
class ReplyBudgetPostgresTests(ReplyBudgetFlowTests):
    async def asyncSetUp(self):
        self.db = PgStorage(os.environ['TEST_POSTGRES_DSN'])
        await self.db.init()
        await self.db.pool.execute('TRUNCATE posts, post_metrics, autopost_slots, dialogue_messages, comment_replies, kv')
        self.now = datetime.now(timezone.utc)

    async def asyncTearDown(self):
        await self.db.pool.close()
