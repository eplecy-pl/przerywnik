from __future__ import annotations

import datetime as dt
import math
import time
import tkinter as tk

import customtkinter as ctk

from .app_icon import apply_window_icon
from .milestones import Milestone
from .polish_inflection import break_count, day_count, rest_duration
from .stats_cards import StatsCards
from .stats_chart import WeekChart
from .stats_summary import dashboard_summary
from .ui_common import (
    ACHIEVEMENT_FAMILIES,
    achievement_collection_view,
    achievement_condition_text,
    stats_card_columns,
    stats_content_width,
)
from .ui_palette import (
    COLORS,
    SettingsText,
    defer_owned_scrollbar_flush,
    hide_unused_scrollbar,
    enable_keyboard_navigation,
)


class AchievementBadge(tk.Canvas):
    """Consistent scalable line badges drawn locally without an image runtime."""
    ICONS = {"breaks": "break", "time": "clock", "days": "calendar",
             "streak": "flame", "share_cards": "card", "discoveries": "star",
             "discovery": "star", "gift": "gift"}

    def __init__(self, master, family, *, earned=False, secret=False, tier=1):
        super().__init__(master, width=52, height=52, highlightthickness=0,
                         borderwidth=0, takefocus=0)
        self.family = "gift" if secret and not earned else "discoveries" if secret else family
        self.earned = bool(earned)
        self.tier = max(1, min(5, 1 + int(math.log10(max(1, int(tier))))))
        self.bind("<Configure>", self._draw, add="+")
        self._draw()

    def _set_appearance_mode(self, mode):
        super()._set_appearance_mode(mode)
        self._draw()

    def _draw(self, _event=None):
        if not self.winfo_exists():
            return
        dark = ctk.get_appearance_mode() == "Dark"
        idx = int(dark)
        bg = COLORS["background"][idx]
        ink = COLORS["accent_text"][idx] if self.earned else COLORS["muted"][idx]
        accent = COLORS["action"][idx] if self.earned else COLORS["border"][idx]
        self.configure(bg=bg)
        self.delete("all")
        scale = ctk.ScalingTracker.get_widget_scaling(self)
        cx, cy = self.winfo_width() / 2, self.winfo_height() / 2
        unit = 20 * scale
        x0, y0 = cx - unit / 2, cy - unit / 2
        x1, y1 = cx + unit / 2, cy + unit / 2
        width = max(2, round(2.4 * scale))
        family = self.ICONS.get(self.family, "star")
        self.create_oval(cx-unit/2-4*scale, cy-unit/2-4*scale,
                         cx+unit/2+4*scale, cy+unit/2+4*scale,
                         outline=accent, width=max(1, round(scale)))
        if self.earned:
            for index in range(self.tier):
                angle = -math.pi / 2 + index * 2 * math.pi / self.tier
                px = cx + math.cos(angle) * (unit / 2 + 4 * scale)
                py = cy + math.sin(angle) * (unit / 2 + 4 * scale)
                self.create_oval(px-1.6*scale, py-1.6*scale, px+1.6*scale, py+1.6*scale,
                                 fill=ink, outline="")
        if family == "break":
            self.create_arc(cx+3*scale, cy-3*scale, x1, cy+4*scale, start=-90,
                            extent=180, outline=ink, width=width, style="arc")
            self.create_line(cx-8*scale, cy-3*scale, cx+6*scale, cy-3*scale,
                             cx+5*scale, cy+6*scale, cx-6*scale, cy+6*scale,
                             cx-8*scale, cy-3*scale, fill=ink, width=width)
            for dx in (-4, 1):
                self.create_line(cx+dx*scale, y0+scale, cx+dx*scale, cy-6*scale, fill=ink, width=width)
            self.create_line(cx-8*scale, y1, cx+7*scale, y1, fill=ink, width=width)
        elif family == "clock":
            self.create_oval(x0, y0, x1, y1, outline=ink, width=width)
            self.create_line(cx, cy, cx, y0+5*scale, fill=ink, width=width)
            self.create_line(cx, cy, x1-5*scale, cy+3*scale, fill=ink, width=width)
        elif family == "calendar":
            self.create_rectangle(x0, y0+2*scale, x1, y1, outline=ink, width=width)
            self.create_line(x0, y0+7*scale, x1, y0+7*scale, fill=ink, width=width)
            for dx in (-4, 3):
                self.create_line(cx+dx*scale, y0-1*scale, cx+dx*scale, y0+5*scale, fill=ink, width=width)
            self.create_oval(cx-4*scale, cy+1*scale, cx+4*scale, cy+8*scale, fill=accent, outline="")
        elif family == "flame":
            points = [cx, y0, x1, cy-2*scale, cx+5*scale, y1,
                      cx-5*scale, y1, x0, cy-2*scale]
            self.create_polygon(points, outline=ink, fill="", width=width, smooth=True)
            self.create_oval(cx-3*scale, cy+2*scale, cx+3*scale, y1-2*scale,
                             fill=accent, outline="")
        elif family == "gift":
            self.create_rectangle(x0+scale, cy, x1-scale, y1, outline=ink, width=width)
            self.create_rectangle(x0, cy-4*scale, x1, cy, outline=ink, width=width)
            self.create_line(cx, cy-4*scale, cx, y1, fill=ink, width=width)
            for dx in (-6, 0):
                self.create_oval(cx+dx*scale, y0, cx+(dx+6)*scale, cy-4*scale, outline=ink, width=width)
        elif family == "card":
            self.create_rectangle(x0, y0+2*scale, x1, y1-2*scale, outline=ink, width=width)
            self.create_line(x0+3*scale, cy, x1-3*scale, cy, fill=ink, width=width)
            self.create_line(x0+3*scale, cy+5*scale, cx, cy+5*scale, fill=accent, width=width)
        else:
            pts=[]
            for n in range(10):
                angle=-1.57079632679+n*3.14159265359/5
                radius=(unit/2 if n%2==0 else unit/4)
                pts.extend((cx+math.cos(angle)*radius, cy+math.sin(angle)*radius))
            self.create_polygon(pts, outline=ink, fill="", width=width)


class StatsView:
    def _layout_stats_cards(self, columns: int | None = None) -> None:
        if not hasattr(self, "stats_grid"):
            return
        safe_columns = max(1, min(2, int(columns or 2)))
        if getattr(self, "_stats_columns", None) == safe_columns:
            return
        self._stats_columns = safe_columns
        self.stats_grid.set_columns(safe_columns)
    def _build_stats_tab(self) -> None:
        self._finish_view_build("Statystyki")

    def _refresh_achievement_views(self, snapshot: dict | None = None) -> None:
        if "stats-overview" in getattr(self, "_view_builders", {}):
            return
        for _step in self._achievement_view_steps(snapshot=snapshot):
            pass

    def _stats_overview_steps(self):
        tab = self.tabview.tab("Statystyki")
        yield
        self.stats_scroll = ctk.CTkScrollableFrame(tab, fg_color=COLORS["surface"])
        self.stats_scroll._parent_canvas.bind("<MouseWheel>", lambda _event: self._schedule_support_prompt(), add="+")
        defer_owned_scrollbar_flush(self.stats_scroll)
        hide_unused_scrollbar(self.stats_scroll)
        yield
        self.stats_scroll.pack(fill="both", expand=True, padx=4, pady=(4, 6))
        yield
        yield
        available_width = int(self.root.winfo_width() / ctk.ScalingTracker.get_widget_scaling(self.root))
        self.stats_content = ctk.CTkFrame(self.stats_scroll, fg_color=COLORS["surface"], corner_radius=0,
                                          width=stats_content_width(available_width))
        yield
        self.stats_content.pack(fill="x", expand=True, padx=8, pady=(0, 16))
        yield
        self.stats_heading = ctk.CTkLabel(self.stats_content, text="Twój rytm", font=("Segoe UI", 26, "bold"), anchor="w")
        yield
        self.stats_heading.pack(fill="x", pady=(12, 14))
        yield
        self.stats_view_var = ctk.StringVar(value="Przegląd")
        yield
        self.stats_view_buttons = self._stats_choice_row(
            self.stats_content, ("Przegląd", "Osiągnięcia", "Udostępnij"), "Przegląd",
            lambda view: self._show_stats_view(view) if self.stats_view_var.get() != view else None)
        yield
        self.stats_views_host = ctk.CTkFrame(self.stats_content, fg_color=COLORS["surface"], height=1, corner_radius=0)
        yield
        self.stats_views_host.pack(fill="x")
        yield
        self.stats_overview = ctk.CTkFrame(self.stats_views_host, fg_color=COLORS["surface"], corner_radius=0)
        self.stats_collection = ctk.CTkFrame(self.stats_views_host, fg_color=COLORS["surface"], corner_radius=0)
        self.share_actions = ctk.CTkFrame(self.stats_views_host, fg_color=COLORS["surface"], corner_radius=0)
        self.stats_overview.place(x=0, y=0, relwidth=1)
        self.stats_collection.place(x=0, y=0, relwidth=1)
        self.stats_collection._breakkeeper_prepaint_hidden = True
        self.share_actions._breakkeeper_prepaint_hidden = True
        self.stats_overview.lift()
        for frame in (self.stats_overview, self.stats_collection, self.share_actions):
            frame.bind("<Configure>", self._fit_stats_view_host, add="+")
        yield
        labels = [
            ("today_breaks", "Przerwy", "Ukończone przerwy dzisiaj.", "Dzisiaj"),
            ("today_minutes", "Odpoczynek", "Zebrany czas przerw dzisiaj.", "Dzisiaj"),
            ("week_breaks", "Przerwy", "Ukończone przerwy od poniedziałku.", "W tym tygodniu"),
            ("week_minutes", "Odpoczynek", "Zebrany czas przerw od poniedziałku.", "W tym tygodniu"),
        ]
        yield
        self.stats_grid = StatsCards(self.stats_overview, labels, self._add_tooltip)
        self.stats_grid.pack(fill="x", pady=(0, 8))
        self.stat_labels = dict(self.stats_grid.values)
        yield
        self._layout_stats_cards(stats_card_columns(available_width))
        yield
        self.week_chart_heading = SettingsText(self.stats_overview, text="Ostatnie 7 dni",
                                               font=("Segoe UI", 17, "bold"), anchor="w")
        self.week_chart_heading.pack(fill="x", padx=4, pady=(14, 2))
        self.week_chart = WeekChart(self.stats_overview)
        self.week_chart.pack(fill="x", padx=4, pady=(0, 4))
        self.week_chart_text = SettingsText(self.stats_overview, text="",
                                           text_color=COLORS["muted"], anchor="w", justify="left")
        self.week_chart_text.pack(fill="x", padx=8, pady=(0, 8))
        self.week_chart_text.bind("<Configure>", lambda _event: self._wrap_label_text(self.week_chart_text), add="+")
        yield
        self.more_numbers_button = ctk.CTkButton(self.stats_overview, text="Więcej liczb", fg_color=COLORS["secondary"], command=self._toggle_more_numbers)
        yield
        self.more_numbers_button.pack(fill="x", padx=4, pady=(12, 8))
        yield
        self.more_numbers_frame = ctk.CTkFrame(self.stats_overview, fg_color="transparent", corner_radius=0)
        yield
        self.stats_summary_frame = ctk.CTkFrame(self.stats_overview, border_width=1, border_color=COLORS["border"])
        yield
        self.stats_summary_frame.pack(fill="x", padx=4, pady=(12, 8))
        yield
        self.week_summary_lbl = SettingsText(self.stats_summary_frame, text="", font=("Segoe UI", 14, "bold"), anchor="w", wraplength=480, justify="left")
        yield
        self.week_summary_lbl.pack(fill="x", padx=12, pady=(10, 4))
        yield
        self.week_progress = ctk.CTkProgressBar(self.stats_summary_frame, height=10)
        yield
        self.week_progress.pack(fill="x", padx=12, pady=(0, 10))
        yield
        self.gamification_frame = ctk.CTkFrame(self.stats_summary_frame, fg_color="transparent")
        yield
        # CTk transparent frames paint the parent's background. Keep that paint
        # inside the summary's border when level text wraps or points reappear.
        self.gamification_frame.pack(fill="x", padx=2)
        yield
        self.level_summary_lbl = SettingsText(self.gamification_frame, text="", text_color=COLORS["muted"], anchor="w", wraplength=480, justify="left")
        yield
        self.level_summary_lbl.pack(fill="x", padx=12, pady=(6, 4))
        yield
        self._add_tooltip(self.level_summary_lbl, "Punkty rytmu łączą ukończone przerwy, zebrane minuty i historyczną serię. To lekka zabawa, nie ocena pracownika.")
        yield
        self.level_progress = ctk.CTkProgressBar(self.gamification_frame, height=8)
        yield
        self.level_progress.pack(fill="x", padx=12, pady=(0, 10))
        yield
        self.stats_insight_lbl = SettingsText(self.stats_summary_frame, text="", text_color=COLORS["muted"], wraplength=480, justify="left")
        yield
        self.stats_insight_lbl.pack(fill="x", padx=12, pady=(0, 10))
        yield
        SettingsText(self.stats_overview, text="Najbliższe osiągnięcia", font=("Segoe UI", 17, "bold"), anchor="w").pack(fill="x", padx=4, pady=(12, 6))
        yield
        self.nearest_goals_frame = ctk.CTkFrame(self.stats_overview, fg_color="transparent", corner_radius=0)
        yield
        self.nearest_goals_frame.pack(fill="x", padx=4)
        yield

        self.stats_reset_button = ctk.CTkButton(self.stats_overview, text="Wyczyść historię...", fg_color=COLORS["secondary"], command=self.confirm_reset_stats)
        yield
        self.stats_reset_button.pack(anchor="w", padx=4, pady=(24, 4))
        yield
        self._add_tooltip(self.stats_reset_button, "Po potwierdzeniu usuwa lokalne statystyki i zdobyte osiągnięcia. Ustawienia aplikacji pozostają.")
        yield
        self._apply_points_visibility()
        yield
        yield from self._nearest_goal_steps()
        for label in (self.week_summary_lbl, self.level_summary_lbl,
                      self.stats_insight_lbl):
            label.bind("<Configure>", lambda _event, label=label: self._wrap_label_text(label), add="+")
        yield
    def _stats_collection_steps(self):
        self.collection_counts_lbl = ctk.CTkLabel(self.stats_collection, text="", wraplength=480, justify="left", anchor="w")
        yield
        self.collection_counts_lbl.pack(fill="x", pady=(0, 8))
        yield
        self.achievement_filter_var = ctk.StringVar(value="Wszystkie")
        yield
        self.achievement_filter_buttons = self._stats_choice_row(self.stats_collection, ("Wszystkie", "Zdobyte", "Do zdobycia"), "Wszystkie", self._change_achievement_filter)
        yield
        self.achievement_groups_frame = ctk.CTkFrame(self.stats_collection, fg_color="transparent")
        yield
        self.achievement_groups_frame.pack(fill="x")
        yield
        self._achievement_expanded = set()
        yield
        self._achievement_render_key = None
        yield
        yield from self._achievement_view_steps(prepare_collection=True)
        self.collection_counts_lbl.bind("<Configure>", lambda _event: self._wrap_label_text(self.collection_counts_lbl), add="+")
        yield

    def _stats_choice_row(self, parent, labels, selected, command):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(0, 12))
        buttons = {}
        for index, label in enumerate(labels):
            row.grid_columnconfigure(index, weight=1, uniform="choices")
            button = ctk.CTkButton(row, text=label, width=80, height=34, border_width=1, border_color=COLORS["border"], command=lambda label=label: command(label))
            button.grid(row=0, column=index, sticky="ew", padx=(0 if index == 0 else 4, 0))
            buttons[label] = button
        self._highlight_stats_choice(buttons, selected)
        return buttons

    def _highlight_stats_choice(self, buttons, selected):
        for label, button in buttons.items():
            active = label == selected
            color = COLORS["action"] if active else COLORS["surface"]
            if button.cget("fg_color") != color:
                button.configure(fg_color=color, text_color=COLORS["action_text"] if active else COLORS["text"], hover_color=COLORS["action_hover"] if active else COLORS["background"])

    def _show_stats_view(self, view: str) -> None:
        required = self._STATS_PARTS.get(view, "stats-overview")
        if hasattr(self, "_prepared_views") and required not in self._prepared_views:
            self._request_prepared_view("Statystyki", view)
            return
        self._view_request = None
        self._view_request_callback = None
        self.root.configure(cursor="")
        if self.stats_view_var.get() != view:
            self._hide_support_prompt()
        self.stats_view_var.set(view)
        self._highlight_stats_choice(self.stats_view_buttons, view)
        self.stats_heading.configure(text={"Osiągnięcia": "Twoje osiągnięcia", "Udostępnij": "Udostępnij"}.get(view, "Twój rytm"))
        target = {"Osiągnięcia": self.stats_collection, "Udostępnij": self.share_actions}.get(view, self.stats_overview)
        node = self.root.focus_get()
        frames = (self.stats_overview, self.stats_collection, self.share_actions)
        hidden_frames = tuple(frame for frame in frames if frame is not target)
        while node is not None and node not in hidden_frames:
            node = getattr(node, "master", None)
        for hidden in hidden_frames:
            hidden._breakkeeper_prepaint_hidden = True
        target._breakkeeper_prepaint_hidden = False
        if target.winfo_manager() != "place":
            target.place(x=0, y=0, relwidth=1)
        target.lift()
        if node in hidden_frames:
            self.stats_view_buttons[view]._canvas.focus_set()
        self._fit_stats_view_host()
        self._release_view_prepaint(keep_mapped=True)
        self._schedule_support_prompt()
        if view == "Udostępnij":
            self._start_share_prepare()
        else:
            self._refresh_achievement_views()
        self.root.after_idle(lambda: self.stats_scroll._parent_canvas.yview_moveto(0))
        self._sync_stats_view_mapping()
        self._defer_background_view_warmup()

    def _sync_stats_view_mapping(self) -> None:
        # The collection builder needs mapped rows until its paint step ends.
        if "stats-collection" not in self._prepared_views:
            return
        target = {"Osiągnięcia": self.stats_collection, "Udostępnij": self.share_actions}.get(
            self.stats_view_var.get(), self.stats_overview)
        if target.winfo_manager() != "place":
            target.place(x=0, y=0, relwidth=1)
        for frame in (self.stats_overview, self.stats_collection, self.share_actions):
            if frame is not target and frame.winfo_manager() == "place":
                frame.place_forget()

    def _fit_stats_view_host(self, _event=None) -> None:
        target = {"Osiągnięcia": self.stats_collection, "Udostępnij": self.share_actions}.get(self.stats_view_var.get(), self.stats_overview)
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        height = max(1, round(target.winfo_reqheight() / scale))
        if self.stats_views_host.cget("height") != height:
            self.stats_views_host.configure(height=height)

    def _stats_details_steps(self):
        labels = (
            ("total_snoozes", "Drzemki łącznie"),
            ("total_breaks_completed", "Przerwy łącznie"),
            ("total_break_minutes", "Minuty przerw łącznie"),
            ("days_with_breaks", "Dni z przerwą"),
            ("exported_share_cards", "Utworzone karty wyniku"),
            ("max_consecutive_snoozes", "Najwięcej drzemek z rzędu"),
            ("completion_rate", "Ukończone planowane przerwy"),
        )
        for key, title in labels:
            row = ctk.CTkFrame(self.more_numbers_frame, fg_color="transparent")
            row.pack(fill="x", padx=10, pady=3)
            ctk.CTkLabel(row, text=title, anchor="w").pack(side="left")
            value = ctk.CTkLabel(row, text="0", anchor="e")
            value.pack(side="right")
            self.stat_labels[key] = value
            yield
        self.snooze_observations_lbl = ctk.CTkLabel(self.more_numbers_frame, text="", wraplength=480, justify="left", text_color=COLORS["muted"])
        self.snooze_observations_lbl.pack(fill="x", padx=10, pady=8)
        self.snooze_observations_lbl.bind("<Configure>", lambda _event: self._wrap_label_text(self.snooze_observations_lbl), add="+")

    def _toggle_more_numbers(self) -> None:
        self._defer_background_view_warmup()
        if self.more_numbers_frame.winfo_manager():
            self.more_numbers_frame.pack_forget()
            self.more_numbers_button.configure(text="Więcej liczb - pokaż")
        else:
            while "stats-details" not in self._prepared_views:
                self._advance_view_part("stats-details")
            self.more_numbers_frame.pack(fill="x", padx=4, before=self.stats_summary_frame)
            self.more_numbers_button.configure(text="Więcej liczb - zwiń")

    def _change_achievement_filter(self, _value=None) -> None:
        if _value == self.achievement_filter_var.get():
            return
        if _value is not None:
            self.achievement_filter_var.set(_value)
        self._refresh_achievement_views()

    def _toggle_achievement_history(self, family: str) -> None:
        if family in self._achievement_expanded:
            self._achievement_expanded.remove(family)
        else:
            self._achievement_expanded.add(family)
        self._refresh_achievement_views()

    def _achievement_row(self, parent, item: dict, *, show_state=True):
        row = ctk.CTkFrame(parent, fg_color=COLORS["background"])
        row.pack(fill="x", pady=6)
        label_type = SettingsText if parent is getattr(self, "nearest_goals_frame", None) else ctk.CTkLabel
        state = "Zdobyte" if item["unlocked"] else "Do zdobycia"
        badge = AchievementBadge(row, item.get("family", "discovery"),
                                 earned=item["unlocked"], secret=item["visibility"] == "secret",
                                 tier=item.get("threshold") or 1)
        badge.pack(side="left", padx=(8, 0), pady=8)
        row._badge = badge
        title_label = label_type(row, text=item["title"], font=("Segoe UI", 15, "bold"), anchor="w", justify="left", wraplength=460)
        title_label.pack(fill="x", padx=12, pady=(8, 0))
        showing_detail = item["unlocked"] and item["id"] == getattr(self, "_presenting_milestone_id", None)
        if showing_detail:
            body_label = label_type(row, text=item["body"], anchor="w", justify="left",
                                     wraplength=460, text_color=COLORS["muted"])
            body_label.pack(fill="x", padx=12, pady=(2, 4))
            row._milestone_detail_widgets = (title_label, body_label)
        condition = achievement_condition_text(item)
        if not item["unlocked"] and (not showing_detail or condition != item["body"]):
            label_type(row, text=condition, anchor="w", justify="left", wraplength=460, text_color=COLORS["muted"]).pack(fill="x", padx=12)
        if item["visibility"] != "secret" or item["unlocked"]:
            unit = " min" if item.get("family") == "time" else ""
            progress = item["progress"]
            # Historic unlocks may lack counter evidence: do not invent progress/date.
            earned_date = item.get("earned_date")
            shown_date = dt.date.fromisoformat(earned_date).strftime("%d.%m.%Y") if earned_date else None
            text = ((f"Zdobyto {shown_date}" if shown_date else state) if item["unlocked"]
                    else f"{progress} / {item['threshold']}{unit}")
            label_type(row, text=text, anchor="w", text_color=COLORS["accent_text"] if item["unlocked"] else COLORS["muted"]).pack(fill="x", padx=12, pady=(2, 6))
            if not item["unlocked"]:
                bar = ctk.CTkProgressBar(row, height=5, fg_color=COLORS["surface"])
                bar.set(progress / item["threshold"])
                bar.pack(fill="x", padx=12, pady=(0, 10))
        else:
            label_type(row, text="Jeszcze nieodkryte", anchor="w", text_color=COLORS["muted"]).pack(fill="x", padx=12, pady=(2, 8))
        row.bind("<Configure>", lambda event: self._wrap_achievement_row(row, event.width), add="+")
        return row

    def _wrap_achievement_row(self, row, physical_width: int) -> None:
        width = int(physical_width / ctk.ScalingTracker.get_widget_scaling(self.root)) - 88
        for child in row.winfo_children():
            if child is not row._badge and isinstance(child, (ctk.CTkLabel, SettingsText)):
                wrap = max(100, width)
                if child.cget("wraplength") != wrap:
                    child.configure(wraplength=wrap)

    def _nearest_goal_steps(self, projection=None):
        if not hasattr(self, "nearest_goals_frame"):
            return
        projection = projection or achievement_collection_view(self.stats.snapshot())
        key = (str(projection["nearest"]), getattr(self, "_presenting_milestone_id", None))
        if key == getattr(self, "_nearest_render_key", None):
            return
        self._nearest_render_key = key
        for child in self.nearest_goals_frame.winfo_children():
            child.destroy()
        for item in projection["nearest"]:
            self._achievement_row(self.nearest_goals_frame, item)
            yield
        if not projection["nearest"]:
            SettingsText(self.nearest_goals_frame, text="Wszystkie obecne cele tych ścieżek są zdobyte.", wraplength=460, justify="left").pack(fill="x", pady=8)
            yield

    def _achievement_view_steps(self, *, prepare_collection=False, snapshot: dict | None = None):
        projection = achievement_collection_view(self.stats.snapshot() if snapshot is None else snapshot)
        yield from self._nearest_goal_steps(projection)
        if hasattr(self, "snooze_observations_lbl"):
            observations = [item["body"] for item in projection["observations"] if item["unlocked"]]
            text = ("Obserwacje drzemek: " + " ".join(observations) if observations else
                    "Drzemki są decyzją awaryjną. Nie są celami kolekcji.")
            if self.snooze_observations_lbl.cget("text") != text:
                self.snooze_observations_lbl.configure(text=text)
        if not hasattr(self, "achievement_groups_frame") or (
            not prepare_collection and "stats-collection" not in getattr(self, "_prepared_views", {"stats-collection"})
        ):
            return
        selection = self.achievement_filter_var.get()
        self._highlight_stats_choice(self.achievement_filter_buttons, selection)
        key = (str(projection), selection, tuple(sorted(self._achievement_expanded)),
               getattr(self, "_presenting_milestone_id", None))
        if key == self._achievement_render_key:
            return
        self._achievement_render_key = key
        self._achievement_rows = {}
        canvas = self.stats_scroll._parent_canvas
        scroll_offset = max(0.0, canvas.canvasy(0))
        focus = self.root.focus_get()
        focus_key = None
        node = focus
        while node is not None:
            focus_key = getattr(node, "_achievement_focus_key", None)
            if focus_key:
                break
            node = getattr(node, "master", None)
        self.collection_counts_lbl.configure(text=f"Zdobyte {projection['unlocked_count']} · Najbliższe cele {projection['upcoming_count']} · Odkrycia {projection['discoveries_unlocked']} z {projection['discoveries_count']}")
        for frame in (self.achievement_groups_frame,):
            for child in frame.winfo_children():
                child.destroy()
        focus_target = None
        visible_count = 0
        for family, items in projection["groups"].items():
            filtered = [item for item in items if selection == "Wszystkie" or item["unlocked"] == (selection == "Zdobyte")]
            if not filtered:
                continue
            visible_count += len(filtered)
            group = ctk.CTkFrame(self.achievement_groups_frame, fg_color="transparent")
            group.pack(fill="x", pady=(4, 14))
            ctk.CTkLabel(group, text=ACHIEVEMENT_FAMILIES.get(family, family), font=("Segoe UI", 17, "bold"), anchor="w").pack(fill="x", pady=(0, 6))
            earned = [item for item in filtered if item["unlocked"]]
            upcoming = [item for item in filtered if not item["unlocked"]]
            expanded = family in self._achievement_expanded
            for item in earned if expanded else earned[-3:]:
                self._achievement_rows[item["id"]] = self._achievement_row(group, item)
                yield
            if len(earned) > 3:
                button = ctk.CTkButton(group, text=f"Zwiń zdobyte ({len(earned)})" if expanded else f"Pokaż zdobyte ({len(earned)})", fg_color=COLORS["secondary"], command=lambda family=family: self._toggle_achievement_history(family))
                button._achievement_focus_key = family
                button.pack(fill="x", pady=4)
                if focus_key == family:
                    focus_target = button
            for item in upcoming:
                self._achievement_rows[item["id"]] = self._achievement_row(group, item)
                yield
        if not visible_count:
            ctk.CTkLabel(self.achievement_groups_frame, text="Jeszcze nie masz zdobytych osiągnięć." if selection == "Zdobyte" else "W tym widoku nie ma kolejnych celów.", wraplength=460, justify="left").pack(fill="x", pady=16)
        enable_keyboard_navigation(self.stats_content)
        def restore_position():
            if canvas.winfo_exists():
                region = canvas.bbox("all")
                height = max(1, region[3] - region[1]) if region else 1
                canvas.yview_moveto(scroll_offset / height)
                if focus_target is not None and focus_target.winfo_exists():
                    focus_target._canvas.focus_set()
        self.root.after_idle(restore_position)
    def _refresh_stats_labels(self) -> None:
        if "stats-overview" in getattr(self, "_view_builders", {}):
            self._refresh_next_result()
            return
        if not hasattr(self, "stat_labels"):
            self._refresh_next_result()
            return
        snapshot = self.stats.snapshot()
        self._schedule_support_prompt()
        summary = dashboard_summary(snapshot, self._weekly_break_goal())
        stat_values = {
            **snapshot,
            "today_breaks": summary["today"]["breaks_completed"],
            "today_minutes": rest_duration(summary["today"]["seconds"]),
            "week_breaks": summary["week"]["breaks_completed"],
            "week_minutes": rest_duration(summary["week"]["seconds"]),
            "break_day_streak": summary["break_day_streak"],
            "best_break_day_streak": summary["best_break_day_streak"],
            "completion_rate": f"{round(summary["completion_rate"] * 100)}%",
        }
        for key, label in self.stat_labels.items():
            value = str(stat_values.get(key, 0))
            if key in {"break_day_streak", "best_break_day_streak"}:
                count = int(stat_values.get(key, 0))
                value = day_count(count)
            if label.cget("text") != value:
                label.configure(text=value)
        self.week_chart.set_data(snapshot)
        if hasattr(self, "week_chart_text"):
            history = self.week_chart._data
            names = ("Pn", "Wt", "Śr", "Cz", "Pt", "So", "Nd")
            accessible = "Ostatnie 7 dni. " + " · ".join(
                f"{names[item['date'].weekday()]}: {break_count(item['breaks'])}" for item in history)
            if self.week_chart_text.cget("text") != accessible:
                self.week_chart_text.configure(text=accessible)
        if hasattr(self, "week_summary_lbl"):
            done = summary["week"]["breaks_completed"]
            goal = summary["weekly_goal"]
            left = summary["week_left"]
            if left:
                week_text = (f"Cel tygodnia: {done} / {break_count(goal)} · jeszcze {left}.  "
                             f"Seria: {day_count(summary['break_day_streak'])} · rekord: {day_count(summary['best_break_day_streak'])}.")
            else:
                week_text = (f"Cel osiągnięty: {done} / {break_count(goal)}.  "
                             f"Seria: {day_count(summary['break_day_streak'])} · rekord: {day_count(summary['best_break_day_streak'])}.")
            if self.week_summary_lbl.cget("text") != week_text:
                self.week_summary_lbl.configure(text=week_text)
            if self.week_progress.get() != summary["week_progress"]:
                self.week_progress.set(summary["week_progress"])
            points_enabled = bool(self.config.get("gamification", {}).get("points_enabled", True))
            if points_enabled:
                level_text = (
                    f"{summary['level_name']} · {summary['points']} pkt"
                )
                if summary["next_level_name"]:
                    level_text += f"\nDo następnego poziomu: {summary['points_left']} pkt ({summary['next_level_name']})."
                else:
                    level_text += "\nMasz najwyższy poziom rytmu w tej wersji."
                if self.level_summary_lbl.cget("text") != level_text:
                    self.level_summary_lbl.configure(text=level_text)
                if self.level_progress.get() != summary["level_progress"]:
                    self.level_progress.set(summary["level_progress"])
                insight = summary["insight"]
            else:
                insight = summary["insight"]
            if self.stats_insight_lbl.cget("text") != insight:
                self.stats_insight_lbl.configure(text=insight)
            self._apply_points_visibility()
        self._refresh_achievement_views(snapshot)
        self._refresh_next_result(snapshot)

    def _apply_points_visibility(self) -> None:
        if not hasattr(self, "gamification_frame"):
            return
        points_enabled = bool(self.config.get("gamification", {}).get("points_enabled", True))
        if points_enabled:
            if not self.gamification_frame.winfo_manager():
                self.gamification_frame.pack(fill="x", padx=2, before=self.stats_insight_lbl)
        else:
            self.gamification_frame.pack_forget()

    def _weekly_break_goal(self) -> int:
        return max(1, int(self.config.get("stats", {}).get("weekly_break_goal", 20)))
    def _present_pending_milestone(self) -> None:
        milestone = self.pending_milestone
        if milestone is None:
            return
        if hasattr(self, "_prepared_views") and "stats-collection" not in self._prepared_views:
            self._request_prepared_view("Statystyki", "Osiągnięcia", self._present_pending_milestone)
            return
        projection = achievement_collection_view(self.stats.snapshot())
        family = next((family for family, items in projection["groups"].items()
                       if any(item["id"] == milestone.id and item["unlocked"] for item in items)), None)
        if family is None:
            return  # An unrenderable/unknown notification remains pending.
        self._select_tab_immediately(self.tabview, "Statystyki")
        self.tabview.tab("Statystyki").lift()
        self._last_ready_main_tab = "Statystyki"
        self._presenting_milestone_id = milestone.id
        self._achievement_expanded.add(family)
        self.achievement_filter_var.set("Zdobyte")
        self._show_stats_view("Osiągnięcia")
        row = self._achievement_rows.get(milestone.id)
        if row is not None:
            # The lazy tab may not have mapped yet. Let its actual layout/map
            # events retry the reveal instead of acknowledging an invisible row.
            def reveal(_event):
                self.root.after_idle(lambda: self._reveal_pending_milestone(milestone))
            row.bind("<Map>", reveal, add="+")
            row.bind("<Configure>", reveal, add="+")
        # Existing collection rendering schedules its own scroll restoration.
        # Reveal this specific row afterwards; acknowledgement requires paint/layout.
        self.root.after_idle(lambda: self._reveal_pending_milestone(milestone))

    def _reveal_pending_milestone(self, milestone: Milestone) -> None:
        if (self.pending_milestone is not milestone or self._closing
                or self.tabview.get() != "Statystyki" or self.stats_view_var.get() != "Osiągnięcia"):
            return
        row = self._achievement_rows.get(milestone.id)
        if row is None or not row.winfo_ismapped():
            return
        canvas = self.stats_scroll._parent_canvas
        region = canvas.bbox("all")
        if not region:
            return
        # Native root positions can lag one canvas scroll in the same idle
        # batch. Use content-local coordinates so repeated reveals are stable.
        offset = 0
        node = row
        while node is not self.stats_scroll:
            if node is None:
                return
            offset += node.winfo_y()
            node = getattr(node, "master", None)
        canvas.yview_moveto(max(0, offset - 4) / max(1, region[3] - region[1]))
        self.root.after_idle(lambda: self._acknowledge_visible_milestone(milestone, row))

    def _acknowledge_visible_milestone(self, milestone: Milestone, row) -> None:
        if (self.pending_milestone is not milestone or self._closing
                or self.tabview.get() != "Statystyki" or self.stats_view_var.get() != "Osiągnięcia"
                or not row.winfo_exists() or not self.root.winfo_viewable()):
            return
        canvas = self.stats_scroll._parent_canvas
        left, top = canvas.winfo_rootx(), canvas.winfo_rooty()
        right, bottom = left + canvas.winfo_width(), top + canvas.winfo_height()
        details = getattr(row, "_milestone_detail_widgets", ())
        if len(details) != 2:
            return
        for widget in details:
            x, y = widget.winfo_rootx(), widget.winfo_rooty()
            if (not widget.winfo_ismapped() or x < left or y < top
                    or x + widget.winfo_width() > right or y + widget.winfo_height() > bottom
                    or widget._label.winfo_reqheight() > widget._label.winfo_height()):
                return
        self.stats.mark_milestone_seen(milestone.id)
        self.pending_milestone = None
        self._set_tray_title(self._tray_title_text())
    def confirm_reset_stats(self) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        apply_window_icon(dialog)
        dialog.title("Wyczyść statystyki")
        dialog.geometry("430x220")
        dialog.attributes("-topmost", True)
        dialog.resizable(False, False)
        dialog._center_grab_requested = True
        ctk.CTkLabel(dialog, text="Wyczyścić statystyki?", font=("Segoe UI", 20, "bold")).pack(pady=(24, 8))
        ctk.CTkLabel(
            dialog,
            text="Usuniesz statystyki, passę i osiągnięcia. Ustawienia zostaną bez zmian.",
            text_color=COLORS["muted"],
            wraplength=360,
        ).pack(pady=(0, 18))
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack()
        ctk.CTkButton(buttons, text="Wyczyść", fg_color="#a6192e", command=lambda: (dialog.destroy(), self.reset_stats())).pack(side="left", padx=8)
        ctk.CTkButton(buttons, text="Zostaw", fg_color=COLORS["secondary"], command=dialog.destroy).pack(side="left", padx=8)
        self._center_owned_dialog(dialog)

    def reset_stats(self) -> None:
        if not self._main_view_ready("Statystyki"):
            self._request_prepared_view("Statystyki", callback=self.reset_stats)
            return
        self.stats.reset()
        self._notified_ids = set()
        self._queued_achievements = []
        self._bubble_milestone = None
        if getattr(self, "_close_bubble", None):
            self._close_bubble()
        self.pending_milestone = None
        self._refresh_stats_labels()
        if hasattr(self, "share_textbox"):
            self.share_status_lbl.configure(text="Historia wyczyszczona.")
            self.share_textbox.configure(state="normal")
            self.share_textbox.delete("1.0", "end")
        self._share_ready_snapshot = None
        self._share_pending_snapshot = None
        self._share_pending_action = None
        self._share_generation = getattr(self, "_share_generation", 0) + 1
        self._share_generated_text = None
        self._share_template = "default"
        self._share_png_bytes = None
        self._share_image_path = None
        self._share_preview_pil = None
        self._share_preview_image = None
        self._share_preview_source = None
        self._share_preview_width = None
        if hasattr(self, "share_preview_lbl"):
            self.share_preview_lbl.configure(image=None, text="Przygotowuję obraz…")
        if self.stats_view_var.get() == "Udostępnij":
            self._start_share_prepare()
