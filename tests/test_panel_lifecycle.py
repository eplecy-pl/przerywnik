from unittest import TestCase, mock
from test_status_panel import status_app
from breakkeeper.timer_engine import TimerState
from breakkeeper.presets import PRESET_LABELS
from breakkeeper import window_placement as placement, win_utils
import time
import os
from unittest import skipUnless


class PanelLifecycleTests(TestCase):
    def test_window_initializes_hidden_before_application_configure_binding(self):
        import customtkinter as ctk
        original = ctk.CTk.update
        observations = []
        def initialize(root):
            observations.append((root.state(), root.attributes("-alpha"), root.bind("<Configure>")))
            return original(root)
        with mock.patch.object(ctk.CTk, "update", side_effect=initialize, autospec=True):
            with status_app(prepare_settings=False):
                pass
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0][:2], ("withdrawn", 0.0))
        self.assertNotIn("_on_root_configure", observations[0][2])

    def observe_real_mainloop(self, app, *, reveal=False):
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL("user32")
        api.IsWindowVisible.argtypes = [wintypes.HWND]
        states = []
        def observe():
            states.append((app.root.state(), bool(api.IsWindowVisible(placement.root_window_handle(app.root.winfo_id())))))
            if reveal:
                app.show_window()
                app.root.after(100, observe_after_reveal)
            else:
                app.root.quit()
        def observe_after_reveal():
            states.append((app.root.state(), bool(api.IsWindowVisible(placement.root_window_handle(app.root.winfo_id())))))
            app.root.quit()
        app.root.after(100, observe)
        watchdog = app.root.after(3000, app.root.quit)
        try:
            app.run()
        finally:
            app.root.after_cancel(watchdog)
        return states

    def test_completed_profile_stays_visible_inside_real_mainloop(self):
        with status_app(prepare_settings=False) as app:
            self.assertEqual(self.observe_real_mainloop(app), [("normal", True)])
            with mock.patch.object(app.root, "update") as dispatch:
                app.root.withdraw()
                app.show_window()
            dispatch.assert_not_called()

    def test_autostart_stays_hidden_until_explicit_reveal_in_real_mainloop(self):
        with mock.patch("sys.argv", ["przerywnik.pyw", "--autostart"]):
            with status_app(prepare_settings=False, initial_config={"autorun": {"start_timer_on_launch": False}}) as app:
                self.assertEqual(self.observe_real_mainloop(app, reveal=True), [("withdrawn", False), ("normal", True)])

    def test_failed_native_placement_does_not_claim_ready_or_leave_panel_hidden(self):
        with status_app(prepare_settings=False) as app:
            app.root.withdraw()
            app._panel_boot_shown = False
            app._panel_position_ready = False
            with mock.patch.object(placement, "center_window", return_value=False), mock.patch.object(placement, "apply_placement", return_value=False):
                app._show_panel_positioned()
            self.assertFalse(app._panel_position_ready)
            self.assertEqual(self.observe_real_mainloop(app), [("normal", True)])

    def test_native_messagebox_centers_on_workarea_of_shifted_parent(self):
        import ctypes
        from ctypes import wintypes
        with status_app() as app:
            app.root.update()
            areas = placement.get_work_areas()
            saved = placement.capture_placement(app.root.winfo_id(), areas)
            monitor = placement.choose_work_area(saved.rect, areas)
            placement.apply_placement(app.root.winfo_id(), placement.Rect(monitor.work.left + 15, monitor.work.top + 15, monitor.work.left + saved.rect.width + 15, monitor.work.top + saved.rect.height + 15))
            app.root.update()
            original = placement.center_window
            observed = []
            api = ctypes.WinDLL("user32")
            api.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            timer_type = ctypes.WINFUNCTYPE(None, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, wintypes.DWORD)
            api.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, timer_type]
            api.SetTimer.restype = ctypes.c_size_t
            api.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
            area_for_timer = [monitor.work]
            phases = []
            center_enabled = [False]
            @timer_type
            def measure_after_paint(hwnd, _message, timer_id, _time):
                phases.append(("timer_enter", time.monotonic()))
                api.KillTimer(hwnd, timer_id)
                observed.append((placement.visible_window_rect(hwnd), area_for_timer[0]))
                phases.append(("measured", time.monotonic()))
                # Tcl/Windows dialog variants need not handle WM_COMMAND/IDOK.
                api.PostMessageW(hwnd, 0x0010, 0, 0)
            def center_and_close(hwnd, area, **options):
                phases.append(("center_enter", time.monotonic()))
                result = original(hwnd, area, **options) if center_enabled[0] else False
                phases.append(("center_exit", time.monotonic()))
                area_for_timer[0] = area.work
                self.assertTrue(api.SetTimer(hwnd, 9231, 100, measure_after_paint))
                return result
            with mock.patch.object(placement, "center_window", side_effect=center_and_close):
                for enabled in (False, True):
                    center_enabled[0] = enabled
                    phases.clear()
                    started = time.monotonic()
                    app._messagebox("showinfo", "Przerywnik — test położenia", "Izolowany test własnego okna.")
                    print("NATIVE_MESSAGEBOX_SECONDS", enabled, time.monotonic() - started)
                    print("NATIVE_MESSAGEBOX_PHASES", [(name, at-started) for name, at in phases])
                    # The native modal lifecycle is measured against a no-move
                    # control; only our activation callback has a UI budget.
                    self.assertLess(phases[1][1] - phases[0][1], 1)
            self.assertEqual(len(observed), 2)
            rect, work = observed[-1]
            self.assertLessEqual(abs((rect.left + rect.right - work.left - work.right) / 2), 1)
            self.assertLessEqual(abs((rect.top + rect.bottom - work.top - work.bottom) / 2), 1)

    def assert_visible_centered(self, window, monitor):
        rect = placement.visible_window_rect(window.winfo_id())
        dx = (rect.left + rect.right - monitor.work.left - monitor.work.right) / 2
        dy = (rect.top + rect.bottom - monitor.work.top - monitor.work.bottom) / 2
        print("VISIBLE_CENTER", window.title(), rect, monitor.work, "delta", dx, dy)
        self.assertLessEqual(abs(dx), 1)
        self.assertLessEqual(abs(dy), 1)

    def test_initial_panel_and_popup_visible_frames_center_on_monitor_workarea(self):
        with status_app() as app:
            app.root.update()
            areas = placement.get_work_areas()
            first = placement.capture_placement(app.root.winfo_id(), areas)
            monitor = placement.choose_work_area(first.rect, areas)
            self.assert_visible_centered(app.root, monitor)
            time.sleep(.25)
            app.root.update()
            self.assert_visible_centered(app.root, monitor)
            shifted = placement.Rect(monitor.work.left + 15, monitor.work.top + 15, monitor.work.left + 15 + first.rect.width, monitor.work.top + 15 + first.rect.height)
            placement.apply_placement(app.root.winfo_id(), shifted)
            app.root.update()
            app.show_about_dialog()
            app.root.update()
            self.assert_visible_centered(app._about_dialog, monitor)
            app._about_dialog.destroy()
            from breakkeeper.wizard import FirstRunWizard
            wizard = FirstRunWizard(app)
            try:
                app.root.update()
                wizard_monitor = placement.choose_work_area(placement.visible_window_rect(wizard.winfo_id()), areas)
                self.assert_visible_centered(wizard, wizard_monitor)
            finally:
                wizard.destroy()

    def test_tray_hides_worked_counter_but_preserves_it_after_snooze(self):
        with status_app() as app:
            now = [1000.0]
            app.timer_engine.clock = lambda: now[0]
            app.start_timer(show_choice_dialog=False)
            now[0] += 100
            app.timer_engine.tick()
            app.timer_engine.begin_break(120)
            app.is_break = True
            app.snooze_break(30)
            app._publish_tray_snapshot()
            self.assertEqual(app.timer_engine.worked_seconds, 100)
            self.assertEqual(app._tray_snapshot[0], "Do przerwy: 00:30")
            self.assertNotIn("Przepracowano", " ".join(app._tray_snapshot))
            app.stop_timer()
            app._publish_tray_snapshot()
            self.assertEqual(app._tray_snapshot[1], "Licznik zatrzymany")
    def test_native_outer_rectangle_cycles_and_restart(self):
        with status_app() as app:
            app.root.update()
            monitors = placement.get_work_areas()
            self.assertTrue(monitors)
            print("NATIVE_MONITORS", [(m.device, m.bounds, m.work, m.dpi) for m in monitors])
            for monitor in monitors:
                target = placement.center_rect(650, 620, monitor.work)
                self.assertTrue(placement.apply_placement(app.root.winfo_id(), target))
                app.root.update()
                baseline = placement.capture_placement(app.root.winfo_id(), monitors).rect
                for _ in range(4):
                    app.root.withdraw()
                    app.show_window()
                    app.root.update()
                    self.assertEqual(placement.capture_placement(app.root.winfo_id(), monitors).rect, baseline)
            persisted = app.config_manager.load()
        with status_app(initial_config=persisted) as restarted:
            restarted.root.update()
            primary = next(m for m in monitors if m.primary)
            self.assert_visible_centered(restarted.root, primary)
            import customtkinter as ctk
            scale = ctk.ScalingTracker.get_window_scaling(restarted.root)
            outer = placement.window_rect(placement.root_window_handle(restarted.root.winfo_id()))
            actual = (restarted.root.winfo_width(), restarted.root.winfo_height())
            borders = (outer.width - actual[0], outer.height - actual[1])
            for value, target, available, border in zip(actual, (660, 820),
                                                        (primary.work.width, primary.work.height), borders):
                expected = min(target, int((available - border) / scale)) * scale
                self.assertLessEqual(abs(value - expected), 1)

    @skipUnless(os.environ.get("PRZERYWNIK_FOREGROUND_TEST") == "1", "Requires exclusive foreground; run separately with PRZERYWNIK_FOREGROUND_TEST=1")
    def test_real_foreground_detector_on_owned_window(self):
        with status_app() as app:
            import subprocess
            import sys
            import tkinter as tk
            # The panel normally fits inside the work area, excluding the taskbar.
            # Only this fixture must be allowed to cover the physical display.
            tk.Wm.wm_maxsize(app.root, app.root.tk.call("winfo", "screenwidth", "."),
                             app.root.tk.call("winfo", "screenheight", "."))
            app.root.title("Przerywnik — test pełnego ekranu")
            for mode, expected in (("normal", False), ("zoomed", False), ("fullscreen", True)):
                app.root.state("zoomed" if mode == "zoomed" else "normal")
                app.root.update()
                app.root.attributes("-fullscreen", mode == "fullscreen")
                app.root.lift()
                app.root.focus_force()
                app.root.update()
                until = time.monotonic() + 30
                while win_utils._fullscreen_user32.GetForegroundWindow() != placement.root_window_handle(app.root.winfo_id()) and time.monotonic() < until:
                    app.root.update()
                    time.sleep(.1)
                self.assertEqual(win_utils._fullscreen_user32.GetForegroundWindow(), placement.root_window_handle(app.root.winfo_id()))
                # This process must ignore its own panel. A second process sees a presentation.
                self.assertFalse(win_utils.is_foreground_window_fullscreen(), mode)
                probe = subprocess.check_output([
                    sys.executable, "-B", "-c",
                    "from breakkeeper import win_utils as w; "
                    "print(w._fullscreen_user32.GetForegroundWindow(), int(w.is_foreground_window_fullscreen()))"
                ], text=True, timeout=10)
                hwnd, fullscreen = map(int, probe.strip().splitlines()[-1].split())
                self.assertEqual(hwnd, placement.root_window_handle(app.root.winfo_id()))
                self.assertEqual(bool(fullscreen), expected, (
                    mode, placement.window_rect(hwnd), win_utils._fullscreen_user32.IsZoomed(hwnd),
                    app.root.winfo_geometry(), app.root.attributes("-fullscreen")))
            app.root.attributes("-fullscreen", False)

    def test_rhythm_keeps_pause_and_explicit_snooze(self):
        with status_app() as app:
            now = [1000.0]
            app.timer_engine.clock = lambda: now[0]
            app.start_timer(show_choice_dialog=False)
            now[0] += 600
            app.timer_engine.pause(TimerState.AFK_PAUSED)
            app.change_preset_from_menu(PRESET_LABELS["pomodoro"])
            self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
            self.assertEqual(app.work_time_left, 900)
            app.timer_engine.resume_work()
            app._status_snoozed = True
            app.timer_engine.start_work(30)
            app.change_preset_from_menu(PRESET_LABELS["bhp_60_5"])
            self.assertEqual(app.work_time_left, 30)
            self.assertTrue(app._status_snoozed)

    def test_hide_show_preserves_position_without_saving_settings_draft(self):
        with status_app() as app:
            app.root.update()
            app.work_time_var.set("47")
            app.root.geometry("650x620+100+80")
            app.root.update()
            before = placement.capture_placement(app.root.winfo_id(), placement.get_work_areas()).rect
            stored = app.config_manager.load()
            self.assertEqual(stored["work_time_minutes"], 30)
            self.assertIsNone(stored["appearance"]["panel_position"])
            self.assertTrue(app.settings_dirty())
            app.root.withdraw()
            app.show_window()
            app.root.update()
            self.assertTrue(app.root.winfo_viewable())
            self.assertEqual(placement.capture_placement(app.root.winfo_id(), placement.get_work_areas()).rect, before)
            self.assertTrue(app.settings_dirty())

    def test_close_preference_dispatch_and_single_question(self):
        with status_app() as app:
            app.config["appearance"]["panel_close_action"] = "hide"
            with mock.patch.object(app, "minimize_to_tray") as hide:
                app.request_close()
                hide.assert_called_once()
            app.config["appearance"]["panel_close_action"] = "quit"
            with mock.patch.object(app, "quit_app") as quit_app:
                app.request_close()
                quit_app.assert_called_once()
            app.config["appearance"]["panel_close_action"] = "ask"
            with mock.patch.object(app, "minimize_to_tray") as hide:
                app.request_close()
                app.request_close()
                self.assertEqual(hide.call_count, 2)
                self.assertFalse(hasattr(app, "_close_dialog"))
