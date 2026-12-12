from __future__ import annotations

# ruff: noqa: E402 - isolate local data before importing app modules.

import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
TEST_TEMP_ROOT = APP_DIR / ".runtime" / "tests" / "audit-runtime-temp"
TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.config import validate_config
from breakkeeper.feed_client import FeedClient
from breakkeeper.quote_repository import QuoteRepository
from breakkeeper.stats_store import StatsStore
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.update_checker import UpdateCheckResult, UpdateInfo


class AuditRuntimeRegressions(unittest.TestCase):
    def quote_app(self, root: Path, *, promotions: bool, kind: str = ""):
        local = root / "quotes.json"
        local.write_text(json.dumps({"quotes": [{"id": "local", "text": "LOCAL"}]}), encoding="utf-8")
        repo = QuoteRepository(local, root / "quote-state.json")
        payload = {"campaigns": [{"id": "course", "items": [{
            "id": "remote-course", "text": "Kup nasz kurs z rabatem. Oferta trwa dzisiaj.",
            "url": "https://eplecy.pl/kurs", "content_kind": kind,
        }]}]}
        repo.set_remote_quotes(FeedClient(["eplecy.pl"]).parse(payload).quotes)
        repo._tone_indexes["balanced"] = 1
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"content": {"remote_content_enabled": True, "promotional_materials_enabled": promotions}})
        app.quote_repo = repo
        app.stats = SimpleNamespace(snapshot=lambda: {"total_breaks_started": 6})
        app.ui_text = {"break_context": "LOCAL FALLBACK"}
        return app

    def test_unclassified_remote_quote_respects_promotion_opt_in(self):
        for promotions in (False, True):
            with self.subTest(promotions=promotions), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app = self.quote_app(Path(tmp), promotions=promotions)
                selected = app._select_primary_quote()
                self.assertEqual(selected["id"], "remote-course" if promotions else "local")

    def test_explicit_remote_education_remains_available_without_promotions(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app = self.quote_app(Path(tmp), promotions=False, kind="education")
            self.assertEqual(app._select_primary_quote()["id"], "remote-course")

    def runtime_app(self, root: Path):
        clock = SimpleNamespace(value=2500.0)
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"work_time_minutes": 25, "break_time_minutes": 5, "break_time_seconds": 300,
                                      "behavior": {"afk_threshold_minutes": 5}})
        app.stats = StatsStore(root / "stats.json")
        app.timer_engine = TimerEngine(clock=lambda: clock.value)
        app._session_started_monotonic = 1000.0
        app._afk_start_time = None
        app.is_running = True
        app.is_break = True
        app.is_test_break = False
        app._test_break_restore_running = False
        app._test_break_restore_work_time = 0
        app._test_break_restore_engine = None
        app.status_lbl = mock.Mock()
        app.time_left_lbl = mock.Mock()
        for method in ("_close_break_windows", "_refresh_stats_labels", "_refresh_welcome", "_sync_status_buttons", "_update_time_displays", "_refresh_next_result", "show_notification_custom", "_queue_milestone"):
            setattr(app, method, mock.Mock())
        return app, clock

    def test_completed_break_cannot_be_credited_again_as_natural_afk(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, clock = self.runtime_app(Path(tmp))
            app.stats.mark_break_started()
            app.timer_engine.begin_break(300)
            clock.value = 2800
            app._complete_break()
            app.return_to_work()
            clock.value = 2801
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=301):
                app._handle_afk_state()
            self.assertLessEqual(app.timer_engine.remaining_seconds(), 1500)
            self.assertEqual(app._afk_start_time, 2800)
            clock.value = 2802
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                app._handle_afk_state()
            stats = app.stats.snapshot()
            self.assertEqual(stats["total_break_seconds"], 300)
            self.assertEqual(stats["total_breaks_completed"], 1)
            self.assertEqual(stats["natural_breaks_completed"], 0)

    def test_snooze_restarts_work_from_current_clock(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, clock = self.runtime_app(Path(tmp))
            app.timer_engine.begin_break(300)
            clock.value = 2800
            app.snooze_break()
            clock.value = 2801
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=301):
                app._handle_afk_state()
            self.assertLessEqual(app.timer_engine.remaining_seconds(), 300)
            self.assertEqual(app._afk_start_time, 2800)

    def test_preset_preserves_elapsed_work_and_pause(self):
        for paused in (False, True):
            with self.subTest(paused=paused), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, clock = self.runtime_app(Path(tmp))
                app.is_break = False
                app.timer_engine.start_work(1500)
                clock.value = 2700
                if paused:
                    app.timer_engine.pause(TimerState.AFK_PAUSED)
                clock.value = 2800
                app.config_manager = mock.Mock()
                app.change_preset_from_menu("Domyślny (30 min / 2 min)")
                self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED if paused else TimerState.WORKING)
                self.assertEqual(app.timer_engine.remaining_seconds(), 1600 if paused else 1500)

    def test_fullscreen_resume_does_not_reuse_earlier_absence(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, clock = self.runtime_app(Path(tmp))
            app.is_break = False
            app.timer_engine.start_work(1)
            app.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
            clock.value = 2800
            with mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False):
                app._handle_fullscreen_pause()
            clock.value = 2801
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=301):
                app._handle_afk_state()
            self.assertEqual(app._afk_start_time, 2800)
            self.assertLessEqual(app.timer_engine.remaining_seconds(), 30)

    def test_test_break_restoration_preserves_remaining_without_reusing_old_afk(self):
        for end_test in ("_complete_break", "snooze_break"):
            with self.subTest(end=end_test), tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
                app, clock = self.runtime_app(Path(tmp))
                app.timer_engine.start_work(600)
                app._test_break_restore_engine = app.timer_engine.snapshot()
                app._test_break_restore_running = True
                app._test_break_restore_work_time = 600
                app.is_test_break = True
                app.timer_engine.begin_break(10)
                clock.value = 2510
                getattr(app, end_test)()
                self.assertEqual(app.timer_engine.remaining_seconds(), 600)
                clock.value = 2511
                with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=311):
                    app._handle_afk_state()
                self.assertEqual(app._afk_start_time, 2510)
                self.assertLessEqual(app.timer_engine.remaining_seconds(), 600)
                self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 0)

    def update_app(self):
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"onboarding": {"completed": True}})
        app._automatic_update_generation = 0
        app._closing = False
        app.update_schedule = mock.Mock()
        app.update_schedule.due.return_value = True
        app.update_schedule.remaining_seconds.return_value = 3600
        app.root = mock.Mock()
        app.status_lbl = mock.Mock()
        app._show_update_available = mock.Mock()
        app.brand = SimpleNamespace(app_version="1.0.1")
        app._check_updates_with_fallback = mock.Mock(return_value=UpdateCheckResult(True,
            UpdateInfo("1.0.2", "stable", "recommended", "", "", "https://eplecy.pl/setup.exe", "a" * 64, "0.0.0")))
        app._wait_for_service_refresh = mock.Mock(return_value=True)
        return app

    def test_saved_auto_update_toggle_increments_generation_only_after_success(self):
        from tests import test_settings_remote_policy as settings_tests

        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app = settings_tests.SettingsRemotePolicyTests().settings_app(Path(tmp) / "config.yaml")
            app._automatic_update_generation = 0
            app.update_checks_var.get = lambda: False
            with mock.patch("breakkeeper.ui.ctk.set_appearance_mode"):
                app.save_settings()
                self.assertEqual(app._automatic_update_generation, 1)
                self.assertFalse(app.config["network"]["update_checks_enabled"])
                app.update_checks_var.get = lambda: True
                with mock.patch.object(app.config_manager, "save", side_effect=PermissionError("locked")), mock.patch("breakkeeper.ui.log_error"):
                    app.save_settings()
                self.assertEqual(app._automatic_update_generation, 1)
                self.assertFalse(app.config["network"]["update_checks_enabled"])
                app.save_settings()
                self.assertEqual(app._automatic_update_generation, 2)

    def test_test_break_restores_afk_pause_without_crediting_its_old_interval(self):
        with tempfile.TemporaryDirectory(dir=TEST_TEMP_ROOT) as tmp:
            app, clock = self.runtime_app(Path(tmp))
            app.timer_engine.start_work(600)
            app.timer_engine.pause(TimerState.AFK_PAUSED)
            app._test_break_restore_engine = app.timer_engine.snapshot()
            app._test_break_restore_running = True
            app._test_break_restore_work_time = 600
            app._afk_start_time = 2100
            app.is_test_break = True
            app.timer_engine.begin_break(10)
            clock.value = 2510
            app._complete_break()
            self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
            self.assertEqual(app.timer_engine.remaining_seconds(), 600)
            clock.value = 2511
            with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=0):
                app._handle_afk_state()
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)

    @staticmethod
    def immediate_thread(*, target, daemon):
        return SimpleNamespace(start=target)

    def test_automatic_update_callback_rechecks_opt_out_generation_and_closing(self):
        for transition in ("disable", "off-on", "close", "unchanged"):
            with self.subTest(transition=transition):
                app = self.update_app()
                with mock.patch("breakkeeper.ui.threading.Thread", side_effect=self.immediate_thread):
                    app._begin_update_check(app._automatic_update_generation)
                queued = app.root.after.call_args.args
                self.assertEqual(queued[0], 0)
                if transition == "disable":
                    app.config["network"]["update_checks_enabled"] = False
                elif transition == "off-on":
                    app._automatic_update_generation = 2
                elif transition == "close":
                    app._closing = True
                queued[1](*queued[2:])
                self.assertEqual(app._show_update_available.call_count, 1 if transition == "unchanged" else 0)

    def test_manual_update_check_still_reports_results_when_automatic_checks_are_off(self):
        app = self.update_app()
        app.config["network"]["update_checks_enabled"] = False
        with mock.patch("breakkeeper.ui.threading.Thread", side_effect=self.immediate_thread):
            app.check_updates_now()
        for queued in app.root.after.call_args_list:
            args = queued.args
            args[1](*args[2:])
        app._show_update_available.assert_called_once_with(app._check_updates_with_fallback.return_value.info)


if __name__ == "__main__":
    unittest.main()
