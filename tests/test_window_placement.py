from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from breakkeeper import window_placement as placement
from breakkeeper.window_placement import (
    Rect, WindowPlacement, WorkArea, center_rect, choose_work_area,
    apply_placement, capture_placement, clamp_rect, restore_placement,
)


class WindowPlacementTests(unittest.TestCase):
    def setUp(self):
        self.left = WorkArea("LEFT", Rect(-1920, 0, 0, 1080), Rect(-1920, 0, 0, 1040), 96)
        self.primary = WorkArea("MAIN", Rect(0, 0, 2560, 1440), Rect(0, 0, 2560, 1400), 144, True)

    def test_clamp_preserves_negative_coordinates_inside_left_work_area(self):
        fitted = clamp_rect(Rect(-2100, 1000, -1500, 1300), self.left.work)
        self.assertEqual(fitted, Rect(-1920, 740, -1320, 1040))

    def test_clamp_shrinks_only_when_window_exceeds_work_area(self):
        self.assertEqual(clamp_rect(Rect(-20, -30, 1000, 900), Rect(0, 0, 500, 400)),
                         Rect(0, 0, 500, 400))

    def test_center_places_first_window_in_work_area_with_negative_origin(self):
        self.assertEqual(center_rect(800, 600, self.left.work),
                         Rect(-1360, 220, -560, 820))

    def test_saved_monitor_is_used_when_present_and_dpi_scales_size(self):
        saved = WindowPlacement(Rect(-1800, 100, -1000, 700), dpi=96, device="LEFT")
        rect, monitor = restore_placement(saved, [self.left, self.primary])
        self.assertEqual(monitor, self.left)
        self.assertEqual(rect, Rect(-1800, 100, -1000, 700))

    def test_removed_monitor_falls_back_to_nearest_and_scales_size(self):
        saved = WindowPlacement(Rect(-1800, 100, -1000, 700), dpi=96, device="REMOVED")
        rect, monitor = restore_placement(saved, [self.primary])
        self.assertEqual(monitor, self.primary)
        self.assertEqual(rect, Rect(0, 100, 1200, 1000))

    def test_missing_monitor_returns_no_restoration(self):
        self.assertIsNone(restore_placement(WindowPlacement(Rect(1, 2, 300, 200)), []))

    def test_monitor_selection_prefers_largest_intersection_then_nearest(self):
        self.assertEqual(choose_work_area(Rect(-300, 100, 100, 300), [self.left, self.primary]), self.left)
        self.assertEqual(choose_work_area(Rect(-5000, 100, -4900, 200), [self.left, self.primary]), self.left)

    def test_capture_uses_outer_window_rectangle_dpi_and_monitor(self):
        rect = Rect(-1700, 120, -900, 720)
        with mock.patch.object(placement, "root_window_handle", return_value=77) as root, \
                mock.patch.object(placement, "window_rect", return_value=rect) as read_rect, \
                mock.patch.object(placement, "window_dpi", return_value=120) as read_dpi:
            saved = capture_placement(11, [self.left, self.primary])
        root.assert_called_once_with(11)
        read_rect.assert_called_once_with(77)
        read_dpi.assert_called_once_with(77)
        self.assertEqual(saved, WindowPlacement(rect, 120, "LEFT"))

    def test_center_discards_stale_compositor_coordinates_before_moving(self):
        outer = Rect(100, 100, 900, 700)
        with mock.patch.object(placement, "root_window_handle", return_value=77), \
                mock.patch.object(placement, "window_rect", return_value=outer), \
                mock.patch.object(placement, "visible_window_rect", side_effect=[Rect(-1900, 10, -1100, 610), Rect(107, 100, 893, 693)]), \
                mock.patch.object(placement, "window_dpi", return_value=96), \
                mock.patch.object(placement, "_flush_compositor") as flush, \
                mock.patch.object(placement, "apply_placement", return_value=True) as move:
            self.assertTrue(placement.center_window(11, self.left))
        flush.assert_called_once_with()
        desired = center_rect(786, 593, self.left.work)
        move.assert_called_once_with(11, Rect(desired.left - 7, desired.top, desired.right + 7, desired.bottom + 7))

    def test_center_persistent_stale_frame_uses_outer_frame_without_unbounded_retry(self):
        outer = Rect(100, 100, 900, 700)
        with mock.patch.object(placement, "root_window_handle", return_value=77), \
                mock.patch.object(placement, "window_rect", return_value=outer), \
                mock.patch.object(placement, "visible_window_rect", return_value=Rect(-1900, 10, -1100, 610)), \
                mock.patch.object(placement, "window_dpi", return_value=96), \
                mock.patch.object(placement, "_flush_compositor") as flush, \
                mock.patch.object(placement, "apply_placement", return_value=False) as move:
            self.assertFalse(placement.center_window(11, self.left))
        flush.assert_called_once_with()
        move.assert_called_once_with(11, center_rect(800, 600, self.left.work))

    @unittest.skipUnless(hasattr(placement.ctypes, "WinDLL"), "Win32 API only")
    def test_apply_sets_full_outer_frame_rectangle_without_activation_or_z_order(self):
        user32 = mock.MagicMock()
        user32.GetAncestor.return_value = 88
        user32.SetWindowPos.return_value = 1
        with mock.patch.object(placement.sys, "platform", "win32"), \
                mock.patch.object(placement.ctypes, "WinDLL", return_value=user32):
            result = apply_placement(55, Rect(-1500, 40, -700, 640))
        self.assertTrue(result)
        args = user32.SetWindowPos.call_args.args
        self.assertEqual(tuple(args[2:6]), (-1500, 40, 800, 600))
        self.assertEqual(args[6], 0x0014)
        user32.GetAncestor.assert_called_once()

    @unittest.skipUnless(hasattr(placement.ctypes, "WinDLL"), "Win32 API only")
    def test_passthrough_style_is_set_and_verified_on_outer_window(self):
        api = mock.MagicMock()
        api.GetWindowLongPtrW.side_effect = [0x40000, 0x080800A0]
        api.SetWindowLongPtrW.return_value = 0x40000
        with mock.patch.object(placement.sys, "platform", "win32"), \
                mock.patch.object(placement.ctypes, "WinDLL", return_value=api), \
                mock.patch.object(placement, "root_window_handle", return_value=77):
            self.assertTrue(placement.prepare_passthrough_window(11))
        api.SetWindowLongPtrW.assert_called_once_with(77, -20, 0x080800A0)
        api.SetLayeredWindowAttributes.assert_called_once_with(77, 0, 255, 2)

    @unittest.skipUnless(hasattr(placement.ctypes, "WinDLL"), "Win32 API only")
    def test_passthrough_fails_when_opacity_cannot_be_set(self):
        api = mock.MagicMock()
        api.GetWindowLongPtrW.side_effect = [0x40000, 0x080800A0]
        api.SetWindowLongPtrW.return_value = 0x40000
        api.SetLayeredWindowAttributes.return_value = 0
        with mock.patch.object(placement.sys, "platform", "win32"), \
                mock.patch.object(placement.ctypes, "WinDLL", return_value=api), \
                mock.patch.object(placement, "root_window_handle", return_value=77):
            self.assertFalse(placement.prepare_passthrough_window(11))

    @unittest.skipUnless(hasattr(placement.ctypes, "WinDLL"), "Win32 API only")
    def test_passthrough_fails_if_windows_does_not_keep_styles(self):
        api = mock.MagicMock()
        api.GetWindowLongPtrW.side_effect = [0, 0]
        api.SetWindowLongPtrW.return_value = 1
        with mock.patch.object(placement.sys, "platform", "win32"), \
                mock.patch.object(placement.ctypes, "WinDLL", return_value=api), \
                mock.patch.object(placement, "root_window_handle", return_value=77):
            self.assertFalse(placement.prepare_passthrough_window(11))

    def test_passthrough_counter_uses_break_colors_and_maps_without_deiconify(self):
        from breakkeeper import ui
        for background, foreground in (("#f4f6f4", "#303b34"), ("#050505", "white")):
            with self.subTest(background=background):
                monitor = SimpleNamespace(x=0, y=0, width=1920)
                app = SimpleNamespace(root=object(), _break_bg_color=lambda: background,
                                      _break_fg=lambda _color: foreground)
                window = mock.MagicMock()
                with mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[monitor]), \
                        mock.patch("breakkeeper.break_view.is_primary_monitor", return_value=True), \
                        mock.patch.object(ui.tk, "Toplevel", return_value=window), \
                        mock.patch.object(ui.tk, "Label") as label, \
                        mock.patch.object(ui.placement, "prepare_passthrough_window", return_value=True):
                    self.assertTrue(ui.BreakEnforcerApp._show_pass_through_break(app))
                window.configure.assert_called_once_with(bg=background)
                self.assertEqual(label.call_count, 2)
                for call in label.call_args_list:
                    self.assertEqual((call.kwargs["bg"], call.kwargs["fg"]), (background, foreground))
                window.state.assert_called_once_with("normal")
                window.deiconify.assert_not_called()


if __name__ == "__main__":
    unittest.main()
