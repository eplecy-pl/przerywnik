from __future__ import annotations

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk

from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.content_loader import DEFAULT_UI_STRINGS, load_ui_strings
import test_break_return_preview as return_tests


class PrimaryQuotePolicyTests(unittest.TestCase):
    def test_static_space_hint_preserves_three_changes_and_stop_message(self):
        self.assertEqual(load_ui_strings("pl")["space_hint_default"], "Spacja: zmień myśl")
        self.assertEqual(DEFAULT_UI_STRINGS["space_hint_default"], "Spacja: zmień myśl")
        for preview in (False, True):
            for hint_on in (False, True):
                with self.subTest(preview=preview, hint_on=hint_on), tempfile.TemporaryDirectory() as tmp:
                    app, _ = return_tests.BreakReturnPreviewTests().app(Path(tmp))
                    app.is_test_break = preview
                    app.quote_cycles_left = 3
                    app.stop_messages = ["Koniec wyboru. Odpocznij od ekranu."]
                    app.quote_lbl = mock.Mock()
                    hint = mock.Mock() if hint_on else None
                    app.space_hint_lbl = hint
                    app._select_primary_quote = mock.Mock(return_value={"text": "Kolejna myśl."})
                    app._select_brand_nudge = mock.Mock(return_value=None)
                    for remaining in (2, 1, 0):
                        self.assertEqual(app.cycle_quote(), "break")
                        self.assertEqual(app.quote_cycles_left, remaining)
                    app.cycle_quote()
                    self.assertEqual(app.current_quote["text"], app.stop_messages[0])
                    self.assertEqual(app._select_primary_quote.call_count, 3)
                    app._break_ready_to_return = True
                    app.cycle_quote()
                    self.assertEqual(app._select_primary_quote.call_count, 3)
                    if hint is not None:
                        hint.config.assert_not_called()
    def test_native_long_double_click_interval_is_preserved(self):
        for milliseconds in (1, 500, 1000, 5000):
            with self.subTest(milliseconds=milliseconds), mock.patch(
                    "ctypes.windll.user32.GetDoubleClickTime", return_value=milliseconds):
                self.assertEqual(BreakEnforcerApp._break_double_click_ms(), milliseconds)
    def test_material_preferences_also_filter_primary_quote(self):
        quote = {"id": "materialy-eplecy-checklista", "text": "Checklista do pobrania",
                 "content_kind": "education", "action_link_key": "checklist_url"}
        plain = {"id": "local", "text": "Spójrz w dal i zmień pozycję."}
        for key in ("checklist_received", "show_checklist", "educational_materials_enabled", "brand_ad_frequency"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                app, _ = return_tests.BreakReturnPreviewTests().app(Path(tmp))
                if key in ("show_checklist", "checklist_received"):
                    app.config["appearance"][key] = key == "checklist_received"
                elif key == "brand_ad_frequency":
                    app.config[key] = 0
                else:
                    app.config["content"][key] = False
                app.quote_repo = mock.Mock()
                app.quote_repo.all_quotes.return_value = [quote, plain]
                app.quote_repo.next_quote.side_effect = [quote, plain]
                self.assertEqual(app._select_primary_quote(), plain)
                self.assertTrue(app._primary_quote_allowed(plain))

    def test_plain_advice_is_not_a_material_by_its_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _ = return_tests.BreakReturnPreviewTests().app(Path(tmp))
            app.config["brand_ad_frequency"] = 0
            app.config["appearance"]["checklist_received"] = True
            app.config["content"]["educational_materials_enabled"] = False
            self.assertTrue(app._primary_quote_allowed({
                "id": "ordinary-monitor-tip", "text": "Twoja własna checklista może zaczekać. Spójrz w dal."}))
            self.assertFalse(app._primary_quote_allowed({
                "id": "materialy-eplecy-checklista-49", "text": "Stare zaproszenie z cache."}))
            self.assertTrue(app._primary_quote_allowed({
                "id": "biurko-monitor-01", "text": "Zwykła porada bez zaproszenia."}))
            self.assertFalse(app._primary_quote_allowed({
                "id": "biurko-monitor-01", "text": "Stara porada z CTA.", "action_text": "Odbierz"}))


class RealTkBreakReadyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app, _ = return_tests.BreakReturnPreviewTests().app(Path(self.temp.name))
        self.app.ui_text = load_ui_strings("pl")
        try:
            self.root = ctk.CTk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.root.withdraw()
        def destroy_root():
            for job in self.root.tk.call("after", "info"):
                self.root.after_cancel(job)
            self.root.destroy()
        self.addCleanup(destroy_root)
        app = self.app
        app.root = self.root
        app._logo_image_refs = []
        app._background_refs = []
        app._break_completion_labels = []
        app._break_legal_labels = []
        app._break_ready_elements = []
        app._show_break_ready = BreakEnforcerApp._show_break_ready.__get__(app)
        app._close_break_windows = BreakEnforcerApp._close_break_windows.__get__(app)
        app._refocus_break_window = mock.Mock()
        app._break_double_click_ms = lambda: 200
        app._install_break_input_bindings()
        self.windows = []
        app.break_windows = self.windows
        for offset in (0, 80):
            window = tk.Toplevel(self.root)
            window.geometry(f"800x600+{offset}+{offset}")
            window._breakkeeper_monitor = SimpleNamespace(width=800, height=600)
            self.windows.append(window)
        app.main_break_window = self.windows[0]
        self.clicks_underneath = mock.Mock()
        self.logo = tk.Label(self.windows[1], text="logo")
        self.logo.pack()
        self.logo.bind("<Button-1>", self.clicks_underneath)
        for window in self.windows:
            app._bind_break_refocus_tree(window)
        self.pump(20)

    def pump(self, milliseconds):
        end = time.monotonic() + milliseconds / 1000
        while time.monotonic() < end:
            self.root.update()
            time.sleep(.005)

    def key(self, key, pressed=True, target=None):
        window = target or self.windows[0]
        window.focus_force()
        self.root.update()
        window.event_generate(f"<Key{'Press' if pressed else 'Release'}-{key}>")
        self.root.update()

    def click(self, widget, pressed=True):
        widget.event_generate(f"<Button{'Press' if pressed else 'Release'}-1>", x=3, y=3)
        self.root.update()

    def ready(self):
        with mock.patch("ctypes.windll.user32.GetAsyncKeyState", return_value=0, create=True):
            self.app._complete_break()
        self.root.update()

    def test_held_enter_repeat_and_fresh_release_return_once(self):
        self.key("Return")
        self.ready()
        for _ in range(3):
            self.key("Return", False)
            self.key("Return")
        self.pump(280)
        self.assertTrue(self.app.is_break)
        self.key("Return", False)
        self.pump(80)
        action = self.app.break_action_btn
        action.focus_set()
        self.key("Return")
        self.assertEqual(action.cget("text"), "Wracam do pracy…")
        self.pump(250)
        self.assertTrue(self.app.is_break, "a held key must not return")
        self.key("Return", False)
        self.pump(300)
        self.assertFalse(self.app.is_break)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 1)
        self.assertEqual(self.app.stats.snapshot()["total_breaks_completed"], 1)
        self.assertEqual(self.app._break_refocus_ids, set())
        self.assertIsNone(self.app._break_input_tag)

    def test_space_changes_thought_during_countdown_and_only_a_fresh_press_returns(self):
        self.app.quote_cycles_left = 3
        self.app._select_primary_quote = mock.Mock(return_value={"text": "Kolejna myśl."})
        self.app._select_brand_nudge = mock.Mock(return_value=None)
        cycles = self.app.quote_cycles_left
        self.key("space")
        self.assertEqual(self.app.quote_cycles_left, cycles - 1)
        self.ready()
        self.key("space", False)
        self.pump(260)
        self.assertTrue(self.app.is_break, "release of the countdown Space must not close READY")
        self.key("space")
        self.key("space")  # an autorepeat press is still one held key
        self.key("space", False)
        self.pump(300)
        self.assertFalse(self.app.is_break)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 1)

    def test_preheld_pointer_and_second_monitor_double_click_consumed(self):
        self.click(self.logo)
        self.clicks_underneath.reset_mock()
        self.ready()
        self.click(self.logo, False)
        self.pump(250)
        self.assertTrue(self.app.is_break)
        # Target the pre-existing logo, whose widget binding must not run READY.
        for _ in range(2):
            self.click(self.logo)
            self.click(self.logo, False)
            self.pump(70)
        self.assertTrue(self.app.is_break)
        self.clicks_underneath.assert_not_called()
        self.pump(220)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 1)
        self.assertFalse(self.app.is_break)

    def test_escape_and_close_cancel_all_owned_callbacks(self):
        self.ready()
        self.app._schedule_break_refocus(delays=(500, 700))
        self.key("Escape")
        self.key("Escape", False)
        self.pump(80)
        self.assertIsNotNone(self.app._break_exit_after_id)
        self.app._close_break_windows()
        self.app._refocus_break_window.reset_mock()
        self.app.is_break = False
        self.pump(750)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 0)
        self.app._refocus_break_window.assert_not_called()
        self.assertIsNone(self.app._break_exit_after_id)
        self.assertIsNone(self.app._escape_release_id)

    def test_ready_geometry_scales_and_hides_active_content(self):
        active = tk.Frame(self.windows[0])
        active.place(x=1, y=1, width=100, height=100)
        self.app._break_content_container = active
        self.ready()
        self.assertFalse(active.winfo_ismapped())
        self.assertEqual(len(self.app._break_ready_elements), 2)
        for item in self.app._break_ready_elements:
            panel = item["panel"]
            self.assertGreaterEqual(panel.winfo_y(), 0)
            self.assertLessEqual(panel.winfo_y() + panel.winfo_height(), 600)
            self.assertGreaterEqual(item["action"].winfo_height(), 76)
            self.assertEqual(item["title"].cget("text"), "Przerwa ukończona")
            self.assertIn("Spację", item["hint"].cget("text"))
            title, action, hint = (item[key] for key in ("title", "action", "hint"))
            above = action.winfo_y() - (title.winfo_y() + title.winfo_height())
            below = hint.winfo_y() - (action.winfo_y() + action.winfo_height())
            self.assertGreater(above, 0)
            self.assertLessEqual(abs(above - below), 2)
        self.app._close_break_windows()

    def test_ready_moves_keyboard_focus_to_return_action(self):
        self.app._schedule_break_refocus = mock.Mock()
        self.ready()
        action = self.app.break_action_btn
        self.assertIs(action, self.app._break_ready_elements[0]["action"])
        self.assertTrue(action.winfo_exists())
        self.app._schedule_break_refocus.assert_called_once_with(delays=(80, 250, 700))
        self.app._close_break_windows()

    def test_auto_close_still_returns_immediately_and_cancels_refocus(self):
        self.app._schedule_break_refocus(delays=(80, 180))
        self.app._break_auto_close = True
        self.app._complete_break()
        self.assertFalse(self.app.is_break)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 1)
        self.pump(250)
        self.app._refocus_break_window.assert_not_called()

    def test_fresh_click_resumes_after_old_held_enter_is_released(self):
        self.key("Return")
        self.ready()
        self.click(self.logo)
        self.click(self.logo, False)
        self.pump(240)
        self.assertTrue(self.app.is_break)
        self.key("Return", False)
        self.pump(300)
        self.assertFalse(self.app.is_break)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 1)
        self.clicks_underneath.assert_not_called()

    def test_fresh_enter_resumes_after_old_held_pointer_is_released(self):
        self.click(self.logo)
        self.clicks_underneath.reset_mock()
        self.ready()
        self.key("Return")
        self.key("Return", False)
        self.pump(300)
        self.assertTrue(self.app.is_break)
        self.click(self.logo, False)
        self.pump(240)
        self.assertFalse(self.app.is_break)
        self.assertEqual(self.app.stats.snapshot()["total_work_returns"], 1)
        self.clicks_underneath.assert_not_called()

    def test_simulated_monitors_with_distinct_dpi_keep_ready_inside_each_window(self):
        for window, dpi in zip(self.windows, (1., 1.5)):
            ctk.CTkButton(window, text="DPI registration")
            ctk.ScalingTracker.window_dpi_scaling_dict[window] = dpi
            ctk.ScalingTracker.update_scaling_callbacks_for_window(window)
        self.ready()
        sizes = []
        for item in self.app._break_ready_elements:
            panel, action = item["panel"], item["action"]
            self.assertGreaterEqual(panel.winfo_y(), 0)
            self.assertLessEqual(panel.winfo_y() + panel.winfo_height(), 600)
            sizes.append(action.winfo_height())
        self.assertGreater(sizes[1], sizes[0])
        self.app._close_break_windows()


if __name__ == "__main__":
    unittest.main()
