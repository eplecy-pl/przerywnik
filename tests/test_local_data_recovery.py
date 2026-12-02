from __future__ import annotations

# ruff: noqa: E402 - isolate local app data before importing app modules.

import os
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")
sys.path.insert(0, str(APP_DIR))

from breakkeeper.config import ConfigManager
from breakkeeper.stats_store import StatsStore
from breakkeeper.stats_summary import dashboard_summary


class LocalDataRecoveryTests(unittest.TestCase):
    def test_unbounded_integer_stats_preserve_source_and_keep_dashboard_usable(self) -> None:
        for payload in (
            {"total_snoozes": 10**309},
            {"daily": {"2026-10-14": {"seconds": 10**309}}},
            {"total_breaks_started": 2**63},
            {"total_break_minutes": 2**63 - 1},
        ):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "stats.json"
                original = json.dumps(payload).encode("utf-8")
                path.write_bytes(original)
                store = StatsStore(path)
                self.assertIsNotNone(store.recovery_path)
                self.assertEqual(store.recovery_path.read_bytes(), original)
                self.assertIsInstance(dashboard_summary(store.snapshot()), dict)

    def test_corrupt_json_is_preserved_before_defaults_are_saved(self) -> None:
        original = b'{"total_breaks_completed": 19'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            path.write_bytes(original)

            store = StatsStore(path)

            self.assertIsNotNone(store.recovery_path)
            self.assertEqual(store.recovery_path.read_bytes(), original)
            self.assertEqual(store.snapshot()["total_breaks_completed"], 0)
            self.assertIn("kopi", store.recovery_notice.lower())

    def test_non_object_json_is_preserved(self) -> None:
        original = b'[1, 2, 3]'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            path.write_bytes(original)

            store = StatsStore(path)

            self.assertEqual(store.recovery_path.read_bytes(), original)

    def test_overflowing_stats_are_preserved_before_recovery(self) -> None:
        for original in (
            b'{"days_used":1e309}',
            b'{"daily":{"2026-10-14":{"minutes":1e309}}}',
        ):
            with self.subTest(original=original), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "stats.json"
                path.write_bytes(original)

                store = StatsStore(path)

                self.assertEqual(store.recovery_path.read_bytes(), original)
                self.assertEqual(store.snapshot()["total_breaks_completed"], 0)

    def test_nonfinite_config_number_preserves_other_settings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("work_time_minutes: .inf\nbreak_time_minutes: 7\n", encoding="utf-8")

            config = ConfigManager(path).load()

            self.assertIsInstance(config["work_time_minutes"], int)
            self.assertGreater(config["work_time_minutes"], 0)
            self.assertEqual(config["break_time_minutes"], 7)

    def test_invalid_yaml_is_preserved_and_onboarding_stays_incomplete(self) -> None:
        original = b"onboarding: [unterminated\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_bytes(original)
            manager = ConfigManager(path)

            config = manager.load()

            self.assertIsNotNone(manager.recovery_path)
            self.assertEqual(manager.recovery_path.read_bytes(), original)
            self.assertFalse(config["onboarding"]["completed"])
            self.assertIn("kopi", manager.recovery_notice.lower())

    def test_non_object_yaml_is_preserved(self) -> None:
        original = b"- one\n- two\n"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_bytes(original)

            manager = ConfigManager(path)
            config = manager.load()

            self.assertEqual(manager.recovery_path.read_bytes(), original)
            self.assertFalse(config["onboarding"]["completed"])

    def test_existing_recovery_copy_is_never_overwritten(self) -> None:
        original = b"[]"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            path.write_bytes(original)
            existing_copy = path.with_name("stats.corrupt-existing.bak")
            existing_copy.write_bytes(b"previous evidence")

            alternate_copy = path.with_name("stats.corrupt-alternate.bak")
            with mock.patch(
                "breakkeeper.local_data_recovery._recovery_candidates",
                return_value=iter([existing_copy, alternate_copy]),
            ):
                store = StatsStore(path)

            self.assertEqual(existing_copy.read_bytes(), b"previous evidence")
            self.assertEqual(store.recovery_path.read_bytes(), original)

    def test_copy_failure_does_not_overwrite_source(self) -> None:
        original = b"not json"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            path.write_bytes(original)
            with mock.patch("breakkeeper.local_data_recovery.os.open", side_effect=PermissionError("denied")):
                with self.assertRaises(OSError):
                    StatsStore(path)
            self.assertEqual(path.read_bytes(), original)

            config_path = Path(tmp) / "config.yaml"
            config_path.write_bytes(b"invalid: [yaml")
            config_original = config_path.read_bytes()
            with mock.patch("breakkeeper.local_data_recovery.os.open", side_effect=PermissionError("denied")):
                with self.assertRaises(OSError):
                    ConfigManager(config_path).load()
            self.assertEqual(config_path.read_bytes(), config_original)

    def test_source_read_failure_is_not_misclassified_or_overwritten(self) -> None:
        original = b"{\"total_breaks_completed\": 8}"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            path.write_bytes(original)
            original_read_bytes = Path.read_bytes

            def fail_read(candidate: Path) -> bytes:
                if candidate == path:
                    raise PermissionError("denied")
                return original_read_bytes(candidate)

            with mock.patch.object(Path, "read_bytes", fail_read):
                with self.assertRaises(PermissionError):
                    StatsStore(path)
            self.assertEqual(original_read_bytes(path), original)

            config_path = Path(tmp) / "config.yaml"
            config_path.write_bytes(b"work_time_minutes: 25\n")
            config_original = config_path.read_bytes()

            def fail_config_read(candidate: Path) -> bytes:
                if candidate == config_path:
                    raise PermissionError("denied")
                return original_read_bytes(candidate)

            with mock.patch.object(Path, "read_bytes", fail_config_read):
                with self.assertRaises(PermissionError):
                    ConfigManager(config_path).load()
            self.assertEqual(original_read_bytes(config_path), config_original)

    def test_valid_roundtrip_and_legacy_onboarding_migration_remain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stats_path = Path(tmp) / "stats.json"
            stats = StatsStore(stats_path)
            stats.mark_break_started()
            stats.mark_break_completed(120)
            self.assertEqual(StatsStore(stats_path).snapshot()["total_breaks_completed"], 1)

            config_path = Path(tmp) / "config.yaml"
            config_path.write_text("work_time_minutes: 25\n", encoding="utf-8")
            config = ConfigManager(config_path).load()
            self.assertTrue(config["onboarding"]["completed"])
            self.assertIsNone(ConfigManager(config_path).recovery_path)


if __name__ == "__main__":
    unittest.main()
