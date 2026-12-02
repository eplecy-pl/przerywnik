from unittest import TestCase, mock

from breakkeeper import window_placement as placement


class NotificationPlacementTests(TestCase):
    def test_visible_frame_centered_on_negative_monitor_without_resize(self):
        area = placement.WorkArea("left", placement.Rect(-1920, -100, 0, 980),
                                  placement.Rect(-1920, -60, 0, 980), dpi=144)
        outer = placement.Rect(-1100, 100, -680, 220)
        visible = placement.Rect(-1090, 108, -690, 212)
        with mock.patch.object(placement, "root_window_handle", return_value=42), \
             mock.patch.object(placement, "window_rect", return_value=outer), \
             mock.patch.object(placement, "visible_window_rect", return_value=visible), \
             mock.patch.object(placement, "window_dpi", return_value=144), \
             mock.patch.object(placement, "move_window", return_value=True) as move:
            self.assertTrue(placement.align_notification_window(9, area))
        move.assert_called_once_with(42, -1170, -88)

    def test_unavailable_window_and_stale_frame_fail_closed(self):
        area = placement.WorkArea("main", placement.Rect(0, 0, 1920, 1080),
                                  placement.Rect(0, 0, 1920, 1040))
        for outer, visible in ((None, None), (placement.Rect(0, 0, 400, 100), placement.Rect(500, 0, 900, 100))):
            with self.subTest(outer=outer), \
                 mock.patch.object(placement, "root_window_handle", return_value=42), \
                 mock.patch.object(placement, "window_rect", return_value=outer), \
                 mock.patch.object(placement, "visible_window_rect", return_value=visible), \
                 mock.patch.object(placement, "window_dpi", return_value=96), \
                 mock.patch.object(placement, "_flush_compositor"), \
                 mock.patch.object(placement, "move_window") as move:
                self.assertFalse(placement.align_notification_window(9, area))
                move.assert_not_called()
