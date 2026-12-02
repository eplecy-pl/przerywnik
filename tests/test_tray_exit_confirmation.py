"""Focused real-Tk checks on isolated profiles; never the installed app."""
import unittest
from unittest import mock
import customtkinter as ctk
from test_status_panel import status_app
from test_settings_viewport import settle
from breakkeeper import window_placement as placement
from breakkeeper.timer_engine import TimerState
from breakkeeper.update_checker import UpdateInfo
from breakkeeper.update_dialog import UpdateDialog


def buttons(window):
    result = {}
    for child in window.winfo_children():
        if isinstance(child, ctk.CTkButton):
            result[child.cget("text")] = child
        result.update(buttons(child))
    return result


class TrayExitConfirmationTests(unittest.TestCase):
    def test_hidden_panel_cancel_escape_and_x_preserve_timer_and_single_modal(self):
        with status_app(prepare_settings=False) as app:
            app.start_timer(show_choice_dialog=False)
            app.pause_work()
            app.root.withdraw()
            before = (app.timer_engine.snapshot(), app.work_time_left, app.is_running)
            with mock.patch.object(app, "quit_app") as quit_app:
                for cancel in ("button", "escape", "x"):
                    with self.subTest(cancel=cancel):
                        app._confirm_tray_exit()
                        dialog = app._tray_exit_dialog
                        settle(app.root)
                        app._confirm_tray_exit()
                        self.assertIs(app._tray_exit_dialog, dialog)
                        self.assertTrue(dialog.winfo_viewable())
                        self.assertEqual(app.root.state(), "withdrawn")
                        controls = buttons(dialog)
                        self.assertEqual(set(controls), {"Tak, wyłącz", "Anuluj"})
                        self.assertEqual(dialog.focus_get(), controls["Anuluj"]._canvas)
                        areas = placement.get_work_areas()
                        primary = next((area for area in areas if area.primary), areas[0])
                        actual = placement.capture_placement(dialog.winfo_id(), areas).rect
                        target = primary.work
                        self.assertLessEqual(abs((actual.left + actual.right) - (target.left + target.right)), 6)
                        self.assertLessEqual(abs((actual.top + actual.bottom) - (target.top + target.bottom)), 6)
                        if cancel == "button":
                            controls["Anuluj"].invoke()
                        elif cancel == "escape":
                            dialog.event_generate("<Escape>")
                        else:
                            dialog.tk.call(dialog.protocol("WM_DELETE_WINDOW"))
                        settle(app.root)
                        self.assertIsNone(app._tray_exit_dialog)
                        self.assertEqual(app.root.state(), "withdrawn")
                        self.assertEqual((app.timer_engine.snapshot(), app.work_time_left, app.is_running), before)
                quit_app.assert_not_called()

    def test_confirmation_calls_common_exit_only_after_explicit_yes(self):
        with status_app(prepare_settings=False) as app, mock.patch.object(app, "quit_app") as quit_app:
            app._confirm_tray_exit()
            settle(app.root)
            quit_app.assert_not_called()
            buttons(app._tray_exit_dialog)["Tak, wyłącz"].invoke()
            quit_app.assert_called_once_with()
            self.assertIsNone(app._tray_exit_dialog)

    def test_confirmed_hidden_exit_keeps_real_unsaved_settings_safeguard(self):
        with status_app() as app:
            app.work_time_var.set("47")
            app._settings_changed()
            self.assertTrue(app.settings_dirty())
            app.root.withdraw()
            observed = []
            def stay_with_draft():
                draft_dialog = app._settings_changes_dialog
                observed.append(bool(draft_dialog.winfo_viewable()))
                buttons(draft_dialog)["Zostań"].invoke()
            app._confirm_tray_exit()
            settle(app.root)
            app.root.after(100, stay_with_draft)
            buttons(app._tray_exit_dialog)["Tak, wyłącz"].invoke()
            self.assertEqual(observed, [True])
            self.assertFalse(app._closing)
            self.assertTrue(app.settings_dirty())
            self.assertEqual(app.work_time_var.get(), "47")
            self.assertEqual(app.root.state(), "withdrawn")

    def test_real_update_textbox_preserves_newlines_and_historical_notes(self):
        base = "Usprawniono działanie aplikacji."
        notes = base + "\n\n- Czytelniejsze menu zasobnika.\n- Potwierdzenie wyłączenia aplikacji."
        with status_app(prepare_settings=False) as app:
            for text in (base, notes, "Historyczna poprawna nota bez nowego wstępu."):
                with self.subTest(text=text):
                    info = UpdateInfo("2.0.0", "stable", "recommended", "", text,
                                      "https://eplecy.pl/setup.exe", "a" * 64, "0.0.0", size_bytes=10)
                    dialog = UpdateDialog(app, info)
                    settle(app.root)
                    self.assertEqual(dialog.notes.get("1.0", "end-1c"), text)
                    self.assertTrue(dialog.notes.winfo_viewable())
                    if text == notes:
                        self.assertEqual(dialog.notes.get("2.0", "2.end"), "")
                        self.assertTrue(dialog.notes.get("3.0", "3.end").startswith("- "))
                        self.assertTrue(dialog.notes.get("4.0", "4.end").startswith("- "))
                    dialog.close()
                    settle(app.root)
