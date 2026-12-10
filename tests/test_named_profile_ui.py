"""Named profiles share one persisted model across both real Tk surfaces."""
from copy import deepcopy
import unittest
from unittest import mock
from test_status_panel import status_app
from test_settings_viewport import settle
from breakkeeper.config import ConfigManager
from breakkeeper.presets import PRESET_LABELS, preset_options, resolve_profile, save_user_profile, apply_preset
from breakkeeper.timer_engine import TimerEngine, TimerState


class NamedProfileUITests(unittest.TestCase):
    def create(self, app, name="Test 🧘", work="45", pause="5"):
        app.change_preset_from_menu(PRESET_LABELS["custom"])
        app.custom_name_var.set(name)
        app.custom_work_var.set(work)
        app.custom_break_var.set(pause)
        self.assertTrue(app._save_custom_rhythm())
        return app.config["presets"]["active"]

    def test_status_settings_rename_times_restart_same_identity(self):
        with status_app() as app:
            key = self.create(app)
            label = preset_options(app.config)[key]
            self.assertEqual(label, "Test 🧘 (45 min / 5 min)")
            self.assertEqual(app.settings_preset_var.get(), label)
            app.profile_name_var.set("Nauka po polsku 📚")
            app.work_time_var.set("50")
            app.break_time_var.set("3")
            app.notif_var.set("120, 30")
            self.assertTrue(app.save_settings())
            self.assertEqual(app.config["presets"]["active"], key)
            self.assertEqual(app.preset_menu_var.get(), "Nauka po polsku 📚 (50 min / 3 min)")
            loaded = ConfigManager(app.config_manager.user_file).load()
            self.assertEqual(loaded["presets"]["active"], key)
            self.assertEqual(resolve_profile(loaded, key)["notifications_seconds_before"], [120, 30])
        with status_app(initial_config=loaded) as app:
            self.assertEqual(app.preset_menu_var.get(), "Nauka po polsku 📚 (50 min / 3 min)")
            self.assertEqual(app.settings_preset_var.get(), app.preset_menu_var.get())
            self.assertEqual(len(app.config["presets"]["user_profiles"]), 1)

    def test_duplicate_create_cancel_and_explicit_update(self):
        with status_app() as app:
            key = self.create(app)
            app.change_preset_from_menu(PRESET_LABELS["custom"])
            app.custom_name_var.set("  Test 🧘  ")
            app.custom_work_var.set("55")
            before = deepcopy(app.config)
            with mock.patch.object(app, "_messagebox", return_value=False):
                self.assertFalse(app._save_custom_rhythm())
            self.assertEqual(app.config, before)
            with mock.patch.object(app, "_messagebox", return_value=True):
                self.assertTrue(app._save_custom_rhythm())
            self.assertEqual(app.config["presets"]["active"], key)
            self.assertEqual(len(app.config["presets"]["user_profiles"]), 1)
            self.assertEqual(app.config["work_time_minutes"], 55)

    def test_five_limit_edit_delete_and_reuse(self):
        with status_app() as app:
            for index in range(5):
                key = self.create(app, f"Rytm {index}")
            app._open_custom_rhythm()
            app.custom_name_var.set("Szósty")
            before = deepcopy(app.config)
            self.assertFalse(app._save_custom_rhythm(as_new=True))
            self.assertEqual(app.config, before)
            app.custom_name_var.set("Piąty zmieniony")
            self.assertTrue(app._save_custom_rhythm())
            self.assertEqual(app.config["presets"]["active"], key)
            self.assertEqual(len(app.config["presets"]["user_profiles"]), 5)
            with mock.patch.object(app, "_messagebox", return_value=True):
                self.assertTrue(app._delete_settings_profile())
            self.assertEqual(app.config["presets"]["active"], "domyslny")
            self.create(app, "Szósty")
            self.assertEqual(len(app.config["presets"]["user_profiles"]), 5)

    def test_settings_new_copy_delete_cancel_and_builtin_protection(self):
        with status_app() as app:
            key = self.create(app)
            app.profile_save_new_var.set(True)
            app.profile_name_var.set("Kopia")
            self.assertTrue(app.save_settings())
            copy_key = app.config["presets"]["active"]
            self.assertNotEqual(key, copy_key)
            before = deepcopy(app.config)
            with mock.patch.object(app, "_messagebox", return_value=False):
                self.assertFalse(app._delete_settings_profile())
            self.assertEqual(app.config, before)
            app._edit_settings_preset(PRESET_LABELS["szkolny"])
            app.settings_preset_var.set(PRESET_LABELS["szkolny"])
            self.assertEqual(app.delete_profile_btn.cget("state"), "disabled")
            self.assertTrue(app.save_settings())
            self.assertEqual(app.config["presets"]["active"], "szkolny")
            self.assertEqual(len(app.config["presets"]["user_profiles"]), 2)

    def test_unnamed_onboarding_custom_saves_settings_and_survives_reload(self):
        rhythm = {"work_time_minutes": 17, "break_time_minutes": 1,
                  "break_time_seconds": 60, "notifications_mode": "auto"}
        initial = {"work_time_minutes": 17, "break_time_minutes": 1,
                   "break_time_seconds": 60,
                   "presets": {"active": "custom", "custom": rhythm,
                               "named_profiles_version": 1}}
        with status_app(initial_config=initial) as app:
            self.assertEqual(app.profile_name_var.get(), "")
            app.protected_apps_draft_var.set(
                '{"protected_apps_disabled": [], "protected_apps_custom": [{"exe_name": "conhost.exe"}]}'
            )
            self.assertTrue(app.save_settings())
            self.assertEqual(app.config["presets"]["active"], "custom")
            self.assertEqual(app.config["presets"]["user_profiles"], [])
            saved = ConfigManager(app.config_manager.user_file).load()
        with status_app(initial_config=saved) as app:
            self.assertEqual(app.config["presets"]["active"], "custom")
            self.assertEqual(app.work_time_var.get(), "17")
            self.assertEqual(app.break_time_var.get(), "1")
            self.assertEqual(app.config["presets"]["user_profiles"], [])
            app.work_time_var.set("18")
            app.break_time_var.set("2")
            self.assertTrue(app.save_settings())
            reloaded = ConfigManager(app.config_manager.user_file).load()
            self.assertEqual(reloaded["presets"]["active"], "custom")
            self.assertEqual(reloaded["work_time_minutes"], 18)
            self.assertEqual(reloaded["break_time_minutes"], 2)
            self.assertEqual(reloaded["presets"]["user_profiles"], [])

    def test_status_preserves_other_settings_draft_and_name_conflict_stay(self):
        with status_app() as app:
            key = self.create(app)
            app.sound_var.set(True)
            app._open_custom_rhythm()
            app.custom_name_var.set("Zmieniony")
            with mock.patch.object(app, "_ask_settings_changes", side_effect=AssertionError("unrelated draft")):
                self.assertTrue(app._save_custom_rhythm())
            self.assertTrue(app.sound_var.get())
            self.assertFalse(app.config["sound_enabled"])
            self.assertTrue(app.settings_dirty())
            app.profile_name_var.set("Szkic")
            app._open_custom_rhythm()
            app.custom_work_var.set("60")
            with mock.patch.object(app, "_ask_settings_changes", return_value="stay"):
                self.assertFalse(app._save_custom_rhythm())
            self.assertEqual(app.profile_name_var.get(), "Szkic")
            self.assertEqual(app.config["work_time_minutes"], 45)
            self.assertEqual(app.config["presets"]["active"], key)

    def test_delete_active_keeps_pause_elapsed_and_fixed_snooze(self):
        for fixed in (False, True):
            with self.subTest(fixed=fixed), status_app() as app:
                self.create(app)
                clock = [100.0]
                app.timer_engine = TimerEngine(lambda: clock[0])
                app.start_timer(show_choice_dialog=False)
                clock[0] += 300
                if fixed:
                    app.timer_engine.start_work(30)
                    app._status_snoozed = app._fixed_snooze = True
                else:
                    app.pause_work()
                with mock.patch.object(app, "_messagebox", return_value=True):
                    self.assertTrue(app._delete_settings_profile())
                self.assertEqual(app.timer_engine.remaining_seconds(), 30 if fixed else 1500)
                self.assertEqual(app.timer_engine.state, TimerState.WORKING if fixed else TimerState.MANUAL_PAUSED)

    def test_manual_off_and_seconds_survive_unrelated_settings_save(self):
        seed = {"presets": {"custom": {"work_time_minutes": 45, "break_time_minutes": 1,
                 "break_time_seconds": 20, "notifications_mode": "manual", "notifications_seconds_before": []}, "active": "custom"},
                 "work_time_minutes": 45, "break_time_seconds": 20, "break_time_minutes": 1, "notifications_seconds_before": []}
        with status_app(initial_config=seed) as app:
            key = app.config["presets"]["active"]
            self.assertIn("20 sek", app.preset_menu_var.get())
            app.sound_var.set(True)
            self.assertTrue(app.save_settings())
            self.assertEqual(app.config["break_time_seconds"], 20)
            self.assertEqual(app.config["notifications_seconds_before"], [])
            self.assertEqual(app.config["presets"]["active"], key)

    def test_no_alert_catchup_replay_or_break_length_coupling(self):
        with status_app() as app:
            self.create(app, work="45", pause="3")
            app.work_time_left = 601
            app._reset_notification_tracking()
            with mock.patch.object(app, "show_notification") as notify:
                app._show_crossed_notification(601, 599)
                notify.assert_called_once_with(600)
                app.work_time_left = 599
                app._reset_notification_tracking(preserve_fired=True)
                app._show_crossed_notification(601, 599)
                notify.assert_called_once()
                app._show_crossed_notification(599, 25)
                self.assertEqual(notify.call_args.args, (30,))
                app._show_crossed_notification(25, 0)
                self.assertEqual(notify.call_count, 2)
            self.assertIn(1800, app.config["notifications_seconds_before"])

    def test_default_status_fits_without_editor_and_invalid_name_preserves_draft(self):
        with status_app(screen=(1920, 1080)) as app:
            settle(app.root)
            app._fit_status_scrollbar()
            self.assertFalse(app.status_scroll._scrollbar.winfo_manager())
            app.change_preset_from_menu(PRESET_LABELS["custom"])
            app.custom_name_var.set("bad\nname")
            before = deepcopy(app.config)
            self.assertFalse(app._save_custom_rhythm())
            self.assertEqual(app.config, before)
            self.assertTrue(app.custom_rhythm_frame.winfo_manager())

    def test_copy_changed_times_keeps_original_and_confirmed_settings_overwrite_works(self):
        with status_app() as app:
            original = self.create(app, "Pierwszy")
            app.profile_save_new_var.set(True)
            app.profile_name_var.set("Drugi")
            app.work_time_var.set("60")
            app.break_time_var.set("7")
            self.assertTrue(app.save_settings())
            second = app.config["presets"]["active"]
            self.assertEqual(resolve_profile(app.config, original)["work_time_minutes"], 45)
            self.assertEqual(resolve_profile(app.config, original)["break_time_seconds"], 300)
            app.profile_name_var.set("Pierwszy")
            app.work_time_var.set("70")
            with mock.patch.object(app, "_messagebox", return_value=True):
                self.assertTrue(app.save_settings())
            self.assertEqual(app.config["presets"]["active"], original)
            self.assertEqual(resolve_profile(app.config, original)["work_time_minutes"], 70)
            self.assertEqual(resolve_profile(app.config, second)["work_time_minutes"], 60)

    def test_status_new_from_twenty_second_and_settings_controls_are_rejected(self):
        with status_app() as app:
            app.change_preset_from_menu(PRESET_LABELS["20-20-20"])
            key = self.create(app, "Oczy", "20", "1")
            self.assertEqual(resolve_profile(app.config, key)["break_time_seconds"], 20)
            before = deepcopy(app.config)
            app.profile_name_var.set("\nOczy")
            self.assertFalse(app.save_settings())
            self.assertEqual(app.config, before)

    def test_reset_after_off_saves_builtin_and_eye_work_edit_preserves_seconds(self):
        with status_app() as app:
            self.create(app)
            app.notif_var.set("")
            self.assertTrue(app.save_settings())
            app.reset_time_settings()
            self.assertTrue(app.save_settings())
            self.assertEqual(app.config["presets"]["active"], "domyslny")
            self.assertEqual(app.delete_profile_btn.cget("state"), "disabled")
            app._edit_settings_preset(PRESET_LABELS["20-20-20"])
            app.work_time_var.set("25")
            app.profile_name_var.set("Moje oczy")
            self.assertTrue(app.save_settings())
            self.assertEqual(app.config["break_time_seconds"], 20)
