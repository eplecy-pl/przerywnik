import unittest
from unittest.mock import Mock

from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp


class TrayExitLifecycleTests(unittest.TestCase):
    def make_app(self, state, resolve_draft):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.timer_engine = TimerEngine(lambda: 100)
        app.timer_engine.state = state
        app.is_running = state != TimerState.STOPPED
        app.is_break = state in (TimerState.BREAK_ACTIVE, TimerState.BREAK_READY)
        app._break_ready_to_return = state == TimerState.BREAK_READY
        app.work_time_left, app.break_time_left = 125, 20
        app._closing = app._updating = False
        app._tick_after_id = None
        app.overlay_windows = []
        app.root = Mock()
        app.tray_icon = Mock()
        app.stats = Mock(save_error=False)
        app._service_wakeup = Mock()
        app._resolve_settings_before_exit = Mock(return_value=resolve_draft)
        app._close_break_windows = Mock()
        for name in ("show_window", "start_timer", "force_break_now", "pause_work", "resume_work", "stop_timer", "return_to_work"):
            setattr(app, name, Mock())
        app._publish_tray_snapshot()
        return app

    def test_confirmed_exit_uses_common_quit_and_respects_draft_cancellation(self):
        for state in (TimerState.STOPPED, TimerState.WORKING, TimerState.MANUAL_PAUSED,
                      TimerState.BREAK_ACTIVE, TimerState.BREAK_READY):
            for resolve_draft in (False, True):
                with self.subTest(state=state, resolve_draft=resolve_draft):
                    app = self.make_app(state, resolve_draft)
                    # Simulate the confirmation's positive action; modal behavior has
                    # separate UI tests. This is the actual common quit lifecycle.
                    app.quit_app()
                    app._resolve_settings_before_exit.assert_called_once()
                    if resolve_draft:
                        self.assertTrue(app._closing)
                        self.assertEqual(app.timer_engine.state, TimerState.STOPPED)
                        app.tray_icon.stop.assert_called_once()
                        app.root.quit.assert_called_once()
                        app._service_wakeup.set.assert_called_once()
                        app._close_break_windows.assert_called_once()
                    else:
                        self.assertFalse(app._closing)
                        self.assertEqual(app.timer_engine.state, state)
                        app.tray_icon.stop.assert_not_called()
                        app.root.quit.assert_not_called()
                        app._service_wakeup.set.assert_not_called()
                        app._close_break_windows.assert_not_called()


if __name__ == "__main__":
    unittest.main()
