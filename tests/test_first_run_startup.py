"""First-run opens the ready wizard without first building an interactive panel."""
from contextlib import ExitStack
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from breakkeeper import ui
from breakkeeper.autorun import AutorunResult
from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.stats_store import StatsStore


class FirstRunStartupTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="first-run-ui-")
        self.addCleanup(self.temporary.cleanup)
        self.profile = Path(self.temporary.name)
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(mock.patch.object(ui, "USER_DATA_DIR", self.profile))
        self.patches.enter_context(mock.patch.object(ui, "ConfigManager", side_effect=lambda **kw: ConfigManager(self.profile / "config.yaml", **kw)))
        self.patches.enter_context(mock.patch.object(ui, "StatsStore", side_effect=lambda **kw: StatsStore(self.profile / "stats.json", **kw)))
        self.patches.enter_context(mock.patch.object(ui.AutorunManager, "enable", return_value=AutorunResult(True, "ok")))
        self.patches.enter_context(mock.patch.object(ui.AutorunManager, "disable", return_value=AutorunResult(True, "ok")))
        self.patches.enter_context(mock.patch("socket.create_connection", side_effect=AssertionError("no network during first-run tests")))
        self.app = None
        self.addCleanup(self.close_app)

    def close_app(self):
        if self.app is not None:
            self.app._closing = True
            self.app._cancel_view_warmup()
            for job in self.app.root.tk.call("after", "info"):
                self.app.root.tk.call("after", "cancel", job)
            self.app.root.destroy()
            self.app = None

    def launch(self, **options):
        self.app = ui.BreakEnforcerApp(enable_tray=False, enable_background_services=False, **options)
        return self.app

    def test_first_interactive_window_is_wizard_with_no_panel_work_or_timer(self):
        with mock.patch.object(ui.BreakEnforcerApp, "_build_gui", side_effect=AssertionError("panel built before onboarding")):
            app = self.launch()
            app.root.update()
            self.assertFalse(app.root.winfo_ismapped())
            self.assertFalse(app._main_gui_ready)
            self.assertIsNotNone(app.first_run_wizard)
            self.assertEqual(app.first_run_wizard.step, 1)
            self.assertIs(app.first_run_wizard.grab_current(), app.first_run_wizard)
            self.assertIsNone(app._tick_after_id)
            self.assertFalse(app.is_running)
            self.assertFalse(app._background_threads_started)

    def test_cancel_preserves_step_and_builds_panel_once_then_relaunch_resumes(self):
        app = self.launch()
        wizard = app.first_run_wizard
        wizard.selected_preset_var.set("pomodoro")
        wizard.next_step()
        with mock.patch.object(app.root, "report_callback_exception") as callback_error:
            wizard.close_wizard()
            app.root.update()
        callback_error.assert_not_called()
        self.assertTrue(app._main_gui_ready)
        self.assertTrue(app._main_runtime_started)
        self.assertFalse(app.config["onboarding"]["completed"])
        self.assertEqual(app.config["onboarding"]["current_step"], 2)
        self.assertEqual(app.config["presets"]["active"], "pomodoro")
        with mock.patch.object(app, "_build_gui", side_effect=AssertionError("panel rebuilt")):
            app._show_main_after_onboarding()
        self.close_app()
        resumed = self.launch()
        self.assertEqual(resumed.first_run_wizard.step, 2)
        self.assertFalse(resumed._main_gui_ready)
        self.assertFalse(resumed.root.winfo_ismapped())

    def test_failed_cancel_keeps_wizard_and_does_not_build_panel(self):
        app = self.launch()
        wizard = app.first_run_wizard
        with mock.patch.object(app.config_manager, "save", side_effect=OSError("locked")), \
             mock.patch("breakkeeper.wizard.messagebox.showerror") as error:
            wizard.close_wizard()
        error.assert_called_once()
        self.assertTrue(wizard.winfo_exists())
        self.assertFalse(app._main_gui_ready)
        self.assertFalse(app.root.winfo_ismapped())

    def test_quit_before_completion_does_not_build_panel_and_relaunch_resumes(self):
        app = self.launch()
        app.first_run_wizard.next_step()
        with mock.patch.object(app.root, "quit") as quit_loop:
            app.quit_app()
        quit_loop.assert_called_once()
        self.assertTrue(app._closing)
        self.assertFalse(app._main_gui_ready)
        self.assertFalse(app.config["onboarding"]["completed"])
        self.close_app()
        resumed = self.launch()
        self.assertEqual(resumed.first_run_wizard.step, 2)
        self.assertFalse(resumed._main_gui_ready)

    def test_completed_profile_has_panel_and_no_wizard(self):
        config = validate_config({"onboarding": {"completed": True}})
        ConfigManager(self.profile / "config.yaml").save(config)
        app = self.launch()
        self.assertTrue(app._main_gui_ready)
        self.assertIsNone(app.first_run_wizard)
        self.assertEqual(app._prepared_views, set(app._VIEW_ORDER))
        self.assertEqual(app.tabview.get(), "Status")
        for name in ("Statystyki", "Ustawienia"):
            self.assertTrue(app.tabview.tab(name).winfo_ismapped())
            self.assertTrue(app.tabview.tab(name)._breakkeeper_prepaint_hidden)
        self.assertEqual(float(app.root.attributes("-alpha")), 1)
        self.assertEqual(app._share_ready_snapshot, app._share_snapshot())
        self.assertTrue(app._share_png_bytes)

    def test_autostart_prepares_tabs_on_first_show_only(self):
        manager = ConfigManager(self.profile / "config.yaml")
        manager.save(validate_config({"onboarding": {"completed": True},
                                      "autorun": {"start_timer_on_launch": False}}))
        with mock.patch.object(ui.sys, "argv", ["przerywnik", "--autostart"]):
            app = self.launch()
        app.root.update()
        self.assertEqual(app.root.state(), "withdrawn")
        self.assertFalse(app._prepared_views)
        app.show_window()
        self.assertEqual(app._prepared_views, set(app._VIEW_ORDER))
        self.assertEqual(app.tabview.get(), "Status")
        self.assertFalse(app.config["stats"]["star_prompt_seen"])
        self.assertFalse(app.config["stats"]["checklist_prompt_seen"])
        app.root.withdraw()
        with mock.patch.object(app, "_prepare_initial_panel", side_effect=AssertionError("prepared twice")):
            app.show_window()

    def test_autostart_prepares_break_assets_without_opening_the_panel(self):
        manager = ConfigManager(self.profile / "config.yaml")
        manager.save(validate_config({"onboarding": {"completed": True},
                                      "autorun": {"start_timer_on_launch": True}}))
        with mock.patch.object(ui.sys, "argv", ["przerywnik", "--autostart"]):
            app = self.launch()
        deadline = time.monotonic() + 2
        while not getattr(app, "_break_footer_logo_cache", None) and time.monotonic() < deadline:
            app.root.update()
            time.sleep(.005)
        self.assertTrue(app.is_running)
        self.assertEqual(app.root.state(), "withdrawn")
        self.assertFalse(app._prepared_views)
        self.assertIsNotNone(getattr(app, "_break_footer_logo_cache", None))

    def test_update_health_read_only_still_builds_panel_without_mutating_profile(self):
        config = validate_config({})
        manager = ConfigManager(self.profile / "config.yaml")
        manager.save(config)
        before = manager.user_file.read_bytes()
        app = self.launch(read_only_profile=True, enable_runtime_callbacks=False)
        self.assertTrue(app._main_gui_ready)
        self.assertIsNone(app.first_run_wizard)
        self.assertEqual(manager.user_file.read_bytes(), before)
        self.assertFalse(app.telemetry.enabled)
        self.assertIsNone(app._tick_after_id)

    def test_finish_builds_panel_after_durable_choice_and_starts_timer(self):
        app = self.launch()
        wizard = app.first_run_wizard
        wizard.next_step()
        wizard.next_step()
        self.assertEqual(wizard._last_step, 3)
        self.assertEqual(wizard.step, 3)
        self.assertFalse(app._main_gui_ready)
        with mock.patch.object(app, "start_timer") as start:
            wizard.finish()
        self.assertTrue(app.config["onboarding"]["completed"])
        self.assertTrue(app._main_gui_ready)
        self.assertFalse(wizard.winfo_exists())
        start.assert_called_once_with(show_choice_dialog=False)

    def test_custom_rhythm_saves_whole_minutes_and_survives_back_navigation(self):
        app = self.launch()
        wizard = app.first_run_wizard
        wizard.selected_preset_var.set("custom")
        wizard.custom_work_minutes_var.set("720")
        wizard.custom_break_minutes_var.set("120")
        wizard.next_step()
        self.assertEqual(app.config["presets"]["active"], "custom")
        self.assertEqual(app.config["work_time_minutes"], 720)
        self.assertEqual(app.config["break_time_minutes"], 120)
        self.assertEqual(app.config["break_time_seconds"], 7200)
        wizard.prev_step()
        self.assertEqual(wizard.selected_preset_var.get(), "custom")
        self.assertEqual(wizard.custom_work_minutes_var.get(), "720")
        self.assertEqual(wizard.custom_break_minutes_var.get(), "120")
        wizard.custom_work_minutes_var.set("0")
        before = app.config.copy()
        with mock.patch("breakkeeper.wizard.messagebox.showerror") as error:
            wizard.next_step()
        self.assertEqual(wizard.step, 1)
        self.assertEqual(app.config, before)
        error.assert_called_once()
