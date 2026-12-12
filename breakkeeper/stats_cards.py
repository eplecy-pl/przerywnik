"""Compact, theme-aware presentation of the overview's core statistics."""

import tkinter as tk

import customtkinter as ctk

from .ui_palette import COLORS


class StatsCards(ctk.CTkFrame):
    def __init__(self, master, entries, add_tooltip):
        super().__init__(master, fg_color="transparent", corner_radius=0)
        self._columns = 2
        self._entries = []
        self.values = {}
        self._groups = []
        self._group_headings = {}
        self._cards_canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, takefocus=0)
        self._cards_canvas.pack(fill="x", expand=True)
        for entry in entries:
            key, title, description = entry[:3]
            group = entry[3] if len(entry) > 3 else ""
            if group and group not in self._group_headings:
                self._group_headings[group] = self._cards_canvas.create_text(
                    0, 0, text=group, anchor="nw", font=("Segoe UI", 14, "bold"))
            background = self._cards_canvas.create_polygon(0, 0, 1, 1, smooth=True, splinesteps=12)
            title_label = tk.Label(self._cards_canvas, text=title, anchor="w", borderwidth=0, highlightthickness=0)
            title_id = self._cards_canvas.create_window(0, 0, window=title_label, anchor="nw")
            value = tk.Label(self._cards_canvas, text="0", anchor="w", borderwidth=0, highlightthickness=0)
            value_id = self._cards_canvas.create_window(0, 0, window=value, anchor="nw")
            add_tooltip(value, description)
            value.bind("<Configure>", self._layout_cards, add="+")
            self.values[key] = value
            self._entries.append((background, title_label, title_id, value, value_id))
            self._groups.append(group)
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
        tile = self._apply_appearance_mode(COLORS["background"])
        text = self._apply_appearance_mode(COLORS["text"])
        accent = self._apply_appearance_mode(COLORS["accent_text"])
        self._cards_canvas.configure(bg=surface)
        for background, title, _, value, _ in self._entries:
            self._cards_canvas.itemconfigure(background, fill=tile, outline=tile)
            title.configure(bg=tile, fg=text)
            value.configure(bg=tile, fg=accent)
        for heading_id in self._group_headings.values():
            self._cards_canvas.itemconfigure(heading_id, fill=text)
        self._layout_cards()

    def _layout_cards(self, _event=None):
        canvas = self._cards_canvas
        scale = ctk.ScalingTracker.get_widget_scaling(self)
        width = max(1, canvas.winfo_width())
        text = self._apply_appearance_mode(COLORS["text"])
        font_scale = (self._apply_font_scaling(("Segoe UI", 14)),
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
        row_height = max(round(98 * scale), *(
            round(title.winfo_reqheight() + value.winfo_reqheight() + 20 * scale)
            for _, title, _, value, _ in self._entries
        ))
        gap = 6 * scale
        radius = 6 * scale
        grouped = [name for name in self._group_headings if name]
        group_column = {name: index % self._columns for index, name in enumerate(grouped)}
        group_row = {name: index // self._columns for index, name in enumerate(grouped)}
        heading_font = self._apply_font_scaling(("Segoe UI", 14, "bold"))
        for name, heading_id in self._group_headings.items():
            col = group_column.get(name, 0)
            x1, x2 = (split, width) if col else (0, split if self._columns == 2 else width)
            self._cards_canvas.itemconfigure(heading_id, text=name, fill=text, font=heading_font)
            self._cards_canvas.coords(heading_id, (x1 + x2) / 2, gap + group_row.get(name, 0) * (row_height * 2 + 28 * scale))
        group_position = {}
        for i, (background, title, title_id, value, value_id) in enumerate(self._entries):
            canvas.itemconfigure(background, width=scale)
            group = self._groups[i]
            column = group_column.get(group, i % self._columns)
            within = group_position.get(group, 0)
            group_position[group] = within + 1
            y_offset = ((group_row.get(group, 0) * (row_height * 2 + 28 * scale)) + 23 * scale + within * row_height
                        if group else (i // self._columns) * row_height)
            x1 = (split if column else 0) + gap
            y1 = y_offset + gap
            x2 = (width if column or self._columns == 1 else split) - gap
            y2 = y1 + row_height - 2 * gap
            canvas.coords(background, x1+radius,y1, x2-radius,y1, x2,y1, x2,y1+radius,
                          x2,y2-radius, x2,y2, x2-radius,y2, x1+radius,y2,
                          x1,y2, x1,y2-radius, x1,y1+radius, x1,y1)
            canvas.coords(title_id, x1 + 12 * scale, y1 + 14 * scale)
            canvas.coords(value_id, x1 + 12 * scale, y1 + 37 * scale)
        for heading_id in self._group_headings.values():
            canvas.tag_raise(heading_id)
        if grouped:
            group_rows = (len(grouped) + self._columns - 1) // self._columns
            height = group_rows * (row_height * 2 + 34 * scale)
        else:
            height = ((len(self._entries) + self._columns - 1) // self._columns) * row_height
        if canvas.winfo_pixels(canvas.cget("height")) != height:
            canvas.configure(height=height)
