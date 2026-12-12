from __future__ import annotations

import os
import math
import re
import sys
from copy import deepcopy
from pathlib import Path
import customtkinter as ctk
from tkinter import messagebox

from .app_icon import apply_window_icon
from .reminders import ReminderEditor, format_times, parse_times
from .presets import PRESETS, PRESET_LABELS, apply_preset as set_preset
from .ui_palette import COLORS, enable_keyboard_navigation, hide_unused_scrollbar
from . import window_placement as placement


def _show_message(window, method, *args, **kwargs):
    hwnd = window.winfo_id() if getattr(window, "__dict__", {}).get("_w") else 0
    if hwnd:
        kwargs.setdefault("parent", window)
    with placement.centered_native_dialog(hwnd):
        return getattr(messagebox, method)(*args, **kwargs)


def wizard_window_geometry(work_area, widget_scale, window_scale, frame_size=(16, 40)):
    """CTk dimensions are logical; work area, decorations and position are physical."""
    left, top, right, bottom = work_area
    frame_width, frame_height = frame_size
    available_width = max(1, int((right - left - frame_width - 24) / window_scale))
    available_height = max(1, int((bottom - top - frame_height - 24) / window_scale))
    min_width = min(available_width, math.ceil(420 * widget_scale / window_scale))
    min_height = min(available_height, math.ceil(320 * widget_scale / window_scale))
    width = min(available_width, max(520, min_width))
    height = min(available_height, max(560, min_height))
    x = left + (right - left - round(width * window_scale) - frame_width) // 2
    y = top + (bottom - top - round(height * window_scale) - frame_height) // 2
    return width, height, min_width, min_height, x, y


class FirstRunWizard(ctk.CTkToplevel):
    def __init__(self, app) -> None:
        super().__init__(app.root)
        # Assemble and lay out the page before the first interactive paint.
        self.withdraw()
        apply_window_icon(self)
        self.app = app
        self.title("Przerywnik - Pierwsza konfiguracja")
        self.attributes("-topmost", False)
        # Toplevel is already resizable. CTk's redundant setter schedules a
        # later title-bar redraw that withdraws an already displayed wizard.
        self.update_idletasks()
        work_area = self._work_area()
        size = wizard_window_geometry(
            work_area, ctk.ScalingTracker.get_widget_scaling(self),
            ctk.ScalingTracker.get_window_scaling(self), self._frame_size(),
        )
        width, height, min_width, min_height, x, y = size
        self.minsize(min_width, min_height)
        self.geometry(f"{width}x{height}{x:+d}{y:+d}")

        self.protocol("WM_DELETE_WINDOW", self.close_wizard)

        # State
        onboarding = self.app.config.get("onboarding", {})
        self._last_step = 2
        self.step = max(1, min(self._last_step, int(onboarding.get("current_step", 1))))
        autorun = self.app.config.get("autorun", {})
        content = self.app.config.get("content", {})
        gamification = self.app.config.get("gamification", {})
        self.theme_var = ctk.StringVar(value=self.app.config.get("appearance", {}).get("app_theme", "light"))
        self.selected_preset_var = ctk.StringVar(
            value=str(onboarding.get("pending_preset", self.app.config.get("presets", {}).get("active", "domyslny")))
        )
        custom = self.app.config.get("presets", {}).get("custom", {})
        self.custom_work_minutes_var = ctk.StringVar(value=str(custom.get("work_time_minutes", 30)))
        self.reminder_work = ctk.StringVar(value=str(self.app.config["work_time_minutes"]))
        self.reminder_times = ctk.StringVar(value=format_times(self.app.config["notifications_seconds_before"]))
        self.custom_work_minutes_var.trace_add("write", self._sync_reminder_work)
        self.custom_break_minutes_var = ctk.StringVar(value=str(custom.get("break_time_minutes", 2)))
        self.tone_mode_var = ctk.StringVar(value=str(onboarding.get("pending_tone_mode", content.get("tone_mode", "balanced"))))
        self.points_enabled_var = ctk.BooleanVar(
            value=bool(onboarding.get("pending_points_enabled", gamification.get("points_enabled", True)))
        )
        network = self.app.config.get("network", {})
        self.update_checks_var = ctk.BooleanVar(
            value=bool(onboarding.get("pending_update_checks_enabled", network.get("update_checks_enabled", True)))
        )
        pending_autorun = onboarding.get("pending_autorun_enabled", True)
        pending_start = onboarding.get("pending_start_timer_on_launch", autorun.get("start_timer_on_launch", True))
        self.autorun_var = ctk.BooleanVar(value=bool(pending_autorun))
        self.start_timer_on_launch_var = ctk.BooleanVar(value=bool(pending_start))

        # Brand colors
        self.primary_color = COLORS["action"]

        # Reserve the footer before allocating the scrollable content.
        self.footer = ctk.CTkFrame(self, fg_color="transparent")
        self.footer.pack(side="bottom", fill="x", padx=24, pady=14)
        self.back_button = ctk.CTkButton(self.footer, text="Wstecz", fg_color="transparent", text_color=COLORS["muted"], hover_color=COLORS["background"], width=74, command=self.prev_step)
        self.progress = ctk.CTkLabel(self.footer, text="", text_color=COLORS["muted"])
        self.next_button = ctk.CTkButton(self.footer, text="Dalej", width=174, height=36, command=self.next_step)
        self.next_button.pack(side="right")
        self.container = ctk.CTkScrollableFrame(self, fg_color=COLORS["surface"])
        hide_unused_scrollbar(self.container)
        self.container.pack(fill="both", expand=True, padx=24, pady=(16, 0))
        self._wrap_pending = False
        self._wrap_after_id = None
        self.container.bind("<Configure>", self._wrap_content, add="+")

        # Show first step
        self.show_step()
        self.update_idletasks()
        self._wrap_content()
        self.update_idletasks()
        self.attributes("-alpha", 0)
        self.deiconify()
        self.update_idletasks()
        work = placement.Rect(*work_area)
        placement.center_window(self.winfo_id(), placement.WorkArea("wizard", work, work, placement.window_dpi(self.winfo_id())))
        self.attributes("-alpha", 1)
        self.grab_set()

    def _work_area(self):
        fallback = (0, 0, self.winfo_screenwidth(), self.winfo_screenheight())
        if sys.platform != "win32":
            return fallback
        import ctypes
        from ctypes import wintypes

        class MonitorInfo(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                        ("work", wintypes.RECT), ("flags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        monitor = user32.MonitorFromWindow(placement.root_window_handle(self.app.root.winfo_id()), 2)
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
        if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return info.work.left, info.work.top, info.work.right, info.work.bottom
        return fallback

    def _frame_size(self):
        # Measure the actual native title bar/borders, independently of CTk scaling.
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetParent.argtypes = [wintypes.HWND]
            user32.GetParent.restype = wintypes.HWND
            user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
            outer, client = wintypes.RECT(), wintypes.RECT()
            hwnd = user32.GetParent(self.winfo_id())
            if (user32.GetWindowRect(hwnd, ctypes.byref(outer))
                    and user32.GetClientRect(hwnd, ctypes.byref(client))):
                return max(16, outer.right - outer.left - client.right), max(40, outer.bottom - outer.top - client.bottom)
        return 16, 40

    def clear_container(self) -> None:
        for widget in self.container.winfo_children():
            widget.destroy()

    def show_step(self) -> None:
        self.clear_container()
        if self.step == 1:
            self.back_button.pack_forget()
            self.progress.pack(side="left", padx=4)
        else:
            self.back_button.pack(side="left")
            self.progress.pack_forget()
            if self.winfo_width() > 400 * ctk.ScalingTracker.get_widget_scaling(self):
                self.progress.pack(side="left", padx=10)
        self.progress.configure(text=f"Krok {self.step} z {self._last_step}")
        final = self.step == self._last_step
        self.next_button.configure(text="Rozpocznij pracę" if final else "Dalej", command=self.finish if final else self.next_step)
        if self.step == 1:
            self.step_1_preset()
        else:
            self.step_2_background()
        self.container._parent_canvas.yview_moveto(0)
        self._queue_wrap()
        enable_keyboard_navigation(self)

    def _queue_wrap(self) -> None:
        if not self._wrap_pending:
            self._wrap_pending = True
            self._wrap_after_id = self.after_idle(self._flush_wrap)

    def _flush_wrap(self) -> None:
        self._wrap_after_id = None
        self._wrap_pending = False
        self._wrap_content()

    def destroy(self) -> None:
        # The main panel can flush idle callbacks while onboarding closes.
        # Cancel our pending layout before its children cease to exist.
        callback = getattr(self, "_wrap_after_id", None)
        if callback is not None:
            self.after_cancel(callback)
            self._wrap_after_id = None
        self._wrap_pending = False
        super().destroy()

    def _wrap_content(self, _event=None) -> None:
        if _event is not None:
            self._queue_wrap()
            return
        def visit(parent):
            for widget in parent.winfo_children():
                if isinstance(widget, ctk.CTkLabel):
                    info = widget.pack_info() if widget.winfo_manager() == "pack" else {}
                    padding = info.get("padx", 0)
                    scale = ctk.ScalingTracker.get_widget_scaling(self)
                    inset = sum(padding) if isinstance(padding, (tuple, list)) else 2 * int(padding)
                    if widget.winfo_manager() == "grid":
                        # The radio column is outside the copy column. Use the
                        # allocated cell, not the width of the complete row.
                        # The copy cell can still report its previous width in
                        # a Configure callback. Its row is already allocated;
                        # subtract only the fixed radio column from that width.
                        available = parent.winfo_width() - parent.grid_bbox(0, 0)[2]
                    else:
                        available = parent.winfo_width() - inset
                    if available <= 1:
                        continue
                    width = max(80, int(available / scale) - 12)
                    if widget.cget("wraplength") != width:
                        widget.configure(wraplength=width, justify="left")
                elif isinstance(widget, (ctk.CTkCheckBox, ctk.CTkRadioButton)):
                    widget._text_label.configure(wraplength=max(80, parent.winfo_width() - int(52 * ctk.ScalingTracker.get_widget_scaling(self))), justify="left")
                elif isinstance(widget, ctk.CTkFrame) and not isinstance(widget, ReminderEditor):
                    visit(widget)
        visit(self.container)

    def _choice_row(self, parent, variable, code: str, title: str, command=None) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(0, 9))
        row.grid_columnconfigure(1, weight=1)
        row.bind("<Configure>", self._wrap_content, add="+")
        radio = ctk.CTkRadioButton(
            row, text="", width=24, variable=variable, value=code,
            hover_color=self.primary_color, fg_color=self.primary_color,
            command=command,
        )
        radio.grid(row=0, column=0, padx=(0, 10))
        heading = ctk.CTkLabel(row, text=title, font=("Segoe UI", 15),
                               justify="left", anchor="w", wraplength=420)
        heading.grid(row=0, column=1, sticky="ew")
        # A cell can be reallocated without resizing the complete row.
        heading.bind("<Configure>", self._wrap_content, add="+")
        heading.bind("<Button-1>", lambda _event: radio.invoke())

    @staticmethod
    def _rhythm_label(code, preset):
        name = {"domyslny": "Na start", "bhp_60_5": "BHP", "20-20-20": "Reguła 20-20-20"}.get(
            code, preset.label.split(" (")[0])
        pause = f"{preset.break_seconds // 60} min" if preset.break_seconds % 60 == 0 else f"{preset.break_seconds} s"
        return f"{preset.work_minutes} min pracy i {pause} przerwy   ·   {name}"

    def step_1_preset(self) -> None:
        ctk.CTkLabel(self.container, text="Wybierz rytm pracy",
                     font=("Segoe UI", 21, "bold"), anchor="w").pack(fill="x", pady=(10, 16))
        presets_frame = ctk.CTkFrame(self.container, fg_color="transparent")
        presets_frame.pack(fill="x")
        for code, preset in PRESETS.items():
            self._choice_row(presets_frame, self.selected_preset_var, code, self._rhythm_label(code, preset),
                             self._toggle_custom_rhythm_fields)
        self._choice_row(presets_frame, self.selected_preset_var, "custom", "Własny rytm",
                         self._toggle_custom_rhythm_fields)
        self.custom_rhythm_frame = ctk.CTkFrame(presets_frame, fg_color="transparent")
        self.custom_rhythm_frame.configure(height=1)
        self._toggle_custom_rhythm_fields()
        ReminderEditor(self.container, self.reminder_times, self.reminder_work, compact=True).pack(fill="x", pady=6)
        ctk.CTkLabel(self.container, text="Przesuń w prawo, żeby dostawać więcej przypomnień.",
                     text_color=COLORS["muted"], anchor="w").pack(fill="x")

    def _sync_reminder_work(self, *_):
        preset = PRESETS.get(self.selected_preset_var.get())
        minutes = str(preset.work_minutes) if preset else self.custom_work_minutes_var.get()
        self.reminder_work.set(minutes)
        # Do not throw away the user's choices while they are still typing.
        if preset:
            values = [int(x) for x in self.reminder_times.get().split(",") if x.strip().isdigit()]
            self.reminder_times.set(format_times([v for v in values if v < int(minutes) * 60]))

    @staticmethod
    def _integer_entry(parent, variable):
        validate = parent.register(lambda value: value == "" or bool(re.fullmatch(r"[0-9]*", value)))
        return ctk.CTkEntry(parent, textvariable=variable, width=92, validate="key",
                            validatecommand=(validate, "%P"))

    def _toggle_custom_rhythm_fields(self) -> None:
        self._sync_reminder_work()
        self._show_custom_rhythm_fields(self.selected_preset_var.get() == "custom")

    def _show_custom_rhythm_fields(self, visible: bool) -> None:
        if not hasattr(self, "custom_rhythm_frame"):
            return
        for widget in self.custom_rhythm_frame.winfo_children():
            widget.destroy()
        if not visible:
            self.custom_rhythm_frame.pack_forget()
            return
        self.custom_rhythm_frame.pack(fill="x", padx=(24, 0), pady=(0, 6))
        ctk.CTkLabel(self.custom_rhythm_frame, text="Praca (min)").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self._integer_entry(self.custom_rhythm_frame, self.custom_work_minutes_var).grid(row=0, column=1, sticky="w", padx=(0, 18))
        ctk.CTkLabel(self.custom_rhythm_frame, text="Przerwa (min)").grid(row=0, column=2, sticky="w", padx=(0, 8))
        self._integer_entry(self.custom_rhythm_frame, self.custom_break_minutes_var).grid(row=0, column=3, sticky="w")

    def step_2_background(self):
        ctk.CTkLabel(self.container, text="Przerywnik w tle", anchor="w",
                     font=("Segoe UI", 21, "bold")).pack(fill="x", pady=(10, 12))
        packaged = getattr(self.app, "_package_update_status", "unpackaged") != "unpackaged"
        installed = self.app.config["onboarding"].get("installer_choices_applied", False)
        summary = ctk.CTkLabel(self.container, text="", anchor="w", justify="left", font=("Segoe UI", 15))
        summary.pack(fill="x", pady=(0, 10))
        if packaged:
            ctk.CTkButton(self.container, text="Otwórz autostart Windows", fg_color=COLORS["secondary"],
                          command=self.app.enable_autorun).pack(anchor="w", pady=6)
        elif installed:
            ctk.CTkLabel(self.container, text="Zachowujemy wybór autostartu z instalatora.",
                         text_color=COLORS["muted"], anchor="w").pack(fill="x")
        def describe():
            enabled = self.app.config["autorun"]["enabled"] if installed else self.autorun_var.get()
            if packaged:
                text = "Uruchamianiem aplikacji zarządza Windows."
            elif enabled:
                text = "Po zalogowaniu do Windows Przerywnik uruchomi się w tle."
            else:
                text = "Przerywnika uruchomisz samodzielnie."
            if enabled or packaged:
                text += ("\nCzas pracy zacznie się liczyć automatycznie." if self.start_timer_on_launch_var.get()
                         else "\nOdliczanie włączysz w panelu.")
            if self.update_checks_var.get():
                text += "\nAktualizacje sprawdzimy w Microsoft Store." if packaged else "\nAktualizacje sprawdzimy na eplecy.pl."
            else:
                text += "\nAutomatyczne sprawdzanie aktualizacji jest wyłączone."
            summary.configure(text=text)
        describe()
        controls = ctk.CTkFrame(self.container, fg_color="transparent")
        collapsed = "Zmień ustawienia  ▾"
        def toggle():
            if controls.winfo_manager():
                controls.pack_forget()
                button.configure(text=collapsed)
            else:
                controls.pack(fill="x", after=button, pady=8)
                button.configure(text="Zwiń ustawienia  ▴")
            self._queue_wrap()
        button = ctk.CTkButton(self.container, text=collapsed, width=1, height=26, anchor="w",
                               text_color=COLORS["accent_text"], fg_color="transparent",
                               hover_color=COLORS["background"], command=toggle)
        button.pack(anchor="w")
        options = [("Automatycznie rozpoczynaj odliczanie", self.start_timer_on_launch_var),
                   ("Sprawdzaj dostępność aktualizacji", self.update_checks_var)]
        if not (installed or packaged):
            options.insert(0, ("Uruchamiaj razem z Windowsem", self.autorun_var))
        for caption, var in options:
            ctk.CTkCheckBox(controls, text=caption, variable=var, command=describe).pack(fill="x", pady=6)
        ctk.CTkLabel(self.container, text="Wygląd aplikacji", font=("Segoe UI", 16, "bold"), anchor="w").pack(fill="x", pady=(20, 6))
        modes = {"system": "Jak w Windows", "light": "Jasny", "dark": "Ciemny"}
        def set_theme(label):
            mode = next(code for code, title in modes.items() if title == label)
            self.theme_var.set(mode)
            ctk.set_appearance_mode(mode)
        theme = ctk.CTkOptionMenu(self.container, values=list(modes.values()), command=set_theme, width=190)
        theme.set(modes.get(self.theme_var.get(), modes["system"]))
        theme.pack(anchor="w", pady=(0, 16))
        ctk.CTkLabel(self.container, text="Panel otworzysz, klikając ikonę Przerywnika obok zegara.",
                     text_color=COLORS["muted"], anchor="w").pack(fill="x", pady=8)

    def next_step(self) -> None:
        target_step = min(getattr(self, "_last_step", 2), self.step + 1)
        if not self._persist_pending_state(step=target_step, apply_preset=self.step == 1):
            return
        self.step = target_step
        self.show_step()

    def prev_step(self) -> None:
        target_step = max(1, self.step - 1)
        if not self._persist_pending_state(step=target_step):
            return
        self.step = target_step
        self.show_step()

    def _persist_pending_state(self, *, step: int | None = None, apply_preset: bool = False) -> bool:
        candidate = deepcopy(self.app.config)
        if apply_preset:
            preset = self.selected_preset_var.get()
            if preset == "custom":
                try:
                    work = int(self.custom_work_minutes_var.get())
                    pause = int(self.custom_break_minutes_var.get())
                    if not (1 <= work <= 720 and 1 <= pause <= 120):
                        raise ValueError
                except (TypeError, ValueError):
                    _show_message(self, "showerror", "Nieprawidłowy rytm",
                                  "Podaj całkowite minuty: praca od 1 do 720, przerwa od 1 do 120.")
                    return False
                candidate.setdefault("presets", {}).setdefault("custom", {}).update(
                    work_time_minutes=work, break_time_minutes=pause, break_time_seconds=pause * 60)
            set_preset(candidate, preset)
            if hasattr(self, "reminder_times"):
                try:
                    values = [v for v in parse_times(self.reminder_times.get(), 1441)
                              if v < candidate["work_time_minutes"] * 60]
                except ValueError as exc:
                    _show_message(self, "showerror", "Przypomnienia", str(exc))
                    return False
                if preset == "custom":
                    candidate["presets"]["custom"].update(notifications_mode="manual", notifications_seconds_before=values)
                else:
                    candidate["presets"].setdefault("reminders", {})[preset] = values
                candidate["notifications_seconds_before"] = values
        onboarding = candidate.setdefault("onboarding", {})
        onboarding["current_step"] = self.step if step is None else step
        onboarding["pending_preset"] = self.selected_preset_var.get()
        onboarding["pending_tone_mode"] = self.tone_mode_var.get()
        onboarding["pending_points_enabled"] = bool(self.points_enabled_var.get())
        onboarding["pending_update_checks_enabled"] = bool(self.update_checks_var.get())
        onboarding["pending_autorun_enabled"] = bool(self.autorun_var.get())
        onboarding["pending_start_timer_on_launch"] = bool(self.start_timer_on_launch_var.get())
        candidate.setdefault("appearance", {})["app_theme"] = self.theme_var.get()
        candidate["appearance"]["break_follows_theme"] = True
        try:
            self.app.config_manager.save(candidate)
        except OSError:
            _show_message(self, "showerror",
                "Nie udało się zapisać wyborów",
                "Nie udało się zapisać ustawień. Twoje wybory zostały w formularzu. "
                "Sprawdź dostęp do folderu danych aplikacji i spróbuj ponownie.",
            )
            return False
        self.app.config = candidate
        return True

    def close_wizard(self) -> None:
        if not self._persist_pending_state():
            return
        self.destroy()
        if hasattr(self.app, "_show_main_after_onboarding"):
            self.app._show_main_after_onboarding()

    def finish(self) -> None:
        autorun_enabled = self.autorun_var.get()
        start_timer_on_launch = self.start_timer_on_launch_var.get()
        requested_tone = str(self.tone_mode_var.get()).strip().lower()
        tone_mode = requested_tone if requested_tone in {"balanced", "humorous", "serious"} else "balanced"
        points_enabled = bool(self.points_enabled_var.get())
        update_checks_enabled = bool(self.update_checks_var.get())

        candidate = deepcopy(self.app.config)
        candidate.setdefault("appearance", {})["app_theme"] = self.theme_var.get()
        candidate["appearance"]["break_follows_theme"] = True
        candidate.setdefault("content", {})["tone_mode"] = tone_mode
        candidate.setdefault("gamification", {})["points_enabled"] = points_enabled
        candidate.setdefault("network", {})["update_checks_enabled"] = update_checks_enabled
        candidate.setdefault("autorun", {})["start_timer_on_launch"] = start_timer_on_launch
        onboarding = candidate.setdefault("onboarding", {})
        onboarding["completed"] = True
        onboarding["version"] = 5
        onboarding["current_step"] = getattr(self, "_last_step", 2)
        onboarding["pending_preset"] = candidate.get("presets", {}).get("active", "domyslny")
        onboarding["pending_tone_mode"] = tone_mode
        onboarding["pending_points_enabled"] = points_enabled
        onboarding["pending_update_checks_enabled"] = update_checks_enabled
        onboarding["pending_autorun_enabled"] = bool(autorun_enabled)
        onboarding["pending_start_timer_on_launch"] = bool(start_timer_on_launch)
        try:
            self.app.config_manager.save(candidate)
        except OSError:
            _show_message(self, "showerror",
                "Nie udało się zapisać wyborów",
                "Nie udało się zapisać ustawień. Twoje wybory zostały w formularzu. "
                "Sprawdź dostęp do folderu danych aplikacji i kliknij „Rozpocznij pracę” ponownie.",
            )
            return
        self.app.config = candidate

        if hasattr(self.app, "_ensure_main_gui"):
            self.app._ensure_main_gui()

        autorun_success = bool(self.app.config["autorun"].get("enabled", False))
        if getattr(self.app, "_package_update_status", "unpackaged") != "unpackaged":
            autorun_success = False  # Windows owns this setting for the Store package.
        elif self.app.config.get("onboarding", {}).get("installer_choices_applied", False):
            # Setup already performed this choice and checked Windows ownership.
            # A first-run wizard must not silently overwrite it a second time.
            snapshot = self.app.autorun_manager.inspect()
            if snapshot.enabled is not None:
                autorun_success = snapshot.enabled
            else:
                _show_message(self, "showwarning", "Autostart", "Nie udało się odczytać stanu autostartu Windows. Zachowaliśmy wybór instalatora; sprawdź status w ustawieniach.")
        elif autorun_enabled:
            from breakkeeper.app_paths import is_portable_mode
            from breakkeeper.autorun import (
                EXISTING_INSTALLATION_MESSAGE, copy_executable_for_autorun, is_stable_path,
            )
            current_exe = Path(sys.executable)
            is_frozen = getattr(sys, "frozen", False)
            if is_frozen and is_portable_mode(current_exe.parent):
                result = self.app.autorun_manager.enable(executable=current_exe)
                if result.success:
                    autorun_success = True
                else:
                    _show_message(self, "showwarning", "Autostart", result.message)
            elif is_frozen and not is_stable_path(current_exe):
                dest_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Przerywnik"
                dest_exe = dest_dir / "Przerywnik.exe"
                try:
                    copy_executable_for_autorun(current_exe, dest_exe)
                    result = self.app.autorun_manager.enable(executable=dest_exe)
                    if result.success:
                        autorun_success = True
                    else:
                        _show_message(self, "showwarning", "Autostart", result.message)
                except FileExistsError:
                    _show_message(self, "showwarning", "Autostart", EXISTING_INSTALLATION_MESSAGE)
                except Exception as exc:
                    from breakkeeper.logging_utils import log_error

                    log_error("Nie udało się ustabilizować aplikacji dla autostartu", exc)
                    _show_message(self, "showwarning",
                        "Autostart",
                        "Nie udało się włączyć autostartu. Przerywnik uruchomi się teraz, a autostart możesz naprawić później w ustawieniach.",
                    )
            else:
                result = self.app.autorun_manager.enable()
                if result.success:
                    autorun_success = True
                else:
                    _show_message(self, "showwarning", "Autostart", result.message)
        else:
            result = self.app.autorun_manager.disable()
            if result.success:
                autorun_success = False
            else:
                _show_message(self, "showwarning", "Autostart", result.message)
        previous_autorun_status = bool(self.app.config["autorun"].get("enabled", False))
        self.app.config["autorun"]["enabled"] = autorun_success
        if previous_autorun_status != autorun_success:
            try:
                self.app.config_manager.save(self.app.config)
            except OSError:
                actual_status = "włączony" if autorun_success else "wyłączony"
                _show_message(self, "showwarning",
                    "Ustawienia zapisane - sprawdź autostart",
                    f"Twoje wybory zostały zapisane, a autostart jest {actual_status}. "
                    "Jego nowego statusu nie udało się zapisać w ustawieniach. "
                    "Zmiana w Windows nie została cofnięta. Sprawdź autostart w ustawieniach aplikacji.",
                )

        if hasattr(self.app, "work_time_var"):
            self.app.work_time_var.set(str(self.app.config["work_time_minutes"]))
        if hasattr(self.app, "break_time_var"):
            self.app.break_time_var.set(str(self.app.config["break_time_minutes"]))
        if hasattr(self.app, "start_timer_on_launch_var"):
            self.app.start_timer_on_launch_var.set(start_timer_on_launch)
        if hasattr(self.app, "tone_mode_var"):
            tone_labels = {
                "balanced": "Lekko i po ludzku",
                "humorous": "Z humorem",
                "serious": "Spokojnie i rzeczowo",
            }
            self.app.tone_mode_var.set(tone_labels.get(tone_mode, tone_labels["balanced"]))
        if hasattr(self.app, "points_enabled_var"):
            self.app.points_enabled_var.set(points_enabled)
        if hasattr(self.app, "quote_repo"):
            self.app.quote_repo.set_tone(tone_mode)
        if hasattr(self.app, "_apply_points_visibility"):
            self.app._apply_points_visibility()
        if hasattr(self.app, "_refresh_stats_labels"):
            self.app._refresh_stats_labels()
        if hasattr(self.app, "update_checks_var"):
            self.app.update_checks_var.set(update_checks_enabled)

        if hasattr(self.app, "preset_menu_var"):
            preset_labels = PRESET_LABELS
            self.app.preset_menu_var.set(preset_labels.get(self.app.config["presets"]["active"], "Własny"))

        if not self.app.is_break:
            self.app.work_time_left = int(self.app.config["work_time_minutes"]) * 60
            self.app._update_time_displays()

        ctk.set_appearance_mode(self.app.config["appearance"].get("app_theme", "light"))
        self.destroy()
        if hasattr(self.app, "_show_main_after_onboarding"):
            self.app._show_main_after_onboarding()
        if hasattr(self.app, "start_background_services_if_allowed"):
            self.app.start_background_services_if_allowed()
        self.app.start_timer(show_choice_dialog=False)
