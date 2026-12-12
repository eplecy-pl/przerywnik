from __future__ import annotations

# ruff: noqa: E402 - isolate app data before runtime imports.
import json
import os
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.config import DEFAULT_CONFIG
from breakkeeper.content_loader import load_ui_strings
from breakkeeper.quote_repository import QuoteRepository
from breakkeeper.stats_store import StatsStore
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp


class UiResilienceTests(unittest.TestCase):
    def test_partial_privacy_panel_refresh_skips_missing_feedback_button(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.telemetry = mock.Mock()
        app.telemetry.summary.return_value = {
            "enabled": False, "status": "ok", "deletion_pending": False, "lost_days": 0,
        }
        app.telemetry_status_lbl = mock.Mock()

        app._refresh_telemetry_status()

        app.telemetry_status_lbl.configure.assert_called_once_with(
            text="Statystyki zostają na tym komputerze. Przerywnik nie wysyła podsumowań użycia."
        )

    def test_unverified_deletion_explains_missing_confirmation_instead_of_offline_success(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.telemetry = mock.Mock()
        app.telemetry.summary.return_value = {
            "enabled": False, "status": "delete_unverified", "deletion_pending": True, "lost_days": 0,
        }
        app.telemetry_status_lbl = mock.Mock()
        app.telemetry_feedback_btn = mock.Mock()
        app._refresh_telemetry_status()
        message = app.telemetry_status_lbl.configure.call_args.kwargs["text"]
        self.assertIn("Nie możemy potwierdzić usunięcia", message)
        self.assertIn("pomocą eplecy.pl", message)
        self.assertNotIn("ponowimy je po uzyskaniu połączenia", message)
        app.telemetry_feedback_btn.configure.assert_called_once_with(state="disabled")

    def runtime(self, path: Path):
        now = [1000.0]
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = deepcopy(DEFAULT_CONFIG)
        app.config["behavior"].update(afk_enabled=False, flow_detection_enabled=False, presentation_mode_enabled=False)
        app.stats = StatsStore(path, retry_clock=lambda: now[0])
        app.ui_text = load_ui_strings("pl")
        app.timer_engine = TimerEngine(clock=lambda: now[0])
        app.root = mock.Mock()
        app.stats_save_lbl = mock.Mock()
        app.status_lbl = mock.Mock()
        app._closing = False
        app._tick_after_id = None
        app._service_wakeup = threading.Event()
        app.overlay_windows = []
        app.tray_icon = None
        app.is_running = True
        app.is_break = False
        app.is_test_break = False
        app._test_break_restore_running = False
        app._test_break_restore_work_time = 0
        app._session_started_monotonic = now[0]
        app._afk_start_time = None
        for method in (
            "_update_time_displays", "_show_crossed_notification", "_sync_status_buttons",
            "_refresh_next_result", "_select_primary_quote", "_select_brand_nudge",
            "_play_sound", "update_break_ui", "_schedule_break_refocus", "_schedule_tick",
            "show_notification_custom", "_refresh_stats_labels", "_refresh_welcome",
            "_queue_milestone", "_close_break_windows",
            "_show_break_ready",
        ):
            setattr(app, method, mock.Mock())
        return app, now

    def test_failed_stats_write_does_not_block_or_duplicate_a_scheduled_break(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            app, now = self.runtime(path)
            app.timer_engine.start_work(1)
            app.work_time_left = 1
            now[0] += 2
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")), mock.patch(
                "breakkeeper.break_view.get_safe_monitors", return_value=[]
            ):
                for _ in range(3):
                    app._tick()
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
                self.assertEqual(app.stats.snapshot()["total_breaks_started"], 1)
                self.assertEqual(json.loads(path.read_text())["total_breaks_started"], 0)
                app._complete_break()
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_READY)
                app.return_to_work()
                self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 1)
                self.assertIn("Nie udało się", app._stats_save_notice)
            self.assertTrue(app.stats.save(force=True))
            app._refresh_storage_notice()
            self.assertEqual(app._stats_save_notice, "")
            persisted = json.loads(path.read_text())
            self.assertEqual(persisted["total_breaks_started"], 1)
            self.assertEqual(persisted["total_breaks_completed"], 1)

    def test_afk_return_is_credited_once_even_when_storage_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, now = self.runtime(Path(tmp) / "stats.json")
            app.config["behavior"]["afk_enabled"] = True
            app.timer_engine.start_work(600)
            app.timer_engine.pause(TimerState.AFK_PAUSED)
            app._afk_start_time = now[0]
            now[0] += 600
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")), mock.patch(
                "breakkeeper.timer_controller.get_idle_seconds", return_value=0
            ):
                self.assertTrue(app._handle_afk_state())
                self.assertFalse(app._handle_afk_state())
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)

    def test_cancel_exit_preserves_running_timer_and_pending_stats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.runtime(Path(tmp) / "stats.json")
            app.timer_engine.start_work(600)
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")):
                app.stats.mark_break_started()
                with mock.patch("tkinter.messagebox.askyesno", return_value=False) as confirm:
                    app.quit_app()
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertFalse(app._closing)
            self.assertFalse(app._service_wakeup.is_set())
            self.assertEqual(confirm.call_args.kwargs["default"], "no")
            app.root.quit.assert_not_called()

    def test_unavailable_data_and_log_cannot_skip_break_screen_or_double_credit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app, now = self.runtime(root / "stats.json")
            quotes = root / "quotes.json"
            quotes.write_text(json.dumps({"quotes": [{"text": "Czas na przerwę."}]}), encoding="utf-8")
            app.quote_repo = QuoteRepository(quotes, root / "quote-state.json")
            app._select_primary_quote = BreakEnforcerApp._select_primary_quote.__get__(app)
            app._select_brand_nudge = mock.Mock(return_value=None)
            app._build_main_break_window = mock.Mock()
            app._apply_break_background = mock.Mock()
            original_mkdir = Path.mkdir

            def reject_data_directory(path, *args, **kwargs):
                if path == root:
                    raise PermissionError("data volume disconnected")
                return original_mkdir(path, *args, **kwargs)

            app.timer_engine.start_work(1)
            app.work_time_left = 1
            now[0] += 2
            monitor = SimpleNamespace(width=1280, height=720, x=0, y=0, is_primary=True)
            with mock.patch.object(Path, "mkdir", reject_data_directory), mock.patch(
                "breakkeeper.logging_utils.LOG_FILE", root / "app.log"
            ), mock.patch("breakkeeper.break_view.get_safe_monitors", return_value=[monitor]), mock.patch(
                "breakkeeper.ui.tk.Toplevel"
            ) as screen:
                app._tick()
                screen.assert_called_once_with(app.root)
                app._build_main_break_window.assert_called_once_with(screen.return_value, monitor)
                self.assertEqual(len(app.break_windows), 1)
                self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 0)
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
                now[0] += app.config["break_time_seconds"] + 1
                app._tick()
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_READY)
                app.return_to_work()
                self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 1)
            self.assertTrue(app.stats.save(force=True))
            saved = json.loads((root / "stats.json").read_text())
            self.assertEqual(saved["total_breaks_started"], 1)
            self.assertEqual(saved["total_breaks_completed"], 1)

    def test_exit_flushes_pending_stats_before_stopping_without_a_dialog(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            app, _ = self.runtime(path)
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")):
                app.stats.mark_break_started()
            with mock.patch("tkinter.messagebox.askyesno") as confirm:
                app.quit_app()
            self.assertTrue(app._closing)
            self.assertEqual(json.loads(path.read_text())["total_breaks_started"], 1)
            confirm.assert_not_called()
            app.root.quit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
