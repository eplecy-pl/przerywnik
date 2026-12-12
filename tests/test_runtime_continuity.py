from __future__ import annotations

import ctypes
import json
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock
from types import SimpleNamespace

from PIL import Image

from breakkeeper import native_tray, win_utils, window_placement as placement
from breakkeeper.runtime_continuity import RuntimeContinuity, SleepClockMonitor
from breakkeeper.timer_engine import TimerState
import test_ui_resilience as ui_fixtures


class RuntimeContinuityTests(unittest.TestCase):
    def test_sleep_clocks_ignore_busy_ticks_quantization_and_missing_api(self):
        monitor = SleepClockMonitor()
        self.assertEqual(monitor.observe((1000, 900), 10), (False, False))
        self.assertEqual(monitor.observe((1001.016, 901), 11), (False, False))
        # 8 hours of a busy/event-loop-stalled process, both clocks advance.
        self.assertEqual(monitor.observe((29801, 29701), 28811), (False, False))
        self.assertEqual(monitor.observe(None, 0), (False, False))
        # A real sleep changes only uptime; stale input cannot signal a person.
        self.assertEqual(monitor.observe((33401, 29702), 32411), (True, False))
        self.assertEqual(monitor.observe((33402, 29703), None), (False, False))
        self.assertEqual(monitor.observe((33403, 29704), 1), (False, True))
        self.assertEqual(monitor.observe((33404, 29705), 0), (False, False))

    def test_fallback_handles_input_wake_and_preserves_known_lock(self):
        mailbox, monitor = RuntimeContinuity(), SleepClockMonitor()
        monitor.observe((1000, 900), 10)
        slept, returned = monitor.observe((4600, 901), 0.1)
        self.assertEqual((slept, returned), (True, True))
        mailbox.notify("lock")
        mailbox.notify("sleep_clock_gap")
        mailbox.notify("input_after_sleep")
        self.assertEqual(mailbox.consume(), (True, False))
        mailbox.notify("disconnect")
        mailbox.notify("connect")  # Connecting to a locked desktop is not unlocking it.
        self.assertEqual(mailbox.consume(), (True, False))
        mailbox.notify("unlock")
        self.assertEqual(mailbox.consume(), (False, True))

    def test_native_pending_return_and_fallback_are_one_reset(self):
        mailbox = RuntimeContinuity()
        mailbox.notify("suspend")
        mailbox.notify("resume")
        mailbox.notify("sleep_clock_gap")
        self.assertEqual(mailbox.consume(), (False, True))
        monitor = SleepClockMonitor()
        monitor.observe((1000, 900), 10)
        monitor.acknowledge_return(clocks_known=False)
        self.assertEqual(monitor.observe((4600, 901), 0.1), (False, False))

    def test_sleep_locked_automatic_wake_waits_for_person_and_deduplicates(self):
        mailbox = RuntimeContinuity()
        for event in ("lock", "suspend", "resume_automatic", "resume"):
            mailbox.notify(event)
            self.assertEqual(mailbox.consume(), (True, False))
        mailbox.notify("unlock")
        self.assertEqual(mailbox.consume(), (False, True))
        for event in ("resume", "unlock", "logon", "connect", "resume_automatic"):
            mailbox.notify(event)
            self.assertEqual(mailbox.consume(), (False, False))
        mailbox.notify("lock")
        mailbox.notify("unlock")
        self.assertEqual(mailbox.consume(), (False, True))

    def test_unlocked_sleep_and_session_only_return_reset_once(self):
        for away, returned in (("suspend", "resume"), ("lock", "unlock"),
                               ("disconnect", "connect"), ("disconnect", "logon")):
            with self.subTest(away=away, returned=returned):
                mailbox = RuntimeContinuity()
                mailbox.notify(away)
                self.assertEqual(mailbox.consume(), (True, False))
                mailbox.notify(returned)
                self.assertEqual(mailbox.consume(), (False, True))
                self.assertEqual(mailbox.consume(), (False, False))

    def runtime(self, directory):
        app, clock = ui_fixtures.UiResilienceTests().runtime(Path(directory) / "stats.json")
        app._runtime_continuity = RuntimeContinuity(app.timer_engine.clock)
        app.config["behavior"].update(system_return_mode="restart", system_break_credit_enabled=False)
        app._set_tray_title = mock.Mock()
        app._tray_title_text = mock.Mock(return_value="test")
        app._set_status_feedback = mock.Mock()
        app.work_time_left = 20
        app.timer_engine.start_work(20)
        return app, clock

    def test_return_preserves_manual_pause_and_explicit_restart_without_credit(self):
        for state in TimerState:
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                app, clock = self.runtime(directory)
                if state == TimerState.STOPPED:
                    app.timer_engine.stop()
                    app.is_running = False
                elif state in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED}:
                    app.timer_engine.pause(state)
                    app._afk_start_time = 900
                elif state == TimerState.MANUAL_PAUSED:
                    app.timer_engine.pause_work()
                elif state in {TimerState.BREAK_ACTIVE, TimerState.BREAK_READY}:
                    app.is_break = True
                    app.timer_engine.begin_break(120)
                    if state == TimerState.BREAK_READY:
                        app.timer_engine.mark_break_ready()
                app._status_snoozed = True
                app._fixed_snooze = True
                app.timer_engine.flow_accumulated_seconds = 85
                app.timer_engine.eye_care_elapsed_seconds = 1199
                before = app.stats.snapshot()
                app._runtime_continuity.notify("suspend")
                clock[0] += 8 * 3600
                app._tick()  # Cannot expire work/break, award AFK or send usage.
                self.assertEqual(app.stats.snapshot(), before)
                app._runtime_continuity.notify("resume_automatic")
                app._tick()
                self.assertEqual(app.stats.snapshot(), before)
                app._runtime_continuity.notify("resume")
                app._tick()
                running = state != TimerState.STOPPED
                expected = TimerState.MANUAL_PAUSED if state == TimerState.MANUAL_PAUSED else (TimerState.WORKING if running else TimerState.STOPPED)
                self.assertEqual(app.timer_engine.state, expected)
                self.assertEqual(app.timer_engine.remaining_seconds(), 20 if state == TimerState.MANUAL_PAUSED else (1800 if running else 0))
                self.assertFalse(app.is_break)
                self.assertEqual(app.stats.snapshot(), before)
                if state != TimerState.MANUAL_PAUSED:
                    self.assertFalse(app._status_snoozed)
                    self.assertFalse(app._fixed_snooze)
                    self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                clock[0] += 10
                app._runtime_continuity.notify("unlock")  # Same return, not a new cycle.
                app._tick()
                self.assertEqual(app.timer_engine.remaining_seconds(), 20 if state == TimerState.MANUAL_PAUSED else (1790 if running else 0))

    def test_adaptive_work_return_threshold_and_old_protection_buffer(self):
        for duration, remaining, completed in ((120, 30, 0), (299, 30, 0), (300, 3600, 1)):
            with self.subTest(duration=duration), tempfile.TemporaryDirectory() as directory:
                app, clock = self.runtime(directory)
                app.config.update(work_time_minutes=60, break_time_seconds=300)
                app.config["behavior"].update(system_return_mode="adaptive", system_break_credit_enabled=True)
                app._protection_buffer = True
                clock[0] += 10
                app._runtime_continuity.notify("lock")
                app._runtime_continuity.notify("suspend")
                clock[0] += duration
                app._runtime_continuity.notify("resume_automatic")
                app._tick()
                self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 0)
                app._runtime_continuity.notify("unlock")
                app._runtime_continuity.notify("resume")
                app._tick()
                self.assertFalse(app._protection_buffer)
                self.assertEqual(app.timer_engine.remaining_seconds(), remaining)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], completed)

    def test_continue_mode_keeps_work_time_after_full_rest_independently_of_credit(self):
        for credit in (False, True):
            with self.subTest(credit=credit), tempfile.TemporaryDirectory() as directory:
                app, clock = self.runtime(directory)
                app.config.update(work_time_minutes=60, break_time_seconds=300)
                app.config["behavior"].update(system_return_mode="continue", system_break_credit_enabled=credit)
                app.timer_engine.start_work(3600)
                clock[0] += 60
                app._runtime_continuity.notify("lock")
                clock[0] += 300
                app._runtime_continuity.notify("unlock")
                app._tick()
                self.assertEqual(app.timer_engine.remaining_seconds(), 3540)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], int(credit))

    def test_scheduled_break_continues_quietly_or_completes_on_unlock(self):
        for duration, remaining in ((120, 180), (300, 0)):
            with self.subTest(duration=duration), tempfile.TemporaryDirectory() as directory:
                app, clock = self.runtime(directory)
                app.config.update(break_time_seconds=300)
                app.config["behavior"]["system_break_credit_enabled"] = True
                app.is_break = True
                app._break_ready_to_return = False
                app._active_break_seconds = 300
                app.stats.mark_break_started()
                app.timer_engine.begin_break(300)
                app._runtime_continuity.notify("lock")
                clock[0] += duration
                app._runtime_continuity.notify("unlock")
                app._tick()
                self.assertEqual(app.is_break, bool(remaining))
                if remaining:
                    self.assertEqual(app.timer_engine.remaining_seconds(), remaining)
                    self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 0)
                    clock[0] += remaining
                    app._tick()
                self.assertFalse(app.is_break)
                app._show_break_ready.assert_not_called()
                self.assertEqual(app.stats.snapshot()["scheduled_breaks_completed"], 1)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)

    def test_afk_after_resume_cannot_credit_overnight_absence(self):
        with tempfile.TemporaryDirectory() as directory:
            app, clock = self.runtime(directory)
            app.config["behavior"].update(afk_enabled=True, afk_credit_enabled=True)
            app._runtime_continuity.notify("suspend")
            clock[0] += 8 * 3600
            app._runtime_continuity.notify("resume")
            app._tick()
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=8 * 3600):
                app._tick()
            self.assertEqual(app._afk_start_time, clock[0])
            clock[0] += 1
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                app._tick()
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
            self.assertGreaterEqual(app.timer_engine.remaining_seconds(), 1799)

    def test_stop_while_away_remains_stopped_on_return(self):
        with tempfile.TemporaryDirectory() as directory:
            app, _ = self.runtime(directory)
            app._runtime_continuity.notify("lock")
            app.stop_timer()
            app._runtime_continuity.notify("unlock")
            app._tick()
            self.assertFalse(app.is_running)
            self.assertEqual(app.timer_engine.state, TimerState.STOPPED)

    def test_preview_restores_running_or_stopped_before_reset(self):
        for running in (False, True):
            with self.subTest(running=running), tempfile.TemporaryDirectory() as directory:
                app, clock = self.runtime(directory)
                if not running:
                    app.timer_engine.stop()
                app._test_break_restore_running = running
                app._test_break_restore_work_time = 20 if running else 0
                app._test_break_restore_engine = app.timer_engine.snapshot()
                app.is_test_break = app.is_break = app.is_running = True
                app.timer_engine.begin_break(10)
                before = app.stats.snapshot()
                app._runtime_continuity.notify("suspend")
                clock[0] += 3600
                app._runtime_continuity.notify("resume")
                app._tick()
                self.assertFalse(app.is_test_break)
                self.assertEqual(app.is_running, running)
                self.assertEqual(app.timer_engine.remaining_seconds(), 1800 if running else 0)
                self.assertEqual(app.stats.snapshot(), before)

    def test_unknown_input_never_extends_flow_or_awards_afk(self):
        with tempfile.TemporaryDirectory() as directory:
            app, clock = self.runtime(directory)
            app.config["behavior"].update(afk_enabled=True, flow_detection_enabled=True)
            app.trigger_break = mock.Mock()
            clock[0] += 21
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=None):
                app._tick()
            app.trigger_break.assert_called_once()
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)

    def test_fallback_with_no_tray_resets_on_input_without_wall_clock_dependency(self):
        with tempfile.TemporaryDirectory() as directory:
            app, clock = self.runtime(directory)
            app._sleep_clock_monitor = SleepClockMonitor()
            with mock.patch("breakkeeper.timer_controller.get_resume_clocks", return_value=(1000, 900)), \
                    mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=10):
                app._tick()
            clock[0] += 3600
            with mock.patch("breakkeeper.timer_controller.get_resume_clocks", return_value=(4600, 901)), \
                    mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=3610):
                app._tick()
            self.assertFalse(app.is_break)
            with mock.patch("breakkeeper.timer_controller.get_resume_clocks", return_value=(4601, 902)), \
                    mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                app._tick()
            self.assertEqual(app.timer_engine.remaining_seconds(), 1800)
            self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 0)

    def test_unknown_afk_sample_does_not_credit_a_return(self):
        with tempfile.TemporaryDirectory() as directory:
            app, clock = self.runtime(directory)
            app.config["behavior"].update(afk_enabled=True, afk_credit_enabled=True)
            app.timer_engine.pause(TimerState.AFK_PAUSED)
            app._afk_start_time = clock[0] - 3600
            self.assertTrue(app._handle_afk_state(None))
            self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)

    def test_system_return_closes_only_owned_overlays_and_cancels_their_callbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            app, _ = self.runtime(directory)
            app.show_notification_custom = type(app).show_notification_custom.__get__(app)
            root = tk.Tk()
            root.withdraw()
            app.root = root
            app.config["notification_duration_seconds"] = 1
            original = tk.Toplevel.__init__
            def hidden_toplevel(window, *args, **kwargs):
                original(window, *args, **kwargs)
                window.withdraw()
                window.attributes = mock.Mock()
            owned_callbacks = []
            try:
                with mock.patch("breakkeeper.ui.tk.Toplevel.__init__", new=hidden_toplevel), \
                        mock.patch("breakkeeper.ui.apply_window_icon"), \
                        mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[
                            SimpleNamespace(x=0, y=0, width=800, height=600)]):
                    foreign = tk.Toplevel(root)
                    foreign_after = foreign.after(10000, lambda: None)
                    initial_callbacks = set(root.tk.splitlist(root.tk.call("after", "info")))
                    with mock.patch("breakkeeper.win_utils.get_idle_seconds", return_value=0), mock.patch.object(app, "_break_protection", return_value=None):
                        app.show_notification(30)
                        app.show_notification_custom("Przerwa za 30 sekund. Zapisz swoją pracę.")
                    overlays = list(app.overlay_windows)
                    overlay_callbacks = set(root.tk.splitlist(root.tk.call("after", "info"))) - initial_callbacks
                    self.assertEqual(len(overlays), len(placement.get_work_areas()))
                    self.assertEqual(len(overlay_callbacks), 1)
                    for callback in overlay_callbacks:
                        command = root.tk.call("after", "info", callback)[0]
                        owner = next(window for window in overlays if command in window._tclCommands)
                        owned_callbacks.append((owner, callback))
                    owned_callbacks.append((foreign, foreign_after))
                    app._runtime_continuity.notify("lock")
                    app._runtime_continuity.notify("unlock")
                    app._tick()
                    self.assertEqual(app.timer_engine.remaining_seconds(), 1800)
                    self.assertEqual(app.overlay_windows, [])
                    self.assertTrue(all(not window.winfo_exists() for window in overlays))
                    pending = set(root.tk.splitlist(root.tk.call("after", "info")))
                    self.assertTrue(overlay_callbacks.isdisjoint(pending))
                    self.assertIn(foreign_after, pending)
                    self.assertTrue(foreign.winfo_exists())
                    # Early destruction is idempotent, including repeated reset.
                    for overlay in overlays:
                        app._destroy_overlay(overlay)
                    app._reset_after_system_return()
                    root.update()
            finally:
                for owner, callback in owned_callbacks:
                    owner.after_cancel(callback)
                root.destroy()

    @unittest.skipUnless(sys.platform == "win32", "Windows API boundary")
    def test_native_listener_owned_window_dispatch_registration_cleanup_and_cost(self):
        received = []
        icon = native_tray.Icon("Przerywnik isolated lifecycle test", Image.new("RGBA", (32, 32)),
                                "Lifecycle test", native_tray.Menu(), on_system_event=received.append)
        errors = []
        def run():
            try:
                icon.run()
            except Exception as exc:
                errors.append(repr(exc))
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            self.assertTrue(icon.ready_event.wait(5), "Native window startup timed out")
            self.assertEqual(errors, [])
            self.assertTrue(icon.session_notifications_registered)
            send = ctypes.WinDLL("user32").SendMessageW
            send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
            send.restype = ctypes.c_ssize_t
            # Messages go ONLY to our HWND; no system power/session operation.
            for message, code in ((native_tray.WM_POWERBROADCAST, 4),
                                  (native_tray.WM_POWERBROADCAST, 18),
                                  (native_tray.WM_WTSSESSION_CHANGE, 7),
                                  (native_tray.WM_POWERBROADCAST, 7),
                                  (native_tray.WM_WTSSESSION_CHANGE, 8)):
                send(icon._hwnd, message, code, 0)
            self.assertEqual(received, ["suspend", "resume_automatic", "lock", "resume", "unlock"])
            cpu, wall = time.process_time(), time.perf_counter()
            time.sleep(2)
            idle_cpu, idle_wall = time.process_time() - cpu, time.perf_counter() - wall
            cpu, wall = time.process_time(), time.perf_counter()
            sample_monitor = SleepClockMonitor()
            offsets = []
            for _ in range(20000):
                idle = win_utils.get_idle_seconds()
                clocks = win_utils.get_resume_clocks()
                self.assertEqual(sample_monitor.observe(clocks, idle), (False, False))
                if clocks is not None:
                    offsets.append(clocks[0] - clocks[1])
            print("LIFECYCLE_API_COST " + json.dumps({
                "idle_listener_observation_wall_seconds": idle_wall,
                "idle_listener_process_cpu_seconds": idle_cpu,
                "complete_tick_samples": 20000, "sample_batch_wall_seconds": time.perf_counter() - wall,
                "sample_batch_process_cpu_seconds": time.process_time() - cpu,
                "clock_offset_span_seconds": max(offsets) - min(offsets),
                "scope": "isolated process, no microphone/hooks; not whole app CPU or end-user sleep proof",
            }))
        finally:
            icon.stop()
            thread.join(5)
        self.assertFalse(thread.is_alive(), "Owned listener did not stop")
        self.assertFalse(icon.session_notifications_registered)
        self.assertIsNone(icon._hwnd)
        self.assertEqual(errors, [])

    @unittest.skipUnless(sys.platform == "win32", "Windows API boundary")
    def test_native_missing_icon_and_failed_session_registration_keep_owned_loop(self):
        received = []
        icon = native_tray.Icon("Przerywnik unavailable tray test", Image.new("RGBA", (32, 32)),
                                "Lifecycle test", native_tray.Menu(), on_system_event=received.append)
        errors = []
        def run():
            try:
                icon.run()
            except Exception as exc:
                errors.append(repr(exc))
        with mock.patch.object(native_tray.wtsapi32, "WTSRegisterSessionNotification", return_value=0), \
                mock.patch.object(native_tray.wtsapi32, "WTSUnRegisterSessionNotification") as unregister, \
                mock.patch.object(icon, "_add_icon", return_value=False), \
                self.assertLogs("breakkeeper.native_tray", level="WARNING") as warnings:
            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            try:
                self.assertTrue(icon.ready_event.wait(5))
                self.assertFalse(icon.visible)
                self.assertFalse(icon.session_notifications_registered)
                self.assertTrue(thread.is_alive())
                native_tray.user32.PostMessageW(icon._hwnd, native_tray.WM_POWERBROADCAST, 7, 0)
            finally:
                icon.stop()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertIsNone(icon._hwnd)
            self.assertEqual(errors, [])
            self.assertEqual(received, ["resume"])
            self.assertEqual(len(warnings.output), 2)
            unregister.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows API boundary")
    def test_native_input_failure_returns_unknown(self):
        with mock.patch.object(ctypes.windll.user32, "GetLastInputInfo", return_value=0):
            self.assertIsNone(win_utils.get_idle_seconds())
        with mock.patch.object(win_utils._resume_kernel32, "QueryUnbiasedInterruptTime", return_value=0):
            self.assertIsNone(win_utils.get_resume_clocks())
        with mock.patch.object(win_utils._resume_kernel32, "GetTickCount64", side_effect=[1000, 1100]):
            self.assertIsNone(win_utils.get_resume_clocks())
