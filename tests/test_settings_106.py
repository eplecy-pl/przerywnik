"""1.0.6 settings/start acceptance; run GUI tests on the private QA desktop."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
import importlib.util
from unittest import mock

import customtkinter as ctk
from breakkeeper import ui
from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.presets import PRESETS
from breakkeeper.wizard import FirstRunWizard
from test_status_panel import status_app


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class Settings106Tests(unittest.TestCase):
    def test_capture_default_panel_and_first_intro_on_private_desktop(self):
        import ctypes as C
        from ctypes import wintypes as W
        from test_settings_viewport import settle
        user = C.WinDLL("user32", use_last_error=True)
        kernel = C.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentThreadId.restype = W.DWORD
        user.GetThreadDesktop.argtypes = [W.DWORD]
        user.GetThreadDesktop.restype = W.HANDLE
        user.GetUserObjectInformationW.argtypes = [W.HANDLE, C.c_int, C.c_void_p, W.DWORD, C.POINTER(W.DWORD)]
        name, needed = C.create_unicode_buffer(256), W.DWORD()
        self.assertTrue(user.GetUserObjectInformationW(user.GetThreadDesktop(kernel.GetCurrentThreadId()),
                        2, name, C.sizeof(name), C.byref(needed)))
        if not name.value.startswith("PrzerywnikGuiQA_"):
            self.skipTest("Optional HWND capture requires private_gui.py; interactive desktop is excluded")
        app_dir = Path(__file__).resolve().parents[1]
        capture_source = app_dir / ".runtime/wizard-finalc-20261021/native_client_capture.py"
        if not capture_source.is_file():
            self.skipTest("Optional local HWND capture helper is not part of the distributed project")
        spec = importlib.util.spec_from_file_location("settings106_native_capture",
            capture_source)
        native = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(native)
        output = app_dir / ".runtime/gui-refresh-20261112"
        with status_app(prepare_settings=False) as app:
            native.map_without_activation(app.root)
            settle(app.root, .2)
            from breakkeeper import window_placement as placement
            primary = next(m for m in placement.get_work_areas() if m.primary)
            outer = placement.window_rect(placement.root_window_handle(app.root.winfo_id()))
            actual = (app.root.winfo_width(), app.root.winfo_height())
            scale = ctk.ScalingTracker.get_window_scaling(app.root)
            for value, target, available, border in zip(actual, (660, 820),
                    (primary.work.width, primary.work.height), (outer.width - actual[0], outer.height - actual[1])):
                self.assertLessEqual(abs(value - min(target, int((available - border) / scale)) * scale), 1)
            native.capture_client(app.root, output / "settings-default-660x820.png")
            app.tray_icon = SimpleNamespace(visible=True)
            with mock.patch.object(app, "minimize_to_tray"):
                app.start_timer()
                dialog = app._start_intro_dialog
                native.map_without_activation(dialog)
                settle(dialog, .2)
                native.capture_client(dialog, output / "settings106-first-intro.png")
                buttons = [item for item in descendants(dialog) if isinstance(item, ctk.CTkButton)]
                self.assertEqual([item.cget("text") for item in buttons], ["OK"])
                buttons[0].invoke()
            app.tray_icon = None
        print(f"Owned HWND captures: {output / 'settings-default-660x820.png'}; {output / 'settings106-first-intro.png'}")

    def test_legacy_escape_migrates_only_without_explicit_long_in_validation_and_file(self):
        for explicit in (None, 1, 45, 300, 601, 86400):
            data = {"snooze_minutes": 7}
            if explicit is not None:
                data["snooze_long_seconds"] = explicit
            expected = 420 if explicit is None else explicit
            self.assertEqual(validate_config(data)["snooze_long_seconds"], expected)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.yaml"
                path.write_text("snooze_minutes: 7\n" + (f"snooze_long_seconds: {explicit}\n" if explicit is not None else ""), encoding="utf-8")
                manager = ConfigManager(path)
                loaded = manager.load()
                self.assertEqual(loaded["snooze_long_seconds"], expected)
                manager.save(loaded)
                self.assertEqual(manager.load()["snooze_long_seconds"], expected)

    def test_unusual_seconds_survive_minutes_form_preview_save_and_reload(self):
        for seconds in (1, 45, 300, 601, 86400):
            with self.subTest(seconds=seconds), status_app(initial_config={"snooze_long_seconds": seconds}) as app:
                before = app.config_manager.user_file.read_bytes()
                self.assertEqual(app._settings_candidate()["snooze_long_seconds"], seconds)
                app.preview_state_var.set("W trakcie")
                with mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[]):
                    app.trigger_test_break()
                self.assertEqual(app._preview_config["snooze_long_seconds"], seconds)
                app._finish_preview()
                self.assertEqual(app.config_manager.user_file.read_bytes(), before)
                self.assertTrue(app.save_settings())
                saved = app.config_manager.load()
                self.assertEqual(saved["snooze_long_seconds"], seconds)
            with status_app(initial_config=saved) as reloaded:
                self.assertEqual(reloaded._settings_candidate()["snooze_long_seconds"], seconds)

    def test_minutes_accept_comma_and_reject_invalid_without_overwriting_saved_data(self):
        with status_app() as app:
            app.snooze_long_var.set("1,5")
            app.snooze_short_var.set("45")
            self.assertEqual(app._settings_candidate()["snooze_long_seconds"], 90)
            self.assertEqual(app._settings_candidate()["snooze_short_seconds"], 45)
            self.assertTrue(app.save_settings())
            before = app.config_manager.user_file.read_bytes()
            for text in ("", "nan", "inf", "-1", "1441", "zero"):
                app.snooze_long_var.set(text)
                self.assertFalse(app.save_settings())
                self.assertEqual(app.snooze_long_var.get(), text)
                self.assertEqual(app.config_manager.user_file.read_bytes(), before)

    def test_tone_is_hidden_in_settings_and_wizard_and_default_covers_every_local_quote(self):
        with status_app(prepare_settings=False) as app:
            with mock.patch.object(app, "_entry", wraps=app._entry) as entries:
                app._build_settings_tab()
            units = {call.args[1]: call.kwargs.get("unit") for call in entries.call_args_list}
            self.assertEqual(units["Krótkie odroczenie"], "s")
            self.assertEqual(units["Długie odroczenie"], "min")
            self.assertNotIn("Odroczenie klawiszem Esc", units)
            labels = [str(widget.cget("text")) for widget in descendants(app.settings_tabs)
                      if isinstance(widget, (ctk.CTkLabel, ctk.CTkRadioButton))]
            self.assertNotIn("Ton tekstów przerwy", labels)
            self.assertNotIn("Odroczenie klawiszem Esc", labels)
            for key, preset in PRESETS.items():
                app.settings_preset_var.set(preset.label)
                app._edit_settings_preset(preset.label)
                self.assertEqual(app.settings_profile_policy_lbl.cget("text"), preset.description)
            self.assertIn("§ 7", PRESETS["bhp_60_5"].description)
            self.assertEqual(app.config["content"]["tone_mode"], "balanced")
            repo = app.quote_repo
            self.assertEqual({repo._quote_key(item) for item in repo.local_quotes},
                             {repo._quote_key(item) for item in repo.all_quotes("balanced")})
            wizard = FirstRunWizard(app)
            try:
                for child in wizard.container.winfo_children():
                    child.destroy()
                wizard.step_2_background()
                labels = [str(widget.cget("text")) for widget in descendants(wizard.container)
                          if isinstance(widget, (ctk.CTkLabel, ctk.CTkRadioButton))]
                self.assertIn("Przerywnik w tle", labels)
                self.assertNotIn("Statystyki i osiągnięcia", labels)
                self.assertNotIn("Jak ma mówić Przerywnik?", labels)
                self.assertNotIn("Z humorem", labels)
                self.assertNotIn("Spokojnie i rzeczowo", labels)
            finally:
                wizard.grab_release()
                wizard.destroy()

    def test_first_manual_start_starts_once_one_ok_persists_then_hides(self):
        with status_app(initial_config={"appearance": {"panel_after_manual_start": "hide"}}) as app:
            app.tray_icon = SimpleNamespace(visible=True)
            with mock.patch.object(app, "minimize_to_tray") as hide, \
                    mock.patch.object(app.timer_engine, "start_work", wraps=app.timer_engine.start_work) as start:
                app.start_timer()
                dialog = app._start_intro_dialog
                self.assertTrue(app.is_running)
                hide.assert_not_called()
                app.start_timer()
                self.assertIs(app._start_intro_dialog, dialog)
                self.assertEqual(start.call_count, 1)
                buttons = [widget for widget in descendants(dialog) if isinstance(widget, ctk.CTkButton)]
                self.assertEqual([button.cget("text") for button in buttons], ["OK"])
                buttons[0].invoke()
                self.assertTrue(app.config_manager.load()["onboarding"]["manual_start_intro_seen"])
                hide.assert_called_once()
                self.assertIsNone(app._start_intro_dialog)
                app.stop_timer()
                app.start_timer()
                self.assertEqual(start.call_count, 2)
                self.assertEqual(hide.call_count, 2)
                self.assertIsNone(app._start_intro_dialog)
            app.tray_icon = None

    def test_first_manual_start_without_tray_keeps_panel_and_does_not_consume_intro(self):
        with status_app() as app, mock.patch.object(app, "_notify_tray_unavailable") as notify, \
                mock.patch.object(app, "minimize_to_tray") as hide:
            app.start_timer()
            self.assertTrue(app.is_running)
            notify.assert_called_once()
            hide.assert_not_called()
            self.assertFalse(app.config["onboarding"]["manual_start_intro_seen"])
            self.assertIsNone(getattr(app, "_start_intro_dialog", None))

    def test_manual_start_from_autorun_origin_shows_intro_and_starts_timer_once(self):
        with status_app(prepare_settings=False) as app:
            app.started_from_autostart = True
            app.tray_icon = SimpleNamespace(visible=True)
            with mock.patch.object(app, "minimize_to_tray"), \
                    mock.patch.object(app.timer_engine, "start_work", wraps=app.timer_engine.start_work) as start:
                app.start_timer()
                dialog = app._start_intro_dialog
                self.assertTrue(dialog.winfo_exists())
                self.assertTrue(app.is_running)
                self.assertEqual(start.call_count, 1)
                app.start_timer()
                self.assertIs(app._start_intro_dialog, dialog)
                self.assertEqual(start.call_count, 1)
                next(widget for widget in descendants(dialog) if isinstance(widget, ctk.CTkButton)).invoke()
                self.assertTrue(app.config_manager.load()["onboarding"]["manual_start_intro_seen"])
            app.tray_icon = None

    def test_automatic_start_suppresses_intro_without_consuming_first_manual_intro(self):
        with status_app(prepare_settings=False) as app:
            app.started_from_autostart = True
            app.tray_icon = SimpleNamespace(visible=True)
            with mock.patch.object(app, "minimize_to_tray") as hide, \
                    mock.patch.object(app.timer_engine, "start_work", wraps=app.timer_engine.start_work) as start:
                before = app.config_manager.user_file.read_bytes()
                app.start_timer(show_choice_dialog=False)
                app.start_timer(show_choice_dialog=False)
                self.assertEqual(start.call_count, 1)
                self.assertTrue(app.is_running)
                self.assertFalse(app.config["onboarding"]["manual_start_intro_seen"])
                self.assertEqual(app.config_manager.user_file.read_bytes(), before)
                self.assertIsNone(getattr(app, "_start_intro_dialog", None))
                hide.assert_not_called()
                app.stop_timer()
                app.start_timer()
                self.assertEqual(start.call_count, 2)
                dialog = app._start_intro_dialog
                self.assertTrue(dialog.winfo_exists())
                next(widget for widget in descendants(dialog) if isinstance(widget, ctk.CTkButton)).invoke()
                self.assertTrue(app.config_manager.load()["onboarding"]["manual_start_intro_seen"])
            app.tray_icon = None


if __name__ == "__main__":
    unittest.main()
