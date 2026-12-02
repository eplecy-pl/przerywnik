from __future__ import annotations

# ruff: noqa: E402 - isolate local data before importing app modules.
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.app_paths import user_data_dir
from breakkeeper.config import ConfigManager


class LegacyMigrationRecoveryTests(unittest.TestCase):
    def paths(self, root):
        legacy = root / "appdata" / "eplecy" / "WymuszaczPrzerw"
        target = legacy.with_name("Przerywnik")
        install = root / "install"
        legacy.mkdir(parents=True)
        install.mkdir()
        return legacy, target, install

    def test_interrupted_config_copy_stops_startup_and_retries_complete_preferences(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy, target, install = self.paths(root)
            original = b"work_time_minutes: 45\nnetwork:\n  update_checks_enabled: false\n"
            (legacy / "config.yaml").write_bytes(original)

            def interrupted_copy(incoming, outgoing):
                outgoing.write(b"work_time_minutes: 1\n")
                raise OSError("disk full")

            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")):
                with mock.patch("breakkeeper.local_data_recovery.shutil.copyfileobj", interrupted_copy):
                    with self.assertRaisesRegex(OSError, "Oryginały pozostały"):
                        user_data_dir(install)
                self.assertFalse((target / "config.yaml").exists())
                self.assertFalse((target / "migration_from_wymuszacz_przerw.json").exists())
                self.assertEqual((legacy / "config.yaml").read_bytes(), original)
                self.assertEqual(user_data_dir(install), target)
            self.assertEqual((target / "config.yaml").read_bytes(), original)
            config = ConfigManager(target / "config.yaml").load()
            self.assertEqual(config["work_time_minutes"], 45)
            self.assertFalse(config["network"]["update_checks_enabled"])
            marker = json.loads((target / "migration_from_wymuszacz_przerw.json").read_text())
            self.assertEqual(marker["status"], "success")

    def test_interrupted_card_copy_resumes_missing_files_and_preserves_existing_cards(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy, target, install = self.paths(root)
            source_cards = legacy / "share_cards" / "nested"
            source_cards.mkdir(parents=True)
            (source_cards / "first.png").write_bytes(b"OLD FIRST")
            (source_cards / "second.png").write_bytes(b"COMPLETE SECOND")
            target_cards = target / "share_cards" / "nested"
            target_cards.mkdir(parents=True)
            (target_cards / "first.png").write_bytes(b"CURRENT FIRST")
            original_copy = shutil.copyfileobj

            def interrupted_copy(incoming, outgoing):
                if Path(incoming.name).name == "second.png":
                    outgoing.write(incoming.read(4))
                    raise OSError("interrupted card copy")
                return original_copy(incoming, outgoing)

            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")):
                with mock.patch("breakkeeper.local_data_recovery.shutil.copyfileobj", interrupted_copy):
                    with self.assertRaises(OSError):
                        user_data_dir(install)
                self.assertFalse((target_cards / "second.png").exists())
                self.assertFalse((target / "migration_from_wymuszacz_przerw.json").exists())
                user_data_dir(install)
            self.assertEqual((target_cards / "first.png").read_bytes(), b"CURRENT FIRST")
            self.assertEqual((target_cards / "second.png").read_bytes(), b"COMPLETE SECOND")
            self.assertEqual((source_cards / "first.png").read_bytes(), b"OLD FIRST")
            self.assertTrue((target / "migration_from_wymuszacz_przerw.json").is_file())

    def test_failed_marker_publication_does_not_claim_success_and_is_retriable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            legacy, target, install = self.paths(root)
            (legacy / "config.yaml").write_bytes(b"work_time_minutes: 45\n")
            marker = target / "migration_from_wymuszacz_przerw.json"
            publish_method = "rename" if os.name == "nt" else "link"
            real_publish = getattr(os, publish_method)

            def reject_marker(source, destination):
                if Path(destination) == marker:
                    raise PermissionError("marker locked")
                return real_publish(source, destination)

            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")):
                with mock.patch(f"breakkeeper.local_data_recovery.os.{publish_method}", reject_marker):
                    with self.assertRaises(OSError):
                        user_data_dir(install)
                self.assertFalse(marker.exists())
                self.assertEqual((target / "config.yaml").read_bytes(), b"work_time_minutes: 45\n")
                user_data_dir(install)
            self.assertEqual(json.loads(marker.read_text())["status"], "success")


if __name__ == "__main__":
    unittest.main()
