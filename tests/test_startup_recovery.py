from __future__ import annotations

# ruff: noqa: E402 - isolate local app data before importing app modules.

import importlib.machinery
import importlib.util
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.content_loader import load_ui_strings
from breakkeeper.ui import BreakEnforcerApp


class StartupRecoveryTests(unittest.TestCase):
    def entrypoint(self):
        loader = importlib.machinery.SourceFileLoader("startup_recovery_test", str(APP_DIR / "przerywnik.pyw"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_startup_failure_reports_original_error_and_exits_nonzero(self) -> None:
        entry = self.entrypoint()
        error = PermissionError("Cannot preserve local data")
        with mock.patch.object(entry, "_run", side_effect=error), mock.patch.object(entry, "show_startup_error") as notify:
            self.assertEqual(entry.main([]), 1)
        notify.assert_called_once_with(error)

    def test_smoke_failure_does_not_leave_a_blocking_error_dialog(self) -> None:
        entry = self.entrypoint()
        with mock.patch.object(entry, "_run", side_effect=ImportError("Missing dependency")), mock.patch.object(entry, "show_startup_error") as notify:
            self.assertEqual(entry.main(["--smoke-test"]), 1)
        notify.assert_not_called()

    def test_recovery_notice_identifies_both_preserved_files(self) -> None:
        strings = load_ui_strings("pl")
        app = SimpleNamespace(
            config_manager=SimpleNamespace(recovery_path=Path("config.yaml.corrupt.bak")),
            stats=SimpleNamespace(recovery_path=Path("stats.json.corrupt.bak")),
            root=mock.Mock(),
            _text=lambda key: strings[key],
            _show_panel_positioned=mock.Mock(),
            _messagebox=mock.Mock(),
        )
        BreakEnforcerApp._show_data_recovery_notice(app)
        self.assertEqual(app._messagebox.call_args.args[:2], ("showwarning", strings["recovery_title"]))
        message = app._messagebox.call_args.args[2]
        self.assertIn("config.yaml.corrupt.bak", message)
        self.assertIn("stats.json.corrupt.bak", message)
        self.assertIn("od zera", message)
        app._show_panel_positioned.assert_called_once()

    def test_normal_start_does_not_show_recovery_notice(self) -> None:
        app = SimpleNamespace(
            config_manager=SimpleNamespace(recovery_path=None),
            stats=SimpleNamespace(recovery_path=None),
            root=mock.Mock(),
        )
        with mock.patch("tkinter.messagebox.showwarning") as notify:
            BreakEnforcerApp._show_data_recovery_notice(app)
        notify.assert_not_called()
        app.root.deiconify.assert_not_called()

    def test_startup_rechecks_update_state_after_acquiring_app_lock(self) -> None:
        entry = self.entrypoint()
        with (
            mock.patch.object(entry, "ensure_venv"),
            mock.patch("breakkeeper.app_paths.SingleInstanceLock.acquire", return_value=True),
            mock.patch("breakkeeper.app_paths.SingleInstanceLock.release"),
            mock.patch(
                "breakkeeper.maintenance.assert_no_pending_update",
                side_effect=[None, RuntimeError("setup owns update lock")],
            ) as check_update,
            mock.patch("breakkeeper.maintenance.recover_and_initialize") as initialize,
        ):
            self.assertEqual(entry.main(["--smoke-test"]), 1)
        self.assertEqual(check_update.call_count, 2)
        initialize.assert_not_called()
