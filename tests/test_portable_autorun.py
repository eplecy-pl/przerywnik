from __future__ import annotations

# ruff: noqa: E402 - isolate app data before app imports.

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
TEST_TEMP_ROOT = APP_DIR / ".runtime" / "tests" / "portable-autorun-temp"
TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.autorun import AutorunResult, EXISTING_INSTALLATION_MESSAGE, copy_executable_for_autorun
from breakkeeper.config import validate_config
from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.wizard import FirstRunWizard


class PortableAutorunTests(unittest.TestCase):
    def fixture(self, root: Path, *, portable: bool, marker: str = "both"):
        folder = root / "Downloads" / "Przerywnik"
        folder.mkdir(parents=True)
        exe = folder / "Przerywnik.exe"
        exe.write_bytes(b"TEST PORTABLE EXE")
        if portable and marker in {"flag", "both"}:
            (folder / "portable.flag").write_bytes(b"portable")
        if portable and marker in {"data", "both"}:
            data = folder / "data"
            data.mkdir()
            (data / "stats.json").write_bytes(b'{"total_breaks_completed":42}')
            (data / "config.yaml").write_bytes(b"onboarding: {completed: true}\n")
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({})
        app.config_manager = mock.Mock()
        app.autorun_manager = mock.Mock()
        app.autorun_manager.enable.return_value = AutorunResult(True, "Enabled")
        app.root = mock.Mock()
        app.status_lbl = mock.Mock()
        for method in ("_refresh_autorun_status", "_apply_points_visibility", "_refresh_stats_labels", "_update_time_displays", "start_background_services_if_allowed", "start_timer", "_ensure_main_gui", "_show_main_after_onboarding"):
            setattr(app, method, mock.Mock())
        app.is_break = False
        local = root / "LOCALAPPDATA"
        local.mkdir()
        return app, exe, local

    def wizard(self, app):
        return SimpleNamespace(
            app=app,
            autorun_var=SimpleNamespace(get=lambda: True),
            start_timer_on_launch_var=SimpleNamespace(get=lambda: True),
            theme_var=SimpleNamespace(get=lambda: "system"),
            tone_mode_var=SimpleNamespace(get=lambda: "humorous"),
            points_enabled_var=SimpleNamespace(get=lambda: False),
            update_checks_var=SimpleNamespace(get=lambda: False),
            destroy=mock.Mock(),
        )

    def test_portable_onboarding_autostart_keeps_executable_and_profile_in_place(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, exe, local = self.fixture(Path(tmp), portable=True)
            before = {str(p.relative_to(exe.parent)): p.read_bytes() for p in exe.parent.rglob("*") if p.is_file()}
            with mock.patch("sys.executable", str(exe)), mock.patch("sys.frozen", True, create=True), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"), mock.patch("breakkeeper.wizard.messagebox.showwarning"):
                FirstRunWizard.finish(self.wizard(app))
            app.autorun_manager.enable.assert_called_once_with(executable=exe)
            self.assertFalse((local / "Programs" / "Przerywnik").exists())
            after = {str(p.relative_to(exe.parent)): p.read_bytes() for p in exe.parent.rglob("*") if p.is_file()}
            self.assertEqual(after, before)
            self.assertTrue(app.config["onboarding"]["completed"])
            self.assertFalse(app.config["network"]["update_checks_enabled"])
            self.assertEqual(app.config["content"]["tone_mode"], "humorous")

    def test_portable_settings_autostart_never_opens_copy_dialog(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, exe, local = self.fixture(Path(tmp), portable=True)
            with mock.patch("sys.executable", str(exe)), mock.patch("sys.frozen", True, create=True), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), mock.patch("breakkeeper.ui.ctk.CTkToplevel") as dialog, mock.patch("breakkeeper.ui.ctk.CTkLabel"), mock.patch("breakkeeper.ui.ctk.CTkFrame"), mock.patch("breakkeeper.ui.ctk.CTkButton"), mock.patch("tkinter.messagebox.showerror"):
                app.enable_autorun()
            dialog.assert_not_called()
            app.autorun_manager.enable.assert_called_once_with(executable=exe)
            self.assertFalse((local / "Programs" / "Przerywnik").exists())
            self.assertEqual((exe.parent / "data" / "stats.json").read_bytes(), b'{"total_breaks_completed":42}')
            self.assertEqual((exe.parent / "portable.flag").read_bytes(), b"portable")

    def test_nonportable_onboarding_still_stabilizes_downloaded_executable(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, exe, local = self.fixture(Path(tmp), portable=False)
            with mock.patch("sys.executable", str(exe)), mock.patch("sys.frozen", True, create=True), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"), mock.patch("breakkeeper.wizard.messagebox.showwarning"):
                FirstRunWizard.finish(self.wizard(app))
            target = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
            self.assertEqual(target.read_bytes(), exe.read_bytes())
            app.autorun_manager.enable.assert_called_once_with(executable=target)

    def test_each_portable_marker_prevents_copying_in_both_entry_points(self):
        for marker in ("flag", "data"):
            for wizard in (True, False):
                with self.subTest(marker=marker, wizard=wizard), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                    app, exe, local = self.fixture(Path(tmp), portable=True, marker=marker)
                    before = {str(p.relative_to(exe.parent)): p.read_bytes() for p in exe.parent.rglob("*") if p.is_file()}
                    with mock.patch("sys.executable", str(exe)), mock.patch("sys.frozen", True, create=True), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"), mock.patch("breakkeeper.ui.ctk.CTkToplevel") as dialog, mock.patch("tkinter.messagebox.showwarning"):
                        if wizard:
                            FirstRunWizard.finish(self.wizard(app))
                        else:
                            app.enable_autorun()
                    dialog.assert_not_called()
                    app.autorun_manager.enable.assert_called_once_with(executable=exe)
                    self.assertFalse((local / "Programs" / "Przerywnik").exists())
                    after = {str(p.relative_to(exe.parent)): p.read_bytes() for p in exe.parent.rglob("*") if p.is_file()}
                    self.assertEqual(after, before)

    def run_autorun_path(self, app, exe, local, *, wizard, race=False):
        buttons = []
        target = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
        publish_method = "rename" if os.name == "nt" else "link"
        real_publish = getattr(os, publish_method)

        def racing_publish(source, destination):
            if race and Path(destination) == target:
                target.write_bytes(b"EXISTING INSTALLATION")
            return real_publish(source, destination)

        def button(*args, **kwargs):
            buttons.append(kwargs)
            return mock.Mock()

        with ExitStack() as stack:
            stack.enter_context(mock.patch("sys.executable", str(exe)))
            stack.enter_context(mock.patch("sys.frozen", True, create=True))
            stack.enter_context(mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}))
            warning = stack.enter_context(mock.patch("tkinter.messagebox.showwarning"))
            stack.enter_context(mock.patch("tkinter.messagebox.showerror"))
            stack.enter_context(mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"))
            for widget in ("CTkToplevel", "CTkLabel", "CTkFrame"):
                stack.enter_context(mock.patch(f"breakkeeper.ui.ctk.{widget}"))
            stack.enter_context(mock.patch("breakkeeper.ui.ctk.CTkButton", side_effect=button))
            stack.enter_context(mock.patch(f"breakkeeper.local_data_recovery.os.{publish_method}", racing_publish))
            if wizard:
                FirstRunWizard.finish(self.wizard(app))
            else:
                app.enable_autorun()
                next(b["command"] for b in buttons if b["text"] == "Tak, zapisz i dodaj")()
        return warning

    def test_existing_installation_is_preserved_and_never_registered(self):
        for wizard in (True, False):
            with self.subTest(wizard=wizard), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, exe, local = self.fixture(Path(tmp), portable=False)
                target = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
                target.parent.mkdir(parents=True)
                target.write_bytes(b"EXISTING INSTALLATION")
                warning = self.run_autorun_path(app, exe, local, wizard=wizard)
                self.assertEqual(target.read_bytes(), b"EXISTING INSTALLATION")
                app.autorun_manager.enable.assert_not_called()
                warning.assert_called_once_with("Autostart", EXISTING_INSTALLATION_MESSAGE, **({"parent": app.root} if not wizard else {}))
                self.assertFalse(app.config["autorun"]["enabled"])

    def test_installation_created_during_copy_is_preserved_and_never_registered(self):
        for wizard in (True, False):
            with self.subTest(wizard=wizard), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, exe, local = self.fixture(Path(tmp), portable=False)
                warning = self.run_autorun_path(app, exe, local, wizard=wizard, race=True)
                target = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
                self.assertEqual(target.read_bytes(), b"EXISTING INSTALLATION")
                app.autorun_manager.enable.assert_not_called()
                warning.assert_called_once_with("Autostart", EXISTING_INSTALLATION_MESSAGE, **({"parent": app.root} if not wizard else {}))

    def test_nonportable_settings_still_copies_only_after_accepting_dialog(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, exe, local = self.fixture(Path(tmp), portable=False)
            buttons = []

            def button(*args, **kwargs):
                buttons.append(kwargs)
                return mock.Mock()

            with mock.patch("sys.executable", str(exe)), mock.patch("sys.frozen", True, create=True), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), mock.patch("breakkeeper.ui.ctk.CTkToplevel"), mock.patch("breakkeeper.ui.ctk.CTkLabel"), mock.patch("breakkeeper.ui.ctk.CTkFrame"), mock.patch("breakkeeper.ui.ctk.CTkButton", side_effect=button):
                app.enable_autorun()
                app.autorun_manager.enable.assert_not_called()
                self.assertFalse((local / "Programs" / "Przerywnik").exists())
                next(b["command"] for b in buttons if b["text"] == "Tak, zapisz i dodaj")()
            target = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
            self.assertEqual(target.read_bytes(), exe.read_bytes())
            app.autorun_manager.enable.assert_called_once_with(executable=target)

    def test_interrupted_copy_leaves_no_executable_and_can_be_retried(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            root = Path(tmp)
            source = root / "source.exe"
            source.write_bytes(b"COMPLETE EXECUTABLE")
            target = root / "stable" / "Przerywnik.exe"

            def interrupted_copy(incoming, outgoing):
                outgoing.write(incoming.read(4))
                raise OSError("disk full")

            with mock.patch("breakkeeper.local_data_recovery.shutil.copyfileobj", interrupted_copy):
                with self.assertRaisesRegex(OSError, "disk full"):
                    copy_executable_for_autorun(source, target)
            self.assertFalse(target.exists())
            self.assertEqual(source.read_bytes(), b"COMPLETE EXECUTABLE")
            copy_executable_for_autorun(source, target)
            self.assertEqual(target.read_bytes(), source.read_bytes())

    def test_failed_flush_does_not_publish_executable(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            root = Path(tmp)
            source = root / "source.exe"
            source.write_bytes(b"COMPLETE EXECUTABLE")
            target = root / "stable" / "Przerywnik.exe"
            with mock.patch("breakkeeper.local_data_recovery.os.fsync", side_effect=OSError("flush failed")):
                with self.assertRaisesRegex(OSError, "flush failed"):
                    copy_executable_for_autorun(source, target)
            self.assertFalse(target.exists())
            copy_executable_for_autorun(source, target)
            self.assertEqual(target.read_bytes(), source.read_bytes())


if __name__ == "__main__":
    unittest.main()
