"""Regression: small stats view must display its text within real Tk allocations."""
from contextlib import contextmanager
from copy import deepcopy
import datetime as dt
import socket
import time
import tkinter as tk
from unittest import TestCase, mock
from tkinter import font as tkfont

import customtkinter as ctk

from breakkeeper.brand_profile import BrandProfile, DEFAULT_BRAND
from breakkeeper.config import validate_config
from breakkeeper.stats_store import DEFAULT_STATS
from breakkeeper.stats_summary import current_period_keys, last_seven_days
from breakkeeper.ui import BreakEnforcerApp, achievement_condition_text
from breakkeeper.ui_palette import SettingsText
from breakkeeper import window_placement as placement

OVERVIEW_LABELS = ("stats_heading", "week_summary_lbl", "level_summary_lbl",
                   "stats_insight_lbl", "snooze_observations_lbl")
COLLECTION_LABELS = ("stats_heading", "collection_counts_lbl")
SHARE_STATUS = "Obrazek zapisany i skopiowany bezpośrednio do schowka!"
SCREENS = (((800, 600), 1, (760, 520)), ((800, 600), 2, (760, 520)),
           ((1366, 768), 1.5, (1326, 688)),
           ((1366, 768), 2, (1326, 688)))


def stats_fixture(full):
    raw = deepcopy(DEFAULT_STATS)
    raw["newly_unlocked_ids"] = ()
    if full:
        raw.update(total_breaks_completed=1234567, total_breaks_started=1500000,
                   total_break_minutes=7654321, total_break_seconds=7654321 * 60,
                   days_with_breaks=12345, best_break_day_streak=1234,
                   total_snoozes=123456, max_consecutive_snoozes=5, exported_share_cards=123)
        day, week, month = current_period_keys()
        raw["daily"] = {day: {"breaks_completed": 12345, "seconds": 24690 * 60}}
        raw["weekly"] = {week: {"breaks_completed": 765432, "seconds": 1530864 * 60}}
        raw["monthly"] = {month: {"breaks_completed": 765432, "seconds": 1530864 * 60}}
    return raw


def settle(root, seconds=0.08):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        root.update()
        time.sleep(0.005)


@contextmanager
def stats_app(screen, scale, physical_size, theme):
    config = validate_config({"onboarding": {"completed": True},
                              "appearance": {"app_theme": theme.lower()}})
    raw = stats_fixture(False)
    store = mock.Mock(snapshot=mock.Mock(side_effect=lambda: raw), save_error=False, recovery_path=None)
    manager = mock.Mock(load=mock.Mock(return_value=config), save_error=False, recovery_path=None, read_only=True)
    forbidden = mock.Mock(side_effect=AssertionError("No persistent/OS/network operation in layout QA"))
    manager.save = forbidden
    store.reset = forbidden
    store.mark_milestone_seen = forbidden
    original = ctk.CTk.__init__
    bounds = placement.Rect(0, 0, screen[0], screen[1])
    work = placement.Rect(0, 0, screen[0], screen[1] - 40)
    monitors = [placement.WorkArea("QA", bounds, work, round(96 * scale), True)]

    def hidden(root, *args, **kwargs):
        original(root, *args, **kwargs)
        root.withdraw()

    app = None
    with mock.patch.object(ctk.CTk, "__init__", hidden), mock.patch.object(ctk.CTk, "winfo_screenwidth", return_value=screen[0]), mock.patch.object(ctk.CTk, "winfo_screenheight", return_value=screen[1]), mock.patch.object(placement, "get_work_areas", return_value=monitors), mock.patch("breakkeeper.ui.ConfigManager", return_value=manager), mock.patch("breakkeeper.ui.StatsStore", return_value=store), mock.patch("breakkeeper.ui.BrandProfileManager.load", return_value=BrandProfile(deepcopy(DEFAULT_BRAND))), mock.patch.object(socket.socket, "connect", forbidden):
        try:
            ctk.set_widget_scaling(scale)
            ctk.set_window_scaling(scale)
            app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                                   enable_runtime_callbacks=False, read_only_profile=True)
            app.root.attributes("-alpha", 0)
            app.root.geometry(f"{round(physical_size[0] / scale)}x{round(physical_size[1] / scale)}+30+30")
            app.root.deiconify()
            app.root.lower()
            app._ensure_stats_tab()
            app.tabview.set("Statystyki")
            settle(app.root, 0.7)
            if not app.root.winfo_ismapped():
                app.root.deiconify()
                settle(app.root, 0.15)
            yield app, raw, config, forbidden
        finally:
            if app is not None:
                app._closing = True
                for job in app.root.tk.call("after", "info"):
                    app.root.tk.call("after", "cancel", job)
                app.root.destroy()
            ctk.set_widget_scaling(1)
            ctk.set_window_scaling(1)


def label_geometry(label):
    text = label._label
    return {"text": label.cget("text"), "outer": [label.winfo_width(), label.winfo_height()],
            "inner": [text.winfo_width(), text.winfo_height()],
            "requested": [text.winfo_reqwidth(), text.winfo_reqheight()],
            "offset": [text.winfo_x(), text.winfo_y()], "mapped": bool(label.winfo_ismapped()),
            "wrap": label.cget("wraplength")}


def reveal(app, target):
    canvas = app.stats_scroll._parent_canvas
    region = canvas.bbox("all")
    height = max(1, region[3] - region[1])
    position = target.winfo_rooty() - canvas.winfo_rooty() + canvas.canvasy(0)
    position -= max(0, (canvas.winfo_height() - target.winfo_height()) // 2)
    canvas.yview_moveto(max(0, position / height))
    settle(app.root)
    top = target.winfo_rooty() - canvas.winfo_rooty()
    return top >= -1 and top + target.winfo_height() <= canvas.winfo_height() + 1


class StatsTextLayoutTests(TestCase):
    def test_week_chart_history_uses_seven_local_calendar_days_and_keeps_gaps_empty(self):
        clock = dt.datetime(2026, 12, 12, 12, 0)
        stats = {"daily": {
            "2026-12-06": {"breaks_completed": 2, "seconds": 120},
            "2026-12-09": {"breaks_completed": 1, "seconds": 180},
        }}
        days = last_seven_days(stats, clock)
        self.assertEqual(len(days), 7)
        self.assertEqual([item["date"].isoformat() for item in days], [
            "2026-12-06", "2026-12-07", "2026-12-08", "2026-12-09",
            "2026-12-10", "2026-12-11", "2026-12-12",
        ])
        self.assertEqual([item["breaks"] for item in days], [2, 0, 0, 1, 0, 0, 0])
        self.assertEqual([item["seconds"] for item in days], [120, 0, 0, 180, 0, 0, 0])

    def test_more_numbers_opens_before_week_without_changing_cards(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.more_numbers_frame = mock.Mock()
        app.more_numbers_button = mock.Mock()
        app.stats_summary_frame = mock.Mock()
        app.more_numbers_frame.winfo_manager.return_value = ""
        app._prepared_views = set()
        app._advance_view_part = mock.Mock(side_effect=app._prepared_views.add)
        app._toggle_more_numbers()
        app._advance_view_part.assert_called_once_with("stats-details")
        app.more_numbers_frame.pack.assert_called_once_with(
            fill="x", padx=4, before=app.stats_summary_frame)
        app.more_numbers_button.configure.assert_called_once_with(text="Więcej liczb - zwiń")
        app.more_numbers_frame.winfo_manager.return_value = "pack"
        app._toggle_more_numbers()
        app.more_numbers_frame.pack_forget.assert_called_once_with()
        self.assertEqual(app.more_numbers_button.configure.call_args.kwargs,
                         {"text": "Więcej liczb - pokaż"})

    def test_points_restored_inside_weekly_border(self):
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = {"gamification": {"points_enabled": False}}
        app.gamification_frame = mock.Mock()
        app.stats_insight_lbl = mock.Mock()
        app._apply_points_visibility()
        app.gamification_frame.pack_forget.assert_called_once_with()
        app.config["gamification"]["points_enabled"] = True
        app.gamification_frame.winfo_manager.return_value = ""
        app._apply_points_visibility()
        app.gamification_frame.pack.assert_called_once_with(
            fill="x", padx=2, before=app.stats_insight_lbl)

    def test_achievement_conditions_are_grammatical_at_one_few_and_many(self):
        for count in (1, 3, 5):
            for family, expected in {"breaks": f"Ukończone przerwy: {count}.",
                                     "time": f"Zebrany czas przerw: {count} min.",
                                     "days": f"Dni z ukończoną przerwą: {count}.",
                                     "streak": f"Najdłuższa seria dni z przerwą: {count}.",
                                     "share_cards": f"Utworzone karty wyniku: {count}."}.items():
                with self.subTest(count=count, family=family):
                    actual = achievement_condition_text({"family": family, "threshold": count,
                                                         "visibility": "visible", "body": "fallback"})
                    self.assertEqual(actual, expected)

    def test_real_tk_text_fits_and_can_be_read_after_scrolling(self):
        for theme in ("Light", "Dark"):
            for screen, scale, size in SCREENS:
                with stats_app(screen, scale, size, theme) as (app, raw, config, forbidden):
                    before_config = deepcopy(config)
                    self.assertFalse(app.more_numbers_frame.winfo_manager(), "Extra numbers start collapsed")
                    cards = app.stats_grid.values
                    self.assertEqual(tuple(cards), ("today_breaks", "today_minutes", "week_breaks",
                                                   "week_minutes"))
                    self.assertEqual(app.stats_grid._columns, app._stats_columns)
                    self.assertEqual(len(app.stats_grid._entries), 4)
                    self.assertTrue(app.week_chart.winfo_exists())
                    alternate = "Dark" if theme == "Light" else "Light"
                    ctk.set_appearance_mode(alternate)
                    settle(app.root)
                    expected_surface = "#222a33" if alternate == "Dark" else "#ffffff"
                    expected_tile = "#171c23" if alternate == "Dark" else "#f5f7f8"
                    self.assertEqual(app.stats_grid._cards_canvas.cget("bg"), expected_surface)
                    for _, title, _, value, _ in app.stats_grid._entries:
                        self.assertEqual(title.cget("bg"), expected_tile)
                        self.assertEqual(value.cget("bg"), expected_tile)
                    for label in (app.week_summary_lbl, app.level_summary_lbl, app.stats_insight_lbl):
                        self.assertEqual(tk.Frame.cget(label, "bg"), expected_surface)
                        self.assertEqual(label._label.cget("bg"), expected_surface)
                    for row in app.nearest_goals_frame.winfo_children():
                        for label in row.winfo_children():
                            if isinstance(label, SettingsText):
                                self.assertEqual(tk.Frame.cget(label, "bg"), expected_tile)
                                self.assertEqual(label._label.cget("bg"), expected_tile)
                    ctk.set_appearance_mode(theme)
                    settle(app.root)
                    overview_children = app.stats_overview.pack_slaves()
                    self.assertLess(overview_children.index(app.stats_grid), overview_children.index(app.more_numbers_button))
                    self.assertLess(overview_children.index(app.more_numbers_button), overview_children.index(app.stats_summary_frame))
                    self.assertLess(overview_children.index(app.stats_summary_frame), overview_children.index(app.nearest_goals_frame))
                    self.assertFalse(app.more_numbers_frame.winfo_children())
                    for full in (False, True):
                        raw.clear()
                        raw.update(stats_fixture(full))
                        before = deepcopy(raw)
                        app._refresh_stats_labels()
                        config["gamification"]["points_enabled"] = False
                        app._apply_points_visibility()
                        config["gamification"]["points_enabled"] = True
                        app._refresh_stats_labels()
                        settle(app.root)
                        for background, title, _, value, _ in app.stats_grid._entries:
                            points = app.stats_grid._cards_canvas.coords(background)
                            self.assertAlmostEqual(float(app.stats_grid._cards_canvas.itemcget(background, "width")), scale)
                            card_width = max(points[::2]) - min(points[::2])
                            for label in (title, value):
                                self.assertLessEqual(label.winfo_reqwidth() + 24 * scale,
                                                     card_width + 1, (label.cget("text"), card_width))
                        inset = app.stats_summary_frame.cget("border_width") * scale
                        level_frame = app.gamification_frame
                        self.assertGreaterEqual(level_frame.winfo_x(), inset)
                        self.assertLessEqual(level_frame.winfo_x() + level_frame.winfo_width(),
                                             app.stats_summary_frame.winfo_width() - inset)
                        if not app.more_numbers_frame.winfo_manager():
                            app._toggle_more_numbers()
                        detail_keys = set(app.stat_labels) - cards.keys()
                        self.assertIn("total_snoozes", detail_keys)
                        self.assertNotEqual(app.snooze_observations_lbl.cget("text"), "")
                        app.share_status_lbl.configure(text=SHARE_STATUS)
                        for view, names in (("Przegląd", OVERVIEW_LABELS), ("Osiągnięcia", COLLECTION_LABELS)):
                            app._show_stats_view(view)
                            settle(app.root)
                            self.assertTrue(app.root.winfo_ismapped())
                            # Requests below the current minimum are clamped;
                            # logical-DPI rounding can add one physical pixel.
                            minimum = (app.root._min_width * scale, app.root._min_height * scale)
                            for actual, requested, lower in zip((app.root.winfo_width(), app.root.winfo_height()), size, minimum):
                                self.assertLessEqual(abs(actual - max(requested, lower)), 1,
                                                     (screen, scale, size, actual, requested, lower))
                            canvas = app.stats_scroll._parent_canvas
                            self.assertLessEqual(app.stats_content.winfo_width(), canvas.winfo_width())
                            for name in names:
                                with self.subTest(theme=theme, screen=screen, scale=scale, full=full, view=view, label=name):
                                    label = getattr(app, name)
                                    self.assertTrue(reveal(app, label), "Text has no fully readable scroll position")
                                    row = label_geometry(label)
                                    self.assertTrue(row["mapped"])
                                    self.assertTrue(row["text"].strip())
                                    for axis in (0, 1):
                                        self.assertLessEqual(row["requested"][axis], row["inner"][axis] + 1, row)
                                        self.assertGreaterEqual(row["offset"][axis], 0, row)
                                        self.assertLessEqual(row["offset"][axis] + row["inner"][axis], row["outer"][axis] + 1, row)
                            if view == "Przegląd":
                                app._show_stats_view("Udostępnij")
                                settle(app.root)
                                # This read-only fixture cannot generate a share
                                # card; exercise the real editable field with text.
                                app.share_textbox.delete("1.0", "end")
                                app.share_textbox.insert("1.0", "Przykładowy opis wyniku do udostępnienia.")
                                app.share_status_lbl.configure(text=SHARE_STATUS)
                                settle(app.root)
                                self.assertTrue(reveal(app, app.share_status_lbl))
                                reveal(app, app.share_textbox)
                                textbox_top = app.share_textbox.winfo_rooty() - canvas.winfo_rooty()
                                visible = min(canvas.winfo_height(), textbox_top + app.share_textbox.winfo_height()) - max(0, textbox_top)
                                line_height = tkfont.Font(root=app.root, font=app.share_textbox._textbox.cget("font")).metrics("linespace")
                                self.assertGreaterEqual(visible, 2 * line_height, "Share text has no readable scroll position")
                                self.assertEqual(app.share_textbox._textbox.cget("wrap"), "word")
                                self.assertTrue(app.share_textbox.get("1.0", "end").strip())
                                self.assertLessEqual(app.share_textbox.winfo_width(), canvas.winfo_width())
                        self.assertEqual(raw, before)
                    self.assertEqual(config, before_config)
                    forbidden.assert_not_called()
