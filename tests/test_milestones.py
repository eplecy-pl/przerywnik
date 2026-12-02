from __future__ import annotations

import unittest

from breakkeeper.milestones import (
    ACHIEVEMENT_CATALOG,
    MILESTONES,
    REWARD_MILESTONE_COUNT,
    achievement_read_model,
    next_unseen_milestone,
)


class MilestoneCatalogTests(unittest.TestCase):
    def test_preserves_legacy_ids_and_message_order_then_adds_two_discoveries(self) -> None:
        old_ids = [item.id for item in MILESTONES]
        all_ids = [item.id for item in ACHIEVEMENT_CATALOG]

        self.assertEqual(len(old_ids), 42)
        self.assertEqual(len(all_ids), 44)
        self.assertEqual(len(all_ids), len(set(all_ids)))
        self.assertEqual(old_ids[:5], ["first_break", "breaks_3", "breaks_5", "breaks_10", "breaks_25"])
        self.assertEqual(old_ids[-5:], ["snooze_streak_3", "snooze_streak_7", "share_card_1", "share_card_5", "share_card_25"])
        self.assertEqual([item.id for item in ACHIEVEMENT_CATALOG[-2:]], ["discovery_rhythm", "discovery_return"])

    def test_collection_uses_historical_maximum_and_hides_secret_progress(self) -> None:
        stats = {
            "best_break_day_streak": 7,
            "break_day_streak": 1,
            "days_with_breaks": 6,
            "total_breaks_completed": 41,
            "achievement_ids_unlocked": [],
        }
        before = dict(stats)
        model = achievement_read_model(stats)
        entries = {item["id"]: item for item in model["entries"]}

        self.assertTrue(entries["streak_7"]["unlocked"])
        self.assertEqual(entries["streak_7"]["progress"], 7)
        self.assertFalse(entries["discovery_rhythm"]["unlocked"])
        self.assertEqual(entries["discovery_rhythm"]["title"], "Ukryte osiągnięcie")
        self.assertIsNone(entries["discovery_rhythm"]["progress"])
        self.assertIsNone(entries["discovery_rhythm"]["threshold"])
        self.assertNotIn("42", entries["discovery_rhythm"]["id"])
        self.assertEqual(stats, before)

    def test_unlocked_secret_reveals_true_condition_and_snoozes_are_not_rewards(self) -> None:
        model = achievement_read_model({
            "total_breaks_completed": 42,
            "days_with_breaks": 7,
            "max_consecutive_snoozes": 7,
        })
        entries = {item["id"]: item for item in model["entries"]}

        self.assertEqual(entries["discovery_rhythm"]["threshold"], 42)
        self.assertEqual(entries["discovery_return"]["threshold"], 7)
        self.assertFalse(entries["snooze_streak_3"]["reward_eligible"])
        self.assertFalse(entries["snooze_streak_7"]["reward_eligible"])
        self.assertEqual(model["reward_count"], REWARD_MILESTONE_COUNT)
        self.assertEqual(REWARD_MILESTONE_COUNT, sum(item.reward_eligible for item in ACHIEVEMENT_CATALOG))

    def test_migration_snapshot_does_not_create_legacy_notifications(self) -> None:
        stats = {
            "total_breaks_completed": 25_000,
            "milestone_ids_shown": [],
            "newly_unlocked_ids": [],
        }
        self.assertIsNone(next_unseen_milestone(stats))


if __name__ == "__main__":
    unittest.main()
