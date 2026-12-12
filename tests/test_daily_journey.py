"""An offline journey through the real wizard, timer, settings and tray."""
import unittest
from unittest.mock import patch


class DailyJourney(unittest.TestCase):
    def test_from_first_run_to_rescaled_panel(self):
        from test_first_run_startup import FirstRunStartupTests
        from test_settings_viewport import settle
        from breakkeeper.timer_engine import TimerState

        fixture = FirstRunStartupTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        app = fixture.launch()
        errors = []
        app.root.report_callback_exception = lambda _, err, tb: errors.append(err)
        wizard = app.first_run_wizard
        wizard.next_button.invoke()
        wizard.next_button.invoke()
        settle(app.root)
        self.assertEqual(app.timer_engine.state, TimerState.WORKING)
        app.pause_work_btn.invoke()
        self.assertEqual(app.pause_work_btn.cget("text"), "Kontynuuj pracę")
        app.pause_work_btn.invoke()
        app.stop_btn.invoke()
        app._build_settings_tab()
        tabs = app.tabview._segmented_button._buttons_dict
        tabs["Ustawienia"].invoke()
        app.open_settings_section("Powiadomienia")
        old = app.notif_var.get()
        app.notif_var.set("45")
        self.assertTrue(app.settings_dirty())
        from breakkeeper.presets import preset_options
        app._edit_settings_preset(preset_options(app.config)["custom"])
        app._cancel_settings_rhythm()
        self.assertEqual(app.notif_var.get(), "45")
        self.assertTrue(app.settings_dirty())
        app.notif_var.set(old.replace(", ", ","))
        self.assertFalse(app.settings_dirty())
        app.open_settings_section("Wygląd")
        app.panel_zoom_var.set("120%")
        with patch.object(app, "_messagebox", return_value=False):
            app.save_settings_btn.invoke()
        settle(app.root)
        self.assertEqual(app.config["appearance"]["panel_zoom"], 120)
        self.assertEqual(app.config["notifications_seconds_before"], [120, 30])
        tabs["Status"].invoke()
        settle(app.root)
        self.assertTrue(app.start_btn.winfo_ismapped())
        for control in (app.force_break_btn, app.pause_work_btn, app.stop_btn, app.update_footer):
            self.assertFalse(control.winfo_ismapped(), control)
        app.config["stats"]["achievement_bubbles"] = False
        app.stats.mark_natural_break_completed(20)
        app._ensure_stats_tab()
        app._refresh_stats_labels()
        app._refresh_next_result()
        self.assertIn("20 s", app.next_result_lbl.cget("text"))
        self.assertEqual(app.stat_labels["today_minutes"].cget("text"), "20 s")
        self.assertIn("1 przerwa", app.week_chart_text.cget("text"))
        self.assertIn("Seria: 1 dzień", app.week_summary_lbl.cget("text"))
        from breakkeeper.milestones import next_unseen_milestone
        app._queue_milestone(next_unseen_milestone(app.stats.snapshot()))
        app.root.withdraw()
        app.show_window()
        settle(app.root)
        self.assertEqual(app.tabview.get(), "Status")
        self.assertFalse(errors)
