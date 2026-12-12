"""Grouped native toasts: one emission, copies on every screen, no input injection."""
import ctypes
from ctypes import wintypes
from unittest import TestCase, mock
from breakkeeper import ui, window_placement as placement
from test_status_panel import status_app
from test_settings_viewport import settle


class NotificationOverlayTests(TestCase):
    def setUp(self):
        self.enterContext(mock.patch("breakkeeper.win_utils.get_idle_seconds", return_value=0))
        self.enterContext(mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False))

    def areas(self):
        return [placement.WorkArea('primary', placement.Rect(0, 0, 1920, 1080), placement.Rect(0, 40, 1920, 1040), 96, True),
                placement.WorkArea('left', placement.Rect(-1920, -100, 0, 980), placement.Rect(-1920, -60, 0, 940), 192)]

    def assert_position(self, window):
        area = window._breakkeeper_area
        rect = placement.visible_window_rect(placement.root_window_handle(window.winfo_id()))
        self.assertLessEqual(abs((rect.left+rect.right)-(area.bounds.left+area.bounds.right)), 1)
        self.assertEqual(rect.top, area.bounds.top+20)
        return rect

    def test_cold_and_warm_first_reveal_and_redraw_stay_centered_on_each_screen(self):
        for cold in range(2):
            with self.subTest(cold=cold), status_app(prepare_settings=False) as app:
                native = ctypes.WinDLL('user32', use_last_error=True)
                native.GetForegroundWindow.restype = wintypes.HWND
                native.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
                native.GetWindowLongPtrW.restype = ctypes.c_ssize_t
                foreground = native.GetForegroundWindow()
                first_frames = []
                original = ui.tk.Toplevel.attributes
                def attributes(window, *args, **kwargs):
                    if args == ('-alpha', 0.88):
                        first_frames.append((window, self.assert_position(window)))
                    return original(window, *args, **kwargs)
                with mock.patch.object(placement, 'get_work_areas', return_value=self.areas()), mock.patch.object(ui.tk.Toplevel, 'attributes', new=attributes), mock.patch.object(app, '_play_sound') as sound:
                    for index, message in enumerate(('Przerwa za 30 sekund', 'Powrót z prezentacji. Masz 30 s na zapisanie pracy.', 'Przerwa odłożona o 10 s, bo nadal pracujesz.')):
                        old = tuple(app.overlay_windows)
                        if index == 0:
                            app.show_notification(30)
                        else:
                            app.show_notification_custom(message)
                        self.assertEqual(len(app.overlay_windows), 2)
                        self.assertTrue(all(not window.winfo_exists() for window in old))
                        settle(app.root)
                        current_frames = first_frames[-2:]
                        self.assertEqual(len(current_frames), 2)
                        for window, first in current_frames:
                            self.assertEqual(self.assert_position(window), first)
                            style = native.GetWindowLongPtrW(placement.root_window_handle(window.winfo_id()), -20)
                            self.assertTrue(style & 0x08000000)
                        self.assertEqual(native.GetForegroundWindow(), foreground)
                        self.assertEqual(sound.call_count, index+1)
                        self.assertEqual(sum(getattr(w, '_breakkeeper_close_after_id', None) is not None for w in app.overlay_windows), 1)
                        heights = [w._breakkeeper_rect.height for w in app.overlay_windows]
                        self.assertGreater(heights[1], heights[0]*1.7)
                    copies = tuple(app.overlay_windows)
                    callback = copies[0]._breakkeeper_close_after_id
                    app._destroy_overlay(copies[1])
                    self.assertEqual(app.overlay_windows, [])
                    self.assertTrue(all(not w.winfo_exists() for w in copies))
                    self.assertNotIn(callback, app.root.tk.call('after', 'info'))

    def test_replacement_during_reveal_never_revives_old_copies(self):
        with status_app(prepare_settings=False) as app:
            original = ui.tk.Toplevel.attributes
            replaced = []
            def attributes(window, *args, **kwargs):
                result = original(window, *args, **kwargs)
                if args == ('-alpha', 0.88) and not replaced:
                    replaced.append(window)
                    app.show_notification_custom('Nowa wiadomość', sound=False)
                return result
            with mock.patch.object(placement, 'get_work_areas', return_value=self.areas()), mock.patch.object(ui.tk.Toplevel, 'attributes', new=attributes):
                app.show_notification_custom('Zastępowana wiadomość', sound=False)
                settle(app.root)
            self.assertEqual(len(app.overlay_windows), 2)
            self.assertTrue(all(w._breakkeeper_message == 'Nowa wiadomość' for w in app.overlay_windows))
            self.assertFalse(replaced[0].winfo_exists())
            app._destroy_overlay(app.overlay_windows[0])

    def test_second_monitor_failure_never_reveals_partial_group(self):
        with status_app(prepare_settings=False) as app:
            reveals = []
            original = ui.tk.Toplevel.attributes
            def attributes(window, *args, **kwargs):
                if args == ('-alpha', 0.88):
                    reveals.append(window)
                return original(window, *args, **kwargs)
            with mock.patch.object(placement, 'get_work_areas', return_value=self.areas()), mock.patch.object(placement, 'align_notification_window', side_effect=[True, False]), mock.patch.object(ui.tk.Toplevel, 'attributes', new=attributes):
                app.show_notification_custom('Wiadomość', sound=False)
            self.assertEqual(reveals, [])
            self.assertEqual(app.overlay_windows, [])
            self.assertEqual(app.status_lbl.cget('text'), 'Wiadomość')

    def test_unavailable_monitors_clear_group_and_keep_one_optional_sound(self):
        with status_app(prepare_settings=False) as app:
            with mock.patch.object(placement, 'get_work_areas', return_value=self.areas()):
                app.show_notification_custom('Poprzedni', sound=False)
            copies = tuple(app.overlay_windows)
            with mock.patch.object(placement, 'get_work_areas', return_value=[]), mock.patch.object(app, '_play_sound') as sound:
                app.show_notification_custom('Awaryjny')
            self.assertTrue(all(not w.winfo_exists() for w in copies))
            self.assertEqual(app.overlay_windows, [])
            self.assertEqual(app.status_lbl.cget('text'), 'Awaryjny')
            sound.assert_called_once_with('SystemAsterisk')

    def test_actual_tick_emits_flow_once_with_two_copies_and_no_extra_grant(self):
        from breakkeeper.timer_engine import TimerEngine
        from breakkeeper.win_utils import IdleSeconds
        with status_app(prepare_settings=False, initial_config={'behavior': {'afk_enabled': False, 'presentation_mode_enabled': False}}) as app:
            clock = [100.0]
            app.timer_engine = TimerEngine(lambda: clock[0])
            app.timer_engine.start_work(5)
            app.is_running = True
            app.work_time_left = 5
            app._reset_notification_tracking()
            with mock.patch.object(placement, 'get_work_areas', return_value=self.areas()), mock.patch.object(app, '_schedule_tick'), mock.patch.object(app, 'trigger_break') as due, mock.patch.object(app, '_play_sound') as sound, mock.patch.object(app, 'show_notification_custom', wraps=app.show_notification_custom) as notice:
                for now in range(101, 116):
                    clock[0] = now
                    last = min(now, 105)
                    with mock.patch('breakkeeper.timer_controller.get_idle_seconds', return_value=IdleSeconds(now-last, last*1000)):
                        app._tick()
                    if now == 105:
                        settle(app.root)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
                notice.assert_called_once_with('Przerwa odłożona o 10 s, bo nadal pracujesz.', sound=False, duration_seconds=6, expires_at=115.0)
                sound.assert_not_called()
                due.assert_called_once()
                self.assertEqual(len(app.overlay_windows), 2)
                app._destroy_overlay(app.overlay_windows[0])
                self.assertEqual(app.overlay_windows, [])
