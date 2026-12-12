from unittest import TestCase, mock
from pathlib import Path
import tempfile
from breakkeeper import ui
from breakkeeper.config import validate_config
from breakkeeper.stats_store import StatsStore
from breakkeeper.timer_engine import TimerState

class SupportPromptTests(TestCase):
    def setUp(self):
        self.enterContext(mock.patch("breakkeeper.win_utils.get_idle_seconds", return_value=0))
        self.enterContext(mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False))

    def app(self, tab="Statystyki", count=5):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app.config = validate_config({})
        app.config_manager = mock.Mock()
        app.stats = mock.Mock()
        app.stats.snapshot.return_value = {"total_breaks_completed": count, "total_work_returns": count}
        app.root = mock.Mock()
        app.root.winfo_viewable.return_value = True
        app.root.attributes.return_value = 1.0
        app.tabview = mock.Mock()
        app.tabview.get.return_value = tab
        app.stats_view_var = mock.Mock()
        app.stats_view_var.get.return_value = "Przegląd"
        app.stats_overview = mock.Mock()
        app.stats_overview.winfo_viewable.return_value = True
        app.stats_grid = mock.Mock()
        app.stats_scroll = mock.Mock()
        app.stats_scroll._parent_canvas.yview.return_value = (0.0, 1.0)
        app.status_scroll = mock.Mock()
        app.status_scroll.winfo_viewable.return_value = True
        app.status_scroll._parent_canvas.yview.return_value = (0.0, 1.0)
        app.status_greeting_lbl = mock.Mock()
        app.is_break = False
        app.is_running = True
        app.timer_engine = mock.Mock()
        app.timer_engine.state = TimerState.WORKING
        app._open_link_safe = mock.Mock()
        return app

    def show(self, app):
        with mock.patch("breakkeeper.notice_controller._panel_is_foreground", return_value=True), mock.patch("breakkeeper.notice_controller.enable_keyboard_navigation"), mock.patch.object(ui.ctk, "CTkFrame") as frame, mock.patch.object(ui.ctk, "CTkLabel"), mock.patch.object(ui.ctk, "CTkButton") as button:
            frame.card = mock.Mock()
            frame.side_effect = [frame.card, mock.Mock()]
            app._show_eligible_support_prompt()
        return frame, button

    def test_star_threshold_visit_and_legacy_optout(self):
        for count, legacy, expected in ((4, False, False), (5, False, True), (10, True, False)):
            with self.subTest(count=count, legacy=legacy):
                app = self.app(count=count)
                app.config["stats"]["support_prompt_dismissed"] = legacy
                frame, _ = self.show(app)
                self.assertEqual(frame.called, expected)
                self.assertEqual(app.config["stats"]["star_prompt_seen"], expected)
                if expected:
                    app._hide_support_prompt()
                    again, _ = self.show(app)
                    again.assert_not_called()

    def test_checklist_after_return_only_and_preferences(self):
        cases = ((9, True, False, True, False, True, False), (10, True, False, True, False, True, True),
                 (10, False, False, True, False, True, False), (10, True, True, True, False, True, False),
                 (10, True, False, False, False, True, False), (10, True, False, True, True, True, False),
                 (10, True, False, True, False, False, False))
        for count, running, on_break, returned, received, educational, expected in cases:
            with self.subTest(count=count, running=running, on_break=on_break, returned=returned, received=received, educational=educational):
                app = self.app(tab="Status", count=count)
                app.is_running, app.is_break = running, on_break
                app.stats.snapshot.return_value["total_work_returns"] = count if returned else 9
                app.config["appearance"]["checklist_received"] = received
                app.config["content"]["educational_materials_enabled"] = educational
                frame, _ = self.show(app)
                self.assertEqual(frame.called, expected)
                self.assertEqual(app.config["stats"]["checklist_prompt_seen"], expected)

    def test_hidden_or_other_view_does_not_consume_prompt(self):
        for tab in ("Status", "Statystyki"):
            with self.subTest(tab=tab):
                mapped = self.app(tab=tab, count=10)
                mapped.root.attributes.return_value = 0.0
                frame, _ = self.show(mapped)
                frame.assert_not_called()
                mapped.config_manager.save.assert_not_called()
        app = self.app()
        app.root.winfo_viewable.return_value = False
        self.show(app)
        self.assertFalse(app.config["stats"]["star_prompt_seen"])
        app.root.winfo_viewable.return_value = True
        app.stats_view_var.get.return_value = "Osiągnięcia"
        self.show(app)
        app.config_manager.save.assert_not_called()

    def test_background_panel_does_not_consume_prompt(self):
        app = self.app()
        with mock.patch("breakkeeper.notice_controller._panel_is_foreground", return_value=False):
            app._show_eligible_support_prompt()
        app.config_manager.save.assert_not_called()

    def test_scrolled_away_from_card_does_not_consume_prompt(self):
        app = self.app()
        app.stats_scroll._parent_canvas.yview.return_value = (0.4, 0.9)
        frame, _ = self.show(app)
        frame.assert_not_called()
        app.config_manager.save.assert_not_called()

    def test_failed_save_never_shows_or_opens_and_action_opens_expected_url(self):
        app = self.app(tab="Status", count=10)
        app.config_manager.save.side_effect = OSError("read only")
        frame, _ = self.show(app)
        frame.card.destroy.assert_called_once()
        frame.card.pack.assert_not_called()
        app._open_link_safe.assert_not_called()
        self.assertFalse(app.config["stats"]["checklist_prompt_seen"])
        app.config_manager.save.side_effect = None
        _, buttons = self.show(app)
        buttons.call_args_list[0].kwargs["command"]()
        app._open_link_safe.assert_called_once_with("https://eplecy.pl/przerywnik/#newsletter")
        self.assertTrue(app.config["stats"]["checklist_prompt_seen"])

    def test_prompts_are_independent_and_do_not_repeat_after_hide(self):
        app = self.app(count=10)
        _, buttons = self.show(app)
        buttons.call_args_list[0].kwargs["command"]()
        app._open_link_safe.assert_called_once_with("https://github.com/eplecy-pl/przerywnik")
        app.tabview.get.return_value = "Status"
        _, buttons = self.show(app)
        buttons.call_args_list[1].kwargs["command"]()
        self.assertTrue(app.config["stats"]["star_prompt_seen"])
        self.assertTrue(app.config["stats"]["checklist_prompt_seen"])
        frame, _ = self.show(app)
        frame.assert_not_called()

    def test_saved_seen_flags_survive_reloading_config(self):
        app = self.app(count=10)
        self.show(app)
        stored = app.config_manager.save.call_args.args[0]
        restored = self.app(count=10)
        restored.config = validate_config(stored)
        frame, _ = self.show(restored)
        frame.assert_not_called()
        self.assertFalse(restored.config["stats"]["checklist_prompt_seen"])

    def test_tenth_natural_break_remains_eligible_after_hidden_panel_and_restart(self):
        base = Path(__file__).resolve().parents[1] / ".runtime" / "tests"
        base.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=base) as directory:
            path = Path(directory) / "stats.json"
            stats = StatsStore(path)
            stats.data["total_breaks_completed"] = 9
            stats.data["total_work_returns"] = 9
            stats.mark_natural_break_completed(60)
            app = self.app(tab="Status", count=0)
            app.stats = stats
            app.root.winfo_viewable.return_value = False
            self.show(app)
            app.config_manager.save.assert_not_called()
            restarted = self.app(tab="Status", count=0)
            restarted.stats = StatsStore(path)
            frame, _ = self.show(restarted)
            self.assertTrue(frame.called)
            self.assertTrue(restarted.config["stats"]["checklist_prompt_seen"])

    def test_tenth_scheduled_break_waits_for_tenth_return_and_working_state(self):
        app = self.app(tab="Status", count=10)
        app.stats.snapshot.return_value["total_work_returns"] = 9
        self.show(app)
        app.config_manager.save.assert_not_called()
        app.stats.snapshot.return_value["total_work_returns"] = 10
        app.timer_engine.state = TimerState.MANUAL_PAUSED
        self.show(app)
        app.config_manager.save.assert_not_called()
        app.timer_engine.state = TimerState.WORKING
        self.show(app)
        app.config_manager.save.assert_called_once()
