from __future__ import annotations

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

from breakkeeper.config import ConfigManager, DEFAULT_CONFIG
from breakkeeper.stats_store import StatsStore
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp


class AfkDefaultTests(unittest.TestCase):
    def config_at(self, path: Path, behavior: dict | None = None) -> dict:
        manager = ConfigManager(path)
        manager.save({**deepcopy(DEFAULT_CONFIG), "behavior": {
            **deepcopy(DEFAULT_CONFIG["behavior"]), **(behavior or {})
        }})
        return manager.load()

    def app_at(self, path: Path, now: list[float], config: dict) -> BreakEnforcerApp:
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = config
        app.stats = StatsStore(path)
        app.timer_engine = TimerEngine(clock=lambda: now[0])
        app.work_time_left = config["work_time_minutes"] * 60
        app._session_started_monotonic = now[0]
        app._afk_start_time = None
        app._is_user_afk = False
        app._status_snoozed = False
        app._fixed_snooze = False
        app._is_waiting_fullscreen_exit = False
        for method in (
            "_update_time_displays", "_reset_notification_tracking",
            "show_notification_custom", "_refresh_stats_labels",
            "_refresh_next_result", "_queue_milestone",
        ):
            setattr(app, method, mock.Mock())
        return app

    def test_new_and_missing_configuration_default_to_seven_but_saved_five_survives(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            self.assertEqual(DEFAULT_CONFIG["behavior"]["afk_threshold_minutes"], 7)
            self.assertEqual(ConfigManager(base / "new" / "config.yaml").load()["behavior"]["afk_threshold_minutes"], 7)

            missing = ConfigManager(base / "missing" / "config.yaml")
            missing.save({"behavior": {"afk_enabled": True}})
            self.assertEqual(missing.load()["behavior"]["afk_threshold_minutes"], 7)

            explicit = ConfigManager(base / "explicit" / "config.yaml")
            explicit.save({"behavior": {"afk_enabled": True, "afk_threshold_minutes": 5}})
            self.assertEqual(explicit.load()["behavior"]["afk_threshold_minutes"], 5)

    def test_actual_afk_pause_boundary_is_419_then_420_seconds_by_saved_setting(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [0.0]
            config = self.config_at(Path(tmp) / "profile.yaml")
            app = self.app_at(Path(tmp) / "stats.json", now, config)
            app.timer_engine.start_work(1800)
            self.assertFalse(app._handle_afk_state(idle_seconds=419))
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertTrue(app._handle_afk_state(idle_seconds=420))
            self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)

    def test_saved_five_minute_threshold_keeps_300_second_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [1000.0]
            config = self.config_at(Path(tmp) / "profile.yaml", {"afk_threshold_minutes": 5})
            app = self.app_at(Path(tmp) / "stats.json", now, config)
            app.timer_engine.start_work(1800)
            self.assertFalse(app._handle_afk_state(idle_seconds=299))
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertTrue(app._handle_afk_state(idle_seconds=300))
            self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)

    def test_credited_qualifying_return_resets_full_work_interval_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [1000.0]
            config = self.config_at(Path(tmp) / "profile.yaml")
            app = self.app_at(Path(tmp) / "stats.json", now, config)
            app.timer_engine.start_work(1800)
            self.assertTrue(app._handle_afk_state(idle_seconds=600))
            now[0] += 600
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                self.assertTrue(app._handle_afk_state())
                self.assertFalse(app._handle_afk_state())
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertEqual(app.timer_engine.remaining_seconds(), 1800)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)

    def test_credit_disabled_return_resumes_remaining_interval_without_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = [0.0]
            config = self.config_at(Path(tmp) / "profile.yaml", {"afk_credit_enabled": False})
            app = self.app_at(Path(tmp) / "stats.json", now, config)
            app.timer_engine.start_work(1800)
            now[0] += 1000
            self.assertTrue(app._handle_afk_state(idle_seconds=600))
            remaining_at_pause = app.timer_engine.remaining_seconds()
            now[0] += 600
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                self.assertFalse(app._handle_afk_state())
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertEqual(app.timer_engine.remaining_seconds(), remaining_at_pause)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)


if __name__ == "__main__":
    unittest.main()
