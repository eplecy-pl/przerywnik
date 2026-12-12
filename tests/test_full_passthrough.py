from types import SimpleNamespace
import unittest
from unittest import mock

from breakkeeper import ui
from breakkeeper.config import validate_config


class FullPassthroughTests(unittest.TestCase):
    def app(self):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app.root = mock.MagicMock()
        app._break_bg_color = lambda: "#050505"
        app._break_fg = lambda color: color
        app.break_windows = []
        return app

    def test_existing_small_timer_setting_is_preserved(self):
        config = validate_config({"behavior": {"pass_through_break": True}})
        self.assertTrue(config["behavior"]["pass_through_break"])
        self.assertFalse(config["behavior"]["full_pass_through_break"])

    def test_failed_second_monitor_destroys_all_before_showing(self):
        app = self.app()
        monitors = [SimpleNamespace(x=0, y=0, width=800, height=600),
                    SimpleNamespace(x=-800, y=0, width=800, height=600)]
        windows = [mock.MagicMock(), mock.MagicMock()]
        hotkey = mock.MagicMock()
        hotkey.start.return_value = True
        with mock.patch("breakkeeper.break_hotkey.BreakHotkey", return_value=hotkey), \
                mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=monitors), \
                mock.patch.object(ui.tk, "Toplevel", side_effect=windows), \
                mock.patch.object(ui.tk, "Label"), \
                mock.patch.object(ui.placement, "apply_placement", return_value=True), \
                mock.patch.object(ui.placement, "root_window_handle", return_value=99), \
                mock.patch.object(ui.placement, "window_rect", return_value=ui.placement.Rect(0, 0, 800, 600)), \
                mock.patch.object(ui.placement, "prepare_passthrough_window", side_effect=[True, False]):
            self.assertFalse(app._show_full_passthrough_break())
        for window in windows:
            window.state.assert_not_called()
            window.destroy.assert_called_once()
        hotkey.stop.assert_called_once()

    def test_negative_monitor_origin_is_passed_to_native_placement(self):
        app = self.app()
        monitor = SimpleNamespace(x=-1920, y=-1080, width=1920, height=1080)
        bounds = ui.placement.Rect(-1920, -1080, 0, 0)
        window = mock.MagicMock()
        window.winfo_id.return_value = 55
        hotkey = mock.MagicMock()
        hotkey.start.return_value = True
        with mock.patch("breakkeeper.break_hotkey.BreakHotkey", return_value=hotkey), \
                mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[monitor]), \
                mock.patch.object(ui.tk, "Toplevel", return_value=window), \
                mock.patch.object(ui.tk, "Label"), \
                mock.patch.object(ui.placement, "prepare_passthrough_window", return_value=True), \
                mock.patch.object(ui.placement, "apply_placement", return_value=True) as place, \
                mock.patch.object(ui.placement, "root_window_handle", return_value=99), \
                mock.patch.object(ui.placement, "window_rect", return_value=bounds):
            self.assertTrue(app._show_full_passthrough_break())
        place.assert_called_once_with(55, bounds)
        window.state.assert_called_once_with("normal")

    def test_unavailable_shortcut_never_shows_a_window(self):
        app = self.app()
        hotkey = mock.MagicMock()
        hotkey.start.return_value = False
        with mock.patch("breakkeeper.break_hotkey.BreakHotkey", return_value=hotkey), \
                mock.patch.object(ui.tk, "Toplevel") as toplevel:
            self.assertFalse(app._show_full_passthrough_break())
        toplevel.assert_not_called()

    def test_monitor_change_ends_cover_through_snooze(self):
        app = self.app()
        app.is_break = True
        app._full_break_hotkey = mock.MagicMock()
        app._full_break_hotkey.consume.return_value = False
        app._full_break_monitors = ((0, 0, 800, 600),)
        app._full_break_poll_count = 4
        app.snooze_break = mock.MagicMock()
        with mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[SimpleNamespace(x=0, y=0, width=1024, height=768)]):
            app._poll_full_passthrough_break()
        app.snooze_break.assert_called_once()


if __name__ == "__main__":
    unittest.main()
