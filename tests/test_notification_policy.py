from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import yaml

from breakkeeper.config import DEFAULT_CONFIG, ConfigManager, validate_config
from breakkeeper.presets import PRESET_LABELS, apply_preset
from breakkeeper.timer_engine import TimerEngine
from breakkeeper.ui import BreakEnforcerApp


class NotificationPolicyTests(unittest.TestCase):
    def test_profiles_set_remaining_time_alerts_preserving_global_snoozes(self):
        config = deepcopy(DEFAULT_CONFIG)
        config.update(snooze_short_seconds=45, snooze_long_seconds=600, snooze_minutes=7)
        for key, expected in (
            ("domyslny", [1200, 600, 300, 120, 30]),
            ("bhp_60_5", [1800, 1200, 600, 300, 120, 30]),
            ("pomodoro", [1200, 600, 300, 120, 30]),
            ("20-20-20", [600, 300, 120, 30]),
        ):
            apply_preset(config, key)
            self.assertEqual(config["notifications_seconds_before"], expected)
            self.assertEqual([config[name] for name in ("snooze_short_seconds", "snooze_long_seconds", "snooze_minutes")], [45, 600, 7])

    def test_alerts_are_unique_positive_and_strictly_inside_work_interval(self):
        config = validate_config({"work_time_minutes": 5,
                                  "notifications_seconds_before": [300, 301, 120, 120, 30, 0, -1, "bad", True]})
        self.assertEqual(config["notifications_seconds_before"], [120, 30])
        self.assertEqual(validate_config({"notifications_seconds_before": []})["notifications_seconds_before"], [])

    def test_explicit_legacy_preferences_survive_loading_and_missing_alerts_get_profile_defaults(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "config.yaml"
            config = {"work_time_minutes": 60, "break_time_minutes": 5,
                      "presets": {"active": "bhp_60_5"}, "snooze_minutes": 11,
                      "notifications_seconds_before": [30]}
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            manager = ConfigManager(path)
            self.assertEqual(manager.load()["notifications_seconds_before"], [30])
            self.assertEqual(manager.load()["snooze_minutes"], 11)
            config.pop("notifications_seconds_before")
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            self.assertEqual(manager.load()["notifications_seconds_before"], [1800, 1200, 600, 300, 120, 30])

    def test_custom_profile_restores_its_alerts_without_replacing_global_snoozes(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["presets"]["custom"] = {"work_time_minutes": 12, "break_time_seconds": 90,
                                        "notifications_seconds_before": [180, 45],
                                        "snooze_short_seconds": 900}
        apply_preset(config, "pomodoro")
        apply_preset(config, "custom")
        self.assertEqual(config["notifications_seconds_before"], [180, 45])
        self.assertEqual(config["snooze_short_seconds"], 30)

    def test_close_migration_preserves_explicit_hide_and_quit(self):
        for old, expected in ((None, "hide"), ("ask", "hide"), ("hide", "hide"), ("quit", "quit")):
            appearance = {} if old is None else {"panel_close_action": old}
            self.assertEqual(validate_config({"appearance": appearance})["appearance"]["panel_close_action"], expected)

    def app(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = deepcopy(DEFAULT_CONFIG)
        app.show_notification = Mock()
        return app

    def test_alerts_do_not_repeat_when_flow_crosses_the_same_threshold_twice(self):
        app = self.app()
        app._show_crossed_notification(121, 120)
        app._show_crossed_notification(125, 119)
        app.show_notification.assert_called_once_with(120)

    def test_delayed_tick_consumes_all_crossed_alerts_and_due_tick_shows_none(self):
        app = self.app()
        app._show_crossed_notification(1300, 31)
        app.show_notification.assert_called_once_with(120)
        app._show_crossed_notification(1300, 31)
        app._show_crossed_notification(31, 0)
        app.show_notification.assert_called_once_with(120)

    def test_reset_after_settings_or_resume_skips_past_and_keeps_future_alerts(self):
        app = self.app()
        app.work_time_left = 140
        app._reset_notification_tracking()
        app._show_crossed_notification(140, 120)
        app.show_notification.assert_called_once_with(120)
        app.config["notifications_seconds_before"] = [300, 120, 60, 30]
        app.work_time_left = 115
        app._reset_notification_tracking()
        app._show_crossed_notification(115, 60)
        self.assertEqual([call.args[0] for call in app.show_notification.call_args_list], [120, 60])

    def test_explicit_snooze_and_escape_use_fixed_actual_durations(self):
        for seconds, expected, fixed in ((45, 45, True), (600, 600, True), (None, 601, True)):
            app = self.app()
            app.config["snooze_minutes"] = 7
            app.config["snooze_long_seconds"] = 601
            app.is_break = True
            app.is_test_break = False
            app.timer_engine = TimerEngine(lambda: 100)
            app.timer_engine.begin_break(120)
            app.stats = Mock()
            for method in ("_telemetry_event", "_close_break_windows", "_refresh_stats_labels", "_sync_status_buttons", "_update_time_displays"):
                setattr(app, method, Mock())
            app.snooze_break(seconds)
            self.assertEqual(app.work_time_left, expected)
            self.assertEqual(app.timer_engine.remaining_seconds(), expected)
            self.assertEqual(app._fixed_snooze, fixed)
            app.stats.mark_snooze.assert_called_once()

    def menu_app(self):
        class Variable:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

            def set(self, value):
                self.value = value

        app = self.app()
        app.config_manager = Mock()
        app._resolve_settings_navigation = Mock(return_value=True)
        app._apply_changed_work_interval = Mock()
        app._set_status_feedback = Mock()
        app._settings_changed = Mock()
        app.work_time_left = 700
        for name, value in (("work_time_var", "30"), ("break_time_var", "2"),
                            ("notif_var", "1200, 600, 300, 120, 30"),
                            ("settings_preset_var", PRESET_LABELS["domyslny"]),
                            ("preset_menu_var", PRESET_LABELS["bhp_60_5"])):
            setattr(app, name, Variable(value))
        app._settings_saved_values = app._settings_form_values()
        return app

    def test_menu_profile_updates_alert_form_baseline_and_runtime_tracking(self):
        app = self.menu_app()
        app.change_preset_from_menu(PRESET_LABELS["bhp_60_5"])
        self.assertEqual(app.config["presets"]["active"], "bhp_60_5")
        self.assertEqual(app.notif_var.get(), "1800, 1200, 600, 300, 120, 30")
        self.assertFalse(app.settings_dirty())
        self.assertEqual(app._fired_notifications, {1800, 1200})
        app.config_manager.save.assert_called_once()
        app._apply_changed_work_interval.assert_called_once_with(1800)
        app._settings_changed.assert_called_once()

    def test_menu_cancel_or_failed_draft_save_preserves_draft_and_active_profile(self):
        app = self.menu_app()
        app.notif_var.set("45")
        app._resolve_settings_navigation.return_value = False
        app.change_preset_from_menu(PRESET_LABELS["bhp_60_5"])
        self.assertEqual(app.notif_var.get(), "45")
        self.assertEqual(app.preset_menu_var.get(), PRESET_LABELS["domyslny"])
        self.assertEqual(app.config["presets"]["active"], "domyslny")
        app.config_manager.save.assert_not_called()
        app._apply_changed_work_interval.assert_not_called()

    def test_menu_profile_save_failure_preserves_form_runtime_and_config(self):
        app = self.menu_app()
        before = deepcopy(app.config)
        app.config_manager.save.side_effect = OSError("disk unavailable")
        app.change_preset_from_menu(PRESET_LABELS["bhp_60_5"])
        self.assertEqual(app.config, before)
        self.assertFalse(app.settings_dirty())
        self.assertEqual(app.preset_menu_var.get(), PRESET_LABELS["domyslny"])
        app._apply_changed_work_interval.assert_not_called()


if __name__ == "__main__":
    unittest.main()
