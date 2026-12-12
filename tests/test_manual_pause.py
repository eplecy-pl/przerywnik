"""Manual work pause contracts; no Tk windows, real input, tray or network."""
from copy import deepcopy
from unittest import TestCase, mock

from breakkeeper.config import DEFAULT_CONFIG
from breakkeeper.timer_engine import TimerEngine, TimerSnapshot, TimerState
from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.update_transaction import validate_resume
from breakkeeper.update_dialog import UpdateDialog


class ManualPauseTests(TestCase):
    def engine(self):
        clock = [1000.0]
        return TimerEngine(clock=lambda: clock[0]), clock

    def test_pause_freezes_fractional_remaining_worked_eye_care_and_flow(self):
        engine, clock = self.engine()
        engine.start_work(100)
        clock[0] += 12.25
        engine.flow_accumulated_seconds = 15
        engine.pause_work()
        frozen = engine.snapshot()
        self.assertEqual(frozen.remaining_seconds, 87.75)
        self.assertEqual(frozen.worked_seconds, 12.25)
        for _ in range(3):
            clock[0] += 3600
            self.assertEqual(engine.tick(), [])
            engine.resume_work()  # AFK/fullscreen's implicit resume cannot release it.
            self.assertEqual(engine.snapshot(), frozen)
            self.assertEqual(engine.postpone_work(5, 90), 0)
        engine.resume_work(manual=True)
        self.assertEqual(engine.snapshot().remaining_seconds, 87.75)
        clock[0] += 1.25
        self.assertEqual(engine.snapshot().remaining_seconds, 86.5)
        self.assertEqual(engine.snapshot().worked_seconds, 13.5)

    def test_manual_pause_takes_ownership_of_automatic_pauses(self):
        for automatic in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
            with self.subTest(automatic=automatic):
                engine, clock = self.engine()
                engine.start_work(100)
                clock[0] += 10
                engine.pause(automatic)
                previous = engine.snapshot()
                clock[0] += 100
                engine.pause_work()
                self.assertEqual(engine.state, TimerState.MANUAL_PAUSED)
                self.assertEqual(engine.snapshot().remaining_seconds, previous.remaining_seconds)
                self.assertEqual(engine.worked_seconds, previous.worked_seconds)
                engine.resume_work(delay_seconds=30)
                self.assertEqual(engine.state, TimerState.MANUAL_PAUSED)

    def test_stop_clears_pause_and_next_start_uses_a_full_interval(self):
        engine, clock = self.engine()
        engine.start_work(100)
        clock[0] += 10
        engine.pause_work()
        engine.stop()
        engine.resume_work(manual=True)
        self.assertEqual(engine.state, TimerState.STOPPED)
        self.assertEqual(engine.remaining_seconds(), 0)
        engine.start_work(100)
        self.assertEqual(engine.remaining_seconds(), 100)
        self.assertEqual(engine.worked_seconds, 0)

    def test_system_return_preserves_interval_without_releasing_manual_pause(self):
        engine, clock = self.engine()
        engine.start_work(100)
        clock[0] += 10
        engine.pause_work()
        clock[0] += 28800
        engine.restart_after_system_return(100)
        self.assertEqual(engine.state, TimerState.MANUAL_PAUSED)
        self.assertEqual(engine.remaining_seconds(), 90)
        self.assertEqual(engine.worked_seconds, 10)
        self.assertEqual(engine.flow_accumulated_seconds, 0)
        self.assertEqual(engine.eye_care_elapsed_seconds, 10)

    def test_update_wire_preserves_pause_and_keeps_old_schema_and_safe_rollback(self):
        engine, clock = self.engine()
        engine.start_work(100)
        clock[0] += 12.25
        engine.pause_work()
        before = engine.snapshot()
        wire = before.update_resume()
        self.assertEqual(validate_resume(wire), wire)
        self.assertEqual(set(wire), {"state", "remaining_seconds", "worked_seconds",
                                     "flow_accumulated_seconds", "eye_care_elapsed_seconds"})
        self.assertEqual(wire["state"], "stopped")
        restored, _ = self.engine()
        restored.restore(TimerSnapshot.from_update_resume(wire))
        self.assertEqual(restored.snapshot(), before)
        # The old engine consumes the old STOP enum and never resumes itself.
        old_compatible = TimerSnapshot(TimerState(wire["state"]), wire["remaining_seconds"],
                                      wire["flow_accumulated_seconds"], wire["eye_care_elapsed_seconds"], wire["worked_seconds"])
        restored.restore(old_compatible)
        self.assertEqual(restored.state, TimerState.STOPPED)
        self.assertEqual(restored.remaining_seconds(), 0)

    def test_actual_stop_producer_is_unambiguous_even_after_work_flow_and_eye_care(self):
        engine, clock = self.engine()
        for started in (False, True):
            with self.subTest(started=started):
                if started:
                    engine.start_work(100)
                    clock[0] += 10
                    engine.flow_accumulated_seconds = 40
                    engine.snapshot()
                    engine.stop()
                wire = engine.snapshot().update_resume()
                self.assertEqual(wire["remaining_seconds"], 0)
                self.assertEqual(wire["worked_seconds"], 0)
                self.assertEqual(wire["flow_accumulated_seconds"], 0)
                self.assertEqual(TimerSnapshot.from_update_resume(wire).state, TimerState.STOPPED)

    def test_pause_at_zero_remaining_roundtrips_without_mistaking_it_for_stop(self):
        engine, clock = self.engine()
        engine.start_work(100)
        clock[0] += 100
        engine.pause_work()
        before = engine.snapshot()
        self.assertEqual(before.remaining_seconds, 0)
        self.assertEqual(TimerSnapshot.from_update_resume(before.update_resume()), before)

    def test_failed_update_handoff_restores_original_manual_snapshot_in_memory(self):
        engine, clock = self.engine()
        engine.start_work(100)
        clock[0] += 12.25
        engine.pause_work()
        before = engine.snapshot()
        dialog = UpdateDialog.__new__(UpdateDialog)
        dialog.previous_timer = before
        dialog.app = mock.Mock(timer_engine=engine)
        dialog.action = mock.Mock()
        dialog.cancel_button = mock.Mock()
        engine.stop()
        clock[0] += 3600
        dialog._restore()
        self.assertEqual(engine.snapshot(), before)
        self.assertTrue(dialog.app.is_running)
        self.assertFalse(dialog.app._updating)

    def test_ui_pause_tick_never_runs_afk_fullscreen_flow_alerts_or_statistics(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.timer_engine, clock = self.engine()
        app.timer_engine.start_work(100)
        app.config = deepcopy(DEFAULT_CONFIG)
        app.is_running, app.is_break, app.is_test_break = True, False, False
        app._closing, app._updating = False, False
        app._telemetry_runtime_enabled = True
        app.stats, app.telemetry = mock.Mock(), mock.Mock()
        for name in ("_sync_status_buttons", "_update_time_displays", "_set_tray_title", "_tray_title_text",
                     "_refresh_storage_notice", "_refresh_telemetry_status", "_telemetry_dimensions", "_schedule_tick",
                     "_handle_afk_state", "_handle_fullscreen_pause", "_show_crossed_notification", "trigger_break"):
            setattr(app, name, mock.Mock())
        app._telemetry_dimensions.return_value = {}
        app.pause_work()
        frozen = app.timer_engine.snapshot()
        for idle in (0, 10000, None):
            clock[0] += 10000
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=idle):
                app._tick()
            self.assertEqual(app.timer_engine.snapshot(), frozen)
        app._handle_afk_state.assert_not_called()
        app._handle_fullscreen_pause.assert_not_called()
        app._show_crossed_notification.assert_not_called()
        app.trigger_break.assert_not_called()
        self.assertEqual({call[0] for call in app.stats.method_calls}, {"retry_pending_save"})
        self.assertTrue(all(not call.kwargs["timer_running"] for call in app.telemetry.tick.call_args_list))
        app.resume_work()
        self.assertEqual(app.timer_engine.state, TimerState.WORKING)
        self.assertEqual(app.timer_engine.snapshot().remaining_seconds, frozen.remaining_seconds)
