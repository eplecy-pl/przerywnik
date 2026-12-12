from __future__ import annotations

import datetime as dt
import io
import json
import math
import os
import queue
import shutil
import sys
import threading
import time
import tkinter as tk
import uuid
import webbrowser
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog, messagebox
from types import SimpleNamespace

import customtkinter as ctk
from PIL import Image, ImageTk
from screeninfo import get_monitors

try:
    import winsound
except ImportError:  # pragma: no cover - poza Windowsem
    winsound = None

from . import native_tray, panel_notices, protected_apps
from . import window_placement as placement
from .accessibility import safe_break_background, validate_break_background
from .app_icon import apply_window_icon, create_app_icon
from .app_paths import ASSETS_DIR, LOG_FILE, SHARE_DIR, USER_DATA_DIR, is_portable_mode
from .autorun import AutorunManager
from .brand_profile import BrandProfile, BrandProfileManager
from .break_hotkey import HOTKEY_LABEL
from .break_view import BreakView
from .config import (
    DEFAULT_CONFIG,
    ConfigManager,
    normalize_notification_times,
    validate_config,
)
from .content_loader import (
    available_languages,
    load_ui_strings,
    read_content_json,
    sanitize_language,
)
from .content_policy import brand_material_due
from .content_services import ContentServices
from .endpoints import endpoint_candidates
from .external_launch import external_launch_environment
from .feed_client import FeedClient, active_between, normalize_url
from .image_cache import ResizedImageCache
from .logging_utils import log_error
from .milestones import (
    Milestone,
    achievement_read_model,
    next_unseen_milestone,
    status_message,
)
from .notice_controller import NoticeController
from .presets import (
    BHP_POLICY,
    BHP_SOURCE,
    EYE_CARE_DESCRIPTION,
    PRESET_LABELS,
    PRESETS,
    DuplicateProfileName,
    apply_preset,
    delete_user_profile,
    effective_behavior,
    format_duration,
    preset_options,
    save_user_profile,
    update_custom_times,
)
from .privacy_view import PrivacyView
from .quote_repository import QuoteRepository
from .runtime_continuity import RuntimeContinuity, SleepClockMonitor
from .settings_view import SettingsView
from .share_card import (
    build_share_text,
    export_share_card,
    next_share_template,
    polish_plural,
    render_share_card,
)
from .share_view import ShareView
from .social_share import platform_icon, share_url
from .startup_controller import StartupController
from .stats_cards import StatsCards
from .stats_store import StatsStore
from .stats_summary import bucket, dashboard_summary
from .stats_view import StatsView
from .status_view import StatusView
from .telemetry import DESCRIPTION as TELEMETRY_DESCRIPTION
from .telemetry import TelemetryClient
from .timer_controller import TimerController
from .timer_engine import (
    FlowActivity,
    TimerEngine,
    TimerEvent,
    TimerSnapshot,
    TimerState,
)
from .tray_controller import TrayController
from .ui_common import (
    _IDLE_NOT_SAMPLED,
    ACHIEVEMENT_FAMILIES,
    APP_MAX_CONTENT_WIDTH,
    APP_MIN_HEIGHT,
    APP_MIN_WIDTH,
    BRAND_ADS,
    DEFAULT_MATERIALS,
    PANEL_AFTER_START_LABELS,
    SETTINGS_FIELD_WIDTH,
    SETTINGS_WRAP,
    STATS_CARD_HEIGHT,
    STATS_CARD_WIDTH,
    STOP_MESSAGES,
    SYSTEM_RETURN_MODES,
    TONE_LABELS,
    ToolTip,
    _panel_is_foreground,
    _private_rhythm_profile,
    _SettingsTabview,
    achievement_collection_view,
    achievement_condition_text,
    app_theme_from_label,
    app_theme_label,
    app_theme_mode,
    app_window_size,
    brand_material_kind,
    break_layout_metrics,
    clamp_int,
    format_break_credit,
    format_clock,
    get_safe_monitors,
    is_allowed_background_image,
    is_primary_monitor,
    panel_after_start_from_label,
    panel_after_start_label,
    should_check_updates_automatically,
    should_fetch_remote_content,
    stats_card_columns,
    stats_content_width,
    tone_mode_from_label,
    tone_mode_label,
    tray_status_text,
)
from .ui_palette import (
    COLORS,
    SettingsRow,
    SettingsText,
    defer_owned_scrollbar_flush,
    display_text,
    enable_keyboard_navigation,
    install_theme,
    navigation_focus_allowed,
)
from .update_checker import (
    UpdateChecker,
    UpdateCheckResult,
    UpdateInfo,
    is_newer_version,
    valid_version,
)
from .update_controller import UpdateController
from .update_schedule import UpdateSchedule
from .win_utils import (
    copy_image_to_clipboard,
    get_idle_seconds,
    get_resume_clocks,
    has_package_identity,
    is_foreground_window_fullscreen,
)
from .wizard import FirstRunWizard


class BreakEnforcerApp(
    SettingsView,
    StatsView,
    ShareView,
    StatusView,
    TimerController,
    BreakView,
    TrayController,
    NoticeController,
    UpdateController,
    PrivacyView,
    StartupController,
    ContentServices,
):
    def __init__(
        self,
        *,
        enable_tray: bool = True,
        enable_background_services: bool = True,
        enable_runtime_callbacks: bool = True,
        read_only_profile: bool = False,
    ) -> None:
        self._read_only_profile = read_only_profile
        self._update_activated = False
        try:
            self._package_update_status = "packaged" if has_package_identity() else "unpackaged"
        except OSError as exc:
            log_error("Nie udało się ustalić tożsamości pakietu Windows", exc)
            self._package_update_status = "error"
        self.config_manager = ConfigManager(read_only=read_only_profile)
        self.config = self.config_manager.load()
        ctk.set_appearance_mode(app_theme_mode(self.config["appearance"].get("app_theme", "light")))
        install_theme()
        zoom = self.config["appearance"].get("panel_zoom", 100)
        if zoom != 100:
            ctk.set_widget_scaling(zoom / 100)

        self.brand_manager = BrandProfileManager(
            allowed_domains=self.config["content"]["allowed_domains"]
        )
        self.brand: BrandProfile = self.brand_manager.load(include_remote=not read_only_profile and should_fetch_remote_content(self.config))
        self.content_language = sanitize_language(self.config["content"].get("language", "pl"))
        self.ui_text = load_ui_strings(self.content_language)
        self.stop_messages = self._load_stop_messages()
        self.language_options = available_languages()
        self.stats = StatsStore(read_only=read_only_profile)
        self.quote_repo = QuoteRepository(
            language=self.content_language,
            max_length=int(self.config["content"]["quote_max_length"]),
            tone_mode=str(self.config["content"].get("tone_mode", "balanced")),
        )
        self.quote_repo.remote_enabled = should_fetch_remote_content(self.config)
        self._remote_content_generation = 0
        self._automatic_update_generation = 0
        self.feed_client = FeedClient(self.config["content"]["allowed_domains"])
        self.update_checker = UpdateChecker(self.brand.app_version, self.config["content"]["allowed_domains"],
                                            cache_path=USER_DATA_DIR / "updates" / "manifest-cache.json")
        self.update_schedule = UpdateSchedule(USER_DATA_DIR / "updates" / "check-schedule.json")
        self._available_release = None
        self._update_check_busy = False
        self._update_check_message = ""
        self.autorun_manager = AutorunManager()
        self._telemetry_runtime_enabled = bool(enable_background_services and enable_runtime_callbacks and not read_only_profile)
        windows_family = "other"
        if sys.platform == "win32":
            version = sys.getwindowsversion()
            windows_family = "11" if version.build >= 22000 else "10" if version.major == 10 else "other"
        self.telemetry = TelemetryClient(
            USER_DATA_DIR / "telemetry.json", build=self.brand.app_version,
            mode="portable" if is_portable_mode() else "installed", windows=windows_family,
            read_only=read_only_profile,
            new_profile=False,
        )

        self.root = ctk.CTk()
        self.root.withdraw()
        self.root.attributes("-alpha", 0)
        # Initialize CTk's window lifecycle before registering any application
        # callbacks or creating the wizard. Otherwise its first mainloop can
        # withdraw an already positioned panel. No application handler can be
        # re-entered by this single public update of the still-hidden window.
        self.root.update()
        self._first_run_pending = bool(
            enable_runtime_callbacks and not read_only_profile
            and not self.config.get("onboarding", {}).get("completed", False)
        )
        if self._first_run_pending:
            self.root.withdraw()
        self.root.title(display_text(self.brand.app_name))
        apply_window_icon(self.root)
        app_width, app_height = app_window_size(self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        scaling = ctk.ScalingTracker.get_window_scaling(self.root)
        available_width = max(320, int((self.root.winfo_screenwidth() - 40) / scaling))
        available_height = max(240, int((self.root.winfo_screenheight() - 80) / scaling))
        self.root.geometry(f"{min(app_width, available_width)}x{min(app_height, available_height)}")
        self.root.minsize(min(APP_MIN_WIDTH, available_width), min(APP_MIN_HEIGHT, available_height))
        self._layout_scaling = (ctk.ScalingTracker.get_widget_scaling(self.root), scaling)
        self.root.protocol("WM_DELETE_WINDOW", self.request_close)
        self.root.bind_all("<Control-z>", self._undo_focused_widget)
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self.root.bind("<MouseWheel>", self._defer_background_view_warmup, add="+")
        self.root.bind("<B1-Motion>", self._defer_background_view_warmup, add="+")
        self._panel_position_ready = False

        self.is_running = False
        self.is_break = False
        self.is_test_break = False
        self._test_break_restore_running = False
        self._test_break_restore_work_time = 0
        self._test_break_restore_engine: TimerSnapshot | None = None
        self._preview_config: dict | None = None
        self._preview_focus = None
        self._break_auto_close = False
        self._return_key_down = False
        self._return_release_id = None
        self._space_key_down = False
        self._space_release_id = None
        self.work_time_left = 0
        self.break_time_left = 0
        self._flow_accumulated_seconds = 0
        self._flow_activity = FlowActivity()
        self._flow_grant_active = False
        self._is_waiting_fullscreen_exit = False
        self._last_input_tick = None
        self._eye_care_elapsed_seconds = 0
        self._is_user_afk = False
        self._afk_start_time = None
        self._session_started_monotonic: float | None = None
        self.timer_engine = TimerEngine()
        self._runtime_continuity = RuntimeContinuity(self.timer_engine.clock)
        self._sleep_clock_monitor = SleepClockMonitor()
        self._tick_after_id: str | None = None
        self._break_ready_to_return = False
        self.break_windows: list[tk.Toplevel] = []
        self.main_break_window: tk.Toplevel | None = None
        self.overlay_windows: list[tk.Toplevel] = []
        self.tray_icon: native_tray.Icon | None = None
        self._last_tray_menu_key = None
        self.current_quote: dict | None = None
        self.current_brand_nudge: dict | None = None
        self._brand_nudge_break_id: int | None = None
        self._brand_nudge_for_break: dict | None = None
        self.current_high_priority: dict | None = None
        self.high_priority_messages: list[dict] = []
        self.remote_materials: list[dict] = []
        self.quote_cycles_left = 3
        self.pending_update: UpdateInfo | None = None
        self._closing = False
        self.started_from_autostart = "--autostart" in sys.argv
        self._logo_image_refs: list[ImageTk.PhotoImage] = []
        self._background_refs: list[ImageTk.PhotoImage] = []
        self._break_background_cache = ResizedImageCache()
        self._tooltips: list[ToolTip] = []
        self.first_run_wizard: FirstRunWizard | None = None
        self.pending_milestone: Milestone | None = None
        self._background_services_enabled = bool(enable_background_services)
        self._background_threads_started = False
        self._service_wakeup = threading.Event()
        self._stats_tab_ready = False
        self._prepared_views = set()
        self._view_builders = {}
        self._view_prepaint = {}
        self._view_warmup_after_id = None
        self._view_warmup_generation = 0
        self._view_request = None
        self._view_request_callback = None
        self._last_ready_main_tab = "Status"
        self._last_ready_settings_tab = "Najważniejsze"
        self._main_gui_ready = False
        self._panel_positioning = False
        self._main_runtime_started = False
        self._tray_enabled = bool(enable_tray)
        self._runtime_callbacks_enabled = bool(enable_runtime_callbacks)
        self.telemetry_enabled_var = ctk.BooleanVar(master=self.root, value=self.telemetry.enabled)

        self._telemetry_event("gui_opened", stage="gui")
        if self._first_run_pending:
            self._maybe_ask_autorun_first_run()
        else:
            self._ensure_main_gui()
            if not (self.started_from_autostart and not self._read_only_profile):
                self._show_panel_positioned()
            self._start_main_runtime()
        if enable_runtime_callbacks:
            self.root.after(50, self._show_data_recovery_notice)

    def _ensure_main_gui(self) -> None:
        """Build the panel only when it is needed, on the Tk thread."""
        if self._main_gui_ready:
            return
        self._build_gui()
        enable_keyboard_navigation(self.root)
        self._main_gui_ready = True
        self._view_waiting_first_paint = True
        generation = self._view_warmup_generation
        self._view_warmup_after_id = self.root.after_idle(self._schedule_after_first_paint, generation)
        self.root.bind("<Map>", self._resume_view_warmup_on_map, add="+")
        self.root.bind("<Unmap>", self._support_panel_unmapped, add="+")
        self.root.bind("<FocusIn>", self._support_panel_focused, add="+")
        pending_milestone = next_unseen_milestone(self.stats.snapshot())
        if pending_milestone and not self._read_only_profile:
            self._queue_milestone(pending_milestone)

    def _start_main_runtime(self) -> None:
        if self._main_runtime_started or self._closing or getattr(self, "_updating", False):
            return
        self._main_runtime_started = True
        if self.started_from_autostart and not self._read_only_profile and not self._first_run_pending:
            self.root.withdraw()
            if self.config.get("autorun", {}).get("start_timer_on_launch", True):
                self.root.after(100, self._start_autorun_timer)
        if self._tray_enabled:
            self._setup_tray()
        self.start_background_services_if_allowed()
        if self._runtime_callbacks_enabled:
            self._schedule_tick()

    def _start_autorun_timer(self) -> None:
        self.start_timer(show_choice_dialog=False)
        if self.is_running:
            self._prepare_break_assets()

    def _show_main_after_onboarding(self) -> None:
        self._ensure_main_gui()
        self._show_panel_positioned()
        self._start_main_runtime()

    def _show_data_recovery_notice(self) -> None:
        from tkinter import messagebox

        notices = []
        for manager, key in ((self.config_manager, "recovery_config"), (self.stats, "recovery_stats")):
            if manager.recovery_path is not None:
                notices.append(self._text(key).format(path=manager.recovery_path))
        if notices:
            wizard = getattr(self, "first_run_wizard", None)
            parent = wizard if wizard is not None and wizard.winfo_exists() else self.root
            if parent is self.root:
                self._show_panel_positioned()
            self._messagebox("showwarning", self._text("recovery_title"), "\n\n".join(notices), parent=parent)

    # ---------- GUI ----------

    def _build_gui(self) -> None:
        self._initialize_settings_variables()
        wrapper = ctk.CTkFrame(self.root, fg_color="transparent")
        self.gui_wrapper = wrapper
        wrapper.pack(fill="both", expand=True, padx=22, pady=(8, 2))

        self._build_header(wrapper)

        self.tabview = ctk.CTkTabview(wrapper, width=0, height=0, corner_radius=6, command=self._on_tab_selected)
        self._tab_corner_radius = self.tabview.cget("corner_radius")
        self.tabview.pack(fill="both", expand=True, pady=(6, 2))
        for tab in ("Status", "Statystyki", "Ustawienia"):
            self.tabview.add(tab)
        self._wire_tab_intent(self.tabview)

        self._build_status_tab()
        self._refresh_stats_labels()
        self._refresh_storage_notice()
        self.root.after(0, self._refresh_responsive_layout)

    def _on_tab_selected(self, *, already_stacked: bool = False) -> None:
        selected = self.tabview.get()
        previous = getattr(self, "_last_ready_main_tab", "Status")
        if previous == "Ustawienia" and selected != previous and not self._resolve_settings_navigation():
            self._select_tab_immediately(self.tabview, previous)
            return
        self._view_request_callback = None
        if not self._main_view_ready(selected):
            self._request_prepared_view(selected)
            self.tabview.tab(selected).grid_remove()
            self._select_tab_immediately(self.tabview, self._last_ready_main_tab)
            self.tabview.tab(self._last_ready_main_tab).lift()
            return
        self._view_request = None
        self._release_view_prepaint(keep_mapped=True)
        if not already_stacked:
            self.tabview.tab(selected).lift()
        self.root.configure(cursor="")
        self._last_ready_main_tab = selected
        if selected != previous:
            self._hide_support_prompt()
        self._schedule_support_prompt()
        if selected == "Statystyki":
            self._refresh_stats_labels()
            if self.stats_view_var.get() == "Udostępnij":
                self.root.after_idle(self._prepare_visible_share)

    def _wire_tab_intent(self, tabview) -> None:
        # CTk suppresses its command for the already selected segment. Record
        # this real click/keyboard activation too: it cancels a deferred request.
        for name, button in tabview._segmented_button._buttons_dict.items():
            button.configure(command=lambda name=name: self._tab_button_intent(tabview, name))
        if tabview is self.tabview:
            tabview._segmented_button.configure(font=("Segoe UI", 15, "bold"))
        else:
            tabview._segmented_button.grid_forget()
        enable_keyboard_navigation(tabview._segmented_button)

    @staticmethod
    def _select_tab_immediately(tabview, name: str) -> None:
        # CTk 6.0.0 set() hides other tabs after 100 ms using a captured name.
        # That stale cleanup can hide a newer real click. Grid visited tabs in
        # the same cell and lift the selected one instead.
        # Keeping the others mapped avoids rebuilding their native surfaces.
        target = tabview.tab(name)
        current = tabview.get()
        focus = tabview.focus_get()
        old_tab = tabview.tab(current) if current and current != name else None
        ancestor = focus
        while ancestor is not None and ancestor is not old_tab:
            ancestor = getattr(ancestor, "master", None)
        if old_tab is not None:
            old_tab._breakkeeper_prepaint_hidden = True
        target._breakkeeper_prepaint_hidden = False
        tabview._current_name = name
        tabview._segmented_button.set(name)
        tabview._set_grid_current_tab()
        target.lift()
        if old_tab is not None and ancestor is old_tab:
            tabview._segmented_button._buttons_dict[name]._canvas.focus_set()

    def _tab_button_intent(self, tabview, name) -> None:
        leaving_settings = (tabview is self.tabview and tabview.get() == "Ustawienia" and name != "Ustawienia")
        changing_settings = (tabview is getattr(self, "settings_tabs", None) and tabview.get() != name)
        if (leaving_settings or changing_settings) and not self._resolve_settings_navigation():
            return
        if tabview.get() == name:
            self._view_request = self._view_request_callback = None
            self.root.configure(cursor="")
            return
        if tabview is self.tabview and not self._main_view_ready(name):
            self._request_prepared_view(name)
            return
        if changing_settings and self._SETTINGS_PARTS[name] not in self._prepared_views:
            self._request_prepared_view("Ustawienia", name)
            return
        self._select_tab_immediately(tabview, name)
        if tabview is self.tabview:
            self._on_tab_selected(already_stacked=True)
        else:
            self._on_settings_tab_selected(already_stacked=True)
        # Let the selected view paint before resuming unseen views.
        self._defer_background_view_warmup()

    def _ensure_stats_tab(self) -> None:
        if not self._stats_tab_ready:
            self._build_stats_tab()
        self._finish_view_build("stats-collection")
        self._finish_view_build("stats-share")

    _VIEW_FIRST_PAINT_DELAY_MS = 300
    _VIEW_ORDER = ("stats-overview", "settings-shell", "settings-basic",
                   "settings-appearance", "settings-advanced", "stats-collection", "stats-share", "stats-details")
    _STATS_PARTS = {"Przegląd": "stats-overview", "Osiągnięcia": "stats-collection", "Udostępnij": "stats-share"}
    _SETTINGS_PARTS = {"Najważniejsze": "settings-basic", "Wygląd": "settings-appearance", "Zaawansowane": "settings-advanced"}

    def _main_view_ready(self, name: str) -> bool:
        if name == "Status":
            return True
        required = "stats-overview" if name == "Statystyki" else "settings-basic"
        return required in self._prepared_views

    def _request_prepared_view(self, main: str, sub: str | None = None, callback=None) -> None:
        self._view_request = (main, sub)
        self._view_request_callback = callback
        self.root.configure(cursor="watch")
        # An explicit request takes priority over delayed background preparation.
        if self._view_warmup_after_id is not None:
            self.root.after_cancel(self._view_warmup_after_id)
            self._view_warmup_after_id = None
        self._schedule_view_warmup(0)

    def _on_settings_tab_selected(self, *, already_stacked: bool = False) -> None:
        selected = self.settings_tabs.get()
        previous = getattr(self, "_last_ready_settings_tab", "Najważniejsze")
        if selected != previous and not self._resolve_settings_navigation():
            self._select_tab_immediately(self.settings_tabs, previous)
            return
        self._view_request_callback = None
        if self._SETTINGS_PARTS[selected] not in self._prepared_views:
            self._request_prepared_view("Ustawienia", selected)
            self.settings_tabs.tab(selected).grid_remove()
            self._select_tab_immediately(self.settings_tabs, self._last_ready_settings_tab)
            self.settings_tabs.tab(self._last_ready_settings_tab).lift()
        else:
            self._view_request = None
            self._release_view_prepaint(keep_mapped=True)
            if not already_stacked:
                self.settings_tabs.tab(selected).lift()
            self.root.configure(cursor="")
            self._last_ready_settings_tab = selected

    def _defer_background_view_warmup(self, _event=None) -> None:
        # Let the current interaction finish before preparing unseen views. A card
        # explicitly requested by the user still takes priority.
        if getattr(self, "_view_request", None) is not None or getattr(self, "_view_warmup_after_id", None) is None:
            return
        self.root.after_cancel(self._view_warmup_after_id)
        self._view_warmup_after_id = None
        self._schedule_view_warmup(self._VIEW_FIRST_PAINT_DELAY_MS)


    def _schedule_view_warmup(self, delay_ms: int = 8) -> None:
        if (getattr(self, "_closing", False) or getattr(self, "_read_only_profile", False)
                or getattr(self, "_updating", False) or self.is_break
                or not getattr(self, "_main_gui_ready", False)
                or not self.root.winfo_viewable()
                or self._view_warmup_after_id is not None
                or all(part in self._prepared_views for part in self._VIEW_ORDER)):
            return
        generation = self._view_warmup_generation
        self._view_warmup_after_id = self.root.after(delay_ms, self._warm_view_step, generation)

    def _schedule_after_first_paint(self, generation: int) -> None:
        if generation != self._view_warmup_generation:
            return
        self._view_warmup_after_id = None
        self._restore_canvas_window_mapping()
        if all(part in self._prepared_views for part in self._VIEW_ORDER):
            self._view_waiting_first_paint = False
            return
        self._view_waiting_first_paint = True
        self._schedule_view_warmup(self._VIEW_FIRST_PAINT_DELAY_MS)

    def _resume_view_warmup_on_map(self, event) -> None:
        if event.widget is self.root:
            self._schedule_support_prompt()
        if event.widget is self.root and self._view_warmup_after_id is None and not self._closing:
            generation = self._view_warmup_generation
            self._view_warmup_after_id = self.root.after_idle(self._schedule_after_first_paint, generation)

    def _restore_canvas_window_mapping(self) -> None:
        # After withdraw/deiconify an obscured Tk Canvas can be mapped while its
        # embedded window remains unmapped until Expose. Request its normal
        # redraw without selecting the tab or draining Tk's idle queue.
        frames = [getattr(self, name, None) for name in
                  ("status_scroll", "stats_scroll", "settings_feedback_view")]
        frames.extend(getattr(self, "_settings_sections", {}).values())
        for frame in frames:
            if frame is None:
                continue
            canvas = frame._parent_canvas
            if (canvas.winfo_ismapped() and not frame.winfo_ismapped()
                    and canvas.winfo_width() > 1 and canvas.winfo_height() > 1):
                canvas.event_generate("<Expose>", x=0, y=0,
                                      width=canvas.winfo_width(), height=canvas.winfo_height(),
                                      when="tail")

    def _cancel_view_warmup(self) -> None:
        self._view_warmup_generation += 1
        callback = self._view_warmup_after_id
        self._view_warmup_after_id = None
        if callback is not None:
            try:
                self.root.after_cancel(callback)
            except tk.TclError:
                pass
        self._release_view_prepaint()

    def _next_view_part(self) -> str | None:
        order = list(self._VIEW_ORDER)
        if self._view_request is not None:
            main, sub = self._view_request
            priority = (["stats-overview", self._STATS_PARTS.get(sub, "stats-overview")]
                        if main == "Statystyki" else ["settings-shell", self._SETTINGS_PARTS.get(sub or "Najważniejsze", "settings-basic")])
            order = priority + order
        elif self.tabview.get() == "Statystyki" and "stats-overview" in self._prepared_views:
            # Once the user has opened statistics, prepare its next reachable
            # view before unrelated settings sections, still in bounded steps.
            order = ["stats-collection", "stats-share"] + order
        return next((part for part in order if part not in self._prepared_views), None)

    def _prime_view_frame(self, frame, cover) -> None:
        if frame is cover or cover.winfo_width() < 2 or cover.winfo_height() < 2:
            return
        # Only sibling tab frames are staged; never the scrollable frame/canvas.
        # Physical Tk coordinates avoid double scaling CTk's place wrapper.
        frame.tk.call("place", frame._w, "-x", cover.winfo_x(), "-y", cover.winfo_y(),
                      "-width", cover.winfo_width(), "-height", cover.winfo_height())
        frame.tk.call("lower", frame._w, cover._w)
        frame._breakkeeper_prepaint_hidden = True
        self._view_prepaint[frame] = self._view_warmup_generation

    def _prime_view_part(self, part: str) -> None:
        main = "Ustawienia" if part.startswith("settings-") else "Statystyki"
        current = self.tabview.get()
        if current != main:
            self._prime_view_frame(self.tabview.tab(main), self.tabview.tab(current))
        if part.startswith("settings-") and hasattr(self, "settings_tabs"):
            current_sub = self.settings_tabs.get()
            for name in self.settings_tabs._name_list:
                if name != current_sub:
                    self._prime_view_frame(self.settings_tabs.tab(name), self.settings_tabs.tab(current_sub))
        self._restore_canvas_window_mapping()

    def _release_view_prepaint(self, *, keep_mapped: bool = False) -> None:
        for frame, generation in tuple(self._view_prepaint.items()):
            try:
                # A real selection can replace the temporary place with grid/
                # pack. Cleanup owns only place, never that user's selection.
                if frame.winfo_exists() and frame.winfo_manager() == "place":
                    if keep_mapped:
                        continue
                    frame.place_forget()
            except tk.TclError:
                pass
            self._view_prepaint.pop(frame, None)
            frame._breakkeeper_prepaint_hidden = False

    def _painted_view_steps(self, part, factory):
        yield from factory()
        # Keep the real mapped geometry alive for an event-loop turn after the
        # last group. Otherwise fast construction can unmap before its first draw.
        yield "paint"
        if part == "stats-collection":
            while not getattr(self, "_synchronous_view_build", False) and self.root.winfo_viewable() and any(
                row.winfo_width() <= 1 or not row.winfo_ismapped()
                for row in self._achievement_rows.values()
            ):
                yield "paint"

    def _advance_view_part(self, part: str) -> bool:
        if part in self._prepared_views:
            return False
        if part not in self._view_builders:
            factory = {"stats-overview": self._stats_overview_steps,
                       "stats-collection": self._stats_collection_steps,
                       "stats-share": self._stats_share_steps,
                       "stats-details": self._stats_details_steps,
                       "settings-shell": self._settings_shell_steps,
                       "settings-basic": self._settings_basic_steps,
                       "settings-appearance": self._settings_appearance_steps,
                       "settings-advanced": self._settings_advanced_steps}[part]
            self._view_builders[part] = self._painted_view_steps(part, factory)
        if part != "stats-details":
            self._prime_view_part(part)
        try:
            return next(self._view_builders[part]) == "paint"
        except StopIteration:
            self._view_builders.pop(part)
            self._prepared_views.add(part)
            if part == "stats-details":
                # The collapsed rows do not affect any visible geometry.
                self._refresh_stats_labels()
                return False
            self._stats_tab_ready = "stats-overview" in self._prepared_views
            self._release_view_prepaint(keep_mapped=True)
            if part == "settings-shell":
                self._settings_compact_layout = None
                enable_keyboard_navigation(self.tabview.tab("Ustawienia"))
                enable_keyboard_navigation(self.settings_nav)
            if part in {"stats-overview", "stats-collection"}:
                self._refresh_stats_labels()
            if part in {"stats-overview", "stats-collection", "settings-basic", "settings-appearance", "settings-advanced"}:
                target = (self.stats_collection if part == "stats-collection" else self.stats_overview) if part.startswith("stats-") else self._settings_sections[{
                    "settings-basic": "Najważniejsze", "settings-appearance": "Wygląd", "settings-advanced": "Zaawansowane"}[part]]
                enable_keyboard_navigation(target)
            if part == "stats-share":
                enable_keyboard_navigation(self.share_actions)
            self._refresh_responsive_layout()
            self._reveal_requested_view()
            if part == "stats-collection":
                self._sync_stats_view_mapping()
        return False

    def _reveal_requested_view(self) -> None:
        if self._view_request is None:
            return
        main, sub = self._view_request
        required = self._STATS_PARTS.get(sub, "stats-overview") if main == "Statystyki" else self._SETTINGS_PARTS.get(sub or "Najważniejsze", "settings-basic")
        if required not in self._prepared_views:
            return
        self._release_view_prepaint(keep_mapped=True)
        callback = self._view_request_callback
        self._view_request = self._view_request_callback = None
        self.root.configure(cursor="")
        if self.tabview.get() != main:
            self._hide_support_prompt()
        self._select_tab_immediately(self.tabview, main)
        self._last_ready_main_tab = main
        if main == "Statystyki" and self.stats_view_var.get() == "Udostępnij":
            self.root.after_idle(self._prepare_visible_share)
        if main == "Ustawienia":
            selected = sub or "Najważniejsze"
            self._select_tab_immediately(self.settings_tabs, selected)
            self._last_ready_settings_tab = selected
        elif sub is not None:
            self._show_stats_view(sub)
        self._release_view_prepaint(keep_mapped=True)
        if callback is not None:
            callback()
        self._schedule_support_prompt()

    def _warm_view_step(self, generation: int) -> None:
        if generation != self._view_warmup_generation or self._closing:
            return
        self._view_warmup_after_id = None
        if (self.is_break or getattr(self, "_updating", False) or self._read_only_profile
                or not self.root.winfo_viewable()):
            self._release_view_prepaint(keep_mapped=True)
            return  # Existing timer/return path resumes preparation; no idle poll.
        self._view_waiting_first_paint = False
        # Batch cheap assignments/pack calls, but yield before accumulating
        # several costly constructors (CTkScrollbar flushes idle internally).
        requested = self._view_request is not None
        deadline = time.perf_counter() + .002
        while time.perf_counter() < deadline:
            part = self._next_view_part()
            if part is None:
                break
            waiting_for_paint = self._advance_view_part(part)
            if requested and self._view_request is None:
                # Paint the requested view and handle input before prewarming
                # unrelated widgets. A new click can bypass this delay.
                self._schedule_view_warmup(self._VIEW_FIRST_PAINT_DELAY_MS)
                return
            if waiting_for_paint:
                break
        self._schedule_view_warmup()

    def _finish_view_build(self, name: str) -> None:
        previous = getattr(self, "_synchronous_view_build", False)
        self._synchronous_view_build = True
        try:
            self._finish_view_build_without_paint(name)
        finally:
            self._synchronous_view_build = previous

    def _finish_view_build_without_paint(self, name: str) -> None:
        # Explicit synchronous preparation is kept for internal tooling/tests;
        # normal tab clicks always use bounded asynchronous preparation above.
        parts = ({"Ustawienia": ("settings-shell", "settings-basic", "settings-appearance", "settings-advanced"),
                  "Statystyki": ("stats-overview", "stats-collection", "stats-share")}.get(name, (name,)))
        for part in parts:
            if part.startswith("settings-") and part != "settings-shell" and "settings-shell" not in self._prepared_views:
                self._finish_view_build("settings-shell")
            if part in {"stats-collection", "stats-share", "stats-details"} and "stats-overview" not in self._prepared_views:
                self._finish_view_build("stats-overview")
            while part not in self._prepared_views:
                self._advance_view_part(part)
        self._release_view_prepaint()

    def _refresh_storage_notice(self) -> None:
        text = self._text("stats_save_pending") if self.stats.save_error else ""
        if text != getattr(self, "_stats_save_notice", None):
            self._stats_save_notice = text
            self.stats_save_lbl.configure(text=text)
            if text:
                self.stats_save_lbl.pack(fill="x", pady=(6, 0))
                if getattr(self, "_main_runtime_started", False) and self._background_services_enabled:
                    self._queue_issue_notice("Nie zapisano statystyk", "Sprawdź wolne miejsce na dysku.",
                                             "Ponów zapis", self.stats.retry_pending_save, key="stats_save")
            elif getattr(self, "_bubble_pending_issue", None) and self._bubble_pending_issue[-1] == "stats_save":
                self._bubble_pending_issue = None
                self.stats_save_lbl.pack_forget()
            else:
                self.stats_save_lbl.pack_forget()

    def _add_tooltip(self, widget: tk.Misc, text: str) -> None:
        self._tooltips.append(ToolTip(widget, text))

    def _text(self, key: str) -> str:
        return display_text(self.ui_text.get(key, key))

    def _load_stop_messages(self) -> list[str]:
        data = read_content_json("stop_messages.json", self.content_language)
        messages = data.get("messages", [])
        if isinstance(messages, list):
            clean = [str(item).strip() for item in messages if str(item).strip()]
            if clean:
                return clean
        return STOP_MESSAGES[:]

    def _on_root_configure(self, event: tk.Event) -> None:
        if getattr(self, "_view_waiting_first_paint", False) and getattr(self, "_main_gui_ready", False):
            path = str(event.widget)
            if (event.widget is self.root or path.startswith(str(self._header))
                    or path.startswith(str(self.tabview.tab(self.tabview.get())))):
                callback = self._view_warmup_after_id
                if callback is not None:
                    self.root.after_cancel(callback)
                    self._view_warmup_after_id = None
                self._schedule_view_warmup(self._VIEW_FIRST_PAINT_DELAY_MS)
        if getattr(event, "widget", None) is self.root:
            self._refresh_responsive_layout(int(getattr(event, "width", self.root.winfo_width())))

    def _refresh_header_layout(self, _event=None) -> None:
        if not hasattr(self, "_header_link"):
            return
        width = self._header.winfo_width()
        if width <= 1:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        logical_width = int(width / scale)
        compact = getattr(self, "_compact_layout", False)
        if logical_width < 430:
            logo_width, link_text, title_size, padding = 64, f"v{self.brand.app_version}", 16, 6
        elif compact:
            logo_width, link_text, title_size, padding = 82, f"v{self.brand.app_version}", 18, 8
        elif logical_width < 620:
            logo_width, link_text, title_size, padding = 92, f"v{self.brand.app_version}", 18, 8
        else:
            logo_width, link_text, title_size, padding = 116, f"v{self.brand.app_version}", 20, 12
        layout = (logo_width, link_text, title_size, padding)
        if layout == getattr(self, "_header_layout_state", None):
            return
        self._header_layout_state = layout
        if self._header_logo_image is not None:
            self._header_logo_image.configure(
                size=(logo_width, int(logo_width * self._header_logo_aspect))
            )
            self._header_logo_label.pack_configure(padx=(0, padding))
        self._refresh_update_controls()
        self._header_title_label.configure(font=("Segoe UI", title_size + (3 if logical_width >= 480 else 0), "bold"))

    def _refresh_responsive_layout(self, width: int | None = None) -> None:
        self._refresh_vertical_layout()
        if not hasattr(self, "stats_content"):
            return
        try:
            available = int((width or self.root.winfo_width()) / ctk.ScalingTracker.get_widget_scaling(self.root))
        except tk.TclError:
            return
        content_width = stats_content_width(available)
        if self.stats_content.cget("width") != content_width:
            self.stats_content.configure(width=content_width)
        for label_name in ("week_summary_lbl", "level_summary_lbl",
                           "stats_insight_lbl", "share_status_lbl", "snooze_observations_lbl",
                           "collection_counts_lbl"):
            label = getattr(self, label_name, None)
            if label is not None:
                self._wrap_label_text(label)
        if hasattr(self, "share_textbox"):
            share_width = max(1, content_width - 36)
            if self.share_textbox.cget("width") != share_width:
                self.share_textbox.configure(width=share_width)
        self._layout_stats_cards(stats_card_columns(available))

    def _sync_after_scaling(self):
        if self._closing or not self._main_gui_ready:
            return
        self._sync_status_buttons()
        self._refresh_update_controls()
        self._fit_status_scrollbar()
        if hasattr(self, "settings_tabs"):
            self.settings_tabs._segmented_button.grid_forget()
            self._fit_settings_navigation()
        if hasattr(self, "autorun_disable_btn") and self._package_update_status != "unpackaged":
            self.autorun_disable_btn.grid_forget()

    def _refresh_vertical_layout(self) -> None:
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        window_scale = ctk.ScalingTracker.get_window_scaling(self.root)
        if (scale, window_scale) != self._layout_scaling:
            self._layout_scaling = (scale, window_scale)
            self.root.after_idle(self._sync_after_scaling)
            # CTk rescales the original logical minimum and temporarily locks
            # min=max to the enlarged window. Refit public bounds to this display.
            width = max(320, int((self.root.winfo_screenwidth() - 40) / window_scale))
            height = max(240, int((self.root.winfo_screenheight() - 80) / window_scale))
            self.root.minsize(min(APP_MIN_WIDTH, width), min(APP_MIN_HEIGHT, height))
            self.root.maxsize(width, height)
            target_width = min(width, int(self.root.winfo_width() / window_scale))
            target_height = min(height, int(self.root.winfo_height() / window_scale))
            self.root.geometry(f"{target_width}x{target_height}")
        compact = self.root.winfo_height() / scale < 560
        if compact != getattr(self, "_compact_layout", None):
            self._compact_layout = compact
            # Keep the primary action above the fold even on the smallest clamped
            # display. Reduce spacing, not the readable counter/body type.
            self.status_greeting_lbl.configure(height=20 if compact else 28)
            self._fit_status_scrollbar()
            self.timer_caption_lbl.pack_configure(pady=(0 if compact else 38, 0))
            self.time_left_lbl.pack_configure(pady=(0, 6 if compact else 26))
            self.gui_wrapper.pack(fill="both", expand=True, padx=8 if compact else 22, pady=3 if compact else (8, 2))
            self.tabview.pack(fill="both", expand=True, pady=0 if compact else (6, 2))
            self.tabview.configure(corner_radius=0 if compact else self._tab_corner_radius)
            self._refresh_header_layout()
        if "settings-shell" not in getattr(self, "_prepared_views", set()):
            return
        if compact == getattr(self, "_settings_compact_layout", None):
            return
        self._settings_compact_layout = compact
        self.settings_tabs.grid(row=int(getattr(self, "_nav_compact", False)), column=1, sticky="nsew", padx=2 if compact else 6, pady=0)
        self.settings_tabs.configure(corner_radius=0 if compact else self._settings_tab_corner_radius)
        for name, frame in self._settings_sections.items():
            # CTkScrollableFrame.pack redirects to its outer frame; Tk's inherited
            # pack_configure would detach the scroll content from its canvas.
            frame.pack(fill="both", expand=True, padx=2 if compact else 6, pady=2 if compact else 4)
            frame.configure(corner_radius=0 if compact else self._settings_section_corners[name])
        self.settings_tabs._segmented_button.grid_forget()
        self.settings_footer.grid(row=2, column=0, columnspan=2, sticky="ew", padx=4 if compact else 8, pady=(0, 2))
        self.save_settings_btn.configure(text="Zapisz zmiany", width=180)
        self._fit_settings_feedback()

    def _fit_settings_feedback(self, _event=None) -> None:
        if not hasattr(self, "settings_feedback_lbl"):
            return
        self._wrap_label_text(self.settings_feedback_lbl)
        if self.settings_feedback_lbl.cget("text"):
            self.settings_feedback_lbl.pack(fill="x", pady=(4, 0))
        else:
            self.settings_feedback_lbl.pack_forget()

    def _wrap_label_text(self, label: ctk.CTkLabel | SettingsText, maximum: int | None = None) -> None:
        """Wrap to allocated logical width, including layout changes after scrolling."""
        physical_width = label.winfo_width()
        if physical_width <= 1:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(label)
        wrap = max(1, int(physical_width / scale) - 4)
        if maximum is not None:
            wrap = min(maximum, wrap)
        if label.cget("wraplength") != wrap:
            label.configure(wraplength=wrap)

    def _build_header(self, parent: ctk.CTkFrame) -> None:
        header = ctk.CTkFrame(parent, fg_color="transparent")
        self._header = header
        self._header_logo_image = None
        header.pack(fill="x")

        logo_path = ASSETS_DIR / self.brand.logo_file
        if logo_path.exists():
            try:
                file_info = logo_path.stat()
                pil_img = Image.open(logo_path)
                ratio = 116 / max(1, pil_img.width)
                image = ctk.CTkImage(pil_img, size=(116, int(pil_img.height * ratio)))
                self._header_logo_image = image
                self._header_logo_source = (logo_path, file_info.st_mtime_ns, file_info.st_size)
                self._header_logo_aspect = pil_img.height / max(1, pil_img.width)
                logo_lbl = ctk.CTkLabel(header, image=image, text="", cursor="hand2")
                self._header_logo_label = logo_lbl
                logo_lbl.pack(side="left", padx=(0, 12), pady=2)
                logo_lbl.bind("<Button-1>", lambda _e: self._open_tracked_link(self.brand.homepage_url, "header_logo"))
            except Exception:
                pass

        self._header_title_label = ctk.CTkButton(
            header, text=display_text(self.brand.app_name), font=("Segoe UI", 20, "bold"),
            fg_color="transparent", hover=False, border_width=0, text_color=COLORS["text"],
            command=self.show_about_dialog, cursor="hand2", width=150)
        self._header_title_label._canvas.configure(takefocus=True)
        self._header_title_label.bind("<Return>", lambda _event: self.show_about_dialog())
        self._header_title_label.bind("<space>", lambda _event: self.show_about_dialog())
        self._add_tooltip(self._header_title_label, "Otwiera informacje o wersji i trybie działania aplikacji.")
        self._header_title_label.place(relx=0.5, rely=0.5, anchor="center")
        link = ctk.CTkLabel(
            header,
            text=f"v{self.brand.app_version}",
            font=("Segoe UI", 12, "underline"),
            text_color=COLORS["accent_text"],
            cursor="hand2",
        )
        self._header_link = link
        link.pack(side="right")
        link.bind("<Button-1>", lambda _e: self._open_tracked_link(self.brand.project_url, "header_version"))
        header.bind("<Configure>", self._refresh_header_layout, add="+")

    def _about_details(self) -> str:
        mode = "wersja przenośna (portable)" if is_portable_mode() else "instalacja Windows"
        return f"{self.brand.app_name}\nWersja: {self.brand.app_version}\nTryb: {mode}\nStrona aplikacji: {self.brand.project_url}"

    def show_about_dialog(self) -> None:
        existing = getattr(self, "_about_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            existing.focus_force()
            return
        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        self._about_dialog = dialog
        apply_window_icon(dialog)
        dialog.title("O aplikacji — Przerywnik")
        dialog.geometry("440x340")
        dialog.resizable(False, False)
        dialog.transient(self.root)
        dialog._center_grab_requested = True
        ctk.CTkLabel(dialog, text="O aplikacji", font=("Segoe UI", 20, "bold")).pack(pady=(20, 10))
        ctk.CTkLabel(dialog, text=self._about_details(), wraplength=390, justify="left").pack(padx=24, pady=(0, 16))
        project = ctk.CTkButton(dialog, text="Otwórz stronę aplikacji", command=lambda: self._open_tracked_link(
            self.brand.project_url, "about_project"))
        project.pack(pady=(0, 10))
        contact = ctk.CTkButton(dialog, text="Napisz do nas", command=lambda: self._open_tracked_link(
            "https://eplecy.pl/kontakt/", "about_contact"))
        contact.pack(pady=(0, 10))
        close = ctk.CTkButton(dialog, text="Zamknij", command=dialog.destroy)
        close.pack()
        for button in (project, contact, close):
            button._canvas.configure(takefocus=True)
            def activate(_event, button=button):
                button.invoke()
                return "break"
            button.bind("<Return>", activate)
            button.bind("<space>", activate)
        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        dialog.protocol("WM_DELETE_WINDOW", dialog.destroy)
        self._center_owned_dialog(dialog)
        close._canvas.focus_set()

    def _prepare_initial_panel(self) -> None:
        # The window is already mapped at its final size, with opacity zero.
        # Prepaint the actual tab frames before revealing the Status panel.
        self._cancel_view_warmup()
        self._view_waiting_first_paint = False
        was_synchronous = getattr(self, "_synchronous_view_build", False)
        self._synchronous_view_build = True
        try:
            for part in self._VIEW_ORDER:
                while part not in self._prepared_views:
                    if self._advance_view_part(part):
                        self._restore_canvas_window_mapping()
                        self.root.update_idletasks()
        finally:
            self._synchronous_view_build = was_synchronous
        self._restore_canvas_window_mapping()
        self.root.update_idletasks()
        self.share_actions.place(x=0, y=0, relwidth=1)
        self.share_actions.lower(self.stats_overview)
        self.root.update_idletasks()
        self._start_share_prepare(synchronous=True)
        self._sync_stats_view_mapping()
        self._prepare_break_assets()

    def _show_panel_positioned(self) -> None:
        if (self._closing or getattr(self, "_updating", False)
                or self._panel_positioning):
            return
        wizard = getattr(self, "first_run_wizard", None)
        if wizard is not None and wizard.winfo_exists():
            return
        if self.root.state() == "normal" and getattr(self, "_panel_position_ready", False):
            return
        self._panel_positioning = True
        try:
            self.root.attributes("-alpha", 0)
            self.root.deiconify()
            self.root.update_idletasks()
            if not getattr(self, "_panel_boot_shown", False):
                self._panel_position_ready = self._position_new_panel()
                if not self._panel_position_ready:
                    self.root.geometry("+0+0")
                    self.root.update_idletasks()
                if getattr(self, "_main_gui_ready", False) and not self._read_only_profile:
                    self._prepare_initial_panel()
            if not self._closing and not getattr(self, "_updating", False):
                self.root.attributes("-alpha", 1)
                self._panel_boot_shown = True
        finally:
            self._panel_positioning = False

    def _position_new_panel(self) -> bool:
        monitors = placement.get_work_areas()
        if not monitors:
            return False
        monitor = next((item for item in monitors if item.primary), monitors[0])
        hwnd = self.root.winfo_id()
        if not placement.center_window(hwnd, monitor):
            return False
        self.root.update_idletasks()
        outer_handle = placement.root_window_handle(hwnd)
        tracker = ctk.ScalingTracker
        known_dpi = tracker.window_dpi_scaling_dict.get(self.root)
        if known_dpi is not None:
            current_dpi = tracker.get_window_dpi_scaling(self.root)
            if current_dpi > 0 and current_dpi != known_dpi:
                tracker.window_dpi_scaling_dict[self.root] = current_dpi
                self.root.block_update_dimensions_event()
                try:
                    tracker.update_scaling_callbacks_for_window(self.root)
                finally:
                    self.root.unblock_update_dimensions_event()
                self.root.update_idletasks()
        outer = placement.window_rect(outer_handle)
        scale = tracker.get_window_scaling(self.root)
        if outer is None or scale <= 0:
            return False
        border_width = max(0, outer.width - self.root.winfo_width())
        border_height = max(0, outer.height - self.root.winfo_height())
        available_width = max(1, int((monitor.work.width - border_width) / scale))
        available_height = max(1, int((monitor.work.height - border_height) / scale))
        self.root.minsize(min(APP_MIN_WIDTH, available_width), min(APP_MIN_HEIGHT, available_height))
        self.root.maxsize(available_width, available_height)
        self.root.geometry(f"{min(660, available_width)}x{min(820, available_height)}")
        self.root.update_idletasks()
        return bool(placement.center_window(hwnd, monitor))
    def _center_owned_dialog(self, dialog, *, primary: bool = False) -> None:
        dialog.attributes("-alpha", 0)
        dialog.deiconify()
        dialog.update_idletasks()
        monitors = placement.get_work_areas()
        if primary:
            monitor = next((item for item in monitors if item.primary), monitors[0] if monitors else None)
        else:
            parent = placement.capture_placement(self.root.winfo_id(), monitors)
            monitor = placement.choose_work_area(parent.rect, monitors) if parent else next(
                (item for item in monitors if item.primary), None)
        if monitor:
            placement.center_window(dialog.winfo_id(), monitor)
        dialog.attributes("-alpha", 1)
        if getattr(dialog, "_center_grab_requested", False):
            dialog.grab_set()

    def _messagebox(self, method: str, *args, **kwargs):
        parent = kwargs.setdefault("parent", self.root)
        with placement.centered_native_dialog(parent.winfo_id()):
            return getattr(messagebox, method)(*args, **kwargs)

    def request_close(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "_updating", False):
            return
        if self.config["appearance"].get("panel_close_action", "hide") == "quit":
            self.quit_app()
        else:
            self.minimize_to_tray()

    def quit_app(self, *, for_update: bool = False) -> None:
        if self._closing:
            return
        if not for_update and not self._resolve_settings_before_exit():
            return
        if self.stats.save_error and not self.stats.save(force=True):
            from tkinter import messagebox

            self.root.deiconify()
            if not self._messagebox("askyesno",
                self._text("stats_save_title"),
                self._text("stats_save_exit"),
                parent=self.root,
                default="no",
            ):
                self._refresh_storage_notice()
                return
        self._closing = True
        if hasattr(self, "_view_warmup_after_id"):
            self._cancel_view_warmup()
        self._service_wakeup.set()
        self.is_running = False
        self.timer_engine.stop()
        if self._tick_after_id is not None:
            try:
                self.root.after_cancel(self._tick_after_id)
            except tk.TclError:
                pass
            self._tick_after_id = None
        self._close_break_windows()
        for window in tuple(self.overlay_windows):
            self._destroy_overlay(window)
        if self.tray_icon:
            self.tray_icon.stop()
        self.root.quit()

    def activate_after_update(self, resume: dict, *, recovered: bool = False) -> None:
        """Called once by bootstrap, after the helper's durable COMMIT."""
        if getattr(self, "_update_activated", False) is True:
            return
        self._update_activated = True
        self._read_only_profile = False
        self._schedule_view_warmup()
        self.config_manager.read_only = False
        self.stats.read_only = False
        self.telemetry.read_only = False
        self.stats.mark_app_opened()
        self.timer_engine.restore(TimerSnapshot.from_update_resume(resume))
        self.is_running = self.timer_engine.state != TimerState.STOPPED
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._reset_notification_tracking()
        self._session_started_monotonic = self.timer_engine.clock()
        self._afk_start_time = self.timer_engine.clock()
        self._telemetry_runtime_enabled = True
        self._telemetry_event("gui_opened", stage="gui")
        self._telemetry_event("update_recovery" if recovered else "update_healthy", stage="recovery" if recovered else "health")
        self._background_services_enabled = True
        self._setup_tray()
        self.start_background_services_if_allowed()
        self._schedule_tick()
        self._refresh_autorun_status()
        self._refresh_update_result()
        self._sync_status_buttons()
        self._update_time_displays()
        self._set_status_feedback(text="Przywrócono poprzednią wersję. Ustawienia i dane pozostały." if recovered else "Aktualizacja ukończona. Możesz wrócić do pracy.")
        if not self.config.get("onboarding", {}).get("completed", False):
            self._maybe_ask_autorun_first_run()

    def _tracked_url(self, url: str, campaign: str) -> str:
        return normalize_url(url, campaign)

    def _open_tracked_link(self, url: str, campaign: str) -> None:
        self._open_link_safe(self._tracked_url(url, campaign))

    def _open_link_safe(self, url: str) -> bool:
        opened = False
        try:
            with external_launch_environment():
                opened = webbrowser.open(url)
            if opened:
                if self.is_break:
                    self._set_link_feedback("Link otwarty. Ekran przerwy zostaje na miejscu.")
                else:
                    self._set_link_feedback("Otworzyłem stronę aplikacji w przeglądarce.")
            else:
                self._set_link_feedback("Nie udało się otworzyć strony. Spróbuj później.")
        except Exception as exc:
            log_error("Nie udało się otworzyć linku z ekranu przerwy", exc)
            self._set_link_feedback("Nie udało się otworzyć strony. Spróbuj później.")
        if self.is_break:
            self._schedule_break_refocus()
        return bool(opened)

    def _set_link_feedback(self, text: str) -> None:
        feedback = getattr(self, "link_feedback_lbl", None)
        try:
            if feedback is not None and feedback.winfo_exists():
                feedback.config(text=text)
                if getattr(self, "is_break", False):
                    self._position_break_auxiliary()
                return
        except tk.TclError:
            pass
        status = getattr(self, "status_lbl", None)
        try:
            if status is not None and status.winfo_exists():
                self._set_status_feedback(text=text)
        except tk.TclError:
            pass

    def run(self) -> None:
        self.root.mainloop()
