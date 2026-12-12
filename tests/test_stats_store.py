from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


from breakkeeper.milestones import next_unseen_milestone
from breakkeeper.stats_store import StatsStore

APP_DIR = Path(__file__).resolve().parents[1]
TEST_RUNTIME_DIR = APP_DIR / ".runtime" / "test_stats_store"
TEST_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)


class StatsStoreAchievementTests(unittest.TestCase):
    def test_new_unlock_records_real_local_earned_date_and_legacy_dates_stay_missing(self) -> None:
        current = dt.datetime(2026, 12, 12, 10, 30)
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            store = StatsStore(path, clock=lambda: current)
            store.mark_break_started()
            self.assertTrue(store.mark_break_completed(120))
            snapshot = store.snapshot()
            self.assertEqual(snapshot["milestone_earned_dates"]["first_break"], "2026-12-12")
            restored = StatsStore(path, clock=lambda: current)
            self.assertEqual(restored.snapshot()["milestone_earned_dates"]["first_break"], "2026-12-12")

        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            path.write_text(json.dumps({"total_breaks_completed": 1,
                                        "achievement_ids_unlocked": ["first_break"]}), encoding="utf-8")
            legacy = StatsStore(path, read_only=True, clock=lambda: current).snapshot()
        self.assertNotIn("first_break", legacy["milestone_earned_dates"])

    def test_writable_migration_unions_shown_and_proven_ids_without_toasts(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            path.write_text(json.dumps({
                "total_breaks_completed": 3,
                "milestone_ids_shown": ["breaks_5", "future_milestone"],
                "achievement_ids_unlocked": ["future_unlock"],
            }), encoding="utf-8")

            store = StatsStore(path)
            snapshot = store.snapshot()
            persisted = json.loads(path.read_text(encoding="utf-8"))

        unlocked = set(snapshot["achievement_ids_unlocked"])
        self.assertTrue({"first_break", "breaks_3", "breaks_5", "future_unlock"} <= unlocked)
        self.assertEqual(snapshot["milestone_ids_shown"], ["breaks_5", "future_milestone"])
        self.assertEqual(snapshot["newly_unlocked_ids"], [])
        self.assertIsNone(next_unseen_milestone(snapshot))
        self.assertEqual(persisted["achievement_ids_unlocked"], snapshot["achievement_ids_unlocked"])

    def test_read_only_load_and_repeated_snapshots_leave_file_unchanged(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            original = b'{"total_breaks_completed": 42, "milestone_ids_shown": ["mystery"]}'
            path.write_bytes(original)

            store = StatsStore(path, read_only=True)
            first = store.snapshot()
            second = store.snapshot()

            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(first["newly_unlocked_ids"], [])
            self.assertEqual(second["newly_unlocked_ids"], [])
            self.assertIn("mystery", first["milestone_ids_shown"])
            self.assertNotIn("achievement_ids_unlocked", json.loads(original))

    def test_corrupt_read_only_profile_is_preserved_and_rejected_for_recovery(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            original = b"{broken profile"
            path.write_bytes(original)

            with self.assertRaises(ValueError):
                StatsStore(path, read_only=True)

            self.assertEqual(path.read_bytes(), original)

    def test_read_only_rejects_every_public_mutation_before_memory_changes(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            original = b'{"total_breaks_started":1,"total_breaks_completed":0}'
            path.write_bytes(original)
            store = StatsStore(path, read_only=True)
            before = store.snapshot()
            mutations = (
                store.mark_app_opened, store.mark_break_started,
                lambda: store.mark_break_completed(60), store.mark_work_return,
                lambda: store.mark_natural_break_completed(60), store.mark_snooze,
                store.mark_share_exported, lambda: store.mark_milestone_seen("first_break"),
                store.reset, store.save,
            )
            for mutation in mutations:
                with self.subTest(mutation=mutation), self.assertRaises(RuntimeError):
                    mutation()
                self.assertEqual(store.snapshot(), before)
                self.assertEqual(path.read_bytes(), original)

    def test_failed_toast_ack_is_not_redisplayed_and_retry_drains_delivery_delta(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            store = StatsStore(path, retry_clock=lambda: 100.0)
            store.mark_break_started()
            store.mark_break_completed(60)
            self.assertEqual(next_unseen_milestone(store.snapshot()).id, "first_break")
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")):
                store.mark_milestone_seen("first_break")
            self.assertIn("first_break", store.snapshot()["newly_unlocked_ids"])
            self.assertIsNone(next_unseen_milestone(store.snapshot()))
            self.assertNotIn("first_break", json.loads(path.read_bytes())["milestone_ids_shown"])
            store._last_save_failure_at = -100.0
            self.assertTrue(store.retry_pending_save())
            self.assertEqual(store.snapshot()["newly_unlocked_ids"], [])
            self.assertIn("first_break", json.loads(path.read_bytes())["milestone_ids_shown"])

    def test_writable_corrupt_profile_keeps_exact_recovery_copy_without_false_unlocks(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            original = b"{broken profile"
            path.write_bytes(original)

            store = StatsStore(path)

            self.assertIsNotNone(store.recovery_path)
            self.assertEqual(store.recovery_path.read_bytes(), original)
            self.assertEqual(store.snapshot()["achievement_ids_unlocked"], [])

    def test_failed_save_retains_unlock_delta_and_retry_persists_it_once(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            path.write_text(json.dumps({
                "total_breaks_started": 2,
                "total_breaks_completed": 2,
            }), encoding="utf-8")
            store = StatsStore(path)
            store.mark_break_started()

            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")):
                self.assertTrue(store.mark_break_completed(60))
                first_snapshot = store.snapshot()
                self.assertIn("breaks_3", first_snapshot["achievement_ids_unlocked"])
                self.assertIn("breaks_3", first_snapshot["newly_unlocked_ids"])

            store._last_save_failure_at = -100
            self.assertTrue(store.retry_pending_save())
            second_snapshot = store.snapshot()
            persisted = json.loads(path.read_text(encoding="utf-8"))

        self.assertEqual(second_snapshot["newly_unlocked_ids"], ["breaks_3"])
        self.assertEqual(persisted["achievement_ids_unlocked"].count("breaks_3"), 1)

    def test_fresh_event_delta_is_ordered_persistent_across_reads_until_ack(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            path.write_text(json.dumps({
                "total_breaks_started": 9,
                "total_breaks_completed": 9,
                "total_break_minutes": 14,
                "total_break_seconds": 840,
            }), encoding="utf-8")
            store = StatsStore(path)
            store.mark_break_started()
            self.assertTrue(store.mark_break_completed(60))

            first = store.snapshot()
            second = store.snapshot()
            first_milestone = next_unseen_milestone(first)
            self.assertEqual(first["newly_unlocked_ids"], ["breaks_10", "minutes_15"])
            self.assertEqual(second["newly_unlocked_ids"], first["newly_unlocked_ids"])
            self.assertEqual(first_milestone.id, "breaks_10")

            store.mark_milestone_seen(first_milestone.id)
            after_ack = store.snapshot()
            self.assertEqual(after_ack["newly_unlocked_ids"], ["minutes_15"])
            self.assertEqual(next_unseen_milestone(after_ack).id, "minutes_15")

    def test_historical_streak_unlock_survives_weekend_and_reset_clears_history(self) -> None:
        current = dt.datetime(2026, 10, 12, 9, 0)

        def clock() -> dt.datetime:
            return current

        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            store = StatsStore(path, clock=clock)
            store.mark_break_started()
            store.mark_break_completed(60)
            for day in (13, 14):
                current = dt.datetime(2026, 10, day, 9, 0)
                store.mark_break_started()
                store.mark_break_completed(60)
            current = dt.datetime(2026, 10, 19, 9, 0)
            store.mark_break_started()
            store.mark_break_completed(60)
            snapshot = store.snapshot()
            self.assertEqual(snapshot["break_day_streak"], 1)
            self.assertEqual(snapshot["best_break_day_streak"], 3)
            self.assertIn("streak_3", snapshot["achievement_ids_unlocked"])

            store.reset()
            reset = store.snapshot()

        self.assertEqual(reset["achievement_ids_unlocked"], [])
        self.assertEqual(reset["total_breaks_completed"], 0)


if __name__ == "__main__":
    unittest.main()
