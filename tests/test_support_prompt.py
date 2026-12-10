from unittest import TestCase, mock

from breakkeeper import ui


class SupportPromptTests(TestCase):
    def app(self):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app.config = {"stats": {}}
        app.config_manager = mock.Mock()
        app.stats = mock.Mock()
        app.stat_labels = {}
        app.support_prompt = mock.Mock()
        app.support_prompt.winfo_manager.return_value = ""
        app.stats_grid = mock.Mock()
        app._refresh_achievement_views = mock.Mock()
        app._refresh_next_result = mock.Mock()
        app._messagebox = mock.Mock()
        app._open_link_safe = mock.Mock()
        app.root = mock.Mock()
        return app

    def test_prompt_appears_from_fifth_completed_break_only(self):
        app = self.app()
        summary = {"today": {"breaks_completed": 0, "minutes": 0},
                   "week": {"breaks_completed": 0, "minutes": 0},
                   "break_day_streak": 0, "best_break_day_streak": 0,
                   "completion_rate": 0}
        with mock.patch.object(ui, "dashboard_summary", return_value=summary):
            app.stats.snapshot.return_value = {"total_breaks_completed": 4}
            app._refresh_stats_labels()
            app.support_prompt.pack.assert_not_called()
            app.stats.snapshot.return_value = {"total_breaks_completed": 5}
            app._refresh_stats_labels()
            app.support_prompt.pack.assert_called_once()
            app.config["stats"]["support_prompt_dismissed"] = True
            app.support_prompt.pack.reset_mock()
            app._refresh_stats_labels()
            app.support_prompt.pack.assert_not_called()

    def test_hiding_saves_before_disappearing_and_save_failure_remains_visible(self):
        app = self.app()
        app.config_manager.save.side_effect = OSError("read only")
        app._respond_support_prompt()
        self.assertNotIn("support_prompt_dismissed", app.config["stats"])
        app.support_prompt.pack_forget.assert_not_called()
        app._messagebox.assert_called_once()
        app.config_manager.save.side_effect = None
        app._respond_support_prompt()
        self.assertTrue(app.config["stats"]["support_prompt_dismissed"])
        app.support_prompt.pack_forget.assert_called_once()
