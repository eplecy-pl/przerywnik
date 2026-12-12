"""Runtime notification boundaries on a controlled clock, without real input."""
import json
import os
from unittest import TestCase, mock
from breakkeeper import ui, win_utils
from breakkeeper.config import validate_config
from breakkeeper.presets import apply_preset, save_user_profile
from breakkeeper.timer_engine import TimerEngine, TimerState
import test_flow_activity as flow_fixture


class NotificationRuntimeTests(TestCase):
    def setUp(self):
        self.enterContext(mock.patch("breakkeeper.win_utils.get_idle_seconds", return_value=0))
        self.enterContext(mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False))

    def runtime(self, minutes, rest=7, alerts=None):
        app, clock = flow_fixture.FlowTickTests().make_app()
        app.config = validate_config({"behavior": {"afk_enabled": False, "presentation_mode_enabled": False,
                                                   "flow_detection_enabled": False}})
        key = save_user_profile(app.config, "Mój rytm", minutes, rest * 60,
                                "auto" if alerts is None else "manual", alerts)
        apply_preset(app.config, key)
        app.timer_engine.start_work(minutes * 60)
        app.work_time_left = minutes * 60
        app._reset_notification_tracking()
        events = []
        app.show_notification.side_effect = lambda seconds: events.append((round(clock.value - 100), seconds))
        return app, clock, events

    def tick(self, app, clock, elapsed):
        clock.value = 100 + elapsed
        with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=None), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False):
            app._tick()

    def test_45_7_and_long_blocks_emit_exact_work_based_schedule(self):
        for minutes in (45, 90, 120, 180):
            with self.subTest(minutes=minutes):
                app, clock, events = self.runtime(minutes, rest=7 if minutes == 45 else 20)
                due = minutes * 60
                # Exercise every real tick for the full 180-minute work block.
                samples = range(1, due + 1) if minutes in (45, 180) else sorted({due - s for s in (1800, 1200, 600, 300, 120, 30)} | {due})
                for elapsed in samples:
                    self.tick(app, clock, elapsed)
                expected = [(due - seconds, seconds) for seconds in (1800, 1200, 600, 300, 120, 30)]
                self.assertEqual(events, expected)
                app.trigger_break.assert_called_once()
                print("ALERT_TIMELINE", json.dumps({"work_minutes": minutes, "break_seconds": app.config["break_time_seconds"], "elapsed_and_remaining_seconds": events}))

    def test_manual_thresholds_and_off_override_auto(self):
        for alerts in ([900, 45], []):
            app, clock, events = self.runtime(45, alerts=alerts)
            for elapsed in sorted({2700 - value for value in (1800, 1200, 900, 600, 300, 120, 45, 30)} | {2700}):
                self.tick(app, clock, elapsed)
            self.assertEqual(events, [(2700 - seconds, seconds) for seconds in alerts])

    def test_presentation_grant_is_distinct_and_threshold_not_replayed(self):
        app, clock, events = self.runtime(45)
        app.config["behavior"]["presentation_mode_enabled"] = True
        app._handle_fullscreen_pause = ui.BreakEnforcerApp._handle_fullscreen_pause.__get__(app)
        self.tick(app, clock, 2670)
        self.assertEqual(events, [(2670, 30)])
        clock.value = 2800
        with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=None), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=True):
            app._tick()
        self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
        self.tick(app, clock, 2710)
        self.assertEqual(app.timer_engine.remaining_seconds(), 30)
        app.show_notification_custom.assert_called_once_with("Powrót z prezentacji. Masz 30 s na zapisanie pracy.")
        self.tick(app, clock, 2711)
        self.tick(app, clock, 2740)
        self.assertEqual(events, [(2670, 30)])
        app.trigger_break.assert_called_once()

    def test_windowed_app_defers_and_reentry_restarts_quiet_buffer(self):
        app, clock, alerts = self.runtime(45)
        app._handle_fullscreen_pause = ui.BreakEnforcerApp._handle_fullscreen_pause.__get__(app)
        teams = ui.protected_apps.AppIdentity("", "MSTeams_8wekyb3d8bbwe")
        with mock.patch.object(ui.protected_apps, "foreground_identity", return_value=teams) as focus:
            self.tick(app, clock, 2670)
            self.tick(app, clock, 2700)
            self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
            self.assertFalse(alerts)
            app.trigger_break.assert_not_called()
            focus.return_value = None
            self.tick(app, clock, 2710)
            self.assertEqual(app.timer_engine.remaining_seconds(), 30)
            focus.return_value = teams
            self.tick(app, clock, 2720)
            self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
            focus.return_value = None
            self.tick(app, clock, 2721)
            self.assertEqual(app.timer_engine.remaining_seconds(), 30)
            self.tick(app, clock, 2750)
            app.trigger_break.assert_not_called()
            self.tick(app, clock, 2751)
        app.trigger_break.assert_called_once()
        self.assertEqual(app.show_notification_custom.call_args_list, [
            mock.call("Przerwa za 30 s. Możesz dokończyć bieżącą czynność.", sound=False),
        ] * 2)

    def test_profile_changes_do_not_replay_consumed_30_seconds(self):
        app, clock, events = self.runtime(45)
        self.tick(app, clock, 2670)
        for old, new in ((2700, 5400), (5400, 2700)):
            app.config["work_time_minutes"] = new // 60
            app.timer_engine.change_work_interval(old, new)
            app.work_time_left = app.timer_engine.remaining_seconds()
            app._reset_notification_tracking(preserve_fired=True)
        self.tick(app, clock, 2671)
        self.tick(app, clock, 2700)
        self.assertEqual(events, [(2670, 30)])
        app.trigger_break.assert_called_once()

    def test_own_process_never_counts_as_fullscreen_but_external_window_does(self):
        api = mock.Mock()
        api.GetForegroundWindow.return_value = 123
        api.IsZoomed.return_value = False
        api.MonitorFromWindow.return_value = 1
        api.GetClassNameW.side_effect = lambda hwnd, buf, size: setattr(buf, "value", "TkTopLevel") or 10
        def monitor(hwnd, ptr):
            ptr._obj.rcMonitor.right = 1920
            ptr._obj.rcMonitor.bottom = 1080
            return 1
        def rect(hwnd, ptr):
            ptr._obj.right = 1920
            ptr._obj.bottom = 1080
            return 1
        api.GetMonitorInfoW.side_effect = monitor
        api.GetWindowRect.side_effect = rect
        for pid, expected in ((os.getpid(), False), (os.getpid() + 1, True)):
            api.GetWindowThreadProcessId.side_effect = lambda hwnd, ptr, pid=pid: setattr(ptr._obj, "value", pid) or 1
            with mock.patch.object(win_utils, "_fullscreen_user32", api):
                self.assertEqual(win_utils.is_foreground_window_fullscreen(), expected)

    def test_flow_new_default_and_saved_choice(self):
        self.assertEqual(validate_config({})["behavior"]["flow_postpone_seconds"], 10)
        self.assertEqual(validate_config({"behavior": {"flow_postpone_seconds": 5}})["behavior"]["flow_postpone_seconds"], 5)

    def test_scheduler_keeps_one_pending_callback(self):
        app = object.__new__(ui.BreakEnforcerApp)
        app._closing = False
        app._tick_after_id = None
        app.root = mock.Mock()
        app.root.after.return_value = "one-callback"
        app._schedule_tick()
        app._schedule_tick()
        app.root.after.assert_called_once_with(1000, app._tick)
