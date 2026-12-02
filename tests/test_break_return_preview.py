from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper.config import validate_config
from breakkeeper.stats_store import StatsStore
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.ui import BreakEnforcerApp


class BreakReturnPreviewTests(unittest.TestCase):
    def app(self, path: Path, *, auto_close: bool = False):
        now = SimpleNamespace(value=100.0)
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"behavior": {"auto_close_break_screen": auto_close}})
        app.timer_engine = TimerEngine(clock=lambda: now.value)
        app.timer_engine.begin_break(120)
        app.stats = StatsStore(path / "stats.json")
        app.stats.mark_break_started()
        app.is_running = True
        app.is_break = True
        app.is_test_break = False
        app._break_ready_to_return = False
        app._break_auto_close = auto_close
        app._active_break_seconds = 120
        app._return_key_down = False
        app._return_release_id = None
        app._preview_config = None
        app.work_time_left = 0
        app.break_time_left = 0
        app.root = mock.Mock()
        app.status_lbl = mock.Mock()
        app.time_left_lbl = mock.Mock()
        for name in ("_close_break_windows", "_refresh_stats_labels", "_refresh_welcome",
                     "_sync_status_buttons", "_update_time_displays", "_queue_milestone", "_show_break_ready"):
            setattr(app, name, mock.Mock())
        return app, now

    def test_default_waits_indefinitely_and_return_counts_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, now = self.app(Path(tmp))
            now.value = 220
            app._complete_break()
            now.value = 3700
            for _ in range(3):
                app.timer_engine.tick()
                app._complete_break()
                self.assertTrue(app._handle_afk_state())
            self.assertTrue(app.is_break)
            self.assertEqual(app.timer_engine.state, TimerState.BREAK_READY)
            self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 1)
            self.assertEqual(app.stats.snapshot()["total_work_returns"], 0)
            app._close_break_windows.assert_not_called()
            app.return_to_work()
            app.return_to_work()
            self.assertEqual(app.timer_engine.remaining_seconds(), 1800)
            self.assertEqual(app.stats.snapshot()["total_work_returns"], 1)
            app._close_break_windows.assert_called_once()

    def test_auto_close_is_frozen_for_this_break(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.app(Path(tmp), auto_close=True)
            app.config["behavior"]["auto_close_break_screen"] = False
            app._complete_break()
            self.assertFalse(app.is_break)
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertEqual(app.stats.snapshot()["total_work_returns"], 1)

    def test_escape_after_completion_returns_without_snooze_penalty(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.app(Path(tmp))
            app._complete_break()
            app.snooze_break()
            self.assertEqual(app.timer_engine.remaining_seconds(), 1800)
            self.assertEqual(app.stats.snapshot()["total_snoozes"], 0)

    def test_held_return_does_not_confirm_newly_completed_break(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.app(Path(tmp))
            app.on_enter_break()
            app._complete_break()
            app.on_enter_break()
            self.assertTrue(app.is_break)
            app.on_return_key_release()
            app.root.after.call_args.args[1]()
            app.on_enter_break()
            self.assertTrue(app.is_break)
            app.on_return_key_release()
            app.root.after.call_args.args[1]()
            app.root.after.call_args.args[1]()
            self.assertFalse(app.is_break)

    def test_start_cannot_replace_active_or_ready_session_and_stop_closes_it(self):
        for ready in (False, True):
            with self.subTest(ready=ready), tempfile.TemporaryDirectory() as tmp:
                app, _ = self.app(Path(tmp))
                app.tray_icon = None
                app._refresh_next_result = mock.Mock()
                if ready:
                    app._complete_break()
                state = app.timer_engine.state
                app.start_timer()
                self.assertEqual(app.timer_engine.state, state)
                app.stop_timer()
                self.assertFalse(app.is_break)
                self.assertEqual(app.timer_engine.state, TimerState.STOPPED)
                self.assertEqual(app.stats.snapshot()["total_work_returns"], 0)
                app._close_break_windows.assert_called_once()

    def test_save_failure_does_not_duplicate_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = self.app(Path(tmp))
            with mock.patch("breakkeeper.stats_store.os.replace", side_effect=PermissionError("locked")):
                app._complete_break()
                app._complete_break()
            self.assertTrue(app.stats.save_error)
            self.assertEqual(app.stats.snapshot()["total_breaks_completed"], 1)
            self.assertTrue(app.stats.save(force=True))

    def test_many_previews_preserve_fractional_work_time(self):
        now = SimpleNamespace(value=1.0)
        engine = TimerEngine(clock=lambda: now.value)
        engine.start_work(60)
        now.value += 0.25
        for _ in range(50):
            saved = engine.snapshot()
            engine.begin_break(10)
            now.value += 10
            engine.restore(saved)
        self.assertAlmostEqual(engine.snapshot().remaining_seconds, 59.75)

    def test_preview_uses_draft_and_does_not_touch_quote_rotation_or_disk(self):
        from test_settings_remote_policy import SettingsRemotePolicyTests

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = SettingsRemotePolicyTests().settings_app(root / "config.yaml")
            app.quote_repo.all_quotes.return_value = [{"text": "Spójrz w dal."}, {"text": "Zmień pozycję."}]
            app.quote_repo.brand_nudges = []
            original = (root / "config.yaml").read_bytes()
            app.is_break = False
            app.is_running = True
            app.work_time_left = 600
            app.is_test_break = False
            app.bg_color_var.get = lambda: "#151515"
            app._sync_status_buttons = mock.Mock()
            app._update_time_displays = mock.Mock()
            app._close_break_windows = mock.Mock()
            app._settings_saved_values = app._settings_form_values()
            app.bg_color_var.get = lambda: "#101010"
            app._preview_focus = None

            def open_preview(*, test):
                self.assertTrue(test)
                self.assertEqual(app._break_view_config["appearance"]["background_color"], "#101010")
                self.assertEqual(app.config["appearance"]["background_color"], "#050505")
                app.timer_engine.begin_break(10)
                app.current_quote = app._select_primary_quote(test=True)
            app.trigger_break = open_preview
            app.trigger_test_break()
            app.cycle_quote()
            app.snooze_break()
            self.assertEqual((root / "config.yaml").read_bytes(), original)
            app.quote_repo.next_quote.assert_not_called()
            app.quote_repo.set_tone.assert_not_called()
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertTrue(app.settings_dirty())

    def test_failed_save_blocks_quit_with_draft_preserved(self):
        from test_settings_remote_policy import SettingsRemotePolicyTests

        with tempfile.TemporaryDirectory() as tmp:
            app = SettingsRemotePolicyTests().settings_app(Path(tmp) / "config.yaml")
            app._settings_saved_values = app._settings_form_values()
            app.snooze_long_var.get = lambda: "invalid"
            with mock.patch.object(app, "_ask_settings_changes", return_value="save"):
                self.assertFalse(app._resolve_settings_before_exit())
            self.assertTrue(app.settings_dirty())

    def test_partial_monitor_creation_failure_closes_created_window_and_restores_timer(self):
        from test_settings_remote_policy import SettingsRemotePolicyTests

        with tempfile.TemporaryDirectory() as tmp:
            app = SettingsRemotePolicyTests().settings_app(Path(tmp) / "config.yaml")
            app.is_running, app.is_break, app.is_test_break = True, False, False
            app.quote_repo.all_quotes.return_value = [{"text": "Spójrz w dal."}]
            app.quote_repo.brand_nudges = []
            app.work_time_left = 600
            app._sync_status_buttons = mock.Mock()
            app._update_time_displays = mock.Mock()
            app._build_main_break_window = mock.Mock()
            app._apply_break_background = mock.Mock()
            window = mock.Mock()
            monitor = SimpleNamespace(width=800, height=600, x=0, y=0)
            snapshot = app.timer_engine.snapshot()
            with mock.patch("breakkeeper.ui.get_safe_monitors", return_value=[monitor, monitor]), mock.patch(
                "breakkeeper.ui.tk.Toplevel", side_effect=[window, RuntimeError("second monitor failed")]
            ):
                app.trigger_test_break()
            window.destroy.assert_called_once()
            self.assertFalse(app.is_break)
            self.assertFalse(app.is_test_break)
            self.assertEqual(app.timer_engine.snapshot(), snapshot)
            app.quote_repo.next_quote.assert_not_called()


@unittest.skipUnless(os.name == "nt", "real Tk geometry smoke requires Windows")
class RealTkSettingsLayoutTests(unittest.TestCase):
    def test_minimum_window_layout_at_emulated_scalings_and_all_settings_tabs(self):
        repo_root = Path(__file__).resolve().parents[1]
        qa_root = repo_root / ".runtime" / "tests"
        qa_root.mkdir(parents=True, exist_ok=True)
        script = textwrap.dedent(
            r'''
            import hashlib, json, os, socket, sys
            from pathlib import Path

            scale = float(sys.argv[1])
            repo_root = Path(sys.argv[2]).resolve()
            sys.path.insert(0, str(repo_root))
            qa_root = Path(os.environ["LOCALAPPDATA"]).resolve()
            profile = qa_root / "eplecy" / "Przerywnik"

            def snapshot():
                if not profile.exists():
                    return {}
                result = {}
                for path in profile.rglob("*"):
                    if path.is_file():
                        stat = path.stat()
                        result[str(path.relative_to(profile))] = (
                            stat.st_mtime_ns, stat.st_size,
                            hashlib.sha256(path.read_bytes()).hexdigest(),
                        )
                return result

            before = snapshot()
            try:
                import customtkinter as ctk
                ctk.set_widget_scaling(scale)
                original_connect = socket.socket.connect
                socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(
                    AssertionError("network connect attempted")
                )
                socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(
                    AssertionError("network attempted")
                )
                from breakkeeper.ui import BreakEnforcerApp
                app = BreakEnforcerApp(
                    enable_tray=False,
                    enable_background_services=False,
                    enable_runtime_callbacks=False,
                    read_only_profile=True,
                )
            except Exception as exc:
                import tkinter
                if isinstance(exc, tkinter.TclError):
                    print(json.dumps({"skip": "Tk unavailable: " + str(exc)}))
                    raise SystemExit(77)
                raise

            root = app.root
            try:
                app._finish_view_build("Ustawienia")
                root.update()
                root.geometry(f"{round(620 * scale)}x{round(560 * scale)}+40+40")
                root.update_idletasks()
                root.update()

                def rect(widget):
                    return (
                        widget.winfo_rootx() - root.winfo_rootx(),
                        widget.winfo_rooty() - root.winfo_rooty(),
                        widget.winfo_width(), widget.winfo_height(),
                    )

                def descendants(widget):
                    result = []
                    for child in widget.winfo_children():
                        result.append(child)
                        result.extend(descendants(child))
                    return result

                def inside(bounds, width, height):
                    x, y, w, h = bounds
                    return x >= 0 and y >= 0 and x + w <= width and y + h <= height

                app._select_tab_immediately(app.tabview, "Ustawienia")
                measurements = []
                for name in ("Najważniejsze", "Wygląd", "Zaawansowane"):
                    app._select_tab_immediately(app.settings_tabs, name)
                    root.update_idletasks()
                    root.update()
                    settings = rect(app.settings_tabs)
                    footer = rect(app.settings_footer)
                    save = rect(app.save_settings_btn)
                    frames = [
                        child for child in descendants(app.settings_tabs.tab(name))
                        if isinstance(child, ctk.CTkScrollableFrame)
                    ]
                    assert frames, f"scroll frame missing: {name}"
                    canvas = frames[0]._parent_canvas
                    positions = []
                    for fraction in (0.0, 1.0, 0.0):
                        canvas.yview_moveto(fraction)
                        root.update_idletasks()
                        root.update()
                        positions.append(tuple(round(v, 4) for v in canvas.yview()))
                        assert save == rect(app.save_settings_btn), f"save moved while scrolling: {name}"
                        if name == "Wygląd" and fraction == 1.0:
                            preview = rect(app.preview_btn)
                            viewport = rect(canvas)
                            assert app.preview_btn.winfo_ismapped()
                            assert preview[0] >= viewport[0] and preview[0] + preview[2] <= viewport[0] + viewport[2], (preview, viewport)
                            assert preview[1] >= viewport[1] and preview[1] + preview[3] <= viewport[1] + viewport[3], (preview, viewport)

                    width, height = root.winfo_width(), root.winfo_height()
                    assert (width, height) == (round(620 * scale), round(560 * scale))
                    assert settings[1] + settings[3] <= footer[1], (settings, footer)
                    assert inside(settings, width, height)
                    assert inside(footer, width, height)
                    assert inside(save, width, height) and save[2] > 0 and save[3] > 0
                    assert app.save_settings_btn.winfo_ismapped()
                    measurements.append({
                        "tab": name, "client": [width, height], "settings": settings,
                        "footer": footer, "save": save, "scroll": positions,
                    })
            finally:
                try:
                    app._closing = True
                    root.destroy()
                except Exception:
                    pass
                try:
                    socket.socket.connect = original_connect
                except Exception:
                    pass

            after = snapshot()
            assert before == after, "read-only profile was modified"
            print(json.dumps({"scale": scale, "measurements": measurements,
                              "profile_unchanged": True}, ensure_ascii=False))
            '''
        )

        for scale in (1.0, 1.5, 2.0):
            with self.subTest(scale=scale), tempfile.TemporaryDirectory(
                prefix="r7-layout-", dir=qa_root
            ) as temp_dir:
                isolated = Path(temp_dir)
                env = os.environ.copy()
                for key in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
                    value = isolated / key.lower()
                    value.mkdir(parents=True, exist_ok=True)
                    env[key] = str(value)
                result = subprocess.run(
                    [sys.executable, "-B", "-c", script, str(scale), str(repo_root)],
                    cwd=repo_root, env=env, capture_output=True, text=True, timeout=45,
                )
                if result.returncode == 77:
                    self.skipTest(result.stdout.strip() or "Tk display unavailable")
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertTrue(payload["profile_unchanged"])
                self.assertEqual(len(payload["measurements"]), 3)


if __name__ == "__main__":
    unittest.main()
