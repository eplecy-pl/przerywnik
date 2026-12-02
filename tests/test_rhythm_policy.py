from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import yaml

from breakkeeper.config import DEFAULT_CONFIG, ConfigManager, validate_config
from breakkeeper.presets import (PRESETS, apply_preset, automatic_notification_times,
                                effective_behavior, update_custom_times)
from breakkeeper.timer_engine import TimerEngine, TimerEvent, TimerState


class RhythmPolicyTests(unittest.TestCase):
    def test_custom_notification_provenance_survives_load_and_changes(self):
        cases = [
            ({"notifications_seconds_before": [1800, 1200, 600]}, "manual", [1800, 1200, 600]),
            ({"notifications_seconds_before": [180, 45]}, "manual", [180, 45]),
            ({"notifications_seconds_before": []}, "manual", []),
            ({}, "auto", [1800, 1200, 600, 300, 120, 30]),
        ]
        for custom_values, mode, expected in cases:
            with self.subTest(custom=custom_values), TemporaryDirectory() as temp:
                path = Path(temp) / "config.yaml"
                raw = {"work_time_minutes": 45, "break_time_seconds": 180,
                       "presets": {"active": "custom", "custom": {
                           "work_time_minutes": 45, "break_time_seconds": 180, **custom_values}}}
                path.write_text(yaml.safe_dump(raw), encoding="utf-8")
                manager = ConfigManager(path)
                config = manager.load()
                self.assertEqual(config["presets"]["custom"]["notifications_mode"], mode)
                self.assertEqual(config["notifications_seconds_before"], expected)
                update_custom_times(config, 3, 180)
                manager.save(validate_config(config))
                config = manager.load()
                update_custom_times(config, 45, 180)
                manager.save(validate_config(config))
                self.assertEqual(manager.load()["notifications_seconds_before"], expected)

    def test_legacy_active_custom_global_alerts_and_fresh_defaults(self):
        for alerts in ([], [180, 45]):
            with self.subTest(alerts=alerts), TemporaryDirectory() as temp:
                path = Path(temp) / "config.yaml"
                path.write_text(yaml.safe_dump({"work_time_minutes": 45, "break_time_seconds": 180,
                                                "notifications_seconds_before": alerts,
                                                "presets": {"active": "custom"}}), encoding="utf-8")
                config = ConfigManager(path).load()
                self.assertEqual(config["presets"]["custom"]["notifications_mode"], "manual")
                self.assertEqual(config["notifications_seconds_before"], alerts)
        with TemporaryDirectory() as temp:
            config = ConfigManager(Path(temp) / "config.yaml").load()
            self.assertEqual(config["presets"]["custom"]["notifications_mode"], "auto")

    def test_school_and_automatic_thresholds_follow_work_duration(self):
        config = deepcopy(DEFAULT_CONFIG)
        apply_preset(config, "szkolny")
        self.assertEqual((config["work_time_minutes"], config["break_time_seconds"]), (45, 300))
        self.assertEqual(config["notifications_seconds_before"], [1800, 1200, 600, 300, 120, 30])
        self.assertEqual(automatic_notification_times(3), [120, 30])
        update_custom_times(config, 45, 180)
        config["presets"]["custom"]["notifications_mode"] = "auto"
        apply_preset(config, "custom")
        self.assertEqual(config["notifications_seconds_before"], [1800, 1200, 600, 300, 120, 30])

    def test_manual_alerts_survive_shortening_and_lengthening(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["presets"]["custom"] = {"work_time_minutes": 45, "break_time_seconds": 300,
                                         "notifications_seconds_before": [1800, 300, 30]}
        update_custom_times(config, 3, 180)
        self.assertEqual(config["notifications_seconds_before"], [30])
        self.assertEqual(config["presets"]["custom"]["notifications_seconds_before"], [1800, 300, 30])
        update_custom_times(config, 45, 180)
        self.assertEqual(config["notifications_seconds_before"], [1800, 300, 30])

    def test_explicit_empty_manual_alerts_stay_empty(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["presets"]["custom"] = {"work_time_minutes": 3, "notifications_seconds_before": []}
        update_custom_times(config, 45, 180)
        self.assertEqual(config["notifications_seconds_before"], [])

    def test_every_rhythm_preserves_explicit_behavior_preferences(self):
        for enabled in (False, True):
            config = deepcopy(DEFAULT_CONFIG)
            for key, value in config["behavior"].items():
                if isinstance(value, bool):
                    config["behavior"][key] = enabled
            preferences = deepcopy(config["behavior"])
            config["presets"]["custom"] = {
                "work_time_minutes": 37, "break_time_seconds": 83,
            }
            for key in (*PRESETS, "custom", "bhp_60_5", "pomodoro"):
                with self.subTest(enabled=enabled, preset=key):
                    apply_preset(config, key)
                    self.assertEqual(config["behavior"], preferences)
                    self.assertEqual(effective_behavior(config), preferences)
                    self.assertIsNot(effective_behavior(config), config["behavior"])


class WorkIntervalChangeTests(unittest.TestCase):
    def test_late_afk_removes_only_accrued_idle_not_time_after_deadline(self):
        self.engine.start_work(100)
        self.now += 200
        self.engine.tick()
        self.engine.pause(TimerState.AFK_PAUSED, effective_at=self.now - 150)
        self.assertEqual(self.engine.worked_seconds, 50)

    def test_worked_time_independent_of_deadline_and_pause_and_restore(self):
        self.engine.start_work(1800)
        self.now += 100
        self.engine.tick()
        self.assertEqual(self.engine.worked_seconds, 100)
        self.engine.begin_break(120)
        self.engine.start_work(30, preserve_worked=True)
        self.assertEqual(self.engine.worked_seconds, 100)
        self.now += 10
        self.engine.pause(TimerState.FULLSCREEN_PAUSED)
        self.now += 1000
        self.engine.resume_work(delay_seconds=30)
        self.engine.change_work_interval(1800, 3600)
        self.assertEqual(self.engine.worked_seconds, 110)
        saved = self.engine.snapshot()
        self.engine.stop()
        self.engine.restore(saved)
        self.assertEqual(self.engine.worked_seconds, 110)
        self.now += 10
        self.engine.pause(TimerState.AFK_PAUSED, effective_at=self.now - 5)
        self.assertEqual(self.engine.worked_seconds, 115)

    def test_update_resume_accepts_old_and_new_counter_but_rejects_invalid_worked(self):
        from breakkeeper.update_transaction import validate_resume, UpdateTransactionError
        old = {"state": "working", "remaining_seconds": 30, "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0}
        self.assertEqual(validate_resume(old), old)
        self.assertEqual(validate_resume(dict(old, worked_seconds=123.5))["worked_seconds"], 123.5)
        for invalid in (-1, float("nan"), float("inf"), True, "5"):
            with self.assertRaises(UpdateTransactionError):
                validate_resume(dict(old, worked_seconds=invalid))

    def setUp(self):
        self.now = 100.0
        self.engine = TimerEngine(lambda: self.now)

    def test_longer_interval_keeps_elapsed_fractional_work(self):
        self.engine.start_work(60)
        self.now += 17.25
        self.engine.change_work_interval(60, 120)
        self.assertEqual(self.engine.snapshot().remaining_seconds, 102.75)
        self.now += 102.5
        self.assertNotIn(TimerEvent.WORK_DUE, self.engine.tick())
        self.now += .25
        self.assertIn(TimerEvent.WORK_DUE, self.engine.tick())

    def test_change_after_old_deadline_counts_all_elapsed_work(self):
        for new_seconds, remaining in ((120, 49.75), (30, 0.0)):
            with self.subTest(new_seconds=new_seconds):
                self.engine.start_work(60)
                self.now += 70.25
                self.engine.change_work_interval(60, new_seconds)
                self.assertEqual(self.engine.snapshot().remaining_seconds, remaining)
                self.assertEqual(TimerEvent.WORK_DUE in self.engine.tick(), remaining == 0)

    def test_shorter_elapsed_interval_is_due_without_restarting(self):
        self.engine.start_work(120)
        self.now += 75.125
        self.engine.change_work_interval(120, 60)
        self.assertEqual(self.engine.state, TimerState.WORKING)
        self.assertEqual(self.engine.remaining_seconds(), 0)
        self.assertIn(TimerEvent.WORK_DUE, self.engine.tick())

    def test_unchanged_interval_leaves_overdue_elapsed_time_intact(self):
        self.engine.start_work(60)
        self.now += 70.25
        self.engine.change_work_interval(60, 60)
        self.engine.change_work_interval(60, 120)
        self.assertEqual(self.engine.snapshot().remaining_seconds, 49.75)

    def test_pauses_preserve_state_precision_and_exclude_paused_time(self):
        for state in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
            with self.subTest(state=state):
                self.engine.start_work(60)
                self.now += 17.375
                self.engine.pause(state)
                self.now += 300
                self.engine.change_work_interval(60, 120)
                self.assertEqual(self.engine.state, state)
                self.assertEqual(self.engine.snapshot().remaining_seconds, 102.625)
                self.assertNotIn(TimerEvent.WORK_DUE, self.engine.tick())
                self.engine.resume_work()
                self.assertEqual(self.engine.snapshot().remaining_seconds, 102.625)

    def test_shortening_paused_interval_clamps_to_zero_and_waits_for_resume(self):
        for state in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
            with self.subTest(state=state):
                self.engine.start_work(120)
                self.now += 80.25
                self.engine.pause(state)
                self.engine.change_work_interval(120, 60)
                self.assertEqual(self.engine.snapshot().remaining_seconds, 0)
                self.assertEqual(self.engine.tick(), [])
                self.engine.resume_work()
                self.assertIn(TimerEvent.WORK_DUE, self.engine.tick())

    def test_stop_and_break_states_are_unchanged(self):
        for state in (TimerState.STOPPED, TimerState.BREAK_ACTIVE, TimerState.BREAK_READY):
            with self.subTest(state=state):
                if state == TimerState.STOPPED:
                    self.engine.stop()
                elif state == TimerState.BREAK_ACTIVE:
                    self.engine.begin_break(300)
                else:
                    self.engine.mark_break_ready()
                before = self.engine.snapshot()
                self.engine.change_work_interval(60, 120)
                self.assertEqual(self.engine.snapshot(), before)

    def test_flow_allowance_and_eye_care_elapsed_are_not_reset(self):
        self.engine.start_work(60)
        self.now += 60
        self.engine.tick()
        self.assertEqual(self.engine.postpone_work(20, 30), 20)
        self.now += 5.25
        self.engine.tick()
        elapsed = self.engine.eye_care_elapsed_seconds
        self.engine.change_work_interval(60, 120)
        self.assertEqual(self.engine.flow_accumulated_seconds, 20)
        self.assertEqual(self.engine.eye_care_elapsed_seconds, elapsed)
        self.assertEqual(self.engine.snapshot().remaining_seconds, 74.75)
        self.assertEqual(self.engine.postpone_work(20, 30), 10)


if __name__ == "__main__":
    unittest.main()
