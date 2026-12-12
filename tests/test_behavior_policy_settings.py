from __future__ import annotations

import tempfile
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest import mock

import customtkinter as ctk

from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.protected_apps import AppIdentity, WindowApp
from breakkeeper.presets import PRESET_LABELS, PRESETS, effective_behavior
from breakkeeper.stats_store import StatsStore
from breakkeeper.ui import BreakEnforcerApp


class BehaviorPolicySettingsTests(unittest.TestCase):
    """The real settings form keeps explicit preferences for every rhythm."""

    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.manager = ConfigManager(self.directory / "config.yaml")
        config = validate_config({"onboarding": {"completed": True}, "behavior": {
            "auto_close_break_screen": True, "afk_enabled": True, "afk_credit_enabled": True,
            "presentation_mode_enabled": True, "flow_detection_enabled": True,
        }})
        self.manager.save(config)
        stats = StatsStore(self.directory / "stats.json", read_only=True)
        self.stack.enter_context(mock.patch("breakkeeper.ui.ConfigManager", return_value=self.manager))
        self.stack.enter_context(mock.patch("breakkeeper.ui.StatsStore", return_value=stats))
        self.stack.enter_context(mock.patch("breakkeeper.ui.USER_DATA_DIR", self.directory))
        self.app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                                    enable_runtime_callbacks=False, read_only_profile=True)
        self.app.root.withdraw()
        self.stack.callback(self.close_window)
        # Only the test-owned configuration may be saved; no runtime services are started.
        self.app._read_only_profile = False
        # These tests exercise all policy controls, not asynchronous tab entry.
        self.app._build_settings_tab()

    def close_window(self):
        self.app._closing = True
        self.app._cancel_view_warmup()
        for job in self.app.root.tk.call("after", "info"):
            self.app.root.tk.call("after", "cancel", job)
        self.app.root.destroy()

    def select_profile(self, key):
        label = PRESET_LABELS[key]
        self.app.settings_preset_var.set(label)
        self.app._edit_settings_preset(label)
        self.app.root.update_idletasks()

    def assert_bhp_information(self, *, saved):
        hints = self.app._behavior_preference_hints
        self.assertEqual(set(hints), {
            "auto_close_break_screen", "afk_enabled", "afk_credit_enabled",
            "presentation_mode_enabled", "flow_detection_enabled",
        })
        candidate = self.app._settings_candidate()
        effective = effective_behavior(candidate)
        for key, (label, variable, normal_help) in hints.items():
            with self.subTest(option=key):
                self.assertEqual(effective[key], saved)
                self.assertEqual(variable.get(), saved)
                self.assertEqual(candidate["behavior"][key], saved)
                self.assertEqual(label.cget("text"), normal_help)
                self.assertNotIn("ta opcja jest wyłączona", label.cget("text"))

    def test_unsaved_bhp_choice_updates_all_visible_policy_hints_without_writes(self):
        before = self.manager.user_file.read_bytes()
        original = deepcopy(self.app.config)
        self.select_profile("bhp_60_5")
        self.assert_bhp_information(saved=True)
        self.assertEqual(PRESETS["bhp_60_5"].description, self.app.settings_profile_policy_lbl.cget("text"))
        self.assertEqual(self.app.config, original)
        self.assertEqual(self.manager.user_file.read_bytes(), before)
        self.assertTrue(self.app.settings_dirty())

    def test_save_and_profile_switch_keep_preferences_effective(self):
        self.select_profile("bhp_60_5")
        self.assertTrue(self.app.save_settings())
        self.assert_bhp_information(saved=True)
        stored = self.manager.load()
        self.assertEqual(stored["presets"]["active"], "bhp_60_5")
        self.assertTrue(all(stored["behavior"][key] for key in self.app._behavior_preference_hints))
        self.assertTrue(all(effective_behavior(stored)[key] for key in self.app._behavior_preference_hints))
        self.assertFalse(self.app.settings_dirty())
        self.select_profile("pomodoro")
        for label, _variable, normal_help in self.app._behavior_preference_hints.values():
            self.assertEqual(label.cget("text"), normal_help)
            self.assertNotIn("BHP 60/5:", label.cget("text"))
        self.assertTrue(all(effective_behavior(self.app._settings_candidate())[key]
                            for key in self.app._behavior_preference_hints))
        self.assertTrue(self.app.save_settings())
        self.assertEqual(self.manager.load()["presets"]["active"], "pomodoro")

    def test_preference_edits_in_bhp_are_preserved_for_other_profiles(self):
        self.select_profile("bhp_60_5")
        for _label, variable, _help in self.app._behavior_preference_hints.values():
            variable.set(False)
        self.assert_bhp_information(saved=False)
        self.assertTrue(self.app.save_settings())
        self.select_profile("domyslny")
        self.assertFalse(any(effective_behavior(self.app._settings_candidate())[key]
                             for key in self.app._behavior_preference_hints))

    def test_custom_times_and_incomplete_edits_do_not_claim_bhp_policy(self):
        self.select_profile("bhp_60_5")
        self.app.work_time_var.set("61")
        self.app.profile_name_var.set("Mój rytm 61/5")
        candidate = self.app._settings_candidate()
        active = candidate["presets"]["active"]
        self.assertTrue(active.startswith("user_"))
        self.assertEqual(next(profile["name"] for profile in candidate["presets"]["user_profiles"]
                              if profile["id"] == active), "Mój rytm 61/5")
        for label, _variable, normal_help in self.app._behavior_preference_hints.values():
            self.assertEqual(label.cget("text"), normal_help)
        self.app.work_time_var.set("")
        for label, _variable, _help in self.app._behavior_preference_hints.values():
            self.assertIn("Uzupełnij poprawne czasy", label.cget("text"))
        self.app.work_time_var.set("60")
        self.app.profile_name_var.set("")
        self.assert_bhp_information(saved=True)

    def test_system_return_and_protected_apps_save_through_real_settings(self):
        original = self.manager.load()["behavior"]
        self.assertTrue(original["system_break_credit_enabled"])
        self.assertEqual(original["system_return_mode"], "adaptive")
        self.assertTrue(original["protected_apps_enabled"])
        self.app.system_break_credit_var.set(False)
        self.app.system_return_mode_var.set("Zachowaj pozostały czas")
        with mock.patch("breakkeeper.ui.protected_apps.open_windows", return_value=[
            WindowApp(AppIdentity(r"C:\Games\example.exe"), "example.exe"),
        ]), mock.patch.object(self.app, "_center_owned_dialog") as center, mock.patch(
            "breakkeeper.ui.filedialog.askopenfilename", return_value=r"C:\Tools\player.exe",
        ):
            self.app._edit_protected_apps()
            dialog = center.call_args.args[0]
            pending = [dialog]
            buttons = {}
            while pending:
                widget = pending.pop()
                pending.extend(widget.winfo_children())
                if isinstance(widget, ctk.CTkCheckBox) and widget.cget("text") == "Zoom":
                    widget.toggle()
                elif isinstance(widget, ctk.CTkComboBox):
                    widget.set("1. example.exe")
                elif isinstance(widget, ctk.CTkButton):
                    buttons[widget.cget("text")] = widget
            for label in ("Dodaj", "Wskaż EXE", "Zastosuj"):
                buttons[label].invoke()
        self.assertTrue(self.app.save_settings())
        self.select_profile("bhp_60_5")
        self.assertTrue(self.app.save_settings())
        stored = self.manager.load()["behavior"]
        self.assertFalse(stored["system_break_credit_enabled"])
        self.assertEqual(stored["system_return_mode"], "continue")
        self.assertEqual(stored["protected_apps_disabled"], ["zoom"])
        self.assertEqual(stored["protected_apps_custom"], [
            {"exe_path": r"C:\Games\example.exe"},
            {"exe_path": r"C:\Tools\player.exe"},
        ])

    def test_protected_apps_adds_process_name_on_demand_and_allows_toggle(self):
        with mock.patch("breakkeeper.ui.protected_apps.open_windows", return_value=[]), \
                mock.patch("breakkeeper.ui.protected_apps.list_running_processes", return_value=["Acme.exe"]) as list_processes, \
                mock.patch.object(self.app, "_center_owned_dialog") as center:
            self.app._edit_protected_apps()
            dialog = center.call_args.args[0]

            def widgets():
                pending, found = [dialog], []
                while pending:
                    widget = pending.pop()
                    found.append(widget)
                    pending.extend(widget.winfo_children())
                return found

            controls = {widget.cget("text"): widget for widget in widgets()
                        if isinstance(widget, ctk.CTkButton)}
            entry = next(widget for widget in widgets() if isinstance(widget, ctk.CTkEntry))
            entry.insert(0, "Manual.exe")
            controls["Dodaj .exe"].invoke()
            controls = {widget.cget("text"): widget for widget in widgets()
                        if isinstance(widget, ctk.CTkButton)}
            controls["Odśwież procesy"].invoke()
            picker = next(widget for widget in widgets() if isinstance(widget, ctk.CTkComboBox))
            picker.set("Acme.exe")
            controls = {widget.cget("text"): widget for widget in widgets()
                        if isinstance(widget, ctk.CTkButton)}
            controls["Dodaj proces"].invoke()
            manual_label = next(widget for widget in widgets()
                                if isinstance(widget, ctk.CTkLabel) and widget.cget("text") == "manual.exe")
            manual_row = manual_label.master
            manual_toggle = next(widget for widget in manual_row.winfo_children()
                                 if isinstance(widget, ctk.CTkButton) and widget.cget("text") == "Wyłącz")
            manual_toggle.invoke()
            buttons = {widget.cget("text"): widget for widget in widgets()
                       if isinstance(widget, ctk.CTkButton)}
            buttons["Zastosuj"].invoke()
        list_processes.assert_called_once_with()
        self.assertTrue(self.app.save_settings())
        stored = self.manager.load()["behavior"]["protected_apps_custom"]
        self.assertEqual(stored, [
            {"exe_name": "manual.exe", "enabled": False},
            {"exe_name": "acme.exe"},
        ])

    def test_cancel_and_preview_preserve_saved_policy_and_form_preferences(self):
        before = self.manager.user_file.read_bytes()
        original = deepcopy(self.app.config)
        self.select_profile("bhp_60_5")
        with mock.patch.object(self.app, "_ask_settings_changes", return_value="stay"):
            self.assertFalse(self.app._resolve_settings_before_exit())
        for mode in ("W trakcie", "Po ukończeniu"):
            self.app.preview_state_var.set(mode)
            with mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[]):
                self.app.trigger_test_break()
            self.assertEqual(self.app._preview_config["presets"]["active"], "bhp_60_5")
            self.assertTrue(effective_behavior(self.app._preview_config)["auto_close_break_screen"])
            self.app._finish_preview()
            self.assert_bhp_information(saved=True)
        self.assertEqual(self.app.config, original)
        self.assertEqual(self.manager.user_file.read_bytes(), before)
        self.assertTrue(self.app.settings_dirty())


if __name__ == "__main__":
    unittest.main()
