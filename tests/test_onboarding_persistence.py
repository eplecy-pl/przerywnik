from __future__ import annotations

# ruff: noqa: E402 - isolate runtime data before app imports.
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
TEST_TEMP_ROOT = APP_DIR / ".runtime" / "tests" / "onboarding-persistence-temp"
TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.autorun import AutorunResult
from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.wizard import FirstRunWizard


class OnboardingPersistenceTests(unittest.TestCase):
    def fixture(self, root):
        manager = ConfigManager(root / "config.yaml")
        config = validate_config({"onboarding": {"completed": False}})
        manager.save(config)
        app = SimpleNamespace(
            config=config, config_manager=manager, autorun_manager=mock.Mock(),
            start_timer=mock.Mock(), start_background_services_if_allowed=mock.Mock(),
            _update_time_displays=mock.Mock(), is_break=False,
        )
        app.autorun_manager.enable.return_value = AutorunResult(True, "Enabled")
        app.autorun_manager.disable.return_value = AutorunResult(True, "Disabled")
        wizard = SimpleNamespace(app=app, step=1, destroy=mock.Mock(), show_step=mock.Mock())
        for name, value in {
            "selected_preset": "pomodoro", "tone_mode": "humorous",
            "points_enabled": False, "update_checks": False,
            "autorun": True, "start_timer_on_launch": True, "theme": "light",
        }.items():
            setattr(wizard, name + "_var", SimpleNamespace(get=lambda value=value: value))
        wizard._persist_pending_state = MethodType(FirstRunWizard._persist_pending_state, wizard)
        return app, wizard, manager.user_file

    def test_custom_17_and_1_are_saved_with_selected_theme(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, wizard, path = self.fixture(Path(tmp))
            wizard.selected_preset_var = SimpleNamespace(get=lambda: "custom")
            wizard.custom_work_minutes_var = SimpleNamespace(get=lambda: "17")
            wizard.custom_break_minutes_var = SimpleNamespace(get=lambda: "1")
            wizard.theme_var = SimpleNamespace(get=lambda: "dark")
            self.assertTrue(wizard._persist_pending_state(step=2, apply_preset=True))
            saved = app.config_manager._read_yaml(path)
            self.assertEqual(saved["work_time_minutes"], 17)
            self.assertEqual(saved["break_time_seconds"], 60)
            self.assertEqual(saved["appearance"]["app_theme"], "dark")
            self.assertTrue(saved["appearance"]["break_follows_theme"])

    def test_finish_first_save_failure_preserves_state_and_retries_without_prior_effects(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, wizard, path = self.fixture(Path(tmp))
            before, before_bytes = deepcopy(app.config), path.read_bytes()
            with mock.patch("breakkeeper.config.os.replace", side_effect=PermissionError("locked")), mock.patch("breakkeeper.wizard.messagebox.showerror") as error:
                FirstRunWizard.finish(wizard)
            self.assertEqual(app.config, before)
            self.assertEqual(path.read_bytes(), before_bytes)
            app.autorun_manager.enable.assert_not_called()
            app.autorun_manager.disable.assert_not_called()
            app.start_timer.assert_not_called()
            app.start_background_services_if_allowed.assert_not_called()
            wizard.destroy.assert_not_called()
            error.assert_called_once()
            self.assertEqual(wizard.tone_mode_var.get(), "humorous")

            def check_save_precedes_autorun(*args, **kwargs):
                saved = app.config_manager._read_yaml(path)
                self.assertTrue(saved["onboarding"]["completed"])
                self.assertFalse(saved["network"]["update_checks_enabled"])
                return AutorunResult(True, "Enabled")

            app.autorun_manager.enable.side_effect = check_save_precedes_autorun
            with mock.patch("sys.frozen", False, create=True), mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"):
                FirstRunWizard.finish(wizard)
            self.assertTrue(app.config["onboarding"]["completed"])
            self.assertTrue(app.config_manager._read_yaml(path)["autorun"]["enabled"])
            app.autorun_manager.enable.assert_called_once()
            app.start_timer.assert_called_once_with(show_choice_dialog=False)
            app.start_background_services_if_allowed.assert_called_once()
            wizard.destroy.assert_called_once()

    def test_pending_navigation_and_close_failure_keep_step_and_form_for_retry(self):
        for action, initial_step, expected_step in (("next_step", 1, 2), ("prev_step", 3, 2), ("close_wizard", 2, 2)):
            with self.subTest(action=action), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, wizard, path = self.fixture(Path(tmp))
                wizard.step = initial_step
                before, before_bytes = deepcopy(app.config), path.read_bytes()
                with mock.patch("breakkeeper.config.os.replace", side_effect=PermissionError("locked")), mock.patch("breakkeeper.wizard.messagebox.showerror") as error:
                    getattr(FirstRunWizard, action)(wizard)
                self.assertEqual(wizard.step, initial_step)
                self.assertEqual(app.config, before)
                self.assertEqual(path.read_bytes(), before_bytes)
                wizard.show_step.assert_not_called()
                wizard.destroy.assert_not_called()
                error.assert_called_once()
                getattr(FirstRunWizard, action)(wizard)
                self.assertEqual(wizard.step, expected_step)
                saved = app.config_manager._read_yaml(path)
                self.assertEqual(saved["onboarding"]["current_step"], expected_step)
                self.assertEqual(saved["onboarding"]["pending_preset"], "pomodoro")
                self.assertFalse(saved["onboarding"]["completed"])
                if action == "next_step":
                    self.assertEqual(saved["work_time_minutes"], 25)
                if action == "close_wizard":
                    wizard.destroy.assert_called_once()
                else:
                    wizard.show_step.assert_called_once()
                app.autorun_manager.enable.assert_not_called()
                app.start_timer.assert_not_called()

    def test_status_save_failure_reports_actual_autorun_without_faking_rollback(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, wizard, path = self.fixture(Path(tmp))
                app.config["autorun"]["enabled"] = not enabled
                app.config_manager.save(app.config)
                wizard.autorun_var = SimpleNamespace(get=lambda: enabled)
                real_replace = os.replace
                calls = 0

                def fail_second_replace(*args):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        raise PermissionError("locked status")
                    return real_replace(*args)

                with mock.patch("sys.frozen", False, create=True), mock.patch("breakkeeper.config.os.replace", side_effect=fail_second_replace), mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"), mock.patch("breakkeeper.wizard.messagebox.showwarning") as warning:
                    FirstRunWizard.finish(wizard)
                saved = app.config_manager._read_yaml(path)
                self.assertTrue(saved["onboarding"]["completed"])
                self.assertEqual(saved["autorun"]["enabled"], not enabled)
                self.assertEqual(app.config["autorun"]["enabled"], enabled)
                changed = app.autorun_manager.enable if enabled else app.autorun_manager.disable
                unchanged = app.autorun_manager.disable if enabled else app.autorun_manager.enable
                changed.assert_called_once()
                unchanged.assert_not_called()
                app.start_timer.assert_called_once()
                wizard.destroy.assert_called_once()
                warning.assert_called_once()
                self.assertIn("włączony" if enabled else "wyłączony", warning.call_args.args[1])
                self.assertIn("nie udało się zapisać", warning.call_args.args[1])

    def test_failed_autorun_operations_preserve_previous_status_and_report_failure(self):
        for enable in (True, False):
            with self.subTest(enable=enable), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, wizard, path = self.fixture(Path(tmp))
                app.config["autorun"]["enabled"] = True
                app.config_manager.save(app.config)
                wizard.autorun_var = SimpleNamespace(get=lambda: enable)
                operation = app.autorun_manager.enable if enable else app.autorun_manager.disable
                operation.return_value = AutorunResult(False, "Registry operation denied")
                with mock.patch("sys.frozen", False, create=True), mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"), mock.patch("breakkeeper.wizard.messagebox.showwarning") as warning, mock.patch.object(app.config_manager, "save", wraps=app.config_manager.save) as save:
                    FirstRunWizard.finish(wizard)
                self.assertTrue(app.config["autorun"]["enabled"])
                self.assertTrue(app.config_manager._read_yaml(path)["autorun"]["enabled"])
                self.assertTrue(app.config["onboarding"]["completed"])
                warning.assert_called_once_with("Autostart", "Registry operation denied")
                save.assert_called_once()
                operation.assert_called_once()
                wizard.destroy.assert_called_once()
