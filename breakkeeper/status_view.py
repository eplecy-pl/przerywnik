from __future__ import annotations

import datetime as dt
from copy import deepcopy
from dataclasses import replace

import customtkinter as ctk

from .app_icon import apply_window_icon
from .config import validate_config
from .logging_utils import log_error
from .milestones import status_message
from .polish_inflection import break_count, rest_duration
from .presets import (
    PRESET_LABELS,
    DuplicateProfileName,
    apply_preset,
    effective_behavior,
    format_duration,
    preset_options,
    save_user_profile,
)
from .stats_summary import bucket, dashboard_summary
from .timer_engine import TimerState
from .ui_common import _private_rhythm_profile, format_clock, panel_after_start_label
from .ui_palette import COLORS, defer_owned_scrollbar_flush, enable_keyboard_navigation


class StatusView:
    def _build_status_tab(self) -> None:
        status_tab = self.tabview.tab("Status")
        status_tab.grid_columnconfigure(0, weight=1)
        status_tab.grid_rowconfigure(0, weight=1)
        tab = ctk.CTkScrollableFrame(status_tab, fg_color=COLORS["surface"])
        defer_owned_scrollbar_flush(tab)
        self.status_scroll = tab
        tab._parent_canvas.bind("<MouseWheel>", lambda _event: self._schedule_support_prompt(), add="+")
        tab.grid(row=0, column=0, sticky="nsew")
        self.update_footer = ctk.CTkFrame(status_tab, fg_color="transparent")
        # No reserved footer slot until an update is available.
        self.status_greeting_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 15),
                                              text_color=COLORS["muted"], height=28)
        self.status_greeting_lbl.pack(fill="x", padx=12, pady=(4, 0))
        self.timer_caption_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 15),
                                            text_color=COLORS["muted"], wraplength=460)
        self.timer_caption_lbl.pack(fill="x", padx=12, pady=(24, 0))
        self.time_left_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 64, "bold"),
                                        text_color=COLORS["accent_text"], height=86)
        self.time_left_lbl.pack(fill="x", padx=12, pady=(0, 18))

        # One stable primary action slot. Stop is a distinct, quieter action.
        self.status_buttons = ctk.CTkFrame(tab, fg_color="transparent", width=260, height=92)
        self.status_buttons.pack(pady=(0, 18))
        self.status_buttons.grid_propagate(False)
        self.status_buttons.grid_columnconfigure(0, weight=1)
        self.start_btn = ctk.CTkButton(
            self.status_buttons, text="Rozpocznij pracę", font=("Segoe UI", 15, "bold"),
            height=44, width=260, command=self.start_timer,
        )
        self._add_tooltip(self.start_btn, "Rozpoczyna pełny okres pracy według wybranego rytmu.")
        self.force_break_btn = ctk.CTkButton(
            self.status_buttons, text="Zrób przerwę", font=("Segoe UI", 15, "bold"),
            height=44, width=260, command=self.force_break_now,
        )
        self._add_tooltip(self.force_break_btn, "Rozpoczyna teraz normalną przerwę. Po powrocie zacznie się pełny okres pracy.")
        self.pause_work_btn = ctk.CTkButton(
            self.status_buttons, text="Wstrzymaj pracę", font=("Segoe UI", 13),
            height=32, width=260, fg_color=COLORS["secondary"],
            command=lambda: self.resume_work() if self.timer_engine.state == TimerState.MANUAL_PAUSED else self.pause_work(),
        )
        self._add_tooltip(self.pause_work_btn, "Wstrzymuje blok pracy bez zaliczenia przerwy. Kontynuacja zachowuje pozostały czas.")
        self.stop_btn = ctk.CTkButton(
            self.status_buttons, text="Zatrzymaj i wyzeruj licznik", font=("Segoe UI", 13),
            height=32, width=260, fg_color="transparent", text_color=COLORS["muted"],
            hover_color=COLORS["background"], border_width=1, border_color=COLORS["border"],
            command=self.stop_timer,
        )
        self._add_tooltip(self.stop_btn, "Zatrzymuje licznik. Następny start rozpocznie pełny okres pracy; historia przerw pozostaje.")

        preset_frame = ctk.CTkFrame(tab, fg_color="transparent")
        preset_frame.pack(pady=(0, 12))
        ctk.CTkLabel(preset_frame, text="Rytm", font=("Segoe UI", 13)).pack(side="left", padx=(0, 10))

        preset_labels = preset_options(self.config)
        current_preset = self.config.get("presets", {}).get("active", "domyslny")
        self.preset_menu_var = ctk.StringVar(value=preset_labels.get(current_preset, "Własny"))
        self.preset_menu = ctk.CTkOptionMenu(
            preset_frame,
            values=list(preset_labels.values()),
            variable=self.preset_menu_var,
            command=self.change_preset_from_menu,
            width=220,
            fg_color=COLORS["background"],
            text_color=COLORS["text"],
            button_color=COLORS["background"],
            button_hover_color=COLORS["surface"],
            dropdown_fg_color=COLORS["surface"],
            dropdown_text_color=COLORS["text"],
            dropdown_hover_color=COLORS["background"],
        )
        self.preset_menu.pack(side="left", padx=4)
        self._status_preset_row = preset_frame
        self._add_tooltip(self.preset_menu, "Wybierz gotowy rytm. Własny pozwala ustawić czasy poniżej; dopiero Zapisz zmienia timer.")
        self.custom_edit_btn = ctk.CTkButton(preset_frame, text="Edytuj", width=62,
                                           command=self._open_custom_rhythm)
        if _private_rhythm_profile(self.config, current_preset) is not None:
            self.custom_edit_btn.pack(side="left", padx=(4, 0))
        self.custom_rhythm_frame = ctk.CTkFrame(tab, fg_color="transparent")
        self.custom_name_var = ctk.StringVar()
        self._status_edit_profile_id = None
        name_row = ctk.CTkFrame(self.custom_rhythm_frame, fg_color="transparent")
        name_row.pack(pady=(0, 4))
        ctk.CTkLabel(name_row, text="Nazwa").pack(side="left", padx=(0, 6))
        self.custom_name_entry = ctk.CTkEntry(name_row, textvariable=self.custom_name_var, width=230)
        self.custom_name_entry.pack(side="left")
        self._add_tooltip(self.custom_name_entry, "Nazwa lokalnego profilu, do 40 znaków. Możesz zapisać do pięciu własnych profili.")
        self.custom_work_var = ctk.StringVar()
        self.custom_break_var = ctk.StringVar()
        row = ctk.CTkFrame(self.custom_rhythm_frame, fg_color="transparent")
        row.pack()
        ctk.CTkLabel(row, text="Praca").pack(side="left", padx=(0, 4))
        self.custom_work_entry = ctk.CTkEntry(row, textvariable=self.custom_work_var, width=62)
        self.custom_work_entry.pack(side="left")
        ctk.CTkLabel(row, text="min   Przerwa").pack(side="left", padx=4)
        self.custom_break_entry = ctk.CTkEntry(row, textvariable=self.custom_break_var, width=62)
        self.custom_break_entry.pack(side="left")
        ctk.CTkLabel(row, text="min").pack(side="left", padx=(4, 0))
        actions = ctk.CTkFrame(self.custom_rhythm_frame, fg_color="transparent")
        actions.pack(pady=(6, 0))
        ctk.CTkButton(actions, text="Zapisz", width=105, command=self._save_custom_rhythm).pack(side="left", padx=3)
        self.custom_save_new_btn = ctk.CTkButton(actions, text="Zapisz jako nowy", fg_color=COLORS["secondary"], width=115, command=lambda: self._save_custom_rhythm(as_new=True))
        self.custom_save_new_btn.pack(side="left", padx=3)
        ctk.CTkButton(actions, text="Anuluj", fg_color=COLORS["secondary"], width=86, command=self._cancel_custom_rhythm).pack(side="left", padx=3)
        self.custom_rhythm_feedback = ctk.CTkLabel(self.custom_rhythm_frame, text="", text_color=COLORS["error"], wraplength=440)
        for entry in (self.custom_name_entry, self.custom_work_entry, self.custom_break_entry):
            entry.bind("<Return>", lambda _event: self._save_custom_rhythm())
            entry.bind("<Escape>", lambda _event: self._cancel_custom_rhythm())
        self.next_result_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 16),
                                         text_color=COLORS["muted"], wraplength=460)
        self.next_result_lbl.pack(fill="x", padx=12, pady=(12, 8))
        self.status_week_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 14), text_color=COLORS["muted"])
        self.status_week_lbl.pack(fill="x", padx=12)
        self.status_week_progress = ctk.CTkProgressBar(tab, width=260, height=7)
        self.status_week_progress.pack(pady=(6, 12))
        self.status_feedback_host = ctk.CTkFrame(tab, fg_color="transparent")
        self.status_lbl = ctk.CTkLabel(self.status_feedback_host, text="", font=("Segoe UI", 13),
                                    text_color=COLORS["muted"], wraplength=460)
        self.update_lbl = ctk.CTkLabel(self.update_footer, text="", font=("Segoe UI", 12), text_color=COLORS["muted"], wraplength=460)
        self.stats_save_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 12), text_color=COLORS["warning"], wraplength=460)
        for label in (self.timer_caption_lbl, self.status_lbl, self.next_result_lbl,
                      self.update_lbl, self.stats_save_lbl):
            label.bind("<Configure>", lambda _event, label=label: self._wrap_label_text(label), add="+")
        self._sync_status_buttons()
        self._update_time_displays()
        self._refresh_update_controls()
        enable_keyboard_navigation(tab)
        tab.bind("<Configure>", self._fit_status_scrollbar, add="+")
        tab._parent_canvas.bind("<Configure>", self._fit_status_scrollbar, add="+")

    def _fit_status_scrollbar(self, _event=None) -> None:
        canvas = self.status_scroll._parent_canvas
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        height = int(canvas.winfo_height() / scale)
        # With no history, the stopped timer is the only content. Centre it
        # without reserving space for future progress or hiding the editor.
        compact = getattr(self, "_compact_layout", False)
        top = 0 if compact else 30
        if not (compact or self.next_result_lbl.winfo_manager() or self.custom_rhythm_frame.winfo_manager()):
            top = max(top, round((height - 320) * .43))
        layout = (top, scale)
        if layout != getattr(self, "_status_top_layout", None):
            self._status_top_layout = layout
            self.status_greeting_lbl.pack_configure(pady=(top, 0))
        gap = max(10, min(85, (height - 460) // 3))
        if gap != getattr(self, "_status_gap", None):
            self._status_gap = gap
            if self.next_result_lbl.winfo_manager():
                self.next_result_lbl.pack_configure(pady=(gap, 8))
        first, last = canvas.yview()
        needed = (self.status_scroll.winfo_reqheight() > canvas.winfo_height() + 1
                  or first > 0.001 or last < 0.999)
        scrollbar = self.status_scroll._scrollbar
        if needed and not scrollbar.winfo_manager():
            scrollbar.grid()
        elif not needed and scrollbar.winfo_manager():
            scrollbar.grid_remove()
    def _set_status_feedback(self, *, error: bool = False, **options) -> None:
        """Operation feedback is independent of the live timer caption."""
        options.setdefault("text_color", COLORS["error"] if error else COLORS["muted"])
        self.status_lbl.configure(**options)
        if hasattr(self, "status_feedback_host"):
            if self.status_lbl.cget("text"):
                self.status_feedback_host.pack(fill="x", padx=12)
                self.status_lbl.pack(fill="x", pady=(4, 8))
            else:
                self.status_lbl.pack_forget()
                self.status_feedback_host.pack_forget()
    def _refresh_next_result(self, snapshot: dict | None = None) -> None:
        if not hasattr(self, "next_result_lbl"):
            return
        now = dt.datetime.now()
        if snapshot is None:
            snapshot = self.stats.snapshot()
        today = bucket(snapshot, "daily", now.date().isoformat())
        result = f"Przerwy dzisiaj: {today['breaks_completed']} · {rest_duration(today['seconds'])}"
        if self.next_result_lbl.cget("text") != result:
            self.next_result_lbl.configure(text=result)
        if hasattr(self, "status_week_lbl"):
            goal = self._weekly_break_goal()
            done = dashboard_summary(snapshot, goal)["week"]["breaks_completed"]
            weekly = f"Cel tygodniowy   {done} / {break_count(goal)}"
            if self.status_week_lbl.cget("text") != weekly:
                self.status_week_lbl.configure(text=weekly)
                self.status_week_progress.set(min(1, done / goal))
        if hasattr(self, "status_greeting_lbl"):
            state = self.timer_engine.state
            message = status_message(snapshot, working=self.is_running, on_break=self.is_break)
            if state == TimerState.MANUAL_PAUSED:
                message = "Praca wstrzymana"
            elif state in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
                message = "Odliczanie wstrzymane"
            if hasattr(self, "status_week_lbl"):
                # No empty scorecard on first launch. Keep a working rhythm editable.
                show_progress = self.is_running or bool(snapshot.get("total_breaks_completed"))
                for widget, options in ((self.next_result_lbl, dict(fill="x", padx=12, pady=(getattr(self, "_status_gap", 12), 8))),
                                        (self.status_week_lbl, dict(fill="x", padx=12)),
                                        (self.status_week_progress, dict(pady=(6, 12)))):
                    if show_progress and not widget.winfo_manager():
                        widget.pack(**options)
                    elif not show_progress and widget.winfo_manager():
                        widget.pack_forget()
            if self.status_greeting_lbl.cget("text") != message:
                self.status_greeting_lbl.configure(text=message)
        self._status_result_key = (now.date(), self.is_running, self.is_break, self.timer_engine.state)

    # ---------- Timer ----------
    def _sync_status_buttons(self) -> None:
        if not hasattr(self, "start_btn") or not hasattr(self, "stop_btn"):
            return
        # grid_forget also forgets the CTk scaling callback's layout arguments.
        pause = getattr(self, "pause_work_btn", None)
        for button in (self.start_btn, self.stop_btn, self.force_break_btn, pause):
            if button is not None:
                button.grid_forget()
        working = self.is_running and not self.is_break
        paused = working and pause is not None and self.timer_engine.state == TimerState.MANUAL_PAUSED
        active = self.is_running or self.is_break
        primary = pause if paused else self.force_break_btn if active else self.start_btn
        break_label = "Wróć do pracy" if getattr(self, "_quiet_system_break", False) else "Wróć do przerwy"
        self.force_break_btn.configure(text=break_label if self.is_break else "Zrób przerwę teraz")
        if hasattr(self, "status_buttons"):
            self.status_buttons.configure(height=134 if working else 92 if active else 54)
        primary.configure(fg_color=COLORS["action"], height=44, font=("Segoe UI", 15, "bold"))
        primary.grid(row=0, column=0, sticky="ew")
        if working and pause is not None:
            pause.configure(text="Kontynuuj pracę" if paused else "Wstrzymaj pracę")
            secondary = self.force_break_btn if paused else pause
            secondary.configure(fg_color=COLORS["secondary"], height=32, font=("Segoe UI", 14))
            secondary.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        if active:
            self.stop_btn.grid(row=2 if working else 1, column=0, sticky="ew", pady=(8, 0))

    def _show_start_choice_dialog(self) -> None:
        existing = getattr(self, "_start_intro_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        if self.tray_icon is None or not self.tray_icon.visible:
            self._notify_tray_unavailable()
            return
        dialog = ctk.CTkToplevel(self.root)
        self._start_intro_dialog = dialog
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        apply_window_icon(dialog)
        dialog.title("Przerywnik")
        dialog.geometry("430x235")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog._center_grab_requested = True
        ctk.CTkLabel(dialog, text="Czas pracy już płynie", font=("Segoe UI", 20, "bold")).pack(pady=(22, 8))
        ctk.CTkLabel(
            dialog,
            text="Po kliknięciu OK panel schowa się do zasobnika.\nOtworzysz go ponownie ikoną Przerywnika przy zegarze Windows.",
            text_color=COLORS["muted"],
            wraplength=360,
        ).pack(pady=(0, 18))
        def acknowledge(_event=None):
            if not dialog.winfo_exists():
                return
            candidate = deepcopy(self.config)
            candidate.setdefault("onboarding", {})["manual_start_intro_seen"] = True
            try:
                self.config_manager.save(candidate)
                self.config = candidate
            except OSError as exc:
                log_error("Nie udało się zapisać informacji o pierwszym starcie", exc)
                self._set_status_feedback(text="Czas pracy płynie. Nie udało się zapisać tej podpowiedzi; może pojawić się ponownie.")
            dialog.grab_release()
            dialog.destroy()
            self._start_intro_dialog = None
            self._hide_panel_after_start()
        button = ctk.CTkButton(dialog, text="OK", height=40, command=acknowledge)
        button.pack()
        dialog.protocol("WM_DELETE_WINDOW", acknowledge)
        dialog.bind("<Return>", acknowledge)
        dialog.bind("<Escape>", acknowledge)
        enable_keyboard_navigation(dialog)
        self._center_owned_dialog(dialog)
        dialog.lift()
        button.focus_set()

    def _remember_start_panel_choice(self, dialog: ctk.CTkToplevel, choice: str) -> None:
        clean_choice = choice if choice in {"hide", "keep"} else "keep"
        self.config.setdefault("appearance", {})["panel_after_manual_start"] = clean_choice
        self.config_manager.save(self.config)
        if hasattr(self, "panel_after_start_var"):
            self.panel_after_start_var.set(panel_after_start_label(clean_choice))
        dialog.destroy()
        if clean_choice == "hide":
            self._hide_panel_after_start()

    def _hide_panel_after_start(self) -> None:
        if self.tray_icon is None or not self.tray_icon.visible:
            self._notify_tray_unavailable()
            return
        self.minimize_to_tray()
    def _update_time_displays(self) -> None:
        state = self.timer_engine.state
        if self.is_break:
            ready = getattr(self, "_break_ready_to_return", False)
            caption = "Przerwa ukończona. Wróć do ekranu przerwy." if ready else "Do końca przerwy"
            value = "Gotowe" if ready else format_clock(self.break_time_left)
        elif not self.is_running:
            caption, value = "Pierwsza przerwa po", format_clock(int(self.config["work_time_minutes"]) * 60)
        else:
            caption = {
                TimerState.MANUAL_PAUSED: "Pozostało do przerwy",
                TimerState.AFK_PAUSED: "Licznik czeka na Twój powrót",
                TimerState.FULLSCREEN_PAUSED: ("Przerwa czeka na wyjście z chronionej aplikacji"
                                              if getattr(self, "_listed_app_deferred", False)
                                              else "Przerwa czeka na koniec prezentacji"),
            }.get(state, "Do przerwy")
            if state == TimerState.WORKING:
                if getattr(self, "_status_snoozed", False):
                    caption = "Przerwa odłożona. Do przerwy"
                elif getattr(self, "_flow_grant_active", False):
                    used = int(self.timer_engine.flow_accumulated_seconds)
                    limit = int(effective_behavior(self.config).get("flow_max_postpone_total_seconds", 90))
                    granted = format_duration(used).replace("sek", "s")
                    maximum = format_duration(limit).replace("sek", "s")
                    caption = (f"Przerwa odłożona o {granted} z {maximum}" if used <= limit else
                               f"Przerwa odłożona łącznie o {granted}. Limit wyczerpany.")
            value = format_clock(self.work_time_left)
        if hasattr(self, "timer_caption_lbl") and self.timer_caption_lbl.cget("text") != caption:
            self.timer_caption_lbl.configure(text=caption)
        if getattr(self, "_timer_color_state", None) != state:
            self._timer_color_state = state
            neutral = state in (TimerState.MANUAL_PAUSED, TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED)
            self.time_left_lbl.configure(text_color=COLORS["muted" if neutral else "accent_text"])
        if self.time_left_lbl.cget("text") != value:
            self.time_left_lbl.configure(text=value)
        self._set_tray_title(self._tray_title_text())
        # Stats mutations refresh the result separately. A steady countdown
        # only needs a new greeting on state change or a new day's result.
        if getattr(self, "_status_result_key", None) != (dt.date.today(), self.is_running, self.is_break, state):
            self._refresh_next_result()

    def _open_custom_rhythm(self, *, new=False) -> None:
        if self.custom_rhythm_frame.winfo_manager():
            self.custom_work_entry.focus_set()
            return
        active = self.config["presets"]["active"]
        profile = None if new else _private_rhythm_profile(self.config, active)
        self._status_edit_profile_id = profile["id"] if profile else None
        remembered = profile or self.config
        self.custom_name_var.set(profile["name"] if profile else "Mój rytm")
        self.custom_work_var.set(str(remembered.get("work_time_minutes", self.config["work_time_minutes"])))
        self._status_seed_break_seconds = remembered.get("break_time_seconds", self.config["break_time_seconds"])
        self._status_seed_break_minutes = remembered.get("break_time_minutes", self.config["break_time_minutes"])
        self.custom_break_var.set(str(self._status_seed_break_minutes))
        self.custom_save_new_btn.pack_forget()
        if profile:
            self.custom_save_new_btn.pack(side="left", padx=3)
        self.custom_rhythm_feedback.pack_forget()
        self.custom_rhythm_frame.pack(after=self._status_preset_row, pady=(0, 10))
        self.preset_menu_var.set(PRESET_LABELS["custom"])
        self.custom_edit_btn.pack_forget()
        self.custom_work_entry.focus_set()

    def _cancel_custom_rhythm(self) -> None:
        self.custom_rhythm_frame.pack_forget()
        self._refresh_status_rhythm_controls()
        self.preset_menu._canvas.focus_set()

    def _refresh_status_rhythm_controls(self) -> None:
        options = preset_options(self.config)
        active = self.config["presets"]["active"]
        editing = hasattr(self, "custom_rhythm_frame") and bool(self.custom_rhythm_frame.winfo_manager())
        if hasattr(self, "preset_menu_var"):
            if hasattr(self, "preset_menu"):
                self.preset_menu.configure(values=list(options.values()))
            self.preset_menu_var.set(options["custom" if editing else active])
        if hasattr(self, "settings_preset_menu"):
            self.settings_preset_menu.configure(values=list(options.values()))
        if hasattr(self, "custom_edit_btn"):
            self.custom_edit_btn.pack_forget()
            if _private_rhythm_profile(self.config, active) and not editing:
                self.custom_edit_btn.pack(side="left", padx=(4, 0))

    def _save_custom_rhythm(self, *, as_new=False) -> bool:
        if getattr(self, "_updating", False) or getattr(self, "_read_only_profile", False):
            return False
        try:
            # Validate times before asking about any pending Settings draft.
            editing_id = self._status_edit_profile_id
            times = self._timer_time_candidate(self.custom_work_var.get(), self.custom_break_var.get(), editing_id or "custom")
            if int(self.custom_break_var.get()) == self._status_seed_break_minutes:
                times["break_time_seconds"] = self._status_seed_break_seconds
            saved = getattr(self, "_settings_saved_values", {})
            fields = ("work_time_var", "break_time_var", "settings_preset_var", "notif_var", "profile_name_var", "profile_save_new_var")
            conflict = any(name in saved and hasattr(self, name) and getattr(self, name).get() != saved[name] for name in fields)
            if conflict and not self._resolve_settings_navigation():
                return False
            # Rebase on the successful Settings decision, keeping this editor's draft.
            candidate = deepcopy(self.config)
            profile = _private_rhythm_profile(candidate, editing_id) if editing_id else None
            seed = profile or {"notifications_mode": "auto", "notifications_seconds_before": []}
            kwargs = dict(profile_id=editing_id if not as_new else None)
            try:
                key = save_user_profile(candidate, self.custom_name_var.get(), times["work_time_minutes"], times["break_time_seconds"],
                    seed.get("notifications_mode", "auto"), seed.get("notifications_seconds_before", []), **kwargs)
            except DuplicateProfileName as exc:
                if not self._confirm_profile_overwrite(exc.existing_id):
                    return False
                key = save_user_profile(candidate, self.custom_name_var.get(), times["work_time_minutes"], times["break_time_seconds"],
                    seed.get("notifications_mode", "auto"), seed.get("notifications_seconds_before", []), overwrite_id=exc.existing_id)
            apply_preset(candidate, key)
            committed = self._commit_rhythm_candidate(candidate, preset_options(candidate)[key])
            if not committed:
                self.preset_menu_var.set(PRESET_LABELS["custom"])
            return committed
        except (ValueError, TypeError) as exc:
            self.custom_rhythm_feedback.configure(text=str(exc))
            self.custom_rhythm_feedback.pack(fill="x", pady=(4, 0))
            return False

    def change_preset_from_menu(self, chosen_label: str) -> None:
        preset = self._preset_key(chosen_label)
        if preset == "custom":
            self._open_custom_rhythm(new=True)
            return
        if not self._resolve_settings_navigation():
            self.preset_menu_var.set(preset_options(self.config).get(self.config.get("presets", {}).get("active"), "Własny"))
            return
        candidate = deepcopy(self.config)
        apply_preset(candidate, preset)
        self._commit_rhythm_candidate(candidate, chosen_label)

    def _commit_rhythm_candidate(self, candidate: dict, label: str) -> bool:
        if getattr(self, "_updating", False) or getattr(self, "_read_only_profile", False):
            return False
        candidate = validate_config(candidate)
        previous_work_seconds = int(self.config["work_time_minutes"]) * 60
        try:
            self.config_manager.save(candidate)
        except OSError as exc:
            log_error("Nie udało się zapisać profilu timera", exc)
            self.preset_menu_var.set(preset_options(self.config)[self.config["presets"]["active"]])
            self._set_status_feedback(text="Nie udało się zapisać profilu. Dotychczasowy timer nadal działa; spróbuj ponownie.", error=True)
            return False
        self.config = candidate
        values = {"work_time_var": str(candidate["work_time_minutes"]),
                  "break_time_var": str(candidate["break_time_minutes"]),
                  "settings_preset_var": preset_options(candidate)[candidate["presets"]["active"]],
                  "profile_name_var": (_private_rhythm_profile(candidate, candidate["presets"]["active"]) or {}).get("name", ""),
                  "profile_save_new_var": False,
                  "notif_var": ", ".join(map(str, candidate["notifications_seconds_before"]))}
        for name, value in values.items():
            if hasattr(self, name):
                getattr(self, name).set(value)
                if getattr(self, "_settings_saved_values", None) is not None:
                    self._settings_saved_values[name] = value
        if hasattr(self, "custom_rhythm_frame"):
            self.custom_rhythm_frame.pack_forget()
        self._before_rhythm_edit = self._last_rhythm_label = None
        self._settings_selected_alerts = values["notif_var"]
        self._refresh_status_rhythm_controls()
        self._refresh_profile_delete_button()
        self._apply_changed_work_interval(previous_work_seconds)
        self._reset_notification_tracking(preserve_fired=True)
        self._settings_changed()
        self._set_status_feedback(text=f"Zmieniono rytm: {label}")
        return True
