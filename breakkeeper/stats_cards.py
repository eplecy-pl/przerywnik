"""Compact, theme-aware presentation of the overview's six statistic cards."""

import tkinter as tk

import customtkinter as ctk

from .ui_palette import COLORS


class StatsCards(ctk.CTkFrame):
    def __init__(self, master, entries, add_tooltip):
        super().__init__(master, fg_color="transparent", corner_radius=0)
        self._columns = 2
        self._entries = []
        self.values = {}
        self._cards_canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, takefocus=0)
        self._cards_canvas.pack(fill="x", expand=True)
        for key, title, description in entries:
            background = self._cards_canvas.create_polygon(0, 0, 1, 1, smooth=True, splinesteps=12)
            title_label = tk.Label(self._cards_canvas, text=title, anchor="w", borderwidth=0, highlightthickness=0)
            title_id = self._cards_canvas.create_window(0, 0, window=title_label, anchor="nw")
            value = tk.Label(self._cards_canvas, text="0", anchor="w", borderwidth=0, highlightthickness=0)
            value_id = self._cards_canvas.create_window(0, 0, window=value, anchor="nw")
            add_tooltip(value, description)
            value.bind("<Configure>", self._layout_cards, add="+")
            self.values[key] = value
            self._entries.append((background, title_label, title_id, value, value_id))
        self._cards_canvas.bind("<Configure>", self._layout_cards, add="+")
        self._update_colors()

    def set_columns(self, columns):
        columns = max(1, min(2, int(columns)))
        if self._columns != columns:
            self._columns = columns
            self._layout_cards()

    def _set_appearance_mode(self, mode):
        super()._set_appearance_mode(mode)
        if hasattr(self, "_cards_canvas"):
            self._update_colors()

    def _set_scaling(self, *args, **kwargs):
        super()._set_scaling(*args, **kwargs)
        if hasattr(self, "_cards_canvas"):
            self._layout_cards()

    def _update_colors(self):
        surface = self._apply_appearance_mode(COLORS["surface"])
        border = self._apply_appearance_mode(COLORS["border"])
        text = self._apply_appearance_mode(COLORS["text"])
        accent = self._apply_appearance_mode(COLORS["accent_text"])
        self._cards_canvas.configure(bg=surface)
        for background, title, _, value, _ in self._entries:
            self._cards_canvas.itemconfigure(background, fill=surface, outline=border)
            title.configure(bg=surface, fg=text)
            value.configure(bg=surface, fg=accent)
        self._layout_cards()

    def _layout_cards(self, _event=None):
        canvas = self._cards_canvas
        scale = ctk.ScalingTracker.get_widget_scaling(self)
        width = max(1, canvas.winfo_width())
        font_scale = (self._apply_font_scaling(("Segoe UI", 13)),
                      self._apply_font_scaling(("Segoe UI", 27, "bold")))
        if getattr(self, "_cards_fonts", None) != font_scale:
            self._cards_fonts = font_scale
            for _, title, _, value, _ in self._entries:
                title.configure(font=font_scale[0])
                value.configure(font=font_scale[1])
        requested = tuple((title.winfo_reqwidth(), title.winfo_reqheight(),
                           value.winfo_reqwidth(), value.winfo_reqheight())
                          for _, title, _, value, _ in self._entries)
        geometry = (width, scale, self._columns, requested)
        if geometry == getattr(self, "_cards_geometry", None):
            return
        self._cards_geometry = geometry
        minimums = [0] * self._columns
        for i, (_, title, _, value, _) in enumerate(self._entries):
            column = i % self._columns
            minimums[column] = max(minimums[column], 100 * scale,
                                   title.winfo_reqwidth(), value.winfo_reqwidth())
        if self._columns == 2:
            split = (width + minimums[0] - minimums[1]) / 2
        else:
            split = width
        row_height = max(round(91 * scale), *(
            round(title.winfo_reqheight() + value.winfo_reqheight() + 20 * scale)
            for _, title, _, value, _ in self._entries
        ))
        gap = 4 * scale
        radius = 6 * scale
        for i, (background, title, title_id, value, value_id) in enumerate(self._entries):
            canvas.itemconfigure(background, width=scale)
            column = i % self._columns
            x1 = (split if column else 0) + gap
            y1 = (i // self._columns) * row_height + gap
            x2 = (width if column or self._columns == 1 else split) - gap
            y2 = y1 + 82 * scale
            canvas.coords(background, x1+radius,y1, x2-radius,y1, x2,y1, x2,y1+radius,
                          x2,y2-radius, x2,y2, x2-radius,y2, x1+radius,y2,
                          x1,y2, x1,y2-radius, x1,y1+radius, x1,y1)
            canvas.coords(title_id, x1 + 12 * scale, y1 + 14 * scale)
            canvas.coords(value_id, x1 + 12 * scale, y1 + 37 * scale)
        height = ((len(self._entries) + self._columns - 1) // self._columns) * row_height
        if canvas.winfo_pixels(canvas.cget("height")) != height:
            canvas.configure(height=height)
