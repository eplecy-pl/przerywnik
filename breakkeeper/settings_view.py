from __future__ import annotations

import json
import tkinter as tk
from copy import deepcopy
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from . import protected_apps
from . import window_placement as placement
from .accessibility import validate_break_background
from .app_icon import apply_window_icon
from .app_paths import is_portable_mode
from .break_hotkey import HOTKEY_LABEL
from .config import DEFAULT_CONFIG, validate_config
from .content_loader import load_ui_strings, sanitize_language
from .logging_utils import log_error
from .presets import (
    EYE_CARE_DESCRIPTION,
    PRESET_LABELS,
    PRESETS,
    DuplicateProfileName,
    apply_preset,
    delete_user_profile,
    preset_options,
    save_user_profile,
    update_custom_times,
)
from .reminders import ReminderEditor
from .ui_common import (
    PANEL_AFTER_START_LABELS,
    SETTINGS_FIELD_WIDTH,
    SETTINGS_WRAP,
    SYSTEM_RETURN_MODES,
    _private_rhythm_profile,
    _SettingsTabview,
    app_theme_from_label,
    app_theme_label,
    app_theme_mode,
    is_allowed_background_image,
    panel_after_start_from_label,
    panel_after_start_label,
    should_check_updates_automatically,
    should_fetch_remote_content,
    tone_mode_from_label,
    tone_mode_label,
)
from .ui_palette import (
    COLORS,
    SettingsRow,
    SettingsText,
    defer_owned_scrollbar_flush,
    hide_unused_scrollbar,
    display_text,
    enable_keyboard_navigation,
    navigation_focus_allowed,
)


class SettingsView:
    def _build_settings_tab(self) -> None:
        self._finish_view_build("Ustawienia")
    def _initialize_settings_variables(self) -> None:
        """Cheap draft model exists before the first Status action or exit."""
        if getattr(self, "_settings_model_ready", False):
            return
        self._settings_model_ready = True
        self._behavior_preference_hints = {}
        appearance = self.config["appearance"]
        self.work_time_var = ctk.StringVar(value=str(self.config["work_time_minutes"]))
        self.break_time_var = ctk.StringVar(value=str(self.config["break_time_minutes"]))
        self.notif_var = ctk.StringVar(value=", ".join(map(str, self.config["notifications_seconds_before"])))
        self.notif_dur_var = ctk.StringVar(value=str(self.config["notification_duration_seconds"]))
        self.snooze_short_var = ctk.StringVar(value=str(self.config.get("snooze_short_seconds", 30)))
        self.snooze_long_var = ctk.StringVar(value=format(self.config.get("snooze_long_seconds", 300) / 60, ".10g"))
        self.sound_var = ctk.BooleanVar(value=bool(self.config["sound_enabled"]))
        self.app_theme_var = ctk.StringVar(value=app_theme_label(str(appearance.get("app_theme", "light"))))
        self.bg_color_var = ctk.StringVar(value=str(appearance.get("background_color", "#050505")))
        self.bg_image_var = ctk.StringVar(value=str(appearance.get("background_image", "")))
        self.show_timer_var = ctk.BooleanVar(value=bool(appearance.get("show_timer", True)))
        self.show_checklist_var = ctk.BooleanVar(value=bool(appearance.get("show_checklist", True)))
        self.checklist_received_var = ctk.BooleanVar(value=bool(appearance.get("checklist_received", False)))
        self.show_brand_footer_var = ctk.BooleanVar(value=bool(appearance.get("show_brand_footer", True)))
        self.show_space_hint_var = ctk.BooleanVar(value=bool(appearance.get("show_space_hint", True)))
        self.panel_after_start_var = ctk.StringVar(
            value=panel_after_start_label(appearance.get("panel_after_manual_start", "ask"))
        )
        self.panel_close_var = ctk.StringVar(value="Całkowicie zamknij aplikację" if appearance.get("panel_close_action") == "quit" else "Ukryj w zasobniku")
        autorun_cfg = self.config.get("autorun", {})
        self.start_timer_on_launch_var = ctk.BooleanVar(value=bool(autorun_cfg.get("start_timer_on_launch", True)))

        behavior_cfg = self.config.get("behavior", {})
        self.auto_close_break_var = ctk.BooleanVar(value=bool(behavior_cfg.get("auto_close_break_screen", False)))
        break_mode = "Klasyczna przerwa"
        if behavior_cfg.get("full_pass_through_break"):
            break_mode = "Pełny ekran bez blokowania"
        elif behavior_cfg.get("pass_through_break"):
            break_mode = "Dyskretny licznik"
        self.break_mode_var = ctk.StringVar(value=break_mode)
        self.afk_enabled_var = ctk.BooleanVar(value=bool(behavior_cfg.get("afk_enabled", True)))
        self.afk_credit_enabled_var = ctk.BooleanVar(value=bool(behavior_cfg.get("afk_credit_enabled", True)))
        self.afk_threshold_var = ctk.StringVar(value=str(behavior_cfg.get("afk_threshold_minutes", 10)))
        self.system_break_credit_var = ctk.BooleanVar(value=behavior_cfg.get("system_break_credit_enabled", True))
        self.system_return_mode_var = ctk.StringVar(
            value=SYSTEM_RETURN_MODES.get(behavior_cfg.get("system_return_mode"), SYSTEM_RETURN_MODES["adaptive"])
        )
        self.protected_apps_var = ctk.BooleanVar(value=behavior_cfg.get("protected_apps_enabled", True))
        self.protected_apps_draft_var = ctk.StringVar(value=json.dumps({
            "protected_apps_disabled": behavior_cfg.get("protected_apps_disabled", []),
            "protected_apps_custom": behavior_cfg.get("protected_apps_custom", []),
        }))
        self.presentation_mode_var = ctk.BooleanVar(value=bool(behavior_cfg.get("presentation_mode_enabled", True)))
        self.flow_detection_var = ctk.BooleanVar(value=bool(behavior_cfg.get("flow_detection_enabled", True)))
        self.flow_limit_var = ctk.StringVar(value=str(behavior_cfg.get("flow_max_postpone_total_seconds", 90)))
        self.eye_care_enabled_var = ctk.BooleanVar(value=bool(behavior_cfg.get("eye_care_enabled", False)))
        content_cfg = self.config.get("content", {})
        self.educational_materials_var = ctk.BooleanVar(
            value=bool(content_cfg.get("educational_materials_enabled", True))
        )
        self.promotional_materials_var = ctk.BooleanVar(
            value=bool(content_cfg.get("promotional_materials_enabled", True))
        )
        self.remote_content_var = ctk.BooleanVar(value=bool(content_cfg.get("remote_content_enabled", True)))
        self.brand_ad_frequency_var = ctk.StringVar(value=str(self.config.get("brand_ad_frequency", 4)))
        self.update_checks_var = ctk.BooleanVar(
            value=bool(self.config.get("network", {}).get("update_checks_enabled", True))
        )

        self.language_labels = {item["label"]: item["code"] for item in self.language_options}
        self.language_codes = {item["code"]: item["label"] for item in self.language_options}
        selected_language_label = self.language_codes.get(self.content_language, "Polski")
        self.content_language_var = ctk.StringVar(value=selected_language_label)
        self.tone_mode_var = ctk.StringVar(value=tone_mode_label(self.config["content"].get("tone_mode", "balanced")))
        self.points_enabled_var = ctk.BooleanVar(value=bool(self.config.get("gamification", {}).get("points_enabled", True)))
        self.settings_preset_var = ctk.StringVar(value=preset_options(self.config).get(self.config.get("presets", {}).get("active"), "Własny"))
        profile = _private_rhythm_profile(self.config, self.config["presets"]["active"])
        self.profile_name_var = ctk.StringVar(value=profile["name"] if profile else "")
        self.profile_save_new_var = ctk.BooleanVar(value=False)
        self.panel_zoom_var = ctk.StringVar(value=f'{self.config["appearance"].get("panel_zoom", 100)}%')
        self.weekly_goal_var = ctk.StringVar(value=str(self.config["stats"].get("weekly_break_goal", 20)))
        bubble_defaults = {
            "update_bubbles": True,
            "achievement_bubbles": True,
            "weekly_goal_bubbles": True,
            "support_requests": False,
            "weekly_summary_bubbles": False,
            "stalled_timer_bubbles": False,
            "issue_bubbles": True,
        }
        stats_config = self.config.get("stats", {})
        for key, default in bubble_defaults.items():
            setattr(self, key + "_var", ctk.BooleanVar(value=stats_config.get(key, default)))
        self.preview_state_var = ctk.StringVar(value="W trakcie")
        self._settings_saved_values = self._settings_form_values()
        for variable in self._settings_variables().values():
            variable.trace_add("write", self._settings_changed)

    def _settings_shell_steps(self):
        self._remove_checklist_panel_trace()
        yield
        self._behavior_preference_hints = {}
        yield
        tab = self.tabview.tab("Ustawienia")
        yield
        tab.grid_columnconfigure(0, weight=0, minsize=132)
        tab.grid_columnconfigure(1, weight=1)
        yield
        tab.grid_rowconfigure(0, weight=1)
        yield
        self.settings_nav = ctk.CTkScrollableFrame(tab, fg_color="transparent", width=132, corner_radius=0)
        self.settings_nav.grid(row=0, column=0, sticky="nsew", padx=(6, 2), pady=4)
        defer_owned_scrollbar_flush(self.settings_nav)
        hide_unused_scrollbar(self.settings_nav)
        self._settings_nav_targets = {}
        self._settings_nav_panels = {}
        self._settings_nav_buttons = {}
        self._settings_nav_specs = (
            ("Rytm pracy", "Najważniejsze"), ("Powiadomienia", "Najważniejsze"),
            ("Ekran przerwy", "Wygląd"), ("Automatyka", "Zaawansowane"),
            ("Chronione aplikacje", "Zaawansowane"), ("Wygląd", "Wygląd"),
            ("Uruchamianie", "Zaawansowane"), ("Aktualizacje", "Zaawansowane"),
            ("Prywatność", "Zaawansowane"),
        )
        self._settings_nav_panel_tabs = {name: section_tab for name, section_tab in self._settings_nav_specs}
        for index, (section, _) in enumerate(self._settings_nav_specs):
            button = ctk.CTkButton(self.settings_nav, text=section, anchor="w", height=34,
                                   fg_color=COLORS["secondary"],
                                   command=lambda section=section: self.open_settings_section(section))
            button.pack(fill="x", pady=2)
            self._settings_nav_buttons[section] = button
        self.settings_compact_menu = ctk.CTkOptionMenu(
            tab, values=list(self._settings_nav_buttons), command=self.open_settings_section)
        tab.bind("<Configure>", self._fit_settings_navigation, add="+")
        yield
        self.settings_tabs = _SettingsTabview(tab, width=0, height=0, corner_radius=6, command=self._on_settings_tab_selected)
        yield
        self._settings_tab_corner_radius = self.settings_tabs.cget("corner_radius")
        yield
        self.settings_tabs.grid(row=0, column=1, sticky="nsew", padx=(2, 6), pady=0)
        self.settings_tabs._segmented_button.grid_forget()
        yield
        self._settings_sections = {}
        self._settings_section_corners = {}
        for name in self._SETTINGS_PARTS:
            self.settings_tabs.add(name)
        self._wire_tab_intent(self.settings_tabs)
        yield
        footer = ctk.CTkFrame(tab, fg_color="transparent")
        yield
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=(0, 2))
        yield
        self.settings_footer = footer
        yield
        self.settings_controls = ctk.CTkFrame(footer, fg_color="transparent")
        self.settings_controls.pack(fill="x")
        yield
        self.settings_actions = self.settings_controls
        self.save_settings_btn = ctk.CTkButton(self.settings_controls, text="Zapisz zmiany", width=180, command=self.save_settings)
        self.save_settings_btn.pack(anchor="center")
        self._add_tooltip(self.save_settings_btn, "Zapisuje wszystkie zmiany w ustawieniach.")
        yield
        self.settings_dirty_lbl = ctk.CTkLabel(footer, text="", height=18, justify="center", anchor="center", text_color=COLORS["muted"])
        self.settings_feedback_lbl = ctk.CTkLabel(footer, text="", justify="center", anchor="center", wraplength=420)
        self.settings_feedback_lbl.bind("<Configure>", self._fit_settings_feedback, add="+")
        self._settings_changed()
        self._highlight_settings_section("Rytm pracy")
        yield

    def open_settings_section(self, section: str) -> None:
        tab = self._settings_nav_panel_tabs.get(section)
        if not tab:
            return

        def reveal():
            if self.tabview.get() != "Ustawienia":
                self._select_tab_immediately(self.tabview, "Ustawienia")
                self._last_ready_main_tab = "Ustawienia"
            self._select_tab_immediately(self.settings_tabs, tab)
            self._last_ready_settings_tab = tab
            self._highlight_settings_section(section)
            self.settings_compact_menu.set(section)
            self._show_settings_panel(section)

        if self._SETTINGS_PARTS[tab] not in self._prepared_views:
            self._request_prepared_view("Ustawienia", tab, reveal)
            return
        reveal()

    def _show_settings_panel(self, section: str) -> None:
        selected = self._settings_nav_panels[section]
        tab = self._settings_nav_panel_tabs[section]
        canvas = self._settings_sections[tab]._parent_canvas
        canvas.yview_moveto(0)
        for panel in selected.master.pack_slaves():
            if panel is not selected:
                panel.pack_forget()
        if not selected.winfo_manager():
            selected.pack(fill="x")

    def _new_settings_panel(self, parent, section: str):
        panel = self._settings_nav_panels.get(section)
        if panel is not None:
            return panel
        panel = ctk.CTkFrame(parent, fg_color="transparent")
        self._settings_nav_panels[section] = panel
        self._settings_nav_panel_tabs[section] = next(
            (tab for name, tab in self._settings_nav_specs if name == section), None)
        self._settings_heading(panel, section)
        panel.pack(fill="x")
        return panel

    def _highlight_settings_section(self, section: str) -> None:
        for name, button in getattr(self, "_settings_nav_buttons", {}).items():
            selected = name == section
            color = COLORS["action"] if selected else "transparent"
            if button.cget("fg_color") != color:
                button.configure(fg_color=color, text_color=COLORS["action_text"] if selected else COLORS["text"],
                                 hover_color=COLORS["action_hover"] if selected else ("#e5edf2", "#344454"))

    def _fit_settings_navigation(self, event=None):
        tab = self.tabview.tab("Ustawienia")
        width = tab.winfo_width()
        if width <= 1 or not hasattr(self, "settings_tabs"):
            return
        compact = width < self.settings_nav._apply_widget_scaling(520)
        if compact == getattr(self, "_nav_compact", None):
            return
        self._nav_compact = compact
        tab.grid_columnconfigure(0, minsize=0 if compact else 132)
        tab.grid_rowconfigure(0, weight=0 if compact else 1)
        tab.grid_rowconfigure(1, weight=1 if compact else 0)
        if compact:
            self.settings_nav.grid_forget()
            self.settings_compact_menu.grid(row=0, column=1, sticky="ew", padx=8)
        else:
            self.settings_compact_menu.grid_forget()
            self.settings_nav.grid(row=0, column=0, sticky="nsew", padx=(6, 2), pady=4)
        self.settings_tabs.grid(row=int(compact), column=1, sticky="nsew", padx=2 if compact else 6)
        if hasattr(self, "settings_footer"):
            self.settings_footer.grid(row=2, column=0, columnspan=2, sticky="ew", padx=4, pady=(0, 2))

    def _settings_heading(self, frame, section: str, title: str | None = None):
        label = SettingsText(frame, text=title or section, font=("Segoe UI", 17, "bold"))
        label.pack(anchor="w", pady=(16, 8))
        self._settings_nav_targets[section] = label
        return label

    def _create_settings_section(self, name: str) -> ctk.CTkScrollableFrame:
        frame = ctk.CTkScrollableFrame(self.settings_tabs.tab(name), fg_color=COLORS["surface"])
        defer_owned_scrollbar_flush(frame)
        hide_unused_scrollbar(frame)
        compact = self._settings_compact_layout
        self._settings_sections[name] = frame
        self._settings_section_corners[name] = frame.cget("corner_radius")
        if compact:
            frame.configure(corner_radius=0)
        frame.pack(fill="both", expand=True, padx=2 if compact else 6, pady=2 if compact else 4)
        return frame

    def _settings_basic_steps(self):
        scroll = self._create_settings_section("Najważniejsze")
        yield
        frame = self._new_settings_panel(scroll, "Rytm pracy")
        self.settings_preset_menu = ctk.CTkOptionMenu(frame, values=list(preset_options(self.config).values()), variable=self.settings_preset_var, command=self._edit_settings_preset, width=SETTINGS_FIELD_WIDTH)
        self.settings_preset_menu.pack(anchor="w", pady=8)
        self.settings_profile_policy_lbl = self._section_hint(frame, "")
        editor = self._profile_editor = ctk.CTkFrame(frame, fg_color="transparent")
        self._entry(editor, "Nazwa", self.profile_name_var, "Do 40 znaków. Możesz mieć pięć własnych rytmów.", width=150)
        self._entry(editor, "Praca", self.work_time_var, "Czas do przerwy.", unit="min")
        self._entry(editor, "Przerwa", self.break_time_var, "Czas odpoczynku.", unit="min")
        actions = ctk.CTkFrame(editor, fg_color="transparent")
        actions.pack(fill="x", pady=8)
        ctk.CTkButton(actions, text="Zapisz rytm", width=104, command=self._save_settings_rhythm).pack(side="left")
        ctk.CTkButton(actions, text="Anuluj", width=74, fg_color=COLORS["secondary"],
                      command=self._cancel_settings_rhythm).pack(side="left", padx=6)
        self.profile_copy_btn = ctk.CTkButton(actions, text="Zapisz kopię", width=100, fg_color=COLORS["secondary"],
                                              command=lambda: self._save_settings_rhythm(as_new=True))
        self.delete_profile_btn = ctk.CTkButton(editor, text="Usuń ten rytm…", width=120, fg_color="transparent",
                                                text_color=COLORS["error"], hover_color=COLORS["background"],
                                                command=self._delete_settings_profile)
        self._refresh_profile_delete_button()
        yield
        frame = self._new_settings_panel(scroll, "Powiadomienia")
        yield
        ReminderEditor(frame, self.notif_var, self.work_time_var).pack(fill="x", pady=(0, 10))
        self._entry(frame, "Czas wyświetlania przypomnienia", self.notif_dur_var, "Jak długo wyświetlać mały komunikat.", unit="s")
        self._switch(frame, "Dźwięk przypomnień", self.sound_var, "Dźwięk towarzyszy włączonym przypomnieniom.")
        self._switch(frame, "Dymek o osiągnięciu", self.achievement_bubbles_var, "Kliknij dymek, aby zobaczyć odznakę.")
        self._switch(frame, "Dymek po osiągnięciu celu tygodnia", self.weekly_goal_bubbles_var,
                     "Pokaż raz po osiągnięciu tygodniowego celu.")
        self._switch(frame, "Dymek z podsumowaniem tygodnia", self.weekly_summary_bubbles_var,
                     "Pokaż krótkie podsumowanie na początku tygodnia.")
        self._switch(frame, "Przypomnienie o wstrzymanym timerze", self.stalled_timer_bubbles_var,
                     "Pokaż po dłuższej aktywnej pracy, jeśli timer pozostał wstrzymany.")
        self._switch(frame, "Informacja o problemie z działaniem", self.issue_bubbles_var,
                     "Pokazuj tylko wtedy, gdy możesz coś zrobić.")
        self._switch(frame, "Prośby o gwiazdkę i udostępnienie", self.support_requests_var,
                     "Pokazuj okazjonalnie, po osiągnięciu ważnego wyniku.")
        self._entry(frame, "Cel przerw w tygodniu", self.weekly_goal_var,
                    "Cel służy wyłącznie statystykom. Nie zmienia działania timera.", unit="przerw", width=100)
        yield
        frame = self._settings_nav_panels["Rytm pracy"]
        SettingsText(frame, text="Odroczenia przerwy", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(20, 8))
        self._entry(frame, "Krótkie odroczenie", self.snooze_short_var, "Pierwszy przycisk odroczenia podczas przerwy. Wspólne dla wszystkich rytmów.", unit="s")
        self._entry(frame, "Długie odroczenie", self.snooze_long_var, "Drugi przycisk oraz Esc podczas trwającej przerwy. W minutach, np. 5 lub 1,5. Po ukończeniu przerwy Esc wraca do pracy.", unit="min")
        ctk.CTkButton(frame, text="Przywróć domyślne czasy", height=38, width=220, fg_color=COLORS["secondary"], command=self.reset_time_settings).pack(anchor="w", pady=(8, 4))
        yield
        SettingsText(frame, text="Po ręcznym uruchomieniu timera").pack(anchor="w", pady=(12, 4))
        menu = ctk.CTkOptionMenu(frame, values=list(PANEL_AFTER_START_LABELS.values()), variable=self.panel_after_start_var, width=SETTINGS_FIELD_WIDTH)
        menu.pack(anchor="w", pady=(0, 10))
        self._add_tooltip(menu, "Działanie panelu po kliknięciu Rozpocznij pracę. Działanie przycisku X zmienisz w sekcji Uruchamianie.")
        self._bind_settings_wrapping()
        self._refresh_behavior_preference_hints()
        self._show_settings_panel("Rytm pracy")
        yield

    def _settings_appearance_steps(self):
        scroll = self._create_settings_section("Wygląd")
        frame = self._new_settings_panel(scroll, "Wygląd")
        yield

        theme_menu = ctk.CTkOptionMenu(frame, values=["Jasny", "Ciemny", "Systemowy"], variable=self.app_theme_var)
        yield
        theme_menu.configure(width=SETTINGS_FIELD_WIDTH)
        yield
        theme_menu.pack(anchor="w", pady=(0, 14))
        yield
        self._add_tooltip(theme_menu, "Zmienia wygląd głównego panelu. Ekran przerwy ma osobne ustawienia tła.")
        SettingsText(frame, text="Rozmiar tekstu i elementów panelu").pack(anchor="w", pady=(8, 4))
        zoom = ctk.CTkOptionMenu(frame, values=["100%", "110%", "120%", "130%"],
                                 variable=self.panel_zoom_var, width=140)
        zoom.pack(anchor="w", pady=(0, 8))
        self._add_tooltip(zoom, "Powiększenie obejmie cały panel po zapisaniu zmian.")
        yield
        ctk.CTkButton(frame, text="Przywróć ustawienia aplikacji", height=38, width=240, fg_color=COLORS["secondary"], command=self.reset_app_settings).pack(anchor="w", pady=(6, 4))
        yield
        SettingsText(frame, text="Język aplikacji", font=("Segoe UI", 15, "bold")).pack(anchor="w", pady=(14, 4))
        language_menu = ctk.CTkOptionMenu(frame, values=list(self.language_labels.keys()) or ["Polski"], variable=self.content_language_var, width=SETTINGS_FIELD_WIDTH)
        language_menu.pack(anchor="w", pady=(0, 8))
        self._add_tooltip(language_menu, "Język dostępnych treści aplikacji; nie wybiera tonu tekstów przerwy.")
        self._switch(frame, "Pokazuj punkty i poziomy rytmu", self.points_enabled_var, "Ukrycie punktów nie usuwa statystyk i osiągnięć.")
        yield

        frame = self._new_settings_panel(scroll, "Ekran przerwy")
        yield
        self._switch(frame, "Automatycznie wracaj do pracy po przerwie", self.auto_close_break_var,
                     "Domyślnie wyłączone: po ukończeniu przerwy kliknij „Wracam do pracy” lub naciśnij Enter albo Esc.")
        self._behavior_preference_hint(frame, "auto_close_break_screen", self.auto_close_break_var,
            "Po wyłączeniu wybierz „Wracam do pracy”, Enter lub Esc.")
        mode_menu = ctk.CTkOptionMenu(frame, variable=self.break_mode_var, values=["Klasyczna przerwa", "Dyskretny licznik", "Pełny ekran bez blokowania"], width=SETTINGS_FIELD_WIDTH)
        mode_menu.pack(anchor="w", pady=(0, 8))
        self._add_tooltip(mode_menu, f"Oba tryby bez blokowania kończą się automatycznie. {HOTKEY_LABEL} odracza przerwę na pełnym ekranie.")
        self.mode_explanation = self._section_hint(frame, "")
        self._describe_break_mode()
        ctk.CTkLabel(frame, text="Wygląd przerwy", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(14, 6))
        yield

        yield

        color_actions = ctk.CTkFrame(frame, fg_color="transparent")
        color_actions.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(color_actions, text="Kolor tła (HEX)", anchor="w").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        color_entry = ctk.CTkEntry(color_actions, textvariable=self.bg_color_var, width=110)
        color_entry.grid(row=1, column=0, sticky="w", padx=(0, 8))
        self._attach_entry_undo(color_entry)
        self._attach_entry_context_menu(color_entry)
        self._add_tooltip(color_entry, "Kolor tła w formacie HEX, np. #050505.")
        self.background_color_sample = ctk.CTkLabel(color_actions, text="", width=38, height=30, corner_radius=4)
        self.background_color_sample.grid(row=1, column=1, padx=(0, 8))
        ctk.CTkButton(color_actions, text="Wybierz kolor…", width=145, height=32,
                      fg_color=COLORS["secondary"], command=self.choose_break_color).grid(row=1, column=2, sticky="w")
        self._bind_background_color_sample()
        yield
        self._entry(frame, "Obraz tła", self.bg_image_var, "Opcjonalnie plik PNG/JPG/WebP/BMP. Proste tło zwykle działa lepiej.", full_width=True)
        yield
        image_buttons = ctk.CTkFrame(frame, fg_color="transparent")
        yield
        image_buttons.pack(anchor="w", pady=(0, 8))
        yield
        ctk.CTkButton(image_buttons, text="Wybierz obraz...", height=36, width=160, fg_color=COLORS["secondary"], command=self.choose_break_background).pack(side="left", padx=(0, 8))
        yield
        ctk.CTkButton(image_buttons, text="Usuń obraz", height=36, width=130, fg_color=COLORS["secondary"], command=self.clear_break_background).pack(side="left")
        yield
        self.background_hint_lbl = ctk.CTkLabel(
            frame,
            text="Rekomendacja: proste tło działa lepiej. Przerwa ma odciągnąć od ekranu, nie robić z niego pocztówkę.",
            font=("Segoe UI", 12),
            text_color=COLORS["muted"],
            wraplength=420,
            justify="left",
        )
        yield
        self.background_hint_lbl.pack(fill="x", pady=(0, 12))
        yield
        self._switch(frame, "Pokaż timer", self.show_timer_var, "Timer pomaga wrócić po przerwie, ale możesz go ukryć, jeśli za bardzo kusi do patrzenia w ekran.")
        yield
        self._switch(frame, "Pokaż moduł checklisty", self.show_checklist_var, "Ukrywa checklistę, gdy nie chcesz jej widzieć na ekranie przerwy.")
        yield
        self._switch(frame, "Pokaż podpis i logo marki", self.show_brand_footer_var, "Podpis marki zostaje spokojny i mały. Rdzeniowe materiały eplecy nadal są częścią aplikacji.")
        yield
        self._switch(frame, "Pokaż podpowiedź o spacji", self.show_space_hint_var, "Spacja zmienia tekst. Po ukończeniu przerwy wracasz przyciskiem, Enter lub Esc.")
        yield

        ctk.CTkButton(frame, text="Przywróć wygląd przerwy", height=38, width=220, fg_color=COLORS["secondary"], command=self.reset_break_appearance).pack(anchor="w", pady=(0, 8))
        yield
        self.preview_hint_lbl = ctk.CTkLabel(
            frame,
            text="Test służy do sprawdzenia wyglądu. Nie zapisuje statystyk i nie zaczyna normalnej sesji pracy.",
            font=("Segoe UI", 12),
            text_color=COLORS["muted"],
            wraplength=420,
            justify="left",
        )
        yield
        self.preview_hint_lbl.pack(fill="x", pady=(0, 10))
        yield

        preview_options = ctk.CTkFrame(frame, fg_color="transparent")
        self.settings_preview_options = preview_options
        preview_options.pack(fill="x", pady=(0, 8))
        self.preview_state_caption = ctk.CTkLabel(preview_options, text="Stan podglądu:")
        self.preview_state_caption.pack(anchor="w", pady=(0, 4))
        self.preview_state_menu = ctk.CTkOptionMenu(
            preview_options, values=["W trakcie", "Po ukończeniu"], variable=self.preview_state_var, width=SETTINGS_FIELD_WIDTH)
        self.preview_state_menu.pack(anchor="w")
        self._describe_break_mode()
        self._add_tooltip(self.preview_state_menu, "Wybierz ekran podczas odliczania albo po ukończeniu przerwy.")
        yield
        self.preview_btn = ctk.CTkButton(frame, text="Podgląd przerwy", fg_color=COLORS["secondary"], command=self.trigger_test_break)
        self.preview_btn.pack(anchor="w", pady=(0, 12))
        self._add_tooltip(self.preview_btn, "Pokazuje bieżący wygląd bez zapisu zmian i statystyk. Podgląd trwa 10 sekund. W trybie klasycznym Esc go zamyka.")
        yield

        self._bind_settings_wrapping()
        self._refresh_behavior_preference_hints()
        self._show_settings_panel("Wygląd")
        yield

    def _settings_advanced_steps(self):
        scroll = self._create_settings_section("Zaawansowane")
        yield
        frame = scroll
        advanced_frame = scroll
        headings = {}

        def heading(name):
            section = {"Aktualizacje": "Aktualizacje", "Bezczynność (AFK)": "Automatyka",
                       "Chronione aplikacje": "Chronione aplikacje",
                       "Programy pełnoekranowe": "Chronione aplikacje",
                       "Skupienie": "Automatyka", "Ochrona wzroku": "Automatyka",
                       "Uruchamianie z Windows": "Uruchamianie", "Materiały eplecy": "Prywatność",
                       "O aplikacji": "Prywatność"}.get(name, "Prywatność")
            existing = section in self._settings_nav_panels
            panel = self._new_settings_panel(scroll, section)
            if existing:
                SettingsText(panel, text=name, font=("Segoe UI", 15, "bold")).pack(anchor="w", pady=(16, 6))
            nonlocal frame, advanced_frame
            frame = advanced_frame = panel
            label = self._settings_nav_targets[section]
            headings[name] = label
            return panel
        frame = heading("Aktualizacje")
        self._switch(frame, "Dymek o aktualizacji", self.update_bubbles_var, "Raz dziennie, gdy jest dostępna nowa wersja.")
        yield
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            status = (
                "Aktualizacje dostarcza Microsoft Store."
                if self._package_update_status == "packaged" else
                "Nie można ustalić sposobu instalacji. Sprawdzanie aktualizacji w aplikacji jest niedostępne."
            )
            self._section_hint(frame, f"Zainstalowana wersja: {self.brand.app_version}. {status}")
            if self._package_update_status == "packaged":
                self._switch(frame, "Sprawdzaj aktualizacje w Microsoft Store", self.update_checks_var)
                self.store_status_lbl = self._section_hint(frame, getattr(self, "_store_status", ""))
                ctk.CTkButton(frame, text="Otwórz Microsoft Store", fg_color=COLORS["secondary"],
                              command=self._open_store).pack(anchor="w", pady=(0, 12))
            yield
        else:

            self._switch(
                frame,
                "Automatycznie sprawdzaj nowe wersje",
                self.update_checks_var,
                "Po włączeniu Przerywnik okresowo pyta eplecy.pl tylko o numer dostępnej wersji. Ręczne sprawdzanie działa zawsze.",
            )
            yield
            self.update_settings_status_lbl = ctk.CTkLabel(
                frame,
                text=f"Zainstalowana wersja: {self.brand.app_version}.",
                font=("Segoe UI", 12),
                text_color=COLORS["muted"],
                wraplength=420,
                justify="left",
            )
            yield
            self.update_settings_status_lbl.pack(fill="x", pady=(0, 8))
            yield
            update_actions = ctk.CTkFrame(frame, fg_color="transparent")
            yield
            update_actions.pack(fill="x", pady=(0, 10))
            yield
            update_actions.grid_columnconfigure((0, 1), weight=1, uniform="update")
            yield
            self.check_update_btn = ctk.CTkButton(
                update_actions,
                text="Sprawdź aktualizację\nteraz",
                height=44,
                fg_color=COLORS["secondary"],
                command=self.check_updates_now,
            )
            yield
            self.check_update_btn.grid(row=0, column=0, padx=(0, 4))
            yield
            self._add_tooltip(self.check_update_btn, "Ręcznie sprawdza, czy na eplecy.pl jest nowsza wersja aplikacji.")
            yield
            self.install_update_btn = ctk.CTkButton(
                update_actions, text="Aktualizuj", height=44, state="disabled",
                command=self._open_pending_update,
            )
            yield
            self.install_update_btn.grid(row=0, column=1, padx=(4, 0))
            yield
            update_actions.bind("<Configure>", self._fit_update_action_buttons, add="+")
            yield
            self._add_tooltip(self.install_update_btn, "Pokazuje szczegóły sprawdzonej nowszej wersji i pozwala rozpocząć aktualizację.")
            yield
            self._refresh_update_controls()
            yield

            self.portable_download_btn = ctk.CTkButton(
                frame, text="Sprawdź wersję przenośną - ZIP, bez instalacji",
                height=38, fg_color=COLORS["secondary"], command=self.open_portable_download,
            )
            yield
            self.portable_download_btn.pack(anchor="w", pady=(0, 8))
            yield
            self.portable_status_lbl = ctk.CTkLabel(
                frame, text="Wersja ZIP przechowuje ustawienia i dane we własnym folderze.",
                wraplength=SETTINGS_WRAP, justify="left", anchor="w",
            )
            yield
            self.portable_status_lbl.pack(fill="x", pady=(0, 12))
            yield
        frame = heading("Bezczynność (AFK)")
        yield

        
        afk_sw = ctk.CTkSwitch(frame, text="Wstrzymuj licznik przy bezczynności", variable=self.afk_enabled_var)
        yield
        afk_sw.pack(anchor="w", pady=6)
        yield
        self._add_tooltip(afk_sw, "Opis pod przełącznikiem pokazuje działanie wybranego rytmu i zachowany wybór.")
        yield
        self._behavior_preference_hint(frame, "afk_enabled", self.afk_enabled_var,
            "Zatrzymuje timer pracy, gdy odchodzisz od komputera na zdefiniowany czas.")
        yield
        
        self._entry(frame, "Po ilu minutach bezczynności wstrzymać timer", self.afk_threshold_var, "Czas bezczynności w minutach (np. 10).", unit="min")
        yield
        
        afk_cr_sw = ctk.CTkSwitch(frame, text="Zaliczaj bezczynność jako przerwę (AFK)", variable=self.afk_credit_enabled_var)
        yield
        afk_cr_sw.pack(anchor="w", pady=12)
        yield
        self._add_tooltip(afk_cr_sw, "Opis pod przełącznikiem pokazuje działanie wybranego rytmu i zachowany wybór.")
        yield
        self._behavior_preference_hint(frame, "afk_credit_enabled", self.afk_credit_enabled_var,
            "Jeśli wrócisz po czasie nieobecności dłuższym niż czas przerwy, zaliczymy ją i zresetujemy timer.")
        yield

        ctk.CTkSwitch(frame, text="Licz blokadę ekranu i uśpienie jako przerwę",
                      variable=self.system_break_credit_var).pack(anchor="w", pady=6)
        yield
        self._section_hint(frame, "Blokada może też dokończyć trwającą przerwę.")
        yield
        ctk.CTkLabel(frame, text="Licznik pracy po odblokowaniu lub wznowieniu",
                     wraplength=SETTINGS_WRAP).pack(anchor="w", pady=(8, 2))
        yield
        ctk.CTkOptionMenu(frame, values=list(SYSTEM_RETURN_MODES.values()),
                          variable=self.system_return_mode_var, width=260).pack(anchor="w", pady=4)
        yield
        self._section_hint(frame, "Tryb dopasowany wznawia licznik po krótkiej blokadzie, a po pełnej przerwie zaczyna nowy blok.")
        yield

        frame = heading("Programy pełnoekranowe")
        yield
        
        pres_sw = ctk.CTkSwitch(frame, text="Włącz tryb prezentacji", variable=self.presentation_mode_var)
        yield
        pres_sw.pack(anchor="w", pady=6)
        yield
        self._add_tooltip(pres_sw, "Opis pod przełącznikiem pokazuje działanie wybranego rytmu i zachowany wybór.")
        yield
        self._behavior_preference_hint(frame, "presentation_mode_enabled", self.presentation_mode_var,
            "Przerwa zostanie odłożona na 30-sekundowe ostrzeżenie po wyjściu z aplikacji pełnoekranowej.")
        yield

        ctk.CTkSwitch(frame, text="Chroń wybrane aplikacje przed ekranem przerwy",
                      variable=self.protected_apps_var).pack(anchor="w", pady=6)
        yield
        ctk.CTkButton(frame, text="Wybierz chronione aplikacje", command=self._edit_protected_apps,
                      fg_color=COLORS["secondary"]).pack(anchor="w", pady=4)
        yield
        self._section_hint(frame, "Ochrona działa, gdy wybrana aplikacja jest na pierwszym planie.")
        yield

        frame = heading("Skupienie")
        yield
        
        flow_sw = ctk.CTkSwitch(frame, text="Wykrywanie stanu skupienia (Flow)", variable=self.flow_detection_var)
        yield
        flow_sw.pack(anchor="w", pady=6)
        yield
        self._add_tooltip(flow_sw, "Opis pod przełącznikiem pokazuje działanie wybranego rytmu i zachowany wybór.")
        yield
        self._behavior_preference_hint(frame, "flow_detection_enabled", self.flow_detection_var,
            "Odracza przerwę przy powtarzającej się aktywności tuż przed jej terminem. Łączny czas odroczeń w bloku ogranicza limit poniżej.")
        yield

        self._entry(frame, "Łączny limit odroczeń Flow", self.flow_limit_var,
                    "Wspólny dla wszystkich profili, od 5 do 86400 sekund; domyślnie 90 s. Dotyczy tylko Flow. Zmniejszenie limitu nie odbiera już przyznanego czasu. Nowy pełny blok odnawia limit; pauza, zmiana profilu i odroczenie ręczne go nie odnawiają.", unit="s")
        yield

        frame = heading("Ochrona wzroku")
        yield
        self._section_hint(frame, EYE_CARE_DESCRIPTION)
        yield
        eye_sw = ctk.CTkSwitch(frame, text="Powiadomienia o ochronie wzroku", variable=self.eye_care_enabled_var)
        yield
        eye_sw.pack(anchor="w", pady=6)
        yield
        self._add_tooltip(eye_sw, "Co 20 minut aktywnej pracy pokaże mały baner na górze ekranu informujący, żeby spojrzeć w dal na 20 sekund.")
        yield

        frame = heading("Uruchamianie z Windows")
        yield

        self.autorun_status_lbl = ctk.CTkLabel(
            frame,
            text="",
            font=("Segoe UI", 12),
            text_color=COLORS["muted"],
            wraplength=420,
            justify="left",
        )
        yield
        self.autorun_status_lbl.pack(fill="x", pady=(0, 8))
        yield
        autorun_buttons = ctk.CTkFrame(frame, fg_color="transparent")
        yield
        autorun_buttons.pack(fill="x", pady=(0, 10))
        yield
        self.autorun_enable_btn = ctk.CTkButton(
            autorun_buttons,
            text="Dodaj do autostartu",
            height=38,
            width=180,
            fg_color=COLORS["secondary"],
            command=self.enable_autorun,
        )
        yield
        self.autorun_enable_btn.grid(row=0, column=0, sticky="w", padx=(0, 8))
        yield
        self._add_tooltip(self.autorun_enable_btn, "Dodaje aplikację do autostartu Windows albo naprawia wpis po przeniesieniu folderu.")
        yield
        self.autorun_disable_btn = ctk.CTkButton(
            autorun_buttons,
            text="Usuń z autostartu",
            height=38,
            width=160,
            fg_color=COLORS["secondary"],
            command=self.disable_autorun,
        )
        yield
        self.autorun_disable_btn.grid(row=0, column=1, sticky="w")
        def fit_autorun_actions(event):
            if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
                return
            narrow = event.width < autorun_buttons._apply_widget_scaling(360)
            self.autorun_disable_btn.grid_configure(row=1 if narrow else 0, column=0 if narrow else 1,
                                                    pady=(6, 0) if narrow else 0)
        autorun_buttons.bind("<Configure>", fit_autorun_actions, add="+")
        yield
        self._add_tooltip(self.autorun_disable_btn, "Usuwa tylko automatyczne uruchamianie. Sama aplikacja i statystyki zostają.")
        yield
        self._refresh_autorun_status()
        yield

        is_portable = is_portable_mode()
        yield
        if is_portable:
            self._section_hint(
                frame,
                "UWAGA: Działasz w trybie portable. Przeniesienie folderu aplikacji w inne miejsce uszkodzi autostart Windows."
            )
        yield

        self._switch(
            frame,
            "Po uruchomieniu komputera od razu pilnuj przerw",
            self.start_timer_on_launch_var,
            "Jeśli zaznaczone, aplikacja zacznie odliczanie czasu do przerwy automatycznie po starcie Windows."
        )
        yield

        self._section_hint(frame, "Działanie przycisku zamknięcia (X)")
        close_menu = ctk.CTkOptionMenu(frame, values=["Ukryj w zasobniku", "Całkowicie zamknij aplikację"],
                                     variable=self.panel_close_var, width=260)
        close_menu.pack(anchor="w", pady=(0, 12))
        self._add_tooltip(close_menu, "Wybierz, czy X ukrywa panel i zostawia odliczanie w tle, czy zamyka całą aplikację.")
        yield
        frame = heading("Materiały eplecy")
        yield
        ctk.CTkLabel(advanced_frame, text=self._text("checklist_panel_title"),
                     font=("Segoe UI", 16, "bold")).pack(anchor="w", pady=(4, 4))
        yield
        self._section_hint(advanced_frame, self._text("checklist_panel_description"))
        yield
        self.checklist_delivery_lbl = ctk.CTkLabel(
            advanced_frame, text="" if self.checklist_received_var.get() else self._text("checklist_panel_delivery"),
            font=("Segoe UI", 12), text_color=COLORS["muted"], wraplength=SETTINGS_WRAP,
            justify="left", anchor="w")
        yield
        self.checklist_delivery_lbl.pack(anchor="w", pady=(0, 8))
        yield
        self.checklist_panel_btn = ctk.CTkButton(
            advanced_frame, text=self._text("checklist_panel_received_action" if self.checklist_received_var.get()
                                            else "checklist_panel_action"),
            command=self._open_checklist_from_settings)
        yield
        self.checklist_panel_btn.pack(anchor="w", pady=(4, 8))
        yield
        self._switch(advanced_frame, "Mam już checklistę", self.checklist_received_var,
                     "Wyłącza automatyczne zaproszenia do checklisty. Przycisk powyżej pozostaje dostępny.")
        yield
        variable, button, delivery = self.checklist_received_var, self.checklist_panel_btn, self.checklist_delivery_lbl
        yield
        def refresh_checklist(*_args, variable=variable, button=button, delivery=delivery):
            if button.winfo_exists():
                received = variable.get()
                button.configure(text=self._text("checklist_panel_received_action" if received else "checklist_panel_action"))
                delivery.configure(text="" if received else self._text("checklist_panel_delivery"))
        yield
        trace = variable.trace_add("write", refresh_checklist)
        yield
        self._checklist_received_trace = (variable, trace)
        yield
        def remove_checklist_trace(event, variable=variable, button=button, trace=trace):
            if event.widget is button and getattr(self, "_checklist_received_trace", None) == (variable, trace):
                self._remove_checklist_panel_trace()
        yield
        tk.Misc.bind(button, "<Destroy>", remove_checklist_trace, add="+")
        yield

        yield
        self._switch(
            advanced_frame,
            "Pokazuj spokojne materiały edukacyjne",
            self.educational_materials_var,
            "Dotyczy krótkich materiałów o rytmie pracy i ustawieniu biurka.",
        )
        yield
        self._switch(
            advanced_frame,
            "Pokazuj materiały promocyjne",
            self.promotional_materials_var,
            "Dotyczy materiałów o produktach. Możesz je wyłączyć w każdej chwili.",
        )
        yield
        self._switch(
            advanced_frame,
            "Pobieraj dodatkowe cytaty i materiały z eplecy.pl",
            self.remote_content_var,
            "Gdy wyłączone, Przerywnik używa lokalnych treści i nie pobiera zdalnego feedu ani profilu marki.",
        )
        yield
        self._entry(
            advanced_frame,
            "Pokazuj materiały co ile przerw",
            self.brand_ad_frequency_var,
            "Jedna wartość steruje wszystkimi materiałami eplecy. Wpisz 0, żeby ich nie pokazywać.",
        )
        yield

        frame = heading("O aplikacji")
        yield from self._privacy_settings_steps(frame)

        self.update_result_lbl = ctk.CTkLabel(frame, text="", wraplength=SETTINGS_WRAP, justify="left", anchor="w")
        yield
        self.update_result_lbl.pack(fill="x", pady=(0, 8))
        yield
        self._refresh_update_result()
        yield
        ctk.CTkButton(frame, text="Otwórz lokalny dziennik", fg_color=COLORS["secondary"], command=self.open_local_log).pack(anchor="w", pady=(0, 12))
        yield
        self._section_hint(frame, "Dziennik pozostaje na tym komputerze.")
        yield

        self._section_hint(frame, self._about_details())
        ctk.CTkButton(frame, text="Otwórz stronę aplikacji", height=36,
                      fg_color=COLORS["secondary"],
                      command=lambda: self._open_tracked_link(self.brand.project_url, "settings_project")).pack(anchor="w", pady=(0, 8))
        yield

        self._bind_settings_wrapping()
        self._refresh_behavior_preference_hints()
        self._show_settings_panel("Aktualizacje")
        yield

    def _bind_settings_wrapping(self) -> None:
        for name in ("background_hint_lbl", "preview_hint_lbl", "autorun_status_lbl",
                     "update_settings_status_lbl", "portable_status_lbl", "update_result_lbl", "telemetry_status_lbl"):
            label = getattr(self, name, None)
            if label is not None and not getattr(label, "_wrapping_bound", False):
                label.bind("<Configure>", lambda _event, label=label: self._wrap_label_text(label), add="+")
                label._wrapping_bound = True
            if label is not None:
                # Lazy view construction may have painted this label before
                # its Configure listener was attached. Fit that first frame too.
                self._wrap_label_text(label)

    def _edit_protected_apps(self) -> None:
        data = json.loads(self.protected_apps_draft_var.get())
        disabled = set(data["protected_apps_disabled"])
        custom = data["protected_apps_custom"]
        dialogs = protected_apps.open_windows()
        dialog = ctk.CTkToplevel(self.root)
        dialog.title("Chronione aplikacje")
        dialog.geometry("620x540")
        dialog.transient(self.root)
        dialog._center_grab_requested = True
        apply_window_icon(dialog)
        rows = ctk.CTkScrollableFrame(dialog, label_text="Aplikacje chronione na pierwszym planie")
        hide_unused_scrollbar(rows)
        rows.pack(fill="both", expand=True, padx=14, pady=10)
        footer = ctk.CTkFrame(dialog, fg_color="transparent")
        footer.pack(fill="x", padx=14, pady=(0, 10))
        feedback = ctk.CTkLabel(footer, text="", wraplength=480)
        feedback.pack(fill="x")
        window_row = ctk.CTkFrame(footer, fg_color="transparent")
        window_row.pack(fill="x", pady=(6, 0))
        exe_row = ctk.CTkFrame(footer, fg_color="transparent")
        exe_row.pack(fill="x", pady=(4, 0))
        process_row = ctk.CTkFrame(footer, fg_color="transparent")
        process_row.pack(fill="x", pady=(4, 0))

        def show_context_menu(event, items) -> str:
            menu = tk.Menu(dialog, tearoff=0)
            for label, command in items:
                menu.add_command(label=label, command=command)
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"

        def entry_key(entry: dict):
            return protected_apps.custom_entry_key(entry)

        def toggle_entry(entry: dict) -> None:
            if entry.get("enabled", True) is False:
                entry.pop("enabled", None)
            else:
                entry["enabled"] = False
            render()

        def remove_entry(entry: dict) -> None:
            if entry in custom:
                custom.remove(entry)
            render()

        def render() -> None:
            for widget in rows.winfo_children():
                widget.destroy()
            for app in protected_apps.CATALOG:
                var = ctk.BooleanVar(value=app.id not in disabled)
                def toggle(app_id=app.id, selected=var) -> None:
                    if selected.get():
                        disabled.discard(app_id)
                    else:
                        disabled.add(app_id)
                check = ctk.CTkCheckBox(rows, text=app.name, variable=var, command=toggle)
                check.pack(anchor="w", pady=4)
                def toggle_catalog(app_id=app.id, selected=var):
                    selected.set(app_id in disabled)
                    toggle(app_id, selected)
                    render()
                check.bind("<Button-3>", lambda event, app_id=app.id, selected=var:
                           show_context_menu(event, [("Włącz" if app_id in disabled else "Wyłącz",
                                                      lambda: toggle_catalog(app_id, selected))]))
            for entry in custom:
                row = ctk.CTkFrame(rows, fg_color="transparent")
                row.pack(fill="x", pady=3)
                label = (entry.get("package_family") or entry.get("exe_name")
                         or Path(entry.get("exe_path", "")).name)
                active = entry.get("enabled", True) is not False
                title = label if active else f"{label} (wyłączona)"
                name = ctk.CTkLabel(row, text=title, anchor="w", wraplength=340)
                name.pack(side="left", fill="x", expand=True)
                toggle_button = ctk.CTkButton(row, text="Wyłącz" if active else "Włącz", width=78,
                                              command=lambda item=entry: toggle_entry(item))
                toggle_button.pack(side="right", padx=(6, 0))
                remove_button = ctk.CTkButton(row, text="Usuń", width=65,
                                              command=lambda item=entry: remove_entry(item))
                remove_button.pack(side="right")
                actions = [("Wyłącz" if active else "Włącz", lambda item=entry: toggle_entry(item)),
                           ("Usuń", lambda item=entry: remove_entry(item))]
                for widget in (row, name, toggle_button, remove_button):
                    widget.bind("<Button-3>", lambda event, actions=actions:
                                show_context_menu(event, actions))

        def add(entry: dict) -> None:
            key = entry_key(entry)
            if key is None:
                feedback.configure(text="Podaj poprawną nazwę pliku .exe, np. Teams.exe.")
                return
            existing = next((item for item in custom if entry_key(item) == key), None)
            if existing is not None:
                if existing.get("enabled", True) is False:
                    existing.pop("enabled", None)
                    feedback.configure(text="Ta aplikacja jest już na liście; została ponownie włączona.")
                else:
                    feedback.configure(text="Ta aplikacja jest już na liście.")
                render()
                return
            custom.append(entry)
            render()
            feedback.configure(text="")

        def pick_file() -> None:
            filename = filedialog.askopenfilename(parent=dialog, filetypes=[("Aplikacje Windows", "*.exe")])
            if filename:
                add({"exe_path": filename})

        selection = ctk.CTkComboBox(window_row, values=[
            f"{index + 1}. {choice.label}" for index, choice in enumerate(dialogs)
        ], state="readonly", width=290)
        selection.set("Wybierz otwartą aplikację")
        def pick_window() -> None:
            number = selection.get().partition(".")[0]
            if not number.isdigit() or not 1 <= int(number) <= len(dialogs):
                feedback.configure(text="Wybierz rozpoznaną aplikację lub wskaż plik EXE.")
                return
            identity = dialogs[int(number) - 1].identity
            add({"package_family": identity.package_family} if identity.package_family
                else {"exe_path": identity.exe_path})
        selection.pack(side="left", pady=4)
        ctk.CTkButton(window_row, text="Dodaj", command=pick_window, width=65).pack(side="left", padx=6)
        ctk.CTkButton(window_row, text="Wskaż EXE", command=pick_file, width=95).pack(side="left")

        exe_name_var = ctk.StringVar()
        exe_name_entry = ctk.CTkEntry(exe_row, textvariable=exe_name_var, placeholder_text="Nazwa pliku .exe", width=260)
        exe_name_entry.pack(side="left", padx=(0, 4))

        def add_exe_name() -> None:
            name = protected_apps.normalize_exe_name(exe_name_var.get())
            if name is None:
                feedback.configure(text="Wpisz samą nazwę pliku .exe, np. Teams.exe.")
                return
            add({"exe_name": name})
            if not feedback.cget("text"):
                exe_name_var.set("")

        exe_name_entry.bind("<Return>", lambda _event: (add_exe_name(), "break")[1])
        ctk.CTkButton(exe_row, text="Dodaj .exe", command=add_exe_name, width=80).pack(side="left")

        process_var = ctk.StringVar(value="")
        process_picker = ctk.CTkComboBox(process_row, variable=process_var, values=[], state="readonly", width=280)
        process_picker.pack(side="left", padx=(0, 4))

        def refresh_processes() -> None:
            names = protected_apps.list_running_processes()
            process_picker.configure(values=names)
            if names:
                process_var.set(names[0])
                feedback.configure(text=f"Znaleziono {len(names)} nazw procesów.")
            else:
                process_var.set("")
                feedback.configure(text="Nie znaleziono procesów albo Windows nie udostępnił ich listy.")

        def add_selected_process() -> None:
            name = protected_apps.normalize_exe_name(process_var.get())
            if name is None:
                feedback.configure(text="Najpierw odśwież listę i wybierz proces.")
                return
            add({"exe_name": name})

        ctk.CTkButton(process_row, text="Odśwież procesy", command=refresh_processes, width=118).pack(side="left", padx=(0, 4))
        ctk.CTkButton(process_row, text="Dodaj proces", command=add_selected_process, width=105).pack(side="left")

        def apply() -> None:
            self.protected_apps_draft_var.set(json.dumps({
                "protected_apps_disabled": sorted(disabled), "protected_apps_custom": custom,
            }))
            dialog.destroy()

        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkButton(buttons, text="Zastosuj", command=apply, width=105).pack(side="right")
        ctk.CTkButton(buttons, text="Anuluj", command=dialog.destroy, width=90).pack(side="right", padx=8)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        render()
        self._center_owned_dialog(dialog)

    def _behavior_preference_hint(self, frame: ctk.CTkFrame, key: str,
                                  variable: ctk.BooleanVar, normal_help: str) -> None:
        label = self._section_hint(frame, "")
        self._behavior_preference_hints[key] = (label, variable, normal_help)

    def _settings_changed(self, *_args) -> None:
        if hasattr(self, "mode_explanation"):
            self._describe_break_mode()
        if hasattr(self, "settings_dirty_lbl"):
            dirty = self.settings_dirty()
            button = getattr(self, "save_settings_btn", None)
            state = "normal" if dirty else "disabled"
            if button is not None and button.cget("state") != state:
                button.configure(state=state, fg_color=COLORS["action" if dirty else "secondary"])
            self.settings_dirty_lbl.configure(text="Masz niezapisane zmiany" if dirty else "")
            if dirty:
                self.settings_dirty_lbl.pack(fill="x", pady=(2, 0))
            else:
                self.settings_dirty_lbl.pack_forget()
        self._settings_feedback("")
        self._refresh_behavior_preference_hints()

    def _refresh_behavior_preference_hints(self) -> None:
        hints = getattr(self, "_behavior_preference_hints", {})
        if not hints:
            return
        try:
            candidate = self._settings_time_candidate()
        except (ValueError, TypeError):
            for label, _variable, _normal_help in hints.values():
                label.configure(text="Uzupełnij poprawne czasy, aby sprawdzić działanie wybranego rytmu.")
            if hasattr(self, "settings_profile_policy_lbl"):
                self.settings_profile_policy_lbl.configure(text="Uzupełnij poprawne czasy rytmu.")
            return
        for key, (_label, variable, _normal_help) in hints.items():
            candidate["behavior"][key] = bool(variable.get())
        active = candidate["presets"]["active"]
        for key, (label, variable, normal_help) in hints.items():
            label.configure(text=normal_help)
        if hasattr(self, "settings_profile_policy_lbl"):
            preset = PRESETS.get(active)
            text = preset.description if preset else "Własny rytm pracy i przerwy."
            self.settings_profile_policy_lbl.configure(text=text)
    def choose_break_color(self) -> None:
        from tkinter import colorchooser

        from .accessibility import normalize_hex_color
        current = normalize_hex_color(self.bg_color_var.get()) or "#050505"
        with placement.centered_native_dialog(self.root.winfo_id()):
            _rgb, selected = colorchooser.askcolor(color=current, title="Kolor tła przerwy", parent=self.root)
        if selected:
            self.bg_color_var.set(selected)

    def _bind_background_color_sample(self) -> None:
        from .accessibility import normalize_hex_color
        sample, variable = self.background_color_sample, self.bg_color_var

        def refresh(*_args):
            if sample.winfo_exists():
                value = normalize_hex_color(variable.get())
                sample.configure(fg_color=value or COLORS["secondary"], text="" if value else "?")

        trace = variable.trace_add("write", refresh)

        def cleanup(event):
            if event.widget is sample:
                variable.trace_remove("write", trace)

        tk.Misc.bind(sample, "<Destroy>", cleanup, add="+")
        refresh()

    def _entry(self, parent: ctk.CTkFrame, label: str, var: ctk.StringVar, tooltip: str = "",
               *, unit: str = "", width: int = 112, full_width: bool = False) -> ctk.CTkEntry:
        row = SettingsRow(parent)
        row.pack(fill="x", pady=(8, 4))
        row.grid_columnconfigure(0, weight=1)
        caption = SettingsText(row, text=label, anchor="w", justify="left")
        caption.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        caption.bind("<Configure>", lambda _event: self._wrap_label_text(caption), add="+")
        entry = ctk.CTkEntry(row, textvariable=var, width=width)
        entry._entry.configure(takefocus=lambda *_args: navigation_focus_allowed(entry))
        self._attach_entry_undo(entry)
        self._attach_entry_context_menu(entry)
        if full_width:
            entry.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 0))
        else:
            entry.grid(row=0, column=1, sticky="e")
            if unit:
                SettingsText(row, text=unit, width=32, anchor="w").grid(row=0, column=2, padx=(6, 0))
        if tooltip:
            self._add_tooltip(entry, tooltip)
        return entry

    def _section_hint(self, parent: ctk.CTkFrame, text: str) -> SettingsText:
        label = SettingsText(
            parent,
            text=text,
            font=("Segoe UI", 14),
            text_color=COLORS["muted"],
            wraplength=SETTINGS_WRAP,
            justify="left",
            anchor="w",
        )
        label.pack(fill="x", pady=(0, 8))
        label.bind("<Configure>", lambda _event: self._wrap_label_text(label, SETTINGS_WRAP), add="+")
        return label

    def _switch(self, parent: ctk.CTkFrame, text: str, variable: ctk.BooleanVar, tooltip: str = "") -> ctk.CTkSwitch:
        switch = ctk.CTkSwitch(parent, text=text, variable=variable)
        switch.pack(fill="x", pady=6)
        def fit(_event=None):
            scale = ctk.ScalingTracker.get_widget_scaling(switch)
            available = max(80, switch.winfo_width() - round(64 * scale))
            if int(switch._text_label.cget("wraplength")) != available:
                switch._text_label.configure(wraplength=available, justify="left")
        tk.Misc.bind(switch, "<Configure>", fit, add="+")
        if tooltip:
            self._add_tooltip(switch, tooltip)
        return switch

    def _attach_entry_undo(self, entry: ctk.CTkEntry) -> None:
        target = getattr(entry, "_entry", entry)
        stack: list[str] = []
        setattr(target, "_breakkeeper_undo_stack", stack)
        setattr(target, "_breakkeeper_entry_owner", entry)
        setattr(target, "_breakkeeper_last_value", entry.get())

        def remember(event: tk.Event) -> None:
            if getattr(event, "keysym", "").lower() == "z" and getattr(event, "state", 0) & 0x4:
                return
            previous = getattr(target, "_breakkeeper_last_value", entry.get())
            current = entry.get()
            if current == previous:
                return
            stack.append(previous)
            if len(stack) > 50:
                del stack[0]
            setattr(target, "_breakkeeper_last_value", current)

        def undo(_event: tk.Event) -> str:
            self._undo_entry_widget(target)
            return "break"

        target.bind("<KeyRelease>", remember, add="+")
        target.bind("<Control-z>", undo)
        target.bind("<Control-Z>", undo)

    def _attach_entry_context_menu(self, entry: ctk.CTkEntry) -> None:
        target = getattr(entry, "_entry", entry)
        menu = tk.Menu(target, tearoff=0)

        def focus() -> None:
            try:
                target.focus_set()
            except tk.TclError:
                pass

        def select_all() -> None:
            focus()
            try:
                target.select_range(0, "end")
                target.icursor("end")
            except tk.TclError:
                pass

        def make_event(sequence: str):
            def run() -> None:
                focus()
                try:
                    target.event_generate(sequence)
                except tk.TclError:
                    pass
            return run

        menu.add_command(label="Cofnij", command=lambda: self._undo_entry_widget(target))
        menu.add_separator()
        menu.add_command(label="Wytnij", command=make_event("<<Cut>>"))
        menu.add_command(label="Kopiuj", command=make_event("<<Copy>>"))
        menu.add_command(label="Wklej", command=make_event("<<Paste>>"))
        menu.add_separator()
        menu.add_command(label="Zaznacz wszystko", command=select_all)

        def popup(event: tk.Event) -> str:
            focus()
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"

        target.bind("<Button-3>", popup, add="+")

    def _undo_focused_widget(self, _event: tk.Event) -> str:
        widget = self.root.focus_get()
        if widget:
            if self._undo_entry_widget(widget):
                return "break"
            try:
                widget.event_generate("<<Undo>>")
            except tk.TclError:
                pass
        return "break"

    def _undo_entry_widget(self, widget: tk.Misc) -> bool:
        stack = getattr(widget, "_breakkeeper_undo_stack", None)
        if stack is None:
            return False
        owner = getattr(widget, "_breakkeeper_entry_owner", widget)
        if not stack:
            return True
        value = stack.pop()
        owner.delete(0, "end")
        owner.insert(0, value)
        setattr(widget, "_breakkeeper_last_value", value)
        return True

    # ---------- Settings / status ----------
    def reset_time_settings(self) -> None:
        self.work_time_var.set(str(DEFAULT_CONFIG["work_time_minutes"]))
        self.break_time_var.set(str(DEFAULT_CONFIG["break_time_minutes"]))
        self.snooze_short_var.set(str(DEFAULT_CONFIG["snooze_short_seconds"]))
        self.snooze_long_var.set(format(DEFAULT_CONFIG["snooze_long_seconds"] / 60, ".10g"))
        self.settings_preset_var.set(PRESET_LABELS["domyslny"])
        self.profile_name_var.set("")
        self.profile_save_new_var.set(False)
        self.notif_var.set(", ".join(map(str, DEFAULT_CONFIG["notifications_seconds_before"])))
        self._settings_selected_alerts = self.notif_var.get()
        self._refresh_profile_delete_button()
        self.notif_dur_var.set(str(DEFAULT_CONFIG["notification_duration_seconds"]))
        self.sound_var.set(bool(DEFAULT_CONFIG["sound_enabled"]))
        self._set_status_feedback(text="Przywróciłem domyślne czasy. Zapisz ustawienia, żeby je utrwalić.")

    def reset_break_appearance(self) -> None:
        defaults = DEFAULT_CONFIG["appearance"]
        self.bg_color_var.set(str(defaults["background_color"]))
        self.bg_image_var.set(str(defaults["background_image"]))
        self.show_timer_var.set(bool(defaults["show_timer"]))
        self.show_checklist_var.set(bool(defaults["show_checklist"]))
        self.checklist_received_var.set(bool(defaults["checklist_received"]))
        self.show_brand_footer_var.set(bool(defaults["show_brand_footer"]))
        self.show_space_hint_var.set(bool(defaults["show_space_hint"]))
        self._clear_break_background_cache()
        self._set_status_feedback(text="Wygląd przerwy wrócił do domyślnego. Zapisz ustawienia, żeby go utrwalić.")

    def reset_app_settings(self) -> None:
        self.app_theme_var.set(app_theme_label(DEFAULT_CONFIG["appearance"]["app_theme"]))
        self.panel_zoom_var.set("100%")
        self._set_status_feedback(text="Wygląd panelu wrócił do domyślnego. Zapisz ustawienia, żeby go utrwalić.")

    def choose_break_background(self) -> None:
        path = filedialog.askopenfilename(
            title="Wybierz tło ekranu przerwy",
            filetypes=[
                ("Obrazy", "*.png *.jpg *.jpeg *.webp *.bmp"),
                ("Wszystkie pliki", "*.*"),
            ],
        )
        if not path:
            return
        if not is_allowed_background_image(path):
            self._set_status_feedback(text="Ten format obrazu nie pasuje. Wybierz PNG, JPG, WebP albo BMP.")
            return
        self.bg_image_var.set(path)
        self._clear_break_background_cache()
        self._set_status_feedback(text="Wybrałem obraz tła. Zapisz ustawienia, żeby go użyć.")

    def clear_break_background(self) -> None:
        self.bg_image_var.set("")
        self._clear_break_background_cache()
        self._set_status_feedback(text="Obraz tła usunięty z ustawień. Zapisz, żeby wrócić do prostego tła.")

    def _clear_break_background_cache(self) -> None:
        cache = getattr(self, "_break_background_cache", None)
        if cache is not None:
            cache.clear()
    def _settings_variables(self) -> dict:
        names = (
            "work_time_var", "break_time_var", "notif_var", "notif_dur_var", "snooze_short_var", "snooze_long_var",
            "sound_var", "app_theme_var", "bg_color_var", "bg_image_var", "show_timer_var",
            "show_checklist_var", "checklist_received_var", "show_brand_footer_var",
            "show_space_hint_var", "panel_after_start_var", "panel_close_var", "start_timer_on_launch_var",
            "auto_close_break_var", "break_mode_var", "afk_enabled_var", "afk_credit_enabled_var", "afk_threshold_var",
            "system_break_credit_var", "system_return_mode_var", "protected_apps_var", "protected_apps_draft_var",
            "presentation_mode_var", "flow_detection_var", "flow_limit_var", "eye_care_enabled_var",
            "educational_materials_var", "promotional_materials_var", "remote_content_var",
            "brand_ad_frequency_var", "update_checks_var", "content_language_var", "tone_mode_var",
            "points_enabled_var", "settings_preset_var", "profile_name_var", "profile_save_new_var",
            "panel_zoom_var", "update_bubbles_var", "achievement_bubbles_var", "support_requests_var",
            "weekly_summary_bubbles_var", "stalled_timer_bubbles_var", "issue_bubbles_var",
            "weekly_goal_var", "weekly_goal_bubbles_var",
        )
        return {name: getattr(self, name) for name in names if hasattr(self, name)}

    def _settings_form_values(self) -> dict:
        return {name: variable.get() for name, variable in self._settings_variables().items()}

    def settings_dirty(self) -> bool:
        saved = getattr(self, "_settings_saved_values", None)
        if saved is None:
            return False
        current = self._settings_form_values()
        if current.get("notif_var") != saved.get("notif_var"):
            try:
                def times(value):
                    return sorted(int(x) for x in value.split(",") if x.strip())
                if times(current.get("notif_var", "")) == times(saved.get("notif_var", "")):
                    current["notif_var"] = saved.get("notif_var")
            except ValueError:
                return True
        return current != saved

    def _settings_feedback(self, text: str) -> None:
        if hasattr(self, "settings_feedback_lbl"):
            self.settings_feedback_lbl.configure(text=text)
            self._fit_settings_feedback()

    def _resolve_settings_before_exit(self) -> bool:
        return self._resolve_settings_navigation()

    def _discard_settings_draft(self) -> None:
        saved = getattr(self, "_settings_saved_values", {})
        for name, variable in self._settings_variables().items():
            if name in saved:
                variable.set(saved[name])
        self._before_rhythm_edit = self._last_rhythm_label = None
        self._settings_selected_alerts = saved.get("notif_var", self.notif_var.get())
        self._refresh_profile_delete_button()
        self._settings_changed()

    def _ask_settings_changes(self) -> str:
        existing = getattr(self, "_settings_changes_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return "stay"
        # CTkToplevel toggles visibility again on Windows to recolor the title
        # bar. Keep this brief modal mapped once, above its actual parent.
        dialog = tk.Toplevel(self.root, bg=COLORS["background"][int(ctk.get_appearance_mode() == "Dark")])
        dialog.withdraw()
        self._settings_changes_dialog = dialog
        apply_window_icon(dialog)
        dialog.title("Zapisać zmiany?")
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        dialog.geometry(f"{round(420 * scale)}x{round(152 * scale)}")
        dialog.resizable(False, False)
        if self.root.state() == "normal":
            dialog.transient(self.root)
        dialog.attributes("-topmost", True)
        dialog._center_grab_requested = True
        answer = {"value": "stay"}
        def choose(value):
            answer["value"] = value
            dialog.destroy()
        dialog.protocol("WM_DELETE_WINDOW", lambda: choose("stay"))
        dialog.bind("<Escape>", lambda _event: choose("stay"))
        ctk.CTkLabel(dialog, text="Zapisać zmiany?", font=("Segoe UI", 20, "bold")).pack(pady=(24, 18))
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=18)
        buttons.grid_columnconfigure((0, 1, 2), weight=1)
        for col, (caption, value) in enumerate((("Zapisz", "save"), ("Odrzuć", "discard"), ("Zostań", "stay"))):
            button = ctk.CTkButton(buttons, text=caption, width=100, fg_color=COLORS["action" if value == "save" else "secondary"] if value != "stay" else "transparent",
                                   text_color=COLORS["text" if value == "stay" else "action_text"],
                                   hover_color=COLORS["background" if value == "stay" else "action_hover"], command=lambda value=value: choose(value))
            button.grid(row=0, column=col, sticky="ew", padx=4)
        enable_keyboard_navigation(dialog)
        self._center_owned_dialog(dialog)
        dialog.lift()
        dialog.focus_force()
        self.root.wait_window(dialog)
        self._settings_changes_dialog = None
        return answer["value"]

    def _resolve_settings_navigation(self) -> bool:
        if not self.settings_dirty():
            return True
        if getattr(self, "_resolving_settings_navigation", False):
            return False
        self._resolving_settings_navigation = True
        try:
            choice = self._ask_settings_changes()
            if choice == "save":
                return self.save_settings()
            if choice == "discard":
                self._discard_settings_draft()
                return True
            return False
        finally:
            self._resolving_settings_navigation = False

    def _preset_key(self, label):
        return next((key for key, value in preset_options(self.config).items() if value == label), "custom")

    def _describe_break_mode(self):
        message = {
            "Klasyczna przerwa": "Pełny ekran zasłania pracę i przejmuje klawiaturę. Możesz odłożyć przerwę przyciskiem.",
            "Dyskretny licznik": "W rogu pojawia się mały licznik. Możesz dalej korzystać z komputera.",
            "Pełny ekran bez blokowania": f"Ekran zasłania pracę, ale aplikacje pod spodem nadal odbierają klawiaturę i mysz. Przerwa kończy się sama; {HOTKEY_LABEL} ją odracza. Sprawdź najpierw podgląd.",
        }[self.break_mode_var.get()]
        if hasattr(self, "preview_state_menu"):
            state = "normal" if self.break_mode_var.get() == "Klasyczna przerwa" else "disabled"
            if self.preview_state_menu.cget("state") != state:
                self.preview_state_menu.configure(state=state)
        if self.mode_explanation.cget("text") != message:
            self.mode_explanation.configure(text=message)

    def _refresh_profile_delete_button(self):
        if not hasattr(self, "delete_profile_btn"):
            return
        key = self._preset_key(self.settings_preset_var.get())
        private = _private_rhythm_profile(self.config, key)
        self.delete_profile_btn.configure(state="normal" if private else "disabled")
        if private:
            self.profile_copy_btn.pack(side="left")
            self.delete_profile_btn.pack(anchor="w")
        else:
            self.profile_copy_btn.pack_forget()
            self.delete_profile_btn.pack_forget()
        if private or key == "custom":
            self._profile_editor.pack(fill="x", after=self.settings_profile_policy_lbl)
        else:
            self._profile_editor.pack_forget()

    def _cancel_settings_rhythm(self):
        original = getattr(self, "_before_rhythm_edit", None)
        if original is None:
            self._edit_settings_preset(preset_options(self.config)[self.config["presets"]["active"]])
            return
        label, alerts, baseline = original
        self._edit_settings_preset(label)
        self._settings_selected_alerts = baseline
        self.notif_var.set(alerts)
        self._before_rhythm_edit = None

    def _save_settings_rhythm(self, *, as_new=False):
        self.profile_save_new_var.set(as_new)
        try:
            try:
                candidate = self._rhythm_candidate()
            except DuplicateProfileName as exc:
                if not self._confirm_profile_overwrite(exc.existing_id):
                    return
                candidate = self._rhythm_candidate(overwrite_id=exc.existing_id)
            label = preset_options(candidate)[candidate["presets"]["active"]]
            saved = self._commit_rhythm_candidate(candidate, label)
            feedback = "Zapisano rytm." if saved else "Nie udało się zapisać rytmu."
        except ValueError as exc:
            feedback = str(exc)
        finally:
            self.profile_save_new_var.set(False)
        self._settings_feedback(feedback)

    def _edit_settings_preset(self, label: str) -> None:
        # The option menu has already written the new label before this callback.
        previous = getattr(self, "_last_rhythm_label", None) or preset_options(self.config)[self.config["presets"]["active"]]
        key = self._preset_key(label)
        if key == "custom" or _private_rhythm_profile(self.config, key):
            if not getattr(self, "_before_rhythm_edit", None):
                baseline = getattr(self, "_settings_selected_alerts", getattr(self, "_settings_saved_values", {}).get("notif_var", ""))
                self._before_rhythm_edit = (previous, self.notif_var.get(), baseline)
        else:
            self._before_rhythm_edit = None
        self._last_rhythm_label = label
        self.settings_preset_var.set(label)
        candidate = deepcopy(self.config)
        apply_preset(candidate, key)
        profile = _private_rhythm_profile(candidate, key)
        self.profile_name_var.set(profile["name"] if profile else ("Mój rytm" if key == "custom" else ""))
        self.profile_save_new_var.set(False)
        self.work_time_var.set(str(candidate["work_time_minutes"]))
        self.break_time_var.set(str(candidate["break_time_minutes"]))
        self.notif_var.set(", ".join(map(str, candidate["notifications_seconds_before"])))
        self._settings_selected_alerts = self.notif_var.get()
        self._refresh_profile_delete_button()
        self._settings_changed()

    def _timer_time_candidate(self, work_text, break_text, preset: str) -> dict:
        try:
            work_m, break_m = int(work_text), int(break_text)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Podaj czas pracy i przerwy w pełnych minutach.") from exc
        if not 1 <= work_m <= 720 or not 1 <= break_m <= 120:
            raise ValueError("Praca: 1–720 min. Przerwa: 1–120 min.")
        candidate = deepcopy(self.config)
        profile = _private_rhythm_profile(candidate, preset)
        break_seconds = 20 if preset == "20-20-20" and break_m == 1 else break_m * 60
        if profile is not None:
            # Keep an existing sub-minute duration unless the minute field changed.
            if break_m == profile["break_time_minutes"]:
                break_seconds = profile["break_time_seconds"]
            save_user_profile(candidate, profile["name"], work_m, break_seconds, profile_id=preset)
            apply_preset(candidate, preset)
        elif preset in PRESETS and work_m == PRESETS[preset].work_minutes and break_seconds == PRESETS[preset].break_seconds:
            apply_preset(candidate, preset)
        else:
            update_custom_times(candidate, work_m, break_seconds)
        return candidate

    def _settings_time_candidate(self) -> dict:
        preset = self._preset_key(self.settings_preset_var.get())
        return self._timer_time_candidate(self.work_time_var.get(), self.break_time_var.get(), preset)

    def _confirm_profile_overwrite(self, existing_id):
        profile = _private_rhythm_profile(self.config, existing_id)
        return bool(profile and self._messagebox("askyesno", "Zaktualizować profil?",
            f'Profil „{profile["name"]}” już istnieje. Zastąpić jego czasy i przypomnienia?', parent=self.root, default="no"))

    def _delete_settings_profile(self):
        key = self._preset_key(self.settings_preset_var.get())
        profile = _private_rhythm_profile(self.config, key)
        if not profile or not self._resolve_settings_navigation():
            return False
        if not self._messagebox("askyesno", "Usunąć profil?",
                f'Usunąć profil „{profile["name"]}”? Jeśli jest aktywny, włączymy rytm Domyślny.', parent=self.root, default="no"):
            return False
        candidate = deepcopy(self.config)
        delete_user_profile(candidate, key)
        return self._commit_rhythm_candidate(candidate, preset_options(candidate)[candidate["presets"]["active"]])

    def _rhythm_candidate(self, *, overwrite_id=None) -> dict:
        candidate = self._settings_time_candidate()
        # A staged copy must never mutate its source profile.
        candidate["presets"]["user_profiles"] = deepcopy(self.config["presets"].get("user_profiles", []))
        entered_alerts = sorted([int(x.strip()) for x in self.notif_var.get().split(",") if x.strip()], reverse=True)
        baseline = getattr(self, "_settings_selected_alerts", getattr(self, "_settings_saved_values", {}).get("notif_var"))
        try:
            baseline_alerts = sorted(
                (int(value.strip()) for value in str(baseline or "").split(",") if value.strip()),
                reverse=True,
            )
        except ValueError:
            baseline_alerts = None
        alerts_edited = baseline_alerts is None or entered_alerts != baseline_alerts
        if not alerts_edited:
            entered_alerts = list(candidate.get("notifications_seconds_before", ()))
        if any(value <= 0 or value >= candidate["work_time_minutes"] * 60 for value in entered_alerts):
            raise ValueError("Przypomnienie musi wypaść w trakcie pracy.")
        if len(set(entered_alerts)) != len(entered_alerts):
            raise ValueError("Dwa przypomnienia mają ten sam czas.")
        selected_key = self._preset_key(self.settings_preset_var.get())
        profile = _private_rhythm_profile(candidate, selected_key)
        name = self.profile_name_var.get()
        keep_unnamed_custom = (
            selected_key == "custom"
            and self.config.get("presets", {}).get("active") == "custom"
            and not name.strip()
            and not self.profile_save_new_var.get()
        )
        private = (
            profile is not None or bool(name.strip()) or self.profile_save_new_var.get()
            or (candidate["presets"]["active"] == "custom" and not keep_unnamed_custom)
        )
        if keep_unnamed_custom:
            if alerts_edited:
                candidate["presets"]["custom"]["notifications_mode"] = "manual"
                candidate["presets"]["custom"]["notifications_seconds_before"] = entered_alerts
            apply_preset(candidate, "custom")
        elif (selected_key in PRESETS
              and candidate["work_time_minutes"] == PRESETS[selected_key].work_minutes
              and candidate["break_time_seconds"] == PRESETS[selected_key].break_seconds
              and not name.strip() and not self.profile_save_new_var.get()):
            if alerts_edited:
                candidate.setdefault("presets", {}).setdefault("reminders", {})[selected_key] = entered_alerts
            apply_preset(candidate, selected_key)
        elif private:
            seed = profile or candidate["presets"]["custom"]
            mode = "manual" if alerts_edited else seed.get("notifications_mode", "auto")
            values = entered_alerts if alerts_edited else seed.get("notifications_seconds_before", [])
            profile_id = selected_key if profile and not self.profile_save_new_var.get() and overwrite_id is None else None
            key = save_user_profile(candidate, name, candidate["work_time_minutes"], candidate["break_time_seconds"],
                mode, values, profile_id=profile_id, overwrite_id=overwrite_id)
            apply_preset(candidate, key)
        return candidate

    def _settings_candidate(self, *, overwrite_id=None) -> dict:
        candidate = self._rhythm_candidate(overwrite_id=overwrite_id)
        short_seconds = int(self.snooze_short_var.get())
        if not 1 <= short_seconds <= 86400:
            raise ValueError("Krótkie odroczenie musi mieścić się między 1 a 86400 sekund.")
        try:
            minutes = Decimal(self.snooze_long_var.get().strip().replace(",", "."))
            if not minutes.is_finite() or not Decimal(1) / 60 <= minutes <= 1440:
                raise ValueError("Długie odroczenie musi mieścić się między 1 sekundą a 1440 minutami.")
            long_seconds = int((minutes * 60).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        except InvalidOperation as exc:
            raise ValueError("Podaj długie odroczenie w minutach, np. 5 lub 1,5.") from exc
        candidate["snooze_short_seconds"] = short_seconds
        candidate["snooze_long_seconds"] = long_seconds
        if hasattr(self, "weekly_goal_var"):
            try:
                weekly_goal = int(self.weekly_goal_var.get())
            except (ValueError, TypeError) as exc:
                raise ValueError("Cel tygodniowy musi być liczbą od 1 do 200.") from exc
            if not 1 <= weekly_goal <= 200:
                raise ValueError("Cel tygodniowy musi mieścić się od 1 do 200.")
            candidate.setdefault("stats", {})["weekly_break_goal"] = weekly_goal
        candidate["notification_duration_seconds"] = max(1, int(self.notif_dur_var.get()))
        candidate["sound_enabled"] = bool(self.sound_var.get())
        selected_language = self.language_labels.get(self.content_language_var.get(), "pl")
        selected_language = sanitize_language(selected_language)
        candidate["content"]["language"] = selected_language
        selected_tone = tone_mode_from_label(self.tone_mode_var.get())
        candidate["content"]["tone_mode"] = selected_tone
        candidate["content"]["educational_materials_enabled"] = bool(self.educational_materials_var.get())
        candidate["content"]["promotional_materials_enabled"] = bool(self.promotional_materials_var.get())
        candidate["content"]["remote_content_enabled"] = bool(self.remote_content_var.get())
        candidate["brand_ad_frequency"] = max(0, min(999, int(self.brand_ad_frequency_var.get())))
        candidate.setdefault("network", {})["update_checks_enabled"] = bool(self.update_checks_var.get())
        if hasattr(self, "panel_zoom_var"):
            candidate["appearance"]["panel_zoom"] = int(self.panel_zoom_var.get().rstrip("%"))
            for key in ("update_bubbles", "achievement_bubbles", "support_requests", "weekly_goal_bubbles",
                        "weekly_summary_bubbles", "stalled_timer_bubbles", "issue_bubbles"):
                candidate["stats"][key] = getattr(self, key + "_var").get()
        candidate.setdefault("gamification", {})["points_enabled"] = bool(self.points_enabled_var.get())
        background_image = self.bg_image_var.get().strip()
        if background_image and not is_allowed_background_image(background_image):
            raise ValueError("Obraz tła musi być plikiem PNG, JPG, WebP albo BMP.")
        background_color = validate_break_background(self.bg_color_var.get().strip())
        candidate["appearance"].update(
            {
                "app_theme": app_theme_from_label(self.app_theme_var.get()),
                "background_color": background_color,
                "background_image": background_image,
                "show_timer": bool(self.show_timer_var.get()),
                "show_checklist": bool(self.show_checklist_var.get()),
                "checklist_received": bool(self.checklist_received_var.get()),
                "show_brand_footer": bool(self.show_brand_footer_var.get()),
                "show_space_hint": bool(self.show_space_hint_var.get()),
                "panel_after_manual_start": panel_after_start_from_label(self.panel_after_start_var.get()),
                "panel_close_action": "quit" if self.panel_close_var.get() == "Całkowicie zamknij aplikację" else "hide",
            }
        )
        if "autorun" not in candidate:
            candidate["autorun"] = {}
        candidate["autorun"]["start_timer_on_launch"] = bool(self.start_timer_on_launch_var.get())

        if "behavior" not in candidate:
            candidate["behavior"] = {}
        candidate["behavior"]["afk_enabled"] = bool(self.afk_enabled_var.get())
        candidate["behavior"]["afk_credit_enabled"] = bool(self.afk_credit_enabled_var.get())
        if hasattr(self, "system_break_credit_var"):
            candidate["behavior"]["system_break_credit_enabled"] = bool(self.system_break_credit_var.get())
            candidate["behavior"]["system_return_mode"] = next(
                (key for key, label in SYSTEM_RETURN_MODES.items() if label == self.system_return_mode_var.get()),
                "adaptive",
            )
            candidate["behavior"]["protected_apps_enabled"] = bool(self.protected_apps_var.get())
            candidate["behavior"].update(json.loads(self.protected_apps_draft_var.get()))
        candidate["behavior"]["afk_threshold_minutes"] = max(1, int(self.afk_threshold_var.get()))
        candidate["behavior"]["presentation_mode_enabled"] = bool(self.presentation_mode_var.get())
        candidate["behavior"]["flow_detection_enabled"] = bool(self.flow_detection_var.get())
        try:
            flow_limit = int(self.flow_limit_var.get())
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Podaj limit Flow w pełnych sekundach, od 5 do 86400.") from exc
        if not 5 <= flow_limit <= 86400:
            raise ValueError("Limit Flow musi wynosić od 5 do 86400 sekund.")
        candidate["behavior"]["flow_max_postpone_total_seconds"] = flow_limit
        candidate["behavior"]["eye_care_enabled"] = bool(self.eye_care_enabled_var.get())

        candidate["behavior"]["auto_close_break_screen"] = bool(self.auto_close_break_var.get()) if hasattr(self, "auto_close_break_var") else False
        if hasattr(self, "break_mode_var"):
            mode = self.break_mode_var.get()
            candidate["behavior"]["pass_through_break"] = mode == "Dyskretny licznik"
            candidate["behavior"]["full_pass_through_break"] = mode == "Pełny ekran bez blokowania"
        candidate = validate_config(candidate)
        return candidate

    def save_settings(self) -> bool:
        if getattr(self, "_updating", False) is True or getattr(self, "_read_only_profile", False) is True:
            self._settings_feedback("Poczekaj na zakończenie aktualizacji.")
            return False
        try:
            try:
                candidate = self._settings_candidate()
            except DuplicateProfileName as exc:
                if not self._confirm_profile_overwrite(exc.existing_id):
                    return False
                candidate = self._settings_candidate(overwrite_id=exc.existing_id)
            selected_language = candidate["content"]["language"]
            selected_tone = candidate["content"]["tone_mode"]
            self.config_manager.save(candidate)
            if should_check_updates_automatically(candidate) != should_check_updates_automatically(self.config):
                self._automatic_update_generation = getattr(self, "_automatic_update_generation", 0) + 1
            if should_fetch_remote_content(candidate) != should_fetch_remote_content(self.config):
                self._remote_content_generation += 1
                reset_remote_brand = not should_fetch_remote_content(candidate)
            else:
                reset_remote_brand = False
            previous_work_seconds = int(self.config["work_time_minutes"]) * 60
            old_zoom = self.config["appearance"].get("panel_zoom", 100)
            self.config = candidate
            self._before_rhythm_edit = self._last_rhythm_label = None
            self._apply_changed_work_interval(previous_work_seconds)
            self._reset_notification_tracking(preserve_fired=True)
            self.quote_repo.remote_enabled = should_fetch_remote_content(candidate)
            if reset_remote_brand:
                self.brand = self.brand_manager.load(include_remote=False)
                self.root.title(display_text(self.brand.app_name))
            self._refresh_status_rhythm_controls()
            if hasattr(self, "settings_preset_var"):
                self.settings_preset_var.set(preset_options(candidate)[candidate["presets"]["active"]])
                profile = _private_rhythm_profile(candidate, candidate["presets"]["active"])
                self.profile_name_var.set(profile["name"] if profile else "")
                self.profile_save_new_var.set(False)
                self._settings_selected_alerts = ", ".join(map(str, candidate["notifications_seconds_before"]))
                self.notif_var.set(self._settings_selected_alerts)
                self._refresh_profile_delete_button()
            if selected_language != self.content_language:
                self.content_language = selected_language
                self.ui_text = load_ui_strings(self.content_language)
                self.stop_messages = self._load_stop_messages()
                self.quote_repo.set_language(self.content_language)
            self.quote_repo.set_tone(selected_tone)
            self._service_wakeup.set()
            self.start_background_services_if_allowed()
            ctk.set_appearance_mode(app_theme_mode(candidate["appearance"].get("app_theme", "light")))
            if old_zoom != candidate["appearance"]["panel_zoom"]:
                ctk.set_widget_scaling(candidate["appearance"]["panel_zoom"] / 100)
                self.root.after_idle(self._refresh_responsive_layout)
            if getattr(self, "_close_bubble", None):
                self._close_bubble()
            enable_keyboard_navigation(self.root)
            self._apply_points_visibility()
            self._refresh_stats_labels()
            self._refresh_next_result()
            self._settings_saved_values = self._settings_form_values()
            self._settings_changed()
            self._settings_feedback("Zapisano zmiany.")
            self._set_status_feedback(text="Ustawienia zapisane.")
            return True
        except Exception as exc:
            log_error("Nie udało się zapisać ustawień", exc)
            if isinstance(exc, ValueError):
                self._set_status_feedback(text=f"Nie udało się zapisać ustawień. {exc}")
            else:
                self._set_status_feedback(text="Nie udało się zapisać ustawień. Sprawdź wartości i spróbuj ponownie.")
            self._settings_feedback(f"Nie udało się zapisać. {exc}" if isinstance(exc, ValueError) else "Nie udało się zapisać. Zmiany pozostały w formularzu; spróbuj ponownie.")
            return False
