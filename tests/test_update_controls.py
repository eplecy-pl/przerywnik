"""Offline UI acceptance: one update offer, local feedback and switch semantics."""
from dataclasses import replace
import ctypes
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import customtkinter as ctk
from PIL import ImageGrab
import yaml

from breakkeeper import ui, update_dialog
from breakkeeper.accessibility import contrast_ratio
from breakkeeper import APP_VERSION
from breakkeeper.config import ConfigManager, DEFAULT_CONFIG, validate_config
from breakkeeper.ui_palette import COLORS, install_theme
from breakkeeper.update_checker import UpdateCheckResult, UpdateInfo
from test_settings_viewport import settle, rectangle, visible_rectangle, scroll_control_into_view
from test_status_panel import status_app
import test_update_release_flow as release_fixtures


APP = Path(__file__).resolve().parents[1]
PROOF = APP / ".runtime" / "update-ui-20261027"


_CURRENT_RELEASE = APP_VERSION.split("-", 1)[0].split(".")
if "-" in APP_VERSION:
    NEXT_VERSION = ".".join(_CURRENT_RELEASE)
else:
    NEXT_VERSION = ".".join((*_CURRENT_RELEASE[:2], str(int(_CURRENT_RELEASE[2]) + 1)))


def offer(version=NEXT_VERSION):
    return UpdateInfo(version, "stable", "recommended", "", "Reset odliczania po uśpieniu komputera i ogólne usprawnienia działania aplikacji.",
                      "https://eplecy.pl/setup.exe", "a" * 64, "0.0.0", size_bytes=1234)


def capture(window, name):
    PROOF.mkdir(parents=True, exist_ok=True)
    window.update()
    ancestor = ctypes.windll.user32.GetAncestor
    ancestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    ancestor.restype = ctypes.c_void_p
    ImageGrab.grab(window=ancestor(window.winfo_id(), 2)).save(PROOF / name)


class UpdateControlsTests(unittest.TestCase):
    def test_new_profile_defaults_reset_and_explicit_old_off_survive_roundtrip(self):
        packaged = yaml.safe_load((APP / "config.yaml").read_text(encoding="utf-8"))
        for flags in (DEFAULT_CONFIG["content"], packaged["content"], validate_config({})["content"]):
            self.assertTrue(flags["remote_content_enabled"])
            self.assertTrue(flags["promotional_materials_enabled"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            manager = ConfigManager(path)
            fresh = manager.load()
            self.assertTrue(fresh["content"]["remote_content_enabled"])
            for value in (False, "false"):
                manager.save(validate_config({"content": {
                    "remote_content_enabled": value, "promotional_materials_enabled": value}}))
                restored = manager.load()
                self.assertFalse(restored["content"]["remote_content_enabled"])
                self.assertFalse(restored["content"]["promotional_materials_enabled"])
            self.assertTrue(ui.should_fetch_remote_content({}))

    def test_one_check_owner_finishes_all_outcomes_without_top_feedback_or_stale_offer(self):
        with status_app() as app:
            app._set_status_feedback(text="Zachowaj mój komunikat.")
            tasks = []
            def deferred_thread(*, target, daemon):
                return SimpleNamespace(start=lambda: tasks.append(target))
            for result in (UpdateCheckResult(True, offer()), UpdateCheckResult(False, error="offline"),
                           UpdateCheckResult(True), UpdateCheckResult(True, replace(offer(), version="1.0.1"))):
                with mock.patch.object(ui.threading, "Thread", side_effect=deferred_thread), \
                        mock.patch.object(app, "_check_updates_with_fallback", return_value=result) as check, \
                        mock.patch.object(app.update_schedule, "mark_checked"), \
                        mock.patch.object(app.root, "after", side_effect=lambda _ms, fn, *args: fn(*args)):
                    app.check_updates_now()
                    app.check_updates_now()
                    app._begin_update_check(app._automatic_update_generation)
                    self.assertEqual(len(tasks), 1)
                    self.assertEqual(app.check_update_btn.cget("state"), "disabled")
                    self.assertEqual(app.install_update_btn.cget("state"), "disabled")
                    tasks.pop()()
                    check.assert_called_once()
                self.assertEqual(app.status_lbl.cget("text"), "Zachowaj mój komunikat.")
                self.assertNotIn("Sprawdzam", app.update_settings_status_lbl.cget("text"))
                self.assertFalse(app._update_check_busy)
                newer = result.info is not None and result.info.version == NEXT_VERSION
                self.assertEqual(app.install_update_btn.cget("state"), "normal" if newer else "disabled")
                self.assertEqual(bool(app.update_footer.winfo_manager()), newer)
                if newer:
                    with mock.patch.object(app, "_open_update_dialog") as opened:
                        app.install_update_btn.invoke()
                        opened.assert_called_once_with(result.info)
                else:
                    self.assertIsNone(app.pending_update)

    def test_automatic_and_late_built_widgets_share_offer_and_no_update_clears_it(self):
        info = offer()
        late = object.__new__(ui.BreakEnforcerApp)
        late.brand = SimpleNamespace(app_version=APP_VERSION)
        late._show_update_available(info)  # No UI widgets exist yet.
        late.install_update_btn = mock.Mock()
        late._refresh_update_controls()
        late.install_update_btn.configure.assert_called_once_with(state="normal")
        with status_app() as app:
            app._finish_update_check(UpdateCheckResult(True, info), app._automatic_update_generation)
            self.assertEqual(app.install_update_btn.cget("state"), "normal")
            app._finish_update_check(UpdateCheckResult(True), None)
            self.assertFalse(app.update_footer.winfo_manager())
            self.assertEqual(app.install_update_btn.cget("state"), "disabled")

    def test_real_status_footer_and_equal_settings_actions_small_and_normal(self):
        for screen, scale, theme in (((1366, 768), 1, "Light"), ((800, 600), 2, "Dark")):
            with self.subTest(screen=screen, scale=scale, theme=theme), status_app(screen, scale, theme) as app:
                app._show_update_available(offer())
                app.tabview.set("Status")
                settle(app.root)
                self.assertEqual(visible_rectangle(app.update_lbl), rectangle(app.update_lbl))
                tab_bottom = app.tabview.tab("Status").winfo_rooty() + app.tabview.tab("Status").winfo_height()
                bottom = app.update_footer.winfo_rooty() + app.update_footer.winfo_height()
                self.assertLessEqual(abs(tab_bottom - bottom), 3)
                capture(app.root, f"status-{theme.lower()}-{scale}.png")
                app.tabview.set("Ustawienia")
                app.settings_tabs.set("Zaawansowane")
                settle(app.root)
                frame = app._settings_sections["Zaawansowane"]
                scroll_control_into_view(app, frame, app.check_update_btn)
                self.assertEqual(app.check_update_btn.winfo_width(), app.install_update_btn.winfo_width())
                self.assertEqual(app.check_update_btn.winfo_height(), app.install_update_btn.winfo_height())
                for button in (app.check_update_btn, app.install_update_btn):
                    self.assertEqual(visible_rectangle(button), rectangle(button))
                    self.assertLessEqual(button._text_label.winfo_reqwidth(), button.winfo_width() - 4)
                capture(app.root, f"advanced-{theme.lower()}-{scale}.png")

    def test_switch_values_knob_color_and_disabled_match_in_both_themes(self):
        install_theme()
        root = ctk.CTk()
        root.geometry("540x220+80+80")
        try:
            variable = ctk.BooleanVar(root, value=False)
            switch = ctk.CTkSwitch(root, text="Przełącznik", variable=variable)
            switch.pack(padx=40, pady=50)
            for index, theme in enumerate(("Light", "Dark")):
                ctk.set_appearance_mode(theme)
                variable.set(False)
                settle(root)
                off = switch._canvas.bbox("slider_parts")
                self.assertFalse(switch.get())
                self.assertEqual(switch._canvas.itemcget("inner_parts", "fill"), COLORS["switch_off"][index])
                self.assertGreaterEqual(contrast_ratio(COLORS["switch_thumb"][index], COLORS["switch_off"][index]), 3)
                self.assertGreaterEqual(contrast_ratio(COLORS["switch_thumb"][index], COLORS["background"][index]), 3)
                capture(root, f"switch-{theme.lower()}-off.png")
                switch.toggle()
                settle(root)
                on = switch._canvas.bbox("slider_parts")
                self.assertTrue(variable.get())
                self.assertTrue(switch.get())
                self.assertGreater(on[0], off[0])
                self.assertEqual(switch._canvas.itemcget("progress_parts", "fill"), COLORS["switch_on"][index])
                self.assertGreaterEqual(contrast_ratio(COLORS["switch_thumb"][index], COLORS["switch_on"][index]), 3)
                capture(root, f"switch-{theme.lower()}-on.png")
                switch.configure(state="disabled")
                switch.toggle()
                self.assertTrue(variable.get())
                self.assertEqual(switch._canvas.bbox("slider_parts"), on)
                switch.configure(state="normal")
        finally:
            root.destroy()
            ctk.set_appearance_mode("Light")

    def test_restart_handoff_keeps_short_ready_message_and_quits_after_valid_ready(self):
        dialog = release_fixtures.UpdateReleaseFlowTests().worker_dialog(offer())
        dialog.messages.put(("downloaded", (Path("candidate.exe"), Path("recovery.exe"))))
        dialog.poll()
        self.assertEqual(dialog.action.configure.call_args.kwargs["text"], "Uruchom ponownie")
        self.assertEqual(dialog.status.configure.call_args.kwargs["text"], "Uruchom ponownie, żeby dokończyć aktualizację.")
        dialog.status.reset_mock()
        process = SimpleNamespace(poll=lambda: None)
        request = {"schema": 1, "fixed": "synthetic"}
        with mock.patch.object(update_dialog.threading, "Thread", side_effect=release_fixtures.immediate_thread), \
                mock.patch.object(update_dialog, "prepare_request", return_value=Path("a" * 32)), \
                mock.patch.object(update_dialog, "read_record", return_value=request), \
                mock.patch.object(update_dialog, "launch_helper", return_value=process):
            dialog.install()
            dialog.status.configure.assert_not_called()
            # The successful close still requires the exact nonce/digest handshake.
            import hashlib
            from breakkeeper.update_transaction import record_bytes
            digest = hashlib.sha256(record_bytes(request)).hexdigest()
            def quit_app(**kwargs):
                dialog.app._closing = True
            dialog.app.quit_app.side_effect = quit_app
            with mock.patch.object(update_dialog, "read_record", return_value={"nonce": "a" * 32, "request_sha256": digest}):
                dialog.poll()
            dialog.app.quit_app.assert_called_once_with(for_update=True)
            dialog.status.configure.assert_not_called()

    def test_real_dialog_has_notes_and_simple_actions_then_restart_and_cleans_poll(self):
        with status_app() as app, mock.patch.object(update_dialog.sys, "frozen", True, create=True), \
                mock.patch.object(update_dialog, "load_publishers", return_value=()):
            dialog = update_dialog.UpdateDialog(app, offer())
            try:
                settle(app.root)
                self.assertEqual(dialog.action.cget("text"), "Aktualizuj teraz")
                self.assertEqual(dialog.action.cget("state"), "normal")
                self.assertFalse(dialog.status.winfo_manager())
                self.assertEqual(dialog.cancel_button.cget("text"), "Później")
                capture(dialog.window, "dialog-offer.png")
                dialog.messages.put(("downloaded", (Path("candidate.exe"), Path("recovery.exe"))))
                dialog.status.grid()
                # Simulate the scheduled callback, rather than create a second poll chain.
                dialog.window.after_cancel(dialog._poll_after_id)
                dialog._poll_after_id = None
                dialog.poll()
                settle(app.root)
                self.assertEqual(dialog.action.cget("text"), "Uruchom ponownie")
                self.assertEqual(dialog.status.cget("text"), "Uruchom ponownie, żeby dokończyć aktualizację.")
                capture(dialog.window, "dialog-restart.png")
                callback = dialog._poll_after_id
                dialog.close()
                self.assertNotIn(callback, app.root.tk.splitlist(app.root.tk.call("after", "info")))
            finally:
                if dialog.exists():
                    dialog.close()
