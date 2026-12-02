"""Native boot-placement acceptance. Run only on the isolated GUI desktop."""
import sys
from unittest import TestCase, mock
import customtkinter as ctk

from breakkeeper import window_placement as placement
from test_panel_boot_policy import NEW_BOOT, OLD_BOOT
from test_settings_viewport import settle
from test_status_panel import status_app


class PanelBootGuiTests(TestCase):
    def assert_primary_centered(self, app, primary):
        settle(app.root, .3)
        visible = placement.visible_window_rect(app.root.winfo_id())
        self.assertIsNotNone(visible)
        wanted = placement.center_rect(visible.width, visible.height, primary.work)
        self.assertLessEqual(abs(visible.left - wanted.left), 2)
        self.assertLessEqual(abs(visible.top - wanted.top), 2)
        self.assertTrue(app.root.winfo_viewable())

    def test_new_boot_hidden_restarts_first_visible_primary_then_same_boot_manual_position(self):
        monitors = placement.get_work_areas()
        self.assertTrue(monitors)
        primary = next(monitor for monitor in monitors if monitor.primary)
        side = next((monitor for monitor in monitors if not monitor.primary), primary)
        initial = {"appearance": {
            "panel_position_boot_id": OLD_BOOT,
            "panel_position": {"x": side.work.left + 30, "y": side.work.top + 35,
                               "width": 650, "height": 620, "dpi": side.dpi,
                               "device": side.device, "coordinate_space": "outer_physical"}},
            "autorun": {"start_timer_on_launch": False}}
        with mock.patch.object(placement, "current_boot_id", return_value=NEW_BOOT):
            for _ in range(2):
                with mock.patch.object(sys, "argv", ["przerywnik.pyw", "--autostart"]), \
                        status_app(prepare_settings=False, initial_config=initial) as hidden:
                    hidden.root.update()
                    self.assertFalse(hidden.root.winfo_viewable())
                    self.assertFalse(getattr(hidden, "_panel_boot_shown", False))
                    initial = hidden.config_manager.load()
                    self.assertEqual(initial["appearance"]["panel_position_boot_id"], OLD_BOOT)

            with mock.patch.object(sys, "argv", ["przerywnik.pyw", "--autostart"]), \
                    status_app(prepare_settings=False, initial_config=initial) as app:
                app._show_panel_positioned()
                self.assert_primary_centered(app, primary)
                self.assertEqual(app.config_manager.load()["appearance"]["panel_position_boot_id"], OLD_BOOT)
                target = placement.clamp_rect(placement.Rect(side.work.left + 40, side.work.top + 55,
                                                            side.work.left + 690, side.work.top + 675), side.work)
                self.assertTrue(placement.apply_placement(app.root.winfo_id(), target))
                settle(app.root, .2)
                baseline = placement.capture_placement(app.root.winfo_id(), monitors).rect
                initial = app.config_manager.load()
                app.root.withdraw()
                app._show_panel_positioned()
                settle(app.root, .2)
                self.assertEqual(placement.capture_placement(app.root.winfo_id(), monitors).rect, baseline)

            with mock.patch.object(sys, "argv", ["przerywnik.pyw"]), \
                    status_app(prepare_settings=False, initial_config=initial) as restarted:
                self.assert_primary_centered(restarted, primary)
                scale = ctk.ScalingTracker.get_window_scaling(restarted.root)
                outer = placement.window_rect(placement.root_window_handle(restarted.root.winfo_id()))
                actual = (restarted.root.winfo_width(), restarted.root.winfo_height())
                borders = (outer.width - actual[0], outer.height - actual[1])
                for value, target, available, border in zip(actual, (660, 820),
                                                            (primary.work.width, primary.work.height), borders):
                    expected = min(target, int((available - border) / scale)) * scale
                    self.assertLessEqual(abs(value - expected), 1)
                self.assertEqual(restarted.config["appearance"]["panel_position_boot_id"], OLD_BOOT)

    def test_legacy_position_without_boot_metadata_centers_once(self):
        monitors = placement.get_work_areas()
        primary = next(monitor for monitor in monitors if monitor.primary)
        initial = {"appearance": {"panel_position": {
            "x": primary.work.left + 10, "y": primary.work.top + 10,
            "width": 650, "height": 620, "dpi": primary.dpi,
            "device": primary.device, "coordinate_space": "outer_physical"}}}
        with mock.patch.object(placement, "current_boot_id", return_value=NEW_BOOT), \
                status_app(prepare_settings=False, initial_config=initial) as app:
            self.assert_primary_centered(app, primary)
            self.assertIsNone(app.config["appearance"]["panel_position_boot_id"])
