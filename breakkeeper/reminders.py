"""Shared countdown choices. Persist integer seconds, edit minutes and seconds."""
from __future__ import annotations

import tkinter as tk
from itertools import chain

import customtkinter as ctk

from .presets import automatic_notification_times
from .ui_palette import COLORS


def parse_times(text, work):
    try:
        values = [int(x) for x in text.split(",") if x.strip()]
    except ValueError:
        raise ValueError("Wpisz czas w pełnych minutach i sekundach.") from None
    if len(set(values)) != len(values):
        raise ValueError("Dwa przypomnienia mają ten sam czas.")
    if any(v <= 0 or v >= int(work) * 60 for v in values):
        raise ValueError("Przypomnienie musi wypaść w trakcie pracy.")
    return sorted(values, reverse=True)


def format_times(values):
    return ", ".join(str(x) for x in values)


class ReminderEditor(ctk.CTkFrame):
    def __init__(self, parent, variable, work_minutes, *, compact=False):
        self._traces = []
        self._pending = None
        super().__init__(parent, fg_color="transparent")
        self.variable, self.work = variable, work_minutes
        self.compact = compact
        self._writing = False
        self._rows = []
        self.caption = ctk.CTkLabel(self, text="", anchor="w", justify="left",
                                   font=("Segoe UI", 14, "bold"))
        self.caption.pack(fill="x")
        track = ctk.CTkFrame(self, fg_color="transparent")
        track.pack(fill="x", pady=4)
        self.slider = ctk.CTkSlider(track, from_=0, to=5, number_of_steps=5,
                                    command=self._choose, width=120, height=24)
        self.slider.pack(fill="x", expand=True)
        self.slider._canvas.configure(takefocus=True)
        for key, step in (("Left", -1), ("Right", 1), ("Down", -1), ("Up", 1)):
            self.slider.bind("<" + key + ">", lambda e, d=step: self._choose(self.slider.get() + d))
        self.info = ctk.CTkLabel(self, text="", text_color=COLORS["muted"],
                                anchor="w", justify="left", wraplength=310)
        self.info.pack(fill="x")
        tk.Misc.bind(self.info, "<Configure>", self._wrap, add="+")
        self.rows = ctk.CTkFrame(self, fg_color="transparent", height=1)
        self.rows.pack(fill="x")
        if not compact:
            self.add = ctk.CTkButton(self, text="+ Dodaj przypomnienie", width=170,
                                     fg_color=COLORS["secondary"], command=self._add)
            self.add.pack(anchor="w", pady=6)
        self._traces = [(v, v.trace_add("write", self._queue)) for v in (variable, work_minutes)]
        self._refresh()

    def destroy(self):
        for var, trace in self._traces:
            var.trace_remove("write", trace)
        if self._pending:
            self.after_cancel(self._pending)
        super().destroy()

    def _wrap(self, event):
        width = max(120, round(event.width / self._get_widget_scaling()) - 6)
        if self.info.cget("wraplength") != width:
            self.info.configure(wraplength=width)

    def _queue(self, *_):
        if not self._writing and not self._pending:
            self._pending = self.after_idle(self._refresh)

    def _thresholds(self):
        try:
            return automatic_notification_times(int(self.work.get()))
        except ValueError:
            return []

    def _choose(self, position):
        options = self._thresholds()
        count = max(0, min(len(options), round(position)))
        self.variable.set(format_times(options[-count:] if count else []))

    def _add(self):
        values = self._values()
        try:
            limit = min(720, int(self.work.get())) * 60
        except ValueError:
            return
        candidate = next((v for v in chain(reversed(self._thresholds()), range(60, limit, 60), range(1, limit))
                          if v not in values and 0 < v < limit), None)
        if candidate:
            self.variable.set(format_times([*values, candidate]))

    def _values(self):
        return [int(x) for x in self.variable.get().split(",") if x.strip().isdigit()]

    def _refresh(self):
        self._pending = None
        options, values = self._thresholds(), self._values()
        self.slider.configure(to=max(1, len(options)), number_of_steps=max(1, len(options)))
        self.slider.set(min(len(values), len(options)))
        self._describe(values)
        if self.compact:
            return
        for child in self.rows.winfo_children():
            child.destroy()
        self._rows.clear()
        for index, value in enumerate(values):
            row = ctk.CTkFrame(self.rows, fg_color="transparent")
            row.pack(fill="x", pady=3)
            fields = []
            for number, unit in zip(divmod(value, 60), ("min", "s")):
                var = tk.StringVar(master=row, value=str(number))
                field = ctk.CTkEntry(row, width=58, textvariable=var)
                field.pack(side="left")
                ctk.CTkLabel(row, text=unit, width=34).pack(side="left")
                fields.append(var)
                var.trace_add("write", self._edited)
            self._rows.append(fields)
            ctk.CTkButton(row, text="Usuń", width=60, fg_color=COLORS["secondary"],
                          command=lambda i=index: self._remove(i)).pack(side="left", padx=4)

    def _remove(self, index):
        del self._rows[index]
        self._edited()
        self._queue()

    def _edited(self, *_):
        values = []
        for minutes, seconds in self._rows:
            m, s = minutes.get().strip() or "0", seconds.get().strip() or "0"
            if not (m.isdecimal() and s.isdecimal() and len(m) <= 3 and len(s) <= 2 and int(s) < 60):
                values.append(-1)
            else:
                values.append(int(m) * 60 + int(s))
        self._writing = True
        try:
            self.variable.set(format_times(values))
            self._describe(values)
        finally:
            self._writing = False

    def _describe(self, values):
        count = len(values)
        self.caption.configure(text=f"Przypomnienia przed przerwą ({count})" if count else "Bez przypomnień")
        try:
            times = parse_times(self.variable.get(), self.work.get())
            text = ", ".join(f"{v // 60} min" if v % 60 == 0 else
                                f"{v // 60} min {v % 60} s" if v >= 60 else f"{v} s" for v in times)
            if times:
                text = "Przed przerwą: " + text
            if times == [120, 30]:
                text = "Najpierw 2 minuty, potem 30 sekund przed przerwą."
            self.info.configure(text=text or "Przesuń w prawo, żeby dodać przypomnienie.", text_color=COLORS["muted"])
        except ValueError as exc:
            self.info.configure(text=str(exc) if self.work.get().isdigit() else "Podaj czas pracy.",
                                text_color=COLORS["error"])
