from datetime import date, timedelta
from types import SimpleNamespace
from unittest import TestCase, mock

from breakkeeper import panel_notices, ui
from breakkeeper.config import validate_config
from breakkeeper.milestones import MILESTONES
from breakkeeper.timer_engine import TimerState


class PanelNoticeTests(TestCase):
    def setUp(self):
        self.enterContext(mock.patch("breakkeeper.win_utils.get_idle_seconds", return_value=0))
        app = self.app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app._background_services_enabled = True
        app._closing = app._read_only_profile = app.is_break = False
        app._break_protection = mock.Mock(return_value=None)
        app.root = mock.Mock()
        app.root.grab_current.return_value = None
        app.config = validate_config({"onboarding": {"completed": True}})
        app.config_manager = mock.Mock()
        app._package_update_status = "unpackaged"
        app.pending_update = SimpleNamespace(version="1.3.0")
        patch = mock.patch.object(panel_notices, "show_bubble")
        self.show = patch.start()
        self.addCleanup(patch.stop)

    def test_reentrant_idle_during_update_keeps_the_achievement_queued(self):
        app = self.app
        app.pending_milestone = app._bubble_milestone = MILESTONES[0]
        def display(*args):
            app._drain_bubbles()
            return mock.Mock()
        self.show.side_effect = display
        app._offer_update_bubble()
        self.show.assert_called_once()
        self.show.call_args.args[5]()
        app.root.after.call_args.args[1]()
        self.assertEqual(self.show.call_count, 2)
        self.assertEqual(self.show.call_args.args[2], MILESTONES[0].title)

    def test_multiple_rewards_include_secret_once_after_protection(self):
        from breakkeeper.milestones import next_unseen_milestone
        app = self.app
        app.pending_milestone = None
        app._set_tray_title = app._tray_title_text = mock.Mock()
        app.stats = mock.Mock()
        snapshot = {"newly_unlocked_ids": ["breaks_3", "discovery_return"]}
        app.stats.snapshot.return_value = snapshot
        app._queue_milestone(next_unseen_milestone(snapshot))
        app._queue_milestone(next_unseen_milestone(snapshot))
        app.is_break = True
        app._drain_bubbles()
        self.show.assert_not_called()
        app.is_break = False
        for expected in ("breaks_3", "discovery_return"):
            app._drain_bubbles()
            self.assertEqual(app.pending_milestone.id, expected)
            app._close_bubble = app.pending_milestone = None
        app._drain_bubbles()
        self.assertEqual(self.show.call_count, 2)

    def test_urgent_offer_waits_for_safe_return(self):
        from test_update_controls import offer, APP_VERSION
        from dataclasses import replace
        app = self.app
        app.brand = SimpleNamespace(app_version=APP_VERSION)
        app._open_update_dialog = mock.Mock()
        app.timer_engine = mock.Mock(state=TimerState.WORKING)
        app.timer_engine.clock.return_value = 120
        app._break_protection.return_value = "presentation"
        info = replace(offer(), severity="critical")
        app._show_update_available(info)
        app._open_update_dialog.assert_not_called()
        app._break_protection.return_value = None
        app._check_notices()
        app._open_update_dialog.assert_called_once_with(info)

    def test_stalled_timer_excludes_absence(self):
        app = self.app
        app.config["stats"]["stalled_timer_bubbles"] = True
        app.timer_engine = SimpleNamespace(state=TimerState.MANUAL_PAUSED)
        app._manual_pause_since = 0
        app._pause_active_seconds = 0
        app._check_stalled_timer_notice(3600)
        self.assertFalse(app._bubble_pending_stalled)
        for i in range(1, 60):
            app._check_stalled_timer_notice(3600 + i * 30)
        self.assertTrue(app._bubble_pending_stalled)

    def test_update_once_per_local_day_across_restarts(self):
        app = self.app
        app._offer_update_bubble()
        self.assertEqual(self.show.call_args.args[4], app._download_pending_update)
        app.config = validate_config(app.config_manager.save.call_args.args[0])
        app._close_bubble = None
        app._offer_update_bubble()
        self.show.assert_called_once()
        app.config["stats"]["update_date"] = (date.today() - timedelta(days=1)).isoformat()
        app._notice_last_update_date = None
        app._package_update_status = "packaged"
        app.pending_update = None
        app._offer_update_bubble()
        self.assertEqual(self.show.call_args.args[4], app._open_store)

    def test_achievement_is_independent_and_opens_panel_on_click_only(self):
        app = self.app
        app.show_window = mock.Mock()
        app._present_pending_milestone = mock.Mock()
        app.config["stats"]["update_bubbles"] = False
        app._offer_update_bubble()
        self.show.assert_not_called()
        app.pending_milestone = app._bubble_milestone = MILESTONES[0]
        app._drain_bubbles()
        app.show_window.assert_not_called()
        self.show.call_args.args[4]()
        app.show_window.assert_called_once()
        app._present_pending_milestone.assert_called_once()
        app._close_bubble = None
        app.config["stats"]["achievement_bubbles"] = False
        app._bubble_milestone = MILESTONES[0]
        app._drain_bubbles()
        self.show.assert_called_once()

    def test_break_defers_offer_and_disabled_check_suppresses_it(self):
        app = self.app
        app.is_break = True
        app._offer_update_bubble()
        self.show.assert_not_called()
        app.is_break = False
        app.config["network"]["update_checks_enabled"] = False
        app._check_notices = mock.Mock()
        app._drain_bubbles()
        self.show.assert_not_called()

    def test_only_confirmed_sharing_stops_requests(self):
        app = self.app
        app._hide_support_prompt = mock.Mock()
        app._show_stats_view = mock.Mock()
        app._support_prompt_kind = "share"
        app._respond_support_prompt(True)
        app._show_stats_view.assert_called_once_with("Udostępnij")
        stats = {"share_date": "2026-01-01"}
        self.assertFalse(panel_notices.due(stats, "share", 21, date(2026, 1, 21)))
        self.assertTrue(panel_notices.due(stats, "share", 21, date(2026, 1, 22)))
        self.assertTrue(panel_notices.due(app.config["stats"], "share", 21))
        app.share_confirm_btn = app.share_status_lbl = mock.Mock()
        app._confirm_shared()
        self.assertFalse(panel_notices.due(app.config["stats"], "share", 21))

    def test_star_only_stops_after_successful_browser_launch(self):
        app = self.app
        app._support_prompt_kind = "star"
        app._hide_support_prompt = mock.Mock()
        app._open_link_safe = mock.Mock(side_effect=[False, True])
        app._respond_support_prompt()
        app._respond_support_prompt("github")
        self.assertFalse(app.config["stats"]["star_done"])
        app._respond_support_prompt("github")
        self.assertTrue(app.config["stats"]["star_done"])

    def test_notice_gate_defers_break_lock_away_and_protected_app(self):
        app = SimpleNamespace(_closing=False, _updating=False, is_break=False,
                              config={},
                              timer_engine=SimpleNamespace(state=TimerState.WORKING),
                              _runtime_continuity=SimpleNamespace(away=False),
                              _break_protection=mock.Mock(return_value=None), root=mock.Mock())
        app.root.winfo_viewable.return_value = False
        with mock.patch("breakkeeper.win_utils.get_idle_seconds", return_value=0):
            self.assertFalse(panel_notices.defer_for_activity(app))
            app.is_break = True
            self.assertTrue(panel_notices.defer_for_activity(app))
            app.is_break = False
            app.timer_engine.state = TimerState.FULLSCREEN_PAUSED
            self.assertTrue(panel_notices.defer_for_activity(app))
            app.timer_engine.state = TimerState.WORKING
            app._runtime_continuity.away = True
            self.assertTrue(panel_notices.defer_for_activity(app))
            app._runtime_continuity.away = False
            app._break_protection.return_value = "app"
            self.assertTrue(panel_notices.defer_for_activity(app))

    def test_idle_and_unknown_idle_defer_notifications(self):
        app = SimpleNamespace(_closing=False, _updating=False, is_break=False,
                              timer_engine=SimpleNamespace(state=TimerState.WORKING),
                              _break_protection=mock.Mock(return_value=None), root=mock.Mock())
        app.root.winfo_viewable.return_value = False
        with mock.patch("breakkeeper.win_utils.get_idle_seconds", side_effect=(60, None, 2)):
            self.assertTrue(panel_notices.defer_for_activity(app))
            self.assertTrue(panel_notices.defer_for_activity(app))
            self.assertFalse(panel_notices.defer_for_activity(app))

    def test_runtime_overlay_is_discarded_while_notices_are_deferred(self):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app.overlay_windows = []
        app._play_sound = mock.Mock()
        with mock.patch.object(panel_notices, "defer_for_activity", return_value=True):
            app._show_notification_overlay("Przerwa za 2 min")
        app._play_sound.assert_not_called()
        self.assertEqual(app.overlay_windows, [])
