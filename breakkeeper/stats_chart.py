"""Small, dependency-free seven-day break chart."""
import tkinter as tk

import customtkinter as ctk

from .stats_summary import last_seven_days
from .ui_palette import COLORS


class WeekChart(ctk.CTkFrame):
    def __init__(self, master):
        super().__init__(master, fg_color="transparent", corner_radius=0)
        self._data = []
        self.canvas = tk.Canvas(self, height=126, highlightthickness=0, borderwidth=0,
                                takefocus=0, cursor="arrow")
        self.canvas.pack(fill="x", expand=True)
        self.canvas.bind("<Configure>", self._draw_chart, add="+")
        self.bind("<Configure>", self._draw_chart, add="+")
        self._draw_chart()

    def set_data(self, stats, clock=None):
        data = last_seven_days(stats, clock)
        if data == self._data:
            return
        self._data = data
        self._draw_chart()

    def _draw(self, no_color_updates=False):
        super()._draw(no_color_updates)
        if hasattr(self, "canvas"):
            self._draw_chart()

    def _set_appearance_mode(self, mode):
        super()._set_appearance_mode(mode)
        if hasattr(self, "canvas"):
            self._draw_chart()

    def _draw_chart(self, _event=None):
        if not hasattr(self, "canvas"):
            return
        canvas = self.canvas
        scale = ctk.ScalingTracker.get_widget_scaling(self)
        width = max(1, canvas.winfo_width())
        height = max(70, int(126 * scale))
        dark = ctk.get_appearance_mode() == "Dark"
        fg = COLORS["text"][int(dark)]
        muted = COLORS["muted"][int(dark)]
        accent = COLORS["action"][int(dark)]
        track = COLORS["border"][int(dark)]
        canvas.configure(bg=COLORS["surface"][int(dark)], height=height)
        canvas.delete("all")
        data = self._data
        if not data:
            return
        maximum = max((item["breaks"] for item in data), default=0)
        maximum = max(1, maximum)
        left, right, top, baseline = 8 * scale, width - 8 * scale, 8 * scale, height - 31 * scale
        canvas.create_line(left, baseline, right, baseline, fill=track, width=max(1, scale))
        slot = (right - left) / 7
        bar_width = min(24 * scale, slot * .46)
        weekday = ("Pn", "Wt", "Śr", "Cz", "Pt", "So", "Nd")
        for index, item in enumerate(data):
            x = left + slot * (index + .5)
            bar_height = (baseline - top - 18 * scale) * item["breaks"] / maximum
            if item["breaks"]:
                canvas.create_text(x, baseline - bar_height - 3 * scale, anchor="s",
                                   text=str(item["breaks"]), fill=fg,
                                   font=("Segoe UI", -max(11, round(13 * scale)), "bold"))
                canvas.create_rectangle(x - bar_width / 2, baseline - bar_height,
                                        x + bar_width / 2, baseline, fill=accent, outline="")
            if item["date"] == data[-1]["date"]:
                canvas.create_oval(x - 2 * scale, baseline - 2 * scale,
                                   x + 2 * scale, baseline + 2 * scale, fill=fg, outline="")
            canvas.create_text(x, height - 12 * scale, text=weekday[item["date"].weekday()],
                               fill=fg if item["date"] == data[-1]["date"] else muted,
                               font=("Segoe UI", -max(9, round(12 * scale))))
