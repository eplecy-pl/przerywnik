"""Focused Status rhythm editing on isolated real Tk profiles."""
from copy import deepcopy
import unittest
from unittest import mock
from test_status_panel import status_app
from test_settings_viewport import settle
from breakkeeper.presets import PRESET_LABELS, resolve_profile
from breakkeeper.timer_engine import TimerEngine, TimerState


class StatusCustomRhythmTests(unittest.TestCase):
    def clocked_work(self, app):
        clock = [100.0]
        app.timer_engine = TimerEngine(lambda: clock[0])
        app.start_timer(show_choice_dialog=False)
        clock[0] += 300
        app.work_time_left = app.timer_engine.remaining_seconds()
        return clock

    def edit(self, app, work="45", pause="3"):
        app.change_preset_from_menu(PRESET_LABELS["custom"])
        app.custom_work_var.set(work)
        app.custom_break_var.set(pause)

    def test_selection_edit_cancel_and_invalid_input_never_change_running_timer(self):
        with status_app(prepare_settings=False) as app:
            self.clocked_work(app)
            before = deepcopy(app.config)
            snapshot = app.timer_engine.snapshot()
            self.edit(app, "not minutes", "3")
            self.assertEqual(app.config, before)
            self.assertEqual(app.timer_engine.snapshot(), snapshot)
            self.assertFalse(app._save_custom_rhythm())
            self.assertEqual(app.config, before)
            self.assertEqual(app.timer_engine.snapshot(), snapshot)
            self.assertTrue(app.custom_rhythm_frame.winfo_manager())
            app._cancel_custom_rhythm()
            self.assertFalse(app.custom_rhythm_frame.winfo_manager())
            self.assertEqual(app.preset_menu_var.get(), PRESET_LABELS["domyslny"])
            self.assertEqual(app.timer_engine.snapshot(), snapshot)

    def test_valid_status_save_preserves_elapsed_work_and_syncs_settings(self):
        with status_app() as app:
            self.clocked_work(app)
            self.edit(app)
            self.assertTrue(app._save_custom_rhythm())
            self.assertEqual(app.timer_engine.remaining_seconds(), 2400)
            self.assertEqual(app.config["work_time_minutes"], 45)
            self.assertEqual(app.config["break_time_seconds"], 180)
            self.assertEqual(app.config["notifications_seconds_before"], [1800, 1200, 600, 300, 120, 30])
            self.assertEqual(app.work_time_var.get(), "45")
            self.assertEqual(app.break_time_var.get(), "3")
            self.assertFalse(app.settings_dirty())
            self.assertTrue(app.custom_edit_btn.winfo_manager())
            app._open_custom_rhythm()
            self.assertEqual(app.custom_work_var.get(), "45")
            self.assertEqual(app.custom_break_var.get(), "3")

    def test_status_save_preserves_manual_pause_and_fixed_snooze(self):
        for paused in (True, False):
            with self.subTest(paused=paused), status_app(prepare_settings=False) as app:
                self.clocked_work(app)
                if paused:
                    app.pause_work()
                    expected = 2400
                else:
                    app.timer_engine.start_work(30)
                    app._status_snoozed = app._fixed_snooze = True
                    expected = 30
                self.edit(app)
                self.assertTrue(app._save_custom_rhythm())
                self.assertEqual(app.timer_engine.remaining_seconds(), expected)
                self.assertEqual(app.timer_engine.state, TimerState.MANUAL_PAUSED if paused else TimerState.WORKING)
                if not paused:
                    self.assertTrue(app._status_snoozed)
                    self.assertTrue(app._fixed_snooze)

    def test_unrelated_settings_draft_is_not_saved_or_discarded(self):
        with status_app() as app:
            app.sound_var.set(True)
            app._settings_changed()
            self.edit(app)
            with mock.patch.object(app, "_ask_settings_changes") as ask:
                self.assertTrue(app._save_custom_rhythm())
                ask.assert_not_called()
            self.assertTrue(app.sound_var.get())
            self.assertFalse(app.config["sound_enabled"])
            self.assertTrue(app.settings_dirty())
            self.assertEqual(app.work_time_var.get(), "45")

    def test_conflicting_settings_time_draft_can_stay_without_loss(self):
        with status_app() as app:
            app.work_time_var.set("50")
            self.edit(app)
            before = deepcopy(app.config)
            with mock.patch.object(app, "_ask_settings_changes", return_value="stay"):
                self.assertFalse(app._save_custom_rhythm())
            self.assertEqual(app.config, before)
            self.assertEqual(app.work_time_var.get(), "50")
            self.assertEqual(app.custom_work_var.get(), "45")
            self.assertTrue(app.custom_rhythm_frame.winfo_manager())

    def test_failed_persist_retains_editor_and_previous_timer(self):
        with status_app(prepare_settings=False) as app:
            self.clocked_work(app)
            self.edit(app)
            before = deepcopy(app.config)
            snapshot = app.timer_engine.snapshot()
            with mock.patch.object(app.config_manager, "save", side_effect=OSError("synthetic write error")):
                self.assertFalse(app._save_custom_rhythm())
            self.assertEqual(app.config, before)
            self.assertEqual(app.timer_engine.snapshot(), snapshot)
            self.assertTrue(app.custom_rhythm_frame.winfo_manager())
            self.assertEqual(app.custom_work_var.get(), "45")
            self.assertEqual(app.preset_menu_var.get(), "Własny")

    def test_settings_uses_auto_work_alerts_without_marking_unedited_list_manual(self):
        with status_app() as app:
            app.profile_name_var.set("Krótka praca")
            app.work_time_var.set("3")
            app.break_time_var.set("45")
            candidate = app._settings_candidate()
            self.assertEqual(candidate["notifications_seconds_before"], [120, 30])
            self.assertEqual(resolve_profile(candidate, candidate["presets"]["active"])["notifications_mode"], "auto")
            app.notif_var.set("")
            candidate = app._settings_candidate()
            self.assertEqual(candidate["notifications_seconds_before"], [])
            self.assertEqual(resolve_profile(candidate, candidate["presets"]["active"])["notifications_mode"], "manual")

    def test_school_is_present_in_status_settings_and_work_based_alerts(self):
        with status_app() as app:
            label = PRESET_LABELS["szkolny"]
            self.assertIn(label, app.preset_menu.cget("values"))
            app.change_preset_from_menu(label)
            self.assertEqual(app.config["work_time_minutes"], 45)
            self.assertEqual(app.config["break_time_seconds"], 300)
            self.assertEqual(app.settings_preset_var.get(), label)
            self.assertEqual(app.notif_var.get(), "1800, 1200, 600, 300, 120, 30")
