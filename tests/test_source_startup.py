from __future__ import annotations

import importlib.machinery
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


APP_DIR = Path(__file__).resolve().parents[1]


def load_entrypoint():
    loader = importlib.machinery.SourceFileLoader("source_startup_test", str(APP_DIR / "przerywnik.pyw"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class SourceStartupTests(unittest.TestCase):
    def test_prepared_active_venv_needs_no_legacy_directory_or_installer(self):
        entry = load_entrypoint()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "requirements.txt").write_text("Pillow==12.3.0\n")
            with patch.object(entry, "__file__", str(root / "przerywnik.pyw")), patch.object(
                entry.sys, "prefix", str(root / ".runtime" / "venv-py3148")
            ), patch.object(entry.sys, "base_prefix", "different-base"), patch.object(
                entry.subprocess, "check_call"
            ) as install, patch.object(entry.subprocess, "run") as child:
                entry.ensure_venv()
            install.assert_not_called()
            child.assert_not_called()
            self.assertFalse((root / ".venv").exists())

    def test_global_source_start_relaunches_only_prepared_project_runtime(self):
        entry = load_entrypoint()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            interpreter = root / ".runtime" / "venv-py3148" / "Scripts" / "pythonw.exe"
            interpreter.parent.mkdir(parents=True)
            interpreter.touch()
            with patch.object(entry, "__file__", str(root / "przerywnik.pyw")), patch.object(
                entry.sys, "prefix", "global"
            ), patch.object(entry.sys, "base_prefix", "global"), patch.object(
                entry.subprocess, "check_call"
            ) as install, patch.object(entry.subprocess, "run") as child:
                child.return_value.returncode = 7
                with self.assertRaises(SystemExit) as stopped:
                    entry.ensure_venv()
            self.assertEqual(stopped.exception.code, 7)
            self.assertEqual(child.call_args.args[0][0], str(interpreter))
            install.assert_not_called()

    def test_missing_project_runtime_fails_without_installing_or_creating_environment(self):
        entry = load_entrypoint()
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(entry, "__file__", str(Path(tmp) / "przerywnik.pyw")), patch.object(
                entry.sys, "prefix", "global"
            ), patch.object(entry.sys, "base_prefix", "global"), patch.object(
                entry.subprocess, "check_call"
            ) as install, patch.object(entry.subprocess, "run") as child:
                with self.assertRaisesRegex(RuntimeError, "README"):
                    entry.ensure_venv()
            install.assert_not_called()
            child.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
