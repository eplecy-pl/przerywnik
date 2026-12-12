from __future__ import annotations

import unittest
import time
import tkinter as tk
import ctypes
from ctypes import wintypes
from PIL import Image
from copy import deepcopy
from types import SimpleNamespace
from unittest import mock

import customtkinter as ctk
from breakkeeper.ui_palette import COLORS
from breakkeeper.config import validate_config
from breakkeeper.app_icon import apply_window_icon
from breakkeeper.wizard import FirstRunWizard
from breakkeeper.milestones import ACHIEVEMENT_CATALOG
from breakkeeper.stats_store import DEFAULT_STATS
from breakkeeper.ui import BreakEnforcerApp, achievement_collection_view


def snapshot(**values):
    result = deepcopy(DEFAULT_STATS)
    result.update(values)
    return result


def native_icon_color_counts(window):
    """Read only this test window's native icon, not desktop pixels or CTk flags."""
    c, w = ctypes, wintypes
    class BitmapInfo(c.Structure):
        _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD), ("bits", w.WORD), ("compression", w.DWORD), ("imagesize", w.DWORD), ("x", w.LONG), ("y", w.LONG), ("used", w.DWORD), ("important", w.DWORD)]
    user, gdi = c.windll.user32, c.windll.gdi32
    user.GetParent.argtypes, user.GetParent.restype = [w.HWND], w.HWND
    user.SendMessageW.argtypes, user.SendMessageW.restype = [w.HWND, w.UINT, w.WPARAM, w.LPARAM], c.c_void_p
    user.GetDC.argtypes, user.GetDC.restype = [w.HWND], w.HDC
    gdi.CreateCompatibleDC.argtypes, gdi.CreateCompatibleDC.restype = [w.HDC], w.HDC
    gdi.CreateDIBSection.argtypes, gdi.CreateDIBSection.restype = [w.HDC, c.POINTER(BitmapInfo), w.UINT, c.POINTER(c.c_void_p), w.HANDLE, w.DWORD], w.HANDLE
    gdi.SelectObject.argtypes, gdi.SelectObject.restype = [w.HDC, w.HANDLE], w.HANDLE
    user.DrawIconEx.argtypes = [w.HDC, c.c_int, c.c_int, w.HANDLE, c.c_int, c.c_int, w.UINT, w.HANDLE, w.UINT]
    gdi.DeleteObject.argtypes = [w.HANDLE]
    gdi.DeleteDC.argtypes = [w.HDC]
    user.ReleaseDC.argtypes = [w.HWND, w.HDC]
    hwnd = user.GetParent(window.winfo_id())
    icon = user.SendMessageW(hwnd, 0x7f, 1, 0) or user.SendMessageW(hwnd, 0x7f, 0, 0)
    if not icon:
        return 0, 0
    dc = user.GetDC(hwnd)
    memory = gdi.CreateCompatibleDC(dc)
    pointer = c.c_void_p()
    info = BitmapInfo(40, 32, -32, 1, 32, 0, 4096, 0, 0, 0, 0)
    bitmap = gdi.CreateDIBSection(memory, c.byref(info), 0, c.byref(pointer), None, 0)
    previous = gdi.SelectObject(memory, bitmap)
    try:
        c.memset(pointer, 0, 4096)
        user.DrawIconEx(memory, 0, 0, icon, 32, 32, 0, None, 3)
        image = Image.frombytes("RGB", (32, 32), c.string_at(pointer, 4096), "raw", "BGRX")
        pixels = list(image.get_flattened_data() if hasattr(image, "get_flattened_data") else image.getdata())
        return sum(g > 100 and g > r * 1.4 and g > b * 1.4 for r, g, b in pixels), sum(min(pixel) > 230 for pixel in pixels)
    finally:
        gdi.SelectObject(memory, previous)
        gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(hwnd, dc)


class CollectionProjectionTests(unittest.TestCase):
    def test_horizon_advances_at_real_thresholds_and_keeps_earned(self):
        for count, upcoming in ((0, [1, 3]), (10, [25, 50]), (25, [50, 100]), (100, [250, 500])):
            with self.subTest(count=count):
                view = achievement_collection_view(snapshot(total_breaks_completed=count))
                rows = view["groups"]["breaks"]
                self.assertEqual([row["threshold"] for row in rows if not row["unlocked"]], upcoming)
                expected = [item.id for item in ACHIEVEMENT_CATALOG if item.family == "breaks" and item.visibility == "visible" and item.threshold <= count]
                self.assertEqual([row["id"] for row in rows if row["unlocked"]], expected)
                self.assertNotIn(1000, [row["threshold"] for row in rows if not row["unlocked"]])

    def test_all_categories_cap_pending_and_no_catalog_percentage(self):
        view = achievement_collection_view(snapshot(total_breaks_completed=25, total_break_minutes=180, days_with_breaks=35))
        for family, rows in view["groups"].items():
            self.assertLessEqual(sum(not row["unlocked"] for row in rows), 2, family)
        self.assertEqual(view["upcoming_count"], sum(not row["unlocked"] and row["visibility"] != "secret" for row in view["entries"]))
        self.assertNotIn("reward_count", view)
        self.assertNotIn("completion_rate", view)

    def test_nearest_two_are_independent_families_ranked_by_progress(self):
        view = achievement_collection_view(snapshot(total_breaks_completed=24, total_break_minutes=48, days_with_breaks=27))
        self.assertEqual([row["family"] for row in view["nearest"]], ["breaks", "days"])
        empty = achievement_collection_view(snapshot())
        self.assertEqual([row["family"] for row in empty["nearest"]], ["breaks", "time"])

    def test_secrets_are_masked_and_counts_do_not_double_count(self):
        raw = snapshot(achievement_ids_unlocked=["foreign_id"], milestone_ids_shown=["foreign_id"])
        before = deepcopy(raw)
        view = achievement_collection_view(raw)
        for item in view["groups"]["discoveries"]:
            self.assertEqual(item["title"], "Ukryte osiągnięcie")
            self.assertIsNone(item["threshold"])
            self.assertIsNone(item["progress"])
            self.assertNotIn("counter", item)
        self.assertEqual(raw, before)
        self.assertEqual(view["unlocked_count"], 0)
        earned = achievement_collection_view(snapshot(total_breaks_completed=42, days_with_breaks=7))
        self.assertEqual(earned["discoveries_unlocked"], 2)
        self.assertEqual(earned["unlocked_count"], sum(item["unlocked"] for item in earned["entries"]))
        self.assertTrue(all(item["reward_eligible"] for item in earned["entries"]))

    def test_historical_unlock_with_missing_counter_stays_earned_without_invented_date(self):
        view = achievement_collection_view(snapshot(achievement_ids_unlocked=["breaks_100", "foreign_id"]))
        item = next(item for item in view["entries"] if item["id"] == "breaks_100")
        self.assertTrue(item["unlocked"])
        self.assertEqual(item["progress"], 0)
        self.assertNotIn("date", item)
        self.assertEqual(view["unlocked_count"], 1)
        self.assertEqual([row["threshold"] for row in view["groups"]["breaks"] if not row["unlocked"]], [1, 3])

    def test_end_of_catalog_has_no_fabricated_next_goal(self):
        view = achievement_collection_view(snapshot(total_breaks_completed=10**9, total_break_minutes=10**9, days_with_breaks=10**9, best_break_day_streak=10**9, exported_share_cards=10**9))
        self.assertEqual(view["nearest"], ())
        self.assertEqual(view["upcoming_count"], 0)


class CollectionTkTests(unittest.TestCase):
    def test_real_tk_collection_filters_history_points_and_refresh_do_not_mutate(self):
        raw = snapshot(total_breaks_completed=100, total_break_minutes=180, total_break_seconds=10800, days_with_breaks=35, best_break_day_streak=9)
        before = deepcopy(raw)
        store = mock.Mock(snapshot=mock.Mock(return_value=raw), save_error=False, recovery_path=None)
        config = validate_config({"onboarding": {"completed": True}})
        original_init = ctk.CTk.__init__
        def hidden(root, *args, **kwargs):
            original_init(root, *args, **kwargs)
            root.withdraw()
            root.attributes("-alpha", 0)
        with mock.patch.object(ctk.CTk, "__init__", hidden), mock.patch("breakkeeper.ui.StatsStore", return_value=store), mock.patch("breakkeeper.ui.ConfigManager.load", return_value=config):
            app = BreakEnforcerApp(enable_tray=False, enable_background_services=False, enable_runtime_callbacks=False)
        try:
            app.root.geometry("620x560+20000+20000")
            app.root.deiconify()
            app._ensure_stats_tab()
            app.tabview.set("Statystyki")
            app._show_stats_view("Osiągnięcia")
            app.root.update()
            for mode, index in (("Dark", 1), ("Light", 0)):
                ctk.set_appearance_mode(mode)
                app.root.update()
                self.assertEqual(tk.Frame.cget(app.stats_scroll, "bg"), COLORS["surface"][index])
                control = app.achievement_filter_buttons["Wszystkie"]._canvas
                control.event_generate("<FocusIn>")
                app.root.update()
                self.assertEqual(control.cget("highlightcolor"), COLORS["focus"][index])
                self.assertEqual(int(control.cget("highlightthickness")), 2)
                control.event_generate("<FocusOut>")
            for selection in ("Wszystkie", "Zdobyte", "Do zdobycia"):
                app.achievement_filter_var.set(selection)
                app._change_achievement_filter()
                app.root.update()
            app.achievement_filter_var.set("Wszystkie")
            app._change_achievement_filter()
            app._toggle_achievement_history("breaks")
            self.assertIn("breaks", app._achievement_expanded)
            app._toggle_achievement_history("breaks")
            self.assertNotIn("breaks", app._achievement_expanded)
            app.config["gamification"]["points_enabled"] = False
            app._apply_points_visibility()
            self.assertEqual(app.gamification_frame.winfo_manager(), "")
            self.assertTrue(app.achievement_groups_frame.winfo_manager())
            app._show_stats_view("Przegląd")
            app._toggle_more_numbers()
            self.assertTrue(app.more_numbers_frame.winfo_manager())
            for key in ("today_breaks", "today_minutes", "week_breaks", "week_minutes", "total_snoozes", "total_breaks_completed"):
                self.assertIn(key, app.stat_labels)
            self.assertIn("Seria:", app.week_summary_lbl.cget("text"))
            app._refresh_stats_labels()
            self.assertEqual(raw, before)
            store.reset.assert_not_called()
            store.mark_milestone_seen.assert_not_called()
            app.config["gamification"]["points_enabled"] = True
            app._apply_points_visibility()
            self.assertTrue(app.gamification_frame.winfo_manager())
            # New horizon appears in place while the current view stays selected.
            app._show_stats_view("Osiągnięcia")
            app._achievement_expanded.add("breaks")
            app._refresh_achievement_views()
            app.root.update()
            canvas = app.stats_scroll._parent_canvas
            canvas.yview_moveto(0.3)
            app.root.update()
            offset = canvas.canvasy(0)
            def history_button(parent):
                for child in parent.winfo_children():
                    if getattr(child, "_achievement_focus_key", None) == "breaks":
                        return child
                    result = history_button(child)
                    if result is not None:
                        return result
                return None
            old_button = history_button(app.achievement_groups_frame)
            self.assertIsNotNone(old_button)
            raw["total_breaks_completed"] = 250
            with mock.patch.object(app.root, "focus_get", return_value=old_button._canvas):
                app._refresh_stats_labels()
            new_button = history_button(app.achievement_groups_frame)
            with mock.patch.object(new_button._canvas, "focus_set") as restore_focus:
                app.root.update()
                restore_focus.assert_called_once()
            self.assertAlmostEqual(canvas.canvasy(0), offset, delta=2)
            self.assertEqual(app.stats_view_var.get(), "Osiągnięcia")
            self.assertEqual([row["threshold"] for row in achievement_collection_view(raw)["groups"]["breaks"] if not row["unlocked"]], [500, 1000])
        finally:
            for job in app.root.tk.call("after", "info"):
                app.root.tk.call("after", "cancel", job)
            app._cancel_view_warmup()
            app.root.destroy()

    def test_icon_survives_ctk_delay_reopen_and_theme_change(self):
        root = ctk.CTk()
        root.withdraw()
        apply_window_icon(root)
        app = SimpleNamespace(root=root, config=validate_config({}), telemetry_enabled_var=ctk.BooleanVar(value=False), change_telemetry_choice=lambda: None, show_telemetry_preview=lambda: None)
        try:
            for theme in ("Light", "Dark"):
                ctk.set_appearance_mode(theme)
                with mock.patch.object(FirstRunWizard, "grab_set"):
                    wizard = FirstRunWizard(app)
                wizard.attributes("-alpha", 0)
                wizard.geometry("420x320+20000+20000")
                dialog = ctk.CTkToplevel(root)
                dialog.withdraw()
                apply_window_icon(dialog)
                deadline = time.monotonic() + 0.65
                while time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                for window in (root, wizard, dialog):
                    green, white = native_icon_color_counts(window)
                    self.assertGreater(green, 200, type(window).__name__)
                    self.assertGreater(white, 30, type(window).__name__)
                dialog.destroy()
                wizard.destroy()
        finally:
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()
