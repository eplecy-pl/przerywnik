"""Default panel bounds on the primary work area at different DPI values."""
import unittest
from unittest.mock import Mock, patch

from breakkeeper import window_placement as placement
from breakkeeper.ui import BreakEnforcerApp


class PanelDefaultBoundsTests(unittest.TestCase):
    def setUp(self):
        self.app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        self.app.root = Mock()
        self.app.root.winfo_id.return_value = 123
        self.app.root.winfo_width.return_value = 720
        self.app.root.winfo_height.return_value = 600

    def test_small_primary_clamps_client_bounds_at_100_125_and_200_percent(self):
        primary = placement.WorkArea("MAIN", placement.Rect(0, 0, 800, 500),
                                     placement.Rect(0, 0, 800, 460), primary=True)
        side = placement.WorkArea("SIDE", placement.Rect(800, 0, 2400, 1200),
                                  placement.Rect(800, 0, 2400, 1160))
        outer = placement.Rect(20, 10, 756, 649)
        for scale in (1, 1.25, 2):
            with self.subTest(scale=scale):
                self.app.root.reset_mock()
                with patch.object(placement, "get_work_areas", return_value=[side, primary]), \
                     patch.object(placement, "root_window_handle", return_value=123), \
                     patch.object(placement, "window_rect", return_value=outer), \
                     patch.object(placement, "center_window", return_value=True) as center, \
                     patch("breakkeeper.ui.ctk.ScalingTracker.get_window_scaling", return_value=scale):
                    self.assertTrue(self.app._position_new_panel())
                width, height = int(784 / scale), int(421 / scale)
                self.app.root.minsize.assert_called_once_with(min(620, width), min(560, height))
                self.app.root.maxsize.assert_called_once_with(width, height)
                self.app.root.geometry.assert_called_once_with(f"{min(660, width)}x{min(820, height)}")
                self.assertEqual(center.call_count, 2)
                self.assertTrue(all(call.args == (123, primary) for call in center.call_args_list))

    def test_native_placement_failure_does_not_claim_success(self):
        primary = placement.WorkArea("MAIN", placement.Rect(0, 0, 800, 500),
                                     placement.Rect(0, 0, 800, 460), primary=True)
        with patch.object(placement, "get_work_areas", return_value=[primary]), \
             patch.object(placement, "center_window", return_value=False):
            self.assertFalse(self.app._position_new_panel())
        self.app.root.geometry.assert_not_called()