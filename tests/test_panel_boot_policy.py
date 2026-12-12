from copy import deepcopy
import ctypes
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from breakkeeper import window_placement as placement
from breakkeeper.config import DEFAULT_CONFIG, validate_config
from breakkeeper.ui import BreakEnforcerApp

OLD_BOOT = "11111111-1111-1111-1111-111111111111"
NEW_BOOT = "22222222-2222-2222-2222-222222222222"


class PanelBootPolicyTests(unittest.TestCase):
    def app(self, saved_boot=OLD_BOOT):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = deepcopy(DEFAULT_CONFIG)
        app.config["appearance"].update(panel_position_boot_id=saved_boot, panel_position={
            "x": -1500, "y": 100, "width": 650, "height": 620,
            "dpi": 96, "device": "SIDE", "coordinate_space": "outer_physical"})
        app.root = Mock()
        app.root.winfo_id.return_value = 123
        app.root.state.return_value = "normal"
        app.root.winfo_width.return_value = 660
        app.root.winfo_height.return_value = 820
        app._read_only_profile = False
        app._main_gui_ready = False
        app.config_manager = Mock()
        app._closing = False
        app._panel_positioning = False
        app._panel_position_ready = False
        return app

    def setUp(self):
        self.side = placement.WorkArea("SIDE", placement.Rect(-1920, 0, 0, 1080), placement.Rect(-1920, 0, 0, 1040))
        self.primary = placement.WorkArea("MAIN", placement.Rect(0, 0, 1920, 1080), placement.Rect(0, 0, 1920, 1040), primary=True)

    def test_new_process_ignores_legacy_position_and_boot_and_centers_default(self):
        for saved_boot in (OLD_BOOT, NEW_BOOT, None):
            app = self.app(saved_boot)
            before = deepcopy(app.config)
            with patch.object(placement, "get_work_areas", return_value=[self.side, self.primary]), \
                    patch.object(placement, "center_window", return_value=True) as center, \
                    patch.object(placement, "window_rect", return_value=placement.Rect(100, 100, 776, 959)), \
                    patch.object(placement, "root_window_handle", return_value=123), \
                    patch("breakkeeper.ui.ctk.ScalingTracker.get_window_scaling", return_value=1), \
                    patch.object(placement, "restore_placement") as restore:
                self.assertTrue(app._position_new_panel())
            self.assertTrue(center.call_args_list)
            self.assertTrue(all(call.args == (123, self.primary) for call in center.call_args_list))
            app.root.geometry.assert_called_once_with("660x820")
            restore.assert_not_called()
            app.config_manager.save.assert_not_called()
            self.assertEqual(app.config, before)

    def test_reveal_in_same_process_preserves_manual_geometry(self):
        app = self.app()
        app._panel_boot_shown = True
        app._panel_position_ready = True
        app.root.state.return_value = "withdrawn"
        with patch.object(app, "_position_new_panel") as position:
            app._show_panel_positioned()
        position.assert_not_called()
        app.root.geometry.assert_not_called()
        app.config_manager.save.assert_not_called()
        app.root.deiconify.assert_called_once()

    def test_first_actual_show_positions_once_without_persisting_metadata(self):
        app = self.app()
        before = deepcopy(app.config)
        app.root.state.return_value = "withdrawn"
        with patch.object(app, "_position_new_panel", return_value=True) as position:
            app._show_panel_positioned()
            app.root.state.return_value = "withdrawn"
            app._show_panel_positioned()
        position.assert_called_once()
        self.assertTrue(app._panel_boot_shown)
        self.assertEqual(app.config, before)
        app.config_manager.save.assert_not_called()

    def test_hidden_autostart_does_not_consume_first_presentation(self):
        app = self.app()
        app.root.state.return_value = "withdrawn"
        self.assertFalse(getattr(app, "_panel_boot_shown", False))
        with patch.object(app, "_position_new_panel", return_value=True) as position:
            app._show_panel_positioned()
        position.assert_called_once()
        self.assertTrue(app._panel_boot_shown)

    def test_config_accepts_only_nonzero_guid_metadata(self):
        for value, expected in ((NEW_BOOT.upper(), NEW_BOOT), ("bad", None), ("0" * 32, None), (None, None)):
            clean = validate_config({"appearance": {"panel_position_boot_id": value}})
            self.assertEqual(clean["appearance"]["panel_position_boot_id"], expected)

    def test_native_boot_query_uses_loader_guid_and_fails_closed(self):
        def query(info_class, buffer, size, returned):
            self.assertEqual(info_class, 0x5A)
            self.assertEqual(size, 32)
            ctypes.memmove(buffer, uuid.UUID(NEW_BOOT).bytes_le, 16)
            ctypes.cast(returned, ctypes.POINTER(ctypes.c_uint32))[0] = 32
            return 0

        query_api = Mock(side_effect=query)
        with patch.object(placement.sys, "platform", "win32"), \
                patch.object(placement.ctypes, "WinDLL", return_value=SimpleNamespace(NtQuerySystemInformation=query_api)):
            self.assertEqual(placement.current_boot_id(), NEW_BOOT)
            query_api.side_effect = None
            query_api.return_value = -1073741823
            self.assertIsNone(placement.current_boot_id())


if __name__ == "__main__":
    unittest.main()
