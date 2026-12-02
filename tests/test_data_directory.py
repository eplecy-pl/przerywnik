from __future__ import annotations

# ruff: noqa: E402 - isolate local data before importing app modules.
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
TEST_TEMP_ROOT = APP_DIR / ".runtime" / "tests" / "data-directory"
TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.app_paths import resolve_profile_paths, user_data_dir


class DataDirectoryTests(unittest.TestCase):
    def test_portable_directory_failure_never_opens_standard_profile(self):
        # TEST_TEMP_OK: isolated fixture created only under the ignored app runtime.
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            root = Path(tmp)
            portable = root / "portable"
            portable.mkdir()
            (portable / "portable.flag").touch()
            standard = root / "appdata" / "eplecy" / "Przerywnik"
            standard.mkdir(parents=True)
            (standard / "config.yaml").write_text("existing profile", encoding="utf-8")
            original_mkdir = Path.mkdir

            def guarded_mkdir(path, *args, **kwargs):
                if path == portable / "data":
                    raise PermissionError("read-only portable directory")
                return original_mkdir(path, *args, **kwargs)

            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")), mock.patch.object(
                Path, "mkdir", guarded_mkdir
            ):
                with self.assertRaisesRegex(OSError, "portable") as failure:
                    user_data_dir(portable)
            self.assertIn(str(portable / "data"), str(failure.exception))
            self.assertIsInstance(failure.exception.__cause__, PermissionError)
            self.assertEqual((standard / "config.yaml").read_text(encoding="utf-8"), "existing profile")

    def test_standard_directory_failure_does_not_switch_to_temporary_storage(self):
        # TEST_TEMP_OK: isolated fixture created only under the ignored app runtime.
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            intended = root / "appdata" / "eplecy" / "Przerywnik"
            original_mkdir = Path.mkdir
            mkdir_calls = []

            def guarded_mkdir(path, *args, **kwargs):
                mkdir_calls.append(path)
                if path == intended:
                    raise PermissionError("profile directory unavailable")
                return original_mkdir(path, *args, **kwargs)

            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")), mock.patch.object(
                Path, "mkdir", guarded_mkdir
            ):
                with self.assertRaisesRegex(OSError, "folderu danych") as failure:
                    user_data_dir(install)
            self.assertIn(str(intended), str(failure.exception))
            self.assertEqual(mkdir_calls, [intended])

    def test_portable_data_file_cannot_redirect_to_standard_profile(self):
        # TEST_TEMP_OK: isolated fixture created only under the ignored app runtime.
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            root = Path(tmp)
            portable = root / "portable"
            portable.mkdir()
            (portable / "data").write_bytes(b"preserve conflicting file")
            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")):
                with self.assertRaisesRegex(OSError, "portable"):
                    user_data_dir(portable)
            self.assertEqual((portable / "data").read_bytes(), b"preserve conflicting file")
            self.assertFalse((root / "appdata").exists())

    def test_profile_resolution_is_pure_and_does_not_migrate_legacy_data(self):
        # TEST_TEMP_OK: isolated fixture created only under the ignored app runtime.
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            root = Path(tmp)
            install = root / "install"
            install.mkdir()
            legacy = root / "appdata" / "eplecy" / "WymuszaczPrzerw"
            legacy.mkdir(parents=True)
            (legacy / "config.yaml").write_text("work_time_minutes: 45\n", encoding="utf-8")
            target = root / "appdata" / "eplecy" / "Przerywnik"
            with mock.patch.dict(os.environ, LOCALAPPDATA=str(root / "appdata")):
                paths = resolve_profile_paths(install)
            self.assertEqual(paths.data_dir, target)
            self.assertFalse(target.exists())
            self.assertTrue((legacy / "config.yaml").is_file())


if __name__ == "__main__":
    unittest.main()
