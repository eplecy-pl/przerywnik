from __future__ import annotations

# ruff: noqa: E402 - isolate local data before importing app modules.
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


APP_DIR = Path(__file__).resolve().parents[1]
TEST_RUNTIME_DIR = APP_DIR / ".runtime" / "test_stats_persistence"
os.environ["LOCALAPPDATA"] = str(TEST_RUNTIME_DIR)
TEST_RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(APP_DIR))

from breakkeeper.stats_store import StatsStore


class RetryClock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class StatsPersistenceTests(unittest.TestCase):
    def test_replace_failure_keeps_old_file_and_retry_persists_one_snapshot(self) -> None:
        clock = RetryClock()
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            with mock.patch("breakkeeper.stats_store.time.monotonic", clock):
                store = StatsStore(path)
            old_bytes = path.read_bytes()
            original_replace = os.replace
            replace_attempts = 0

            def fail_first_replace(source: Path, destination: Path) -> None:
                nonlocal replace_attempts
                replace_attempts += 1
                if replace_attempts == 1:
                    raise PermissionError("locked")
                original_replace(source, destination)

            with mock.patch(
                "breakkeeper.stats_store.os.replace",
                side_effect=fail_first_replace,
            ) as replace:
                store.mark_break_started()
                self.assertTrue(store.save_error)
                self.assertFalse(store.retry_pending_save())
                clock.advance(29.9)
                self.assertFalse(store.retry_pending_save())
                self.assertEqual(replace.call_count, 1)
                self.assertEqual(path.read_bytes(), old_bytes)

                clock.advance(0.1)
                self.assertTrue(store.retry_pending_save())
                self.assertEqual(replace.call_count, 2)

            persisted = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(store.snapshot()["total_breaks_started"], 1)
            self.assertEqual(persisted["total_breaks_started"], 1)
            self.assertEqual(store.save_error, "")

    def test_write_failure_is_contained_and_error_logging_does_not_repeat(self) -> None:
        clock = RetryClock()
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            path = Path(tmp) / "stats.json"
            with mock.patch("breakkeeper.stats_store.time.monotonic", clock):
                store = StatsStore(path)

            with mock.patch("builtins.open", side_effect=OSError("disk full")):
                with mock.patch("breakkeeper.stats_store.log_error") as log_error:
                    self.assertIsNone(store.mark_break_started())
                    self.assertTrue(store.save_error)
                    self.assertFalse(store.retry_pending_save())
                    clock.advance(30)
                    self.assertFalse(store.retry_pending_save())
                    self.assertEqual(log_error.call_count, 1)

            self.assertEqual(store.snapshot()["total_breaks_started"], 1)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["total_breaks_started"], 0)

    def test_explicit_retry_can_recover_after_cancelled_shutdown(self) -> None:
        clock = RetryClock()
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_DIR) as tmp:
            with mock.patch("breakkeeper.stats_store.time.monotonic", clock):
                store = StatsStore(Path(tmp) / "stats.json")
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=OSError("disk full")) as replace:
                store.mark_break_started()
                self.assertFalse(store.save(force=True))
                self.assertEqual(replace.call_count, 2)
            # A later explicit close must be able to retry immediately after
            # access is restored, even if the automatic cooldown has not elapsed.
            self.assertTrue(store.save(force=True))
            self.assertEqual(store.save_error, "")


if __name__ == "__main__":
    unittest.main()
