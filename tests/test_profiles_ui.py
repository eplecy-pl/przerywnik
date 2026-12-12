from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk
from breakkeeper.accessibility import contrast_ratio
from breakkeeper.config import DEFAULT_CONFIG, ConfigManager, validate_config
from breakkeeper.presets import PRESETS, PRESET_LABELS, apply_preset, effective_behavior
from breakkeeper.telemetry import PRESETS as TELEMETRY_PRESETS
from breakkeeper.timer_engine import TimerState
from breakkeeper.win_utils import IdleSeconds
from breakkeeper.ui import BreakEnforcerApp, app_theme_mode
from breakkeeper.ui_palette import COLORS, display_text, install_theme
from breakkeeper.wizard import FirstRunWizard
import test_onboarding_persistence as onboarding_tests
import test_ui_resilience as resilience_tests


class ProfilePolicyTests(unittest.TestCase):
    def test_catalog_roundtrip_and_custom_times_win(self):
        for key, preset in PRESETS.items():
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                config = deepcopy(DEFAULT_CONFIG)
                apply_preset(config, key)
                manager = ConfigManager(Path(tmp) / "config.yaml")
                manager.save(config)
                restored = manager.load()
                self.assertEqual(restored["presets"]["active"], key)
                self.assertEqual(restored["break_time_seconds"], preset.break_seconds)
                self.assertIn(preset.telemetry, TELEMETRY_PRESETS)
                runtime = BreakEnforcerApp.__new__(BreakEnforcerApp)
                runtime.config = restored
                self.assertEqual(runtime._telemetry_dimensions()["preset"], preset.telemetry)
                restored["work_time_minutes"] += 1
                clean = validate_config(restored)
                self.assertEqual(clean["presets"]["active"], "custom")
                self.assertEqual(clean["work_time_minutes"], restored["work_time_minutes"])
        self.assertEqual(validate_config({})["work_time_minutes"], 30)

    def test_bhp_wizard_persists_to_restart_and_pending_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, wizard, path = onboarding_tests.OnboardingPersistenceTests().fixture(Path(tmp))
            wizard.selected_preset_var = SimpleNamespace(get=lambda: "bhp_60_5")
            self.assertTrue(wizard._persist_pending_state(step=2, apply_preset=True))
            restored = ConfigManager(path).load()
            self.assertEqual(restored["presets"]["active"], "bhp_60_5")
            self.assertEqual(restored["onboarding"]["current_step"], 2)
            self.assertEqual((restored["work_time_minutes"], restored["break_time_seconds"]), (60, 300))

    def test_bhp_does_not_overwrite_other_profile_preferences(self):
        config = deepcopy(DEFAULT_CONFIG)
        preferences = deepcopy(config["behavior"])
        apply_preset(config, "bhp_60_5")
        self.assertEqual(effective_behavior(config), preferences)
        self.assertEqual(config["behavior"], preferences)
        apply_preset(config, "pomodoro")
        self.assertEqual(effective_behavior(config), preferences)

    def test_hour_is_not_postponed_by_input_fullscreen_or_idle_and_break_waits_for_return(self):
        for idle in (0, 7200):
            with self.subTest(idle=idle), tempfile.TemporaryDirectory() as tmp:
                app, now = resilience_tests.UiResilienceTests().runtime(Path(tmp) / "stats.json")
                apply_preset(app.config, "bhp_60_5")
                app.config["behavior"].update(afk_enabled=False, afk_credit_enabled=False,
                                             presentation_mode_enabled=False, flow_detection_enabled=False,
                                             auto_close_break_screen=False)
                app.timer_engine.start_work(3600)
                app.work_time_left = 3600
                now[0] += 3600
                with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=idle), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=True), mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[]):
                    app._tick()
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
                self.assertEqual(app.break_time_left, 300)
                now[0] += 299
                app._tick()
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
                now[0] += 1
                app._tick()
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_READY)
                self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 1)
                app.return_to_work()
                self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                self.assertEqual(app.work_time_left, 3600)

    def test_bhp_honors_enabled_afk_fullscreen_and_flow_at_runtime(self):
        for scenario in ("afk", "fullscreen", "flow"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                app, now = resilience_tests.UiResilienceTests().runtime(Path(tmp) / "stats.json")
                apply_preset(app.config, "bhp_60_5")
                app.config["behavior"].update(afk_enabled=True, afk_credit_enabled=True,
                                             presentation_mode_enabled=True, flow_detection_enabled=True)
                app.timer_engine.start_work(3600)
                app.work_time_left = 3600
                if scenario == "flow":
                    for elapsed in (3597, 1, 1):
                        now[0] += elapsed
                        with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=IdleSeconds(0, round(now[0] * 1000))), mock.patch(
                            "breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False
                        ):
                            app._tick()
                    now[0] += 1
                else:
                    now[0] += 3600
                idle = 600 if scenario == "afk" else IdleSeconds(0, round(now[0] * 1000))
                with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=idle), mock.patch(
                    "breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=scenario == "fullscreen"
                ):
                    app._tick()
                self.assertFalse(app.is_break)
                self.assertEqual(app.stats.snapshot()["total_breaks_started"], 0)
                if scenario == "afk":
                    self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
                    with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                        app._tick()
                    self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                    self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)
                    self.assertEqual(app.work_time_left, 3600)
                elif scenario == "fullscreen":
                    self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
                    with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0), mock.patch(
                        "breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False
                    ):
                        app._tick()
                    self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                    self.assertEqual(app.work_time_left, 30)
                else:
                    self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                    self.assertEqual(app.timer_engine.flow_accumulated_seconds,
                                     app.config["behavior"]["flow_postpone_seconds"])
                    self.assertEqual(app.work_time_left, app.config["behavior"]["flow_postpone_seconds"])

    def test_fullscreen_then_afk_return_credits_once_and_preserves_explicit_off(self):
        for fullscreen_on_return in (False, True):
            for mode in ("credit", "short", "credit_off", "afk_off"):
                with self.subTest(fullscreen=fullscreen_on_return, mode=mode), tempfile.TemporaryDirectory() as tmp:
                    app, now = resilience_tests.UiResilienceTests().runtime(Path(tmp) / "stats.json")
                    apply_preset(app.config, "bhp_60_5")
                    app.config["behavior"].update(afk_enabled=mode != "afk_off", afk_credit_enabled=mode != "credit_off",
                                                 afk_threshold_minutes=1, presentation_mode_enabled=True, flow_detection_enabled=True)
                    app.timer_engine.start_work(3600)
                    app.work_time_left = 3600
                    now[0] += 3600
                    with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=True):
                        app._tick()
                    self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
                    away = 298 if mode == "short" else 600
                    now[0] += away
                    with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=away), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=True):
                        app._tick()
                        start = app._afk_start_time
                        now[0] += 1
                        app._tick()
                        self.assertEqual(app._afk_start_time, start)
                    with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=fullscreen_on_return):
                        app._tick()
                        self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], int(mode == "credit"))
                        if mode == "credit":
                            self.assertEqual(app.work_time_left, 3600)
                            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                            self.assertFalse(app._is_waiting_fullscreen_exit)
                        else:
                            self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED if fullscreen_on_return else TimerState.WORKING)
                            self.assertEqual(app.work_time_left, 0 if fullscreen_on_return else 30)
                        app._tick()
                        self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], int(mode == "credit"))
                        self.assertEqual(app.stats.snapshot()["total_breaks_started"], 0)

    def test_natural_break_clears_both_snooze_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, now = resilience_tests.UiResilienceTests().runtime(Path(tmp) / "stats.json")
            app.config["behavior"].update(afk_enabled=True, afk_credit_enabled=True)
            app.timer_engine.start_work(300)
            app._status_snoozed = app._fixed_snooze = True
            now[0] += 600
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=600):
                app._tick()
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                app._tick()
                self.assertFalse(app._status_snoozed)
                self.assertFalse(app._fixed_snooze)
                self.assertEqual(app.work_time_left, 1800)
                app._tick()
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)

    def test_settings_profile_choice_waits_for_save_and_menu_failure_preserves_config(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = deepcopy(DEFAULT_CONFIG)
        before = deepcopy(app.config)
        for key, value in {"work_time": "30", "break_time": "2", "notif": "1200, 600, 300, 120, 30",
                           "settings_preset": PRESET_LABELS["domyslny"], "profile_name": "", "profile_save_new": False}.items():
            variable = SimpleNamespace(value=value)
            variable.get = lambda variable=variable: variable.value
            variable.set = mock.Mock(side_effect=lambda value, variable=variable: setattr(variable, "value", value))
            setattr(app, f"{key}_var", variable)
        app.preset_menu_var = mock.Mock()
        app._settings_changed = mock.Mock()
        app._settings_feedback = mock.Mock()
        app._edit_settings_preset(PRESET_LABELS["bhp_60_5"])
        app.work_time_var.set.assert_called_with("60")
        app.break_time_var.set.assert_called_with("5")
        self.assertEqual(app.config, before)
        app.config_manager = mock.Mock()
        app.config_manager.save.side_effect = PermissionError("locked")
        app.status_lbl = mock.Mock()
        app.change_preset_from_menu(PRESET_LABELS["bhp_60_5"])
        self.assertEqual(app.config, before)

    def test_palette_normal_text_and_controls_and_remote_punctuation(self):
        for index in (0, 1):
            for surface in ("background", "surface"):
                for text in ("text", "muted", "accent_text", "error", "warning"):
                    self.assertGreaterEqual(contrast_ratio(COLORS[text][index], COLORS[surface][index]), 4.5, (text, surface, index))
                self.assertGreaterEqual(contrast_ratio(COLORS["border"][index], COLORS[surface][index]), 3)
                for role in ("action", "action_hover", "secondary"):
                    self.assertGreaterEqual(contrast_ratio(COLORS[role][index], COLORS[surface][index]), 3)
                    self.assertGreaterEqual(contrast_ratio(COLORS["action_text"][index], COLORS[role][index]), 4.5)
            self.assertGreaterEqual(contrast_ratio(COLORS["action_text"][index], COLORS["action"][index]), 4.5)
        self.assertEqual(display_text("A\u2013B\u2014C → D"), "A-B-C → D")
        self.assertEqual(app_theme_mode("system"), "System")


class WizardGeometryTests(unittest.TestCase):
    def test_real_hidden_tk_footer_and_wrapping_at_emulated_scalings(self):
        # Actual Tk widget geometry, emulated scaling; this is not physical-DPI acceptance.
        install_theme()
        root = ctk.CTk()
        root.withdraw()
        app = SimpleNamespace(root=root, config=validate_config({}), telemetry_enabled_var=ctk.BooleanVar(value=False), change_telemetry_choice=lambda: None, show_telemetry_preview=lambda: None)
        try:
            with mock.patch.object(FirstRunWizard, "grab_set"):
                wizard = FirstRunWizard(app)
                wizard.attributes("-alpha", 0)
                wizard.geometry("420x320+20000+20000")
                root.update()
                for mode in ("Light", "Dark", "System"):
                    ctk.set_appearance_mode(mode)
                    for scale in (1, 1.25, 1.5, 2):
                        ctk.set_widget_scaling(scale)
                        ctk.set_window_scaling(scale)
                        for size in ("420x320", f"{int(1326 / scale)}x{int(688 / scale)}"):
                            wizard.geometry(size + "+20000+20000")
                            for step in range(1, wizard._last_step + 1):
                                wizard.step = step
                                wizard.show_step()
                                root.update()
                                root.update_idletasks()
                                with self.subTest(mode=mode, scale=scale, size=size, step=step):
                                    self.assertLessEqual(wizard.footer.winfo_y() + wizard.footer.winfo_height(), wizard.winfo_height())
                                    self.assertGreater(wizard.next_button.winfo_width(), 100)
                                    self.assertLessEqual(wizard.next_button.winfo_x() + wizard.next_button.winfo_width(), wizard.footer.winfo_width())
                                    self.assertGreater(wizard.container.winfo_height(), 0)
                                    def check_wrap(parent):
                                        for widget in parent.winfo_children():
                                            if isinstance(widget, ctk.CTkLabel):
                                                self.assertLessEqual(widget.cget("wraplength") * scale, parent.winfo_width() + 1)
                                            elif isinstance(widget, ctk.CTkFrame):
                                                check_wrap(widget)
                                    check_wrap(wizard.container)
                                    if step == 2:
                                        radios = []
                                        def collect_tones(parent):
                                            for widget in parent.winfo_children():
                                                if isinstance(widget, ctk.CTkRadioButton):
                                                    radios.append(widget)
                                                elif isinstance(widget, ctk.CTkFrame):
                                                    collect_tones(widget)
                                        collect_tones(wizard.container)
                                        expected = {}  # Tone selection is deliberately hidden in 1.0.6.
                                        captions = {}
                                        for radio in radios:
                                            # The title is now a separately wrapping label
                                            # in the same choice row, not clipped radio text.
                                            caption = next(w for w in radio.master.winfo_children()
                                                           if isinstance(w, ctk.CTkLabel) and w.grid_info().get("row") == 0)
                                            captions[radio.cget("value")] = caption.cget("text")
                                            self.assertTrue(caption.winfo_ismapped())
                                            self.assertGreaterEqual(caption._label.winfo_width() + 1, caption._label.winfo_reqwidth())
                                            radio.invoke()
                                            self.assertEqual(wizard.tone_mode_var.get(), radio.cget("value"))
                                        self.assertEqual(captions, expected)
                wizard.destroy()
        finally:
            ctk.set_widget_scaling(1)
            ctk.set_window_scaling(1)
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()

    def test_main_tabs_real_tk_geometry_in_small_work_area(self):
        # Keep the emulated display for the entire app lifetime: scale changes
        # refit native limits from these metrics, not from a manually reduced minimum.
        self.enterContext(mock.patch.object(ctk.CTk, "winfo_screenwidth", return_value=1366))
        self.enterContext(mock.patch.object(ctk.CTk, "winfo_screenheight", return_value=768))
        config = validate_config({"onboarding": {"completed": True}})
        with mock.patch("breakkeeper.ui.ConfigManager.load", return_value=config):
            app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                                    enable_runtime_callbacks=False, read_only_profile=True)
        app._finish_view_build("Ustawienia")
        app._finish_view_build("Statystyki")
        app.root.attributes("-alpha", 0)
        try:
            for mode in ("Light", "Dark", "System"):
                ctk.set_appearance_mode(mode)
                for scale in (1, 1.25, 1.5, 2):
                    ctk.set_widget_scaling(scale)
                    ctk.set_window_scaling(scale)
                    app.root.minsize(620, 344)
                    app.root.geometry("620x344+20000+20000")
                    for tab in ("Status", "Statystyki", "Ustawienia"):
                        app._select_tab_immediately(app.tabview, tab)
                        app.root.update()
                        with self.subTest(mode=mode, scale=scale, tab=tab):
                            self.assertLessEqual(app.root.winfo_width(), 1366)
                            self.assertLessEqual(app.root.winfo_height(), 768)
                            if tab == "Ustawienia":
                                bottom = app.save_settings_btn.winfo_rooty() + app.save_settings_btn.winfo_height() - app.root.winfo_rooty()
                                self.assertLessEqual(bottom, app.root.winfo_height())
                                canvas = app.save_settings_btn._canvas
                                self.assertTrue(app.root.tk.getboolean(app.root.tk.call(canvas.cget("takefocus"), canvas._w)))
        finally:
            ctk.set_widget_scaling(1)
            ctk.set_window_scaling(1)
            for job in app.root.tk.call("after", "info"):
                app.root.tk.call("after", "cancel", job)
            app.root.destroy()
