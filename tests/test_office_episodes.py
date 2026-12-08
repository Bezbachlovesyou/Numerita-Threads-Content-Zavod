from datetime import datetime, timedelta
from unittest import TestCase

from zavod import series


class OfficeEpisodes(TestCase):
    def test_existing_tuesday_slot_rotates_five_approved_topics_and_original(self):
        day = datetime(2026, 12, 8, 13)
        tags = []
        for week in range(6):
            slot = day + timedelta(weeks=week)
            self.assertEqual(series.window_rubric(slot)[2], "text_office_arcana")
            tag, brief = series.office_episode(slot)
            self.assertEqual((tag, brief), series.office_episode(slot + timedelta(hours=1)))
            if tag != "office":
                self.assertTrue(brief)
            tags.append(tag)
        self.assertCountEqual(tags, ["office", "meeting", "burnout", "job", "deadline", "delay"])

    def test_deadline_keeps_channel_source_after_relay(self):
        import random
        from types import SimpleNamespace
        from zavod.tgchannel import adapt
        post = SimpleNamespace(text="Про дедлайн", rubric="text_office_arcana", id=42,
                               first_comment="https://t.me/Numeritabot?start=ad_th_deadline")
        self.assertIn("start=ad_th_tgdeadline", adapt(post, random.Random(1)))
