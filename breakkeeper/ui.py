from __future__ import annotations

import os
import datetime as dt
import json
import math
import io
import queue
import shutil
import sys
import threading
import time
import uuid
import webbrowser
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import customtkinter as ctk
import tkinter as tk
from tkinter import filedialog, messagebox
from PIL import Image, ImageTk
from screeninfo import get_monitors

try:
    import winsound
except ImportError:  # pragma: no cover - poza Windowsem
    winsound = None

from .app_paths import ASSETS_DIR, LOG_FILE, SHARE_DIR, USER_DATA_DIR, is_portable_mode
from .app_icon import create_app_icon, apply_window_icon
from .accessibility import safe_break_background, validate_break_background
from .autorun import AutorunManager
from .brand_profile import BrandProfile, BrandProfileManager
from .config import ConfigManager, DEFAULT_CONFIG, validate_config, normalize_notification_times
from .content_policy import brand_material_due
from .content_loader import available_languages, load_ui_strings, read_content_json, sanitize_language
from .endpoints import endpoint_candidates
from .feed_client import FeedClient, active_between, normalize_url
from .logging_utils import log_error
from .image_cache import ResizedImageCache
from .milestones import Milestone, next_unseen_milestone, achievement_read_model, status_message
from . import native_tray
from .break_hotkey import HOTKEY_LABEL
from . import window_placement as placement
from .quote_repository import QuoteRepository
from . import protected_apps
from .share_card import build_share_text, export_share_card, render_share_card, next_share_template, polish_plural
from .social_share import share_url, platform_icon
from .external_launch import external_launch_environment
from .stats_summary import bucket, dashboard_summary
from .stats_store import StatsStore
from .runtime_continuity import RuntimeContinuity, SleepClockMonitor
from .timer_engine import TimerEngine, TimerEvent, TimerSnapshot, TimerState, FlowActivity
from .telemetry import DESCRIPTION as TELEMETRY_DESCRIPTION, TelemetryClient
from .update_checker import UpdateCheckResult, UpdateChecker, UpdateInfo, valid_version, is_newer_version
from .update_schedule import UpdateSchedule
from .win_utils import get_idle_seconds, get_resume_clocks, is_foreground_window_fullscreen, copy_image_to_clipboard, has_package_identity
from .wizard import FirstRunWizard
from .presets import (PRESETS, PRESET_LABELS, BHP_POLICY, BHP_SOURCE, EYE_CARE_DESCRIPTION,
                      apply_preset, effective_behavior, update_custom_times,
                      preset_options, save_user_profile, delete_user_profile, DuplicateProfileName, format_duration)

from .ui_palette import COLORS, SettingsRow, SettingsText, install_theme, display_text, enable_keyboard_navigation, navigation_focus_allowed, defer_owned_scrollbar_flush
from .stats_cards import StatsCards


def _private_rhythm_profile(config, key):
    return next((profile for profile in config.get("presets", {}).get("user_profiles", []) if profile["id"] == key), None)


def _panel_is_foreground(root) -> bool:
    if sys.platform != "win32":
        return bool(root.focus_displayof())
    import ctypes
    user = ctypes.windll.user32
    user.GetForegroundWindow.restype = ctypes.c_void_p
    return bool(user.GetForegroundWindow() == placement.root_window_handle(root.winfo_id()))


_IDLE_NOT_SAMPLED = object()
SYSTEM_RETURN_MODES = {
    "adaptive": "Dostosuj do długości odpoczynku",
    "continue": "Zachowaj pozostały czas",
    "restart": "Zacznij nowy blok",
}


DEFAULT_MATERIALS = [
    {
        "id": "checklista-zdrowego-biurka",
        "type": "material",
        "title": "Checklista Zdrowego Biurka",
        "text": "Jeśli jeszcze jej nie masz, odbierz checklistę i ustaw biurko tak, żeby mniej walczyć z własnym ciałem.",
        "action_text": "Odbierz checklistę",
        "action_link_key": "checklist_url",
        "requires_educational_disclaimer": True,
    },
    {
        "id": "koszulka-prostujaca",
        "type": "material",
        "title": "Koszulka Prostująca",
        "text": "Gdy ciało zapomina o postawie, Koszulka Prostująca może mu o niej przypominać w tle.",
        "action_text": "Zobacz Koszulkę Prostującą",
        "action_link_key": "product_url",
        "requires_mdr": True,
        "requires_educational_disclaimer": True,
    },
    {
        "id": "zdrowy-rytm-pracy",
        "type": "material",
        "title": "Polecana przerwa eplecy",
        "text": "Następne dwie minuty są dla oczu, barków i głowy. Komputer naprawdę da sobie radę.",
        "action_text": "Odwiedź eplecy.pl",
        "action_link_key": "homepage_url",
        "requires_educational_disclaimer": True,
    },
]

BRAND_ADS = [
    {
        "id": "native-checklista-biurka",
        "type": "quote",
        "category": "Materiał eplecy",
        "title": "Checklista Zdrowego Biurka",
        "text": "Krótka przerwa to dobry moment, żeby poprawić ustawienie biurka. Checklista pomaga zrobić to raz, porządnie.",
        "action_text": "Odbierz checklistę",
        "action_link_key": "checklist_url",
        "requires_educational_disclaimer": True,
    },
    {
        "id": "native-koszulka-prostujaca",
        "type": "quote",
        "category": "Materiał eplecy",
        "title": "Koszulka Prostująca",
        "text": "Timer przypomina o przerwach. Koszulka Prostująca może przypominać o postawie w tle.",
        "action_text": "Zobacz Koszulkę Prostującą",
        "action_link_key": "product_url",
        "requires_mdr": True,
        "requires_educational_disclaimer": True,
    },
    {
        "id": "native-ergonomia-pracy",
        "type": "quote",
        "category": "Polecana przerwa eplecy",
        "title": "Mniej walki z biurkiem",
        "text": "Monitor, krzesło i przerwy potrafią robić robotę. eplecy zbiera te małe rzeczy w jednym miejscu.",
        "action_text": "Sprawdź eplecy.pl",
        "action_link_key": "homepage_url",
        "requires_educational_disclaimer": True,
    },
    {
        "id": "native-zdrowy-rytm",
        "type": "quote",
        "category": "Polecana przerwa eplecy",
        "title": "Rytm wygrywa z heroicznym siedzeniem",
        "text": "Nie trzeba robić rewolucji. Wystarczy, że ciało dostaje kilka małych resetów dziennie.",
        "action_text": "Zobacz materiały eplecy",
        "action_link_key": "homepage_url",
        "requires_educational_disclaimer": True,
    },
]

STOP_MESSAGES = [
    "Ta myśl zostaje na ekranie. Teraz robimy właściwą przerwę.",
    "Koniec losowania. Komputer chwilę poczeka, serio.",
    "Wystarczy wybierania. Teraz dwie minuty bez negocjacji.",
]


APP_MIN_WIDTH = 620
APP_MIN_HEIGHT = 560
APP_MAX_CONTENT_WIDTH = 820
SETTINGS_FIELD_WIDTH = 380
SETTINGS_WRAP = 520



STATS_CARD_WIDTH = 184
STATS_CARD_HEIGHT = 126
TONE_LABELS = {
    "balanced": "Lekko i po ludzku",
    "humorous": "Z humorem",
    "serious": "Spokojnie i rzeczowo",
}
PANEL_AFTER_START_LABELS = {
    "hide": "Zawsze chowaj do zasobnika",
    "keep": "Zawsze zostawiaj panel",
}


ACHIEVEMENT_FAMILIES = {
    "breaks": "Ukończone przerwy", "time": "Czas dla siebie", "days": "Dni z przerwą",
    "streak": "Historia regularności", "share_cards": "Karty wyniku", "discoveries": "Odkrycia",
}


def achievement_collection_view(snapshot: dict) -> dict:
    """Pure UI horizon: earned history and only two upcoming goals per family."""
    model = achievement_read_model(snapshot)
    groups = {family: [] for family in ACHIEVEMENT_FAMILIES}
    pending = {}
    observations = []
    for source in model["entries"]:
        item = dict(source)
        if not item["reward_eligible"]:
            observations.append(item)
            continue
        family = "discoveries" if item["visibility"] == "secret" else item["family"]
        if not item["unlocked"] and family != "discoveries":
            pending[family] = pending.get(family, 0) + 1
            if pending[family] > 2:
                continue
        groups.setdefault(family, []).append(item)
    nearest = []
    for family in ("breaks", "time", "days"):
        item = next((item for item in groups[family] if not item["unlocked"]), None)
        if item:
            nearest.append(item)
    # Python's stable sort preserves catalog family order for ties.
    nearest.sort(key=lambda item: item["progress"] / item["threshold"], reverse=True)
    entries = tuple(item for group in groups.values() for item in group)
    discoveries = groups["discoveries"]
    return {
        "groups": {family: tuple(group) for family, group in groups.items()},
        "entries": entries, "nearest": tuple(nearest[:2]), "observations": tuple(observations),
        "unlocked_count": sum(item["unlocked"] for item in entries),
        "upcoming_count": sum(not item["unlocked"] and item["visibility"] != "secret" for item in entries),
        "discoveries_unlocked": sum(item["unlocked"] for item in discoveries),
        "discoveries_count": len(discoveries),
    }


def achievement_condition_text(item: dict) -> str:
    if item["visibility"] == "secret":
        return item["body"]
    target = item["threshold"]
    return {
        "breaks": f"Ukończone przerwy: {target}.", "time": f"Zebrany czas przerw: {target} min.",
        "days": f"Dni z ukończoną przerwą: {target}.",
        "streak": f"Najdłuższa seria dni z przerwą: {target}.",
        "share_cards": f"Utworzone karty wyniku: {target}.",
    }.get(item.get("family"), item["body"])


def get_safe_monitors(root: tk.Misc | None = None) -> list:
    try:
        monitors = list(get_monitors())
    except Exception:
        monitors = []
    if monitors:
        return monitors

    try:
        width = max(800, int(root.winfo_screenwidth())) if root else 1024
        height = max(600, int(root.winfo_screenheight())) if root else 768
    except Exception:
        width, height = 1024, 768
    return [SimpleNamespace(x=0, y=0, width=width, height=height, is_primary=True)]


def is_primary_monitor(monitor, index: int, monitors: list) -> bool:
    has_primary = any(bool(getattr(item, "is_primary", False)) for item in monitors)
    return bool(getattr(monitor, "is_primary", False)) or (index == 0 and not has_primary)


def clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def format_clock(seconds: int) -> str:
    safe_seconds = max(0, int(seconds))
    mins = safe_seconds // 60
    secs = safe_seconds % 60
    return f"{mins:02d}:{secs:02d}"


def format_break_credit(seconds: int) -> str:
    safe_seconds = max(1, int(seconds))
    if safe_seconds < 60:
        return f"{safe_seconds} sek"
    return f"{safe_seconds // 60} min"


def app_window_size(screen_width: int, screen_height: int) -> tuple[int, int]:
    width_limit = max(APP_MIN_WIDTH, int(screen_width) - 40)
    height_limit = max(APP_MIN_HEIGHT, int(screen_height) - 80)
    width = min(width_limit, 660)
    height = min(height_limit, 820)
    return max(APP_MIN_WIDTH, width), max(APP_MIN_HEIGHT, height)


def stats_content_width(available_width: int) -> int:
    return max(1, min(int(available_width) - 58, APP_MAX_CONTENT_WIDTH))


def stats_card_columns(available_width: int) -> int:
    if available_width < 500:
        return 1
    if available_width < 660:
        return 2
    if available_width < 820:
        return 3
    return 4


def tray_status_text(is_running: bool, is_break: bool, work_seconds: int, break_seconds: int, ready_to_return: bool = False) -> str:
    if is_break:
        if ready_to_return:
            return "Przerwa gotowa: wciśnij ENTER"
        return f"Przerwa trwa: {format_clock(break_seconds)}"
    if is_running:
        return f"Do przerwy: {format_clock(work_seconds)}"
    return "Zacznij pracę"


def app_theme_mode(value: str) -> str:
    return {"light": "Light", "dark": "Dark", "system": "System"}.get(str(value).strip().lower(), "Light")


def app_theme_label(value: str) -> str:
    return {"light": "Jasny", "dark": "Ciemny", "system": "Systemowy"}.get(str(value).strip().lower(), "Jasny")


def app_theme_from_label(value: str) -> str:
    return {"Jasny": "light", "Ciemny": "dark", "Systemowy": "system"}.get(value, "light")


def tone_mode_label(value: str) -> str:
    return TONE_LABELS.get(str(value).strip().lower(), TONE_LABELS["balanced"])


def tone_mode_from_label(value: str) -> str:
    labels_to_modes = {label: mode for mode, label in TONE_LABELS.items()}
    return labels_to_modes.get(str(value).strip(), "balanced")


def panel_after_start_label(value: str) -> str:
    return PANEL_AFTER_START_LABELS.get(str(value).strip().lower(), PANEL_AFTER_START_LABELS["hide"])


def panel_after_start_from_label(value: str) -> str:
    labels_to_modes = {label: mode for mode, label in PANEL_AFTER_START_LABELS.items()}
    return labels_to_modes.get(str(value).strip(), "hide")


def should_check_updates_automatically(config: dict) -> bool:
    return bool(
        config.get("onboarding", {}).get("completed", False)
        and config.get("network", {}).get("update_checks_enabled", True)
    )


def brand_material_kind(item: dict | None) -> str:
    if not isinstance(item, dict):
        return "education"
    declared = str(item.get("content_kind", "")).strip().lower()
    fingerprint = " ".join(
        str(item.get(key, ""))
        for key in ("id", "text", "action_text", "action_link", "action_link_key")
    ).lower()
    if bool(item.get("requires_mdr", False)) or "product_url" in fingerprint or "koszulka" in fingerprint:
        return "promotion"
    if declared in {"education", "promotion"}:
        return declared
    if item.get("_remote_material") or item.get("_remote_quote"):
        return "promotion"
    return "education"


def should_fetch_remote_content(config: dict) -> bool:
    return bool(config.get("content", {}).get("remote_content_enabled", True))


def is_allowed_background_image(path: str) -> bool:
    if not str(path).strip():
        return True
    suffix = Path(path).suffix.lower()
    return suffix in {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def break_layout_metrics(monitor) -> dict[str, int]:
    width = max(800, int(getattr(monitor, "width", 1024)))
    height = max(600, int(getattr(monitor, "height", 768)))
    scale = max(0.70, min(1.42, min(width / 1920, height / 1080)))
    compact = height <= 720 or width <= 1000
    max_content_width = min(width - 48, 1480)
    max_content_height = min(height - 36, 1540)
    return {
        "compact": 1 if compact else 0,
        "content_width": clamp_int(int(width * (0.86 if compact else 0.66)), 520, max_content_width),
        "content_height": clamp_int(int(height * (0.88 if compact else 0.78)), 500, max_content_height),
        "context_font": clamp_int(int(17 * scale), 12, 24),
        "title_font": clamp_int(int(56 * scale), 34, 82),
        "quote_font": clamp_int(int(23 * scale), 16, 34),
        "timer_font": clamp_int(int(104 * scale), 66, 148),
        "instruction_font": clamp_int(int(23 * scale), 16, 32),
        "material_title_font": clamp_int(int(13 * scale), 10, 16),
        "material_body_font": clamp_int(int(13 * scale), 10, 16),
        "link_font": clamp_int(int(12 * scale), 10, 16),
        "legal_font": clamp_int(int(10 * scale), 8, 13),
        "hint_font": clamp_int(int(11 * scale), 8, 14),
        "gap_small": clamp_int(int(8 * scale), 5, 15),
        "gap_medium": clamp_int(int(20 * scale), 12, 36),
        "gap_large": clamp_int(int(34 * scale), 18, 58),
        "gap_xlarge": clamp_int(int(52 * scale), 28, 84),
        "snooze_width": clamp_int(int(210 * scale), 150, 260),
        "snooze_height": clamp_int(int(54 * scale), 42, 66),
        "snooze_font": clamp_int(int(16 * scale), 12, 18),
        "footer_logo_width": clamp_int(int(150 * scale), 90, 190),
        "footer_font": clamp_int(int(10 * scale), 8, 13),
    }


class ToolTip:
    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 450) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id = None
        self._window: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        try:
            self._after_id = self.widget.after(self.delay_ms, self._show)
        except tk.TclError:
            self._after_id = None

    def _show(self) -> None:
        if self._window or not self.text:
            return
        try:
            x = self.widget.winfo_rootx() + 18
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 8
        except tk.TclError:
            return
        self._window = tk.Toplevel(self.widget)
        self._window.wm_overrideredirect(True)
        self._window.wm_geometry(f"+{x}+{y}")
        label = tk.Label(
            self._window,
            text=self.text,
            justify="left",
            bg="#1f1f1f",
            fg="#f2f2f2",
            relief="solid",
            borderwidth=1,
            padx=9,
            pady=6,
            wraplength=280,
            font=("Segoe UI", 10),
        )
        label.pack()

    def _hide(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        if self._window:
            try:
                self._window.destroy()
            except tk.TclError:
                pass
            self._window = None

    def _cancel(self) -> None:
        if not self._after_id:
            return
        try:
            self.widget.after_cancel(self._after_id)
        except tk.TclError:
            pass
        self._after_id = None


class _SettingsTabview(ctk.CTkTabview):
    # The nested strip already sits below the main strip; CTk's default 10 px
    # outer top spacing otherwise stacks with both tab frames' padding.
    _outer_spacing = 2


class BreakEnforcerApp:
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
            logo_width, link_text, title_size, padding = 40, f"v{self.brand.app_version}", 16, 6
        elif compact:
            logo_width, link_text, title_size, padding = 48, f"v{self.brand.app_version}", 18, 8
        elif logical_width < 620:
            logo_width, link_text, title_size, padding = 52, f"v{self.brand.app_version}", 18, 8
        else:
            logo_width, link_text, title_size, padding = 90, f"v{self.brand.app_version}", 20, 12
        layout = (logo_width, link_text, title_size, padding)
        if layout == getattr(self, "_header_layout_state", None):
            return
        self._header_layout_state = layout
        if self._header_logo_image is not None:
            self._header_logo_image.configure(
                size=(logo_width, int(logo_width * self._header_logo_aspect))
            )
            self._header_logo_label.pack_configure(padx=(0, padding))
        self._header_link.configure(text=link_text)
        self._header_title_label.configure(font=("Segoe UI", title_size, "bold"))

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
        for label_name in ("stats_tagline_lbl", "week_summary_lbl", "level_summary_lbl",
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

    def _refresh_vertical_layout(self) -> None:
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        window_scale = ctk.ScalingTracker.get_window_scaling(self.root)
        if (scale, window_scale) != self._layout_scaling:
            self._layout_scaling = (scale, window_scale)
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
            self.status_greeting_lbl.pack_configure(pady=(0 if compact else 4, 0))
            self.timer_caption_lbl.pack_configure(pady=(0 if compact else 24, 0))
            self.time_left_lbl.pack_configure(pady=(0, 6 if compact else 18))
            self.gui_wrapper.pack(fill="both", expand=True, padx=8 if compact else 22, pady=3 if compact else (8, 2))
            self.tabview.pack(fill="both", expand=True, pady=0 if compact else (6, 2))
            self.tabview.configure(corner_radius=0 if compact else self._tab_corner_radius)
            self._refresh_header_layout()
        if "settings-shell" not in getattr(self, "_prepared_views", set()):
            return
        if compact == getattr(self, "_settings_compact_layout", None):
            return
        self._settings_compact_layout = compact
        self.settings_tabs.grid(row=0, column=0, sticky="nsew", padx=2 if compact else 6, pady=0)
        self.settings_tabs.configure(corner_radius=0 if compact else self._settings_tab_corner_radius)
        for name, frame in self._settings_sections.items():
            # CTkScrollableFrame.pack redirects to its outer frame; Tk's inherited
            # pack_configure would detach the scroll content from its canvas.
            frame.pack(fill="both", expand=True, padx=2 if compact else 6, pady=2 if compact else 4)
            frame.configure(corner_radius=0 if compact else self._settings_section_corners[name])
        self.settings_footer.grid(row=1, column=0, sticky="ew", padx=4 if compact else 8, pady=(0, 2))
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

    def _layout_stats_cards(self, columns: int | None = None) -> None:
        if not hasattr(self, "stats_grid"):
            return
        safe_columns = max(1, min(2, int(columns or 2)))
        if getattr(self, "_stats_columns", None) == safe_columns:
            return
        self._stats_columns = safe_columns
        self.stats_grid.set_columns(safe_columns)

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
                ratio = 90 / max(1, pil_img.width)
                image = ctk.CTkImage(pil_img, size=(90, int(pil_img.height * ratio)))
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
        self.update_footer.grid(row=1, column=0, sticky="ew")
        self.status_greeting_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 13),
                                              text_color=COLORS["muted"], height=28)
        self.status_greeting_lbl.pack(fill="x", padx=12, pady=(4, 0))
        self.timer_caption_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 15),
                                            text_color=COLORS["muted"], wraplength=460)
        self.timer_caption_lbl.pack(fill="x", padx=12, pady=(24, 0))
        self.time_left_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 56, "bold"),
                                        text_color=COLORS["accent_text"], height=76)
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
            self.status_buttons, text="Zakończ blok pracy", font=("Segoe UI", 13),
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
        self.custom_save_new_btn = ctk.CTkButton(actions, text="Zapisz jako nowy", width=125, command=lambda: self._save_custom_rhythm(as_new=True))
        self.custom_save_new_btn.pack(side="left", padx=3)
        ctk.CTkButton(actions, text="Anuluj", width=105, command=self._cancel_custom_rhythm).pack(side="left", padx=3)
        self.custom_rhythm_feedback = ctk.CTkLabel(self.custom_rhythm_frame, text="", text_color=COLORS["error"], wraplength=440)
        for entry in (self.custom_name_entry, self.custom_work_entry, self.custom_break_entry):
            entry.bind("<Return>", lambda _event: self._save_custom_rhythm())
            entry.bind("<Escape>", lambda _event: self._cancel_custom_rhythm())
        self.next_result_lbl = ctk.CTkLabel(tab, text="", font=("Segoe UI", 13),
                                         text_color=COLORS["muted"], wraplength=460)
        self.next_result_lbl.pack(fill="x", padx=12, pady=(0, 8))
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
        first, last = canvas.yview()
        needed = (self.status_scroll.winfo_reqheight() > canvas.winfo_height() + 1
                  or first > 0.001 or last < 0.999)
        scrollbar = self.status_scroll._scrollbar
        if needed and not scrollbar.winfo_manager():
            scrollbar.grid()
        elif not needed and scrollbar.winfo_manager():
            scrollbar.grid_remove()

    def _build_settings_tab(self) -> None:
        self._finish_view_build("Ustawienia")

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
        self.stats_heading.pack(fill="x", pady=(12, 0))
        yield
        self.stats_tagline_lbl = ctk.CTkLabel(self.stats_content, text="Małe przerwy, widoczny postęp.", text_color=COLORS["muted"], anchor="w")
        yield
        self.stats_tagline_lbl.pack(fill="x", pady=(0, 12))
        yield
        self.stats_view_var = ctk.StringVar(value="Przegląd")
        yield
        self.stats_view_buttons = self._stats_choice_row(self.stats_content, ("Przegląd", "Osiągnięcia", "Udostępnij"), "Przegląd", self._show_stats_view)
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
            ("today_breaks", "Przerwy dzisiaj", "Ukończone przerwy dzisiaj."),
            ("today_minutes", "Czas przerw dzisiaj", "Zebrany czas przerw w minutach."),
            ("week_breaks", "Przerwy w tygodniu", "Ukończone przerwy od poniedziałku."),
            ("week_minutes", "Czas przerw w tygodniu", "Zebrany czas przerw od poniedziałku."),
            ("break_day_streak", "Obecna passa", "Obecna seria kolejnych dni z ukończoną przerwą."),
            ("best_break_day_streak", "Najdłuższa passa", "Najdłuższa seria kolejnych dni z ukończoną przerwą."),
        ]
        yield
        self.stats_grid = StatsCards(self.stats_overview, labels, self._add_tooltip)
        self.stats_grid.pack(fill="x", pady=(0, 8))
        self.stat_labels = dict(self.stats_grid.values)
        yield
        self._layout_stats_cards(stats_card_columns(available_width))
        yield
        self.more_numbers_button = ctk.CTkButton(self.stats_overview, text="Więcej liczb - pokaż", fg_color=COLORS["secondary"], command=self._toggle_more_numbers)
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
        ctk.CTkButton(self.stats_overview, text="Zobacz osiągnięcia", command=lambda: self._show_stats_view("Osiągnięcia")).pack(fill="x", padx=4, pady=(8, 6))
        yield
        ctk.CTkButton(self.stats_overview, text="Podziel się wynikami", command=lambda: self._show_stats_view("Udostępnij")).pack(fill="x", padx=4, pady=(8, 4))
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
        for label in (self.stats_tagline_lbl, self.week_summary_lbl, self.level_summary_lbl,
                      self.stats_insight_lbl,
                      self.stats_tagline_lbl):
            label.bind("<Configure>", lambda _event, label=label: self._wrap_label_text(label), add="+")
        yield

    def _stats_share_steps(self):
        ctk.CTkLabel(self.share_actions, text="Podziel się wynikami", font=("Segoe UI", 20, "bold"), anchor="w").pack(fill="x", padx=4, pady=(0, 6))
        social_grid = ctk.CTkFrame(self.share_actions, fg_color="transparent")
        social_grid.pack(fill="x")
        social_grid.grid_columnconfigure((0, 1), weight=1, uniform="social")
        self._social_icon_images = {}
        for idx, platform in enumerate(("Facebook", "Instagram", "X", "LinkedIn")):
            icon = platform_icon(platform)
            self._social_icon_images[platform] = ctk.CTkImage(light_image=icon, dark_image=icon, size=(20, 20))
            button = ctk.CTkButton(social_grid, text=platform, image=self._social_icon_images[platform], compound="left",
                fg_color=COLORS["secondary"], command=lambda name=platform: self._share_to_platform(name))
            button.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=4, pady=2)
            self._add_tooltip(button, "Otwiera serwis w przeglądarce. Publikację potwierdzasz samodzielnie.")
        yield
        self.share_status_lbl = ctk.CTkLabel(self.share_actions, text="", font=("Segoe UI", 12), text_color=COLORS["muted"], wraplength=560)
        self.share_status_lbl.pack(fill="x", padx=4)
        self.share_textbox = ctk.CTkTextbox(self.share_actions, height=120, width=560, wrap="word")
        defer_owned_scrollbar_flush(self.share_textbox)
        self.share_textbox._textbox.configure(takefocus=lambda *_args: navigation_focus_allowed(self.share_textbox))
        self.share_textbox.pack(fill="x", padx=4, pady=(8, 0))
        self.share_textbox._textbox.bind("<<Modified>>", self._share_text_modified, add="+")
        self.share_textbox._textbox.bind("<Configure>", self._share_text_width_changed, add="+")
        self.share_textbox._textbox.edit_modified(False)
        yield
        text_actions = ctk.CTkFrame(self.share_actions, fg_color="transparent")
        text_actions.pack(fill="x", padx=4, pady=(4, 10))
        for label, command in (("Zmień tekst", self._randomize_share_text), ("Kopiuj tekst", self._copy_share_text)):
            ctk.CTkButton(text_actions, text=label, command=command).pack(side="left", expand=True, fill="x", padx=2)
        self.share_preview_lbl = ctk.CTkLabel(self.share_actions, text="Przygotowuję obraz…")
        self.share_preview_lbl.pack(fill="x", padx=4)
        self.share_preview_lbl.bind("<Configure>", self._resize_share_preview, add="+")
        yield
        image_actions = ctk.CTkFrame(self.share_actions, fg_color="transparent")
        image_actions.pack(fill="x", padx=4, pady=(6, 4))
        for label, action in (("Kopiuj obraz", self._copy_share_image), ("Zapisz obraz", self._save_share_image),
                              ("Otwórz folder", lambda: self.open_share_folder(self._share_image_path.parent))):
            ctk.CTkButton(image_actions, text=label, command=lambda action=action: self._queue_share_action(action)).pack(side="left", expand=True, fill="x", padx=2)
        yield
        self.share_status_lbl.bind("<Configure>", lambda _event: self._wrap_label_text(self.share_status_lbl), add="+")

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
            button = ctk.CTkButton(row, text=label, border_width=1, border_color=COLORS["border"], command=lambda label=label: command(label))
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
        row = ctk.CTkFrame(parent, border_width=1, border_color=COLORS["border"])
        row.pack(fill="x", pady=3)
        label_type = SettingsText if parent is getattr(self, "nearest_goals_frame", None) else ctk.CTkLabel
        state = "Zdobyte" if item["unlocked"] else "Do zdobycia"
        title = ("✓ " if item["unlocked"] else "? " if item["visibility"] == "secret" else "○ ") + item["title"]
        title_label = label_type(row, text=title, font=("Segoe UI", 13, "bold"), anchor="w", justify="left", wraplength=460)
        title_label.pack(fill="x", padx=12, pady=(8, 0))
        showing_detail = item["unlocked"] and item["id"] == getattr(self, "_presenting_milestone_id", None)
        if showing_detail:
            body_label = label_type(row, text=item["body"], anchor="w", justify="left",
                                     wraplength=460, text_color=COLORS["muted"])
            body_label.pack(fill="x", padx=12, pady=(2, 4))
            row._milestone_detail_widgets = (title_label, body_label)
        condition = achievement_condition_text(item)
        if not showing_detail or condition != item["body"]:
            label_type(row, text=condition, anchor="w", justify="left", wraplength=460, text_color=COLORS["muted"]).pack(fill="x", padx=12)
        if item["visibility"] != "secret" or item["unlocked"]:
            unit = " min" if item.get("family") == "time" else ""
            progress = item["progress"]
            # Historic unlocks may lack counter evidence: do not invent progress/date.
            text = state if item["unlocked"] else f"{progress} / {item['threshold']}{unit} - {state}"
            label_type(row, text=text, anchor="w", text_color=COLORS["accent_text"] if item["unlocked"] else COLORS["muted"]).pack(fill="x", padx=12, pady=(2, 6))
            if not item["unlocked"]:
                bar = ctk.CTkProgressBar(row, height=8)
                bar.set(progress / item["threshold"])
                bar.pack(fill="x", padx=12, pady=(0, 10))
        else:
            label_type(row, text="Jeszcze nieodkryte", anchor="w", text_color=COLORS["muted"]).pack(fill="x", padx=12, pady=(2, 8))
        row.bind("<Configure>", lambda event: self._wrap_achievement_row(row, event.width), add="+")
        return row

    def _wrap_achievement_row(self, row, physical_width: int) -> None:
        width = int(physical_width / ctk.ScalingTracker.get_widget_scaling(self.root)) - 28
        for child in row.winfo_children():
            if isinstance(child, (ctk.CTkLabel, SettingsText)):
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
        tab.grid_columnconfigure(0, weight=1)
        yield
        tab.grid_rowconfigure(0, weight=1)
        yield
        self.settings_tabs = _SettingsTabview(tab, width=0, height=0, corner_radius=6, command=self._on_settings_tab_selected)
        yield
        self._settings_tab_corner_radius = self.settings_tabs.cget("corner_radius")
        yield
        self.settings_tabs.grid(row=0, column=0, sticky="nsew", padx=6, pady=0)
        yield

        self._settings_sections = {}
        self._settings_section_corners = {}
        for name in self._SETTINGS_PARTS:
            self.settings_tabs.add(name)
        self._wire_tab_intent(self.settings_tabs)
        yield
        footer = ctk.CTkFrame(tab, fg_color="transparent")
        yield
        footer.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 2))
        yield
        self.settings_footer = footer
        yield
        self.settings_controls = ctk.CTkFrame(footer, fg_color="transparent")
        self.settings_controls.pack(fill="x")
        yield
        self.settings_actions = self.settings_controls
        self.save_settings_btn = ctk.CTkButton(self.settings_controls, text="Zapisz zmiany", width=180, command=self.save_settings)
        self.save_settings_btn.pack(anchor="center")
        self._add_tooltip(self.save_settings_btn, "Zapisuje zmiany ze wszystkich kart ustawień.")
        yield
        self.settings_dirty_lbl = ctk.CTkLabel(footer, text="", height=18, justify="center", anchor="center", text_color=COLORS["muted"])
        self.settings_feedback_lbl = ctk.CTkLabel(footer, text="", justify="center", anchor="center", wraplength=420)
        self.settings_feedback_lbl.bind("<Configure>", self._fit_settings_feedback, add="+")
        self._settings_changed()
        yield

    def _create_settings_section(self, name: str) -> ctk.CTkScrollableFrame:
        frame = ctk.CTkScrollableFrame(self.settings_tabs.tab(name), fg_color=COLORS["surface"])
        defer_owned_scrollbar_flush(frame)
        compact = self._settings_compact_layout
        self._settings_sections[name] = frame
        self._settings_section_corners[name] = frame.cget("corner_radius")
        if compact:
            frame.configure(corner_radius=0)
        frame.pack(fill="both", expand=True, padx=2 if compact else 6, pady=2 if compact else 4)
        return frame

    def _settings_basic_steps(self):
        frame = self._create_settings_section("Najważniejsze")
        yield
        SettingsText(frame, text="Czasy i powiadomienia", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(2, 8))
        self._section_hint(frame, "Profil ustawia rytm i przypomnienia. Odroczenia wybierasz niezależnie.")
        self.settings_preset_menu = ctk.CTkOptionMenu(frame, values=list(preset_options(self.config).values()), variable=self.settings_preset_var, command=self._edit_settings_preset, width=SETTINGS_FIELD_WIDTH)
        self.settings_preset_menu.pack(anchor="w", pady=8)
        self._entry(frame, "Nazwa własnego profilu", self.profile_name_var, "Do 40 znaków; pięć lokalnych profili. Zmiana gotowego rytmu zapisuje własny profil, nie zmienia wbudowanego.")
        self._switch(frame, "Zapisz jako nowy profil", self.profile_save_new_var, "Wyłączone: aktualizuj wybrany własny profil. Włączone: utwórz osobny profil z podaną nazwą.")
        self.delete_profile_btn = ctk.CTkButton(frame, text="Usuń wybrany własny profil", command=self._delete_settings_profile, width=240)
        self.delete_profile_btn.pack(anchor="w", pady=(2, 6))
        self._refresh_profile_delete_button()
        self.settings_profile_policy_lbl = self._section_hint(frame, "")
        yield
        self._entry(frame, "Okres pracy", self.work_time_var, "Po tym czasie zaczyna się przerwa.", unit="min")
        self._entry(frame, "Długość przerwy", self.break_time_var, "W profilu 20-20-20 przerwa trwa 20 sekund.", unit="min")
        yield
        self._entry(frame, "Przypomnienia przed przerwą", self.notif_var, "Czas pozostały do przerwy w sekundach, oddzielony przecinkami. 1200 to 20 min, 120 to 2 min, 30 to 30 s. Puste pole wyłącza przypomnienia.", full_width=True)
        self._section_hint(frame, "Podaj czas w sekundach, oddzielając wartości przecinkami. Puste pole wyłącza przypomnienia.")
        self._entry(frame, "Czas wyświetlania przypomnienia", self.notif_dur_var, "Jak długo wyświetlać mały komunikat.", unit="s")
        self._switch(frame, "Dźwięk przypomnień", self.sound_var, "Dźwięk towarzyszy włączonym przypomnieniom.")
        yield
        self._switch(frame, "Po przerwie automatycznie rozpocznij kolejny okres pracy", self.auto_close_break_var,
                     "Domyślnie wyłączone: po ukończeniu przerwy kliknij „Wracam do pracy” lub naciśnij Enter albo Esc.")
        self._behavior_preference_hint(frame, "auto_close_break_screen", self.auto_close_break_var,
            "Gdy opcja jest wyłączona, kolejny okres pracy zacznie się po kliknięciu „Wracam do pracy” (także Enter lub Esc).")
        self._section_hint(frame, "Sposób wyświetlania przerwy")
        mode_menu = ctk.CTkOptionMenu(frame, variable=self.break_mode_var, values=["Klasyczna przerwa", "Dyskretny licznik", "Pełny ekran bez blokowania"], width=SETTINGS_FIELD_WIDTH)
        mode_menu.pack(anchor="w", pady=(0, 8))
        self._add_tooltip(mode_menu, f"Pełny ekran przepuszcza wejście; {HOTKEY_LABEL} odkłada przerwę. Oba tryby bez blokowania kończą się automatycznie.")
        yield
        SettingsText(frame, text="Odroczenia przerwy", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(20, 8))
        self._entry(frame, "Krótkie odroczenie", self.snooze_short_var, "Pierwszy przycisk odroczenia podczas przerwy. Wspólne dla wszystkich rytmów.", unit="s")
        self._entry(frame, "Długie odroczenie", self.snooze_long_var, "Drugi przycisk oraz Esc podczas trwającej przerwy. W minutach, np. 5 lub 1,5. Po ukończeniu przerwy Esc wraca do pracy.", unit="min")
        ctk.CTkButton(frame, text="Przywróć domyślne czasy", height=38, width=220, fg_color=COLORS["secondary"], command=self.reset_time_settings).pack(anchor="w", pady=(8, 4))
        yield
        SettingsText(frame, text="Język aplikacji", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(20, 8))
        language_menu = ctk.CTkOptionMenu(frame, values=list(self.language_labels.keys()) or ["Polski"], variable=self.content_language_var, width=SETTINGS_FIELD_WIDTH)
        language_menu.pack(anchor="w", pady=(0, 10))
        self._add_tooltip(language_menu, "Język dostępnych treści aplikacji; nie wybiera tonu tekstów przerwy.")
        yield
        self._switch(frame, "Pokazuj punkty i poziomy rytmu", self.points_enabled_var, "Ukrycie punktów nie usuwa statystyk i osiągnięć.")
        SettingsText(frame, text="Po ręcznym uruchomieniu timera").pack(anchor="w", pady=(12, 4))
        menu = ctk.CTkOptionMenu(frame, values=list(PANEL_AFTER_START_LABELS.values()), variable=self.panel_after_start_var, width=SETTINGS_FIELD_WIDTH)
        menu.pack(anchor="w", pady=(0, 10))
        self._add_tooltip(menu, "Działanie panelu po kliknięciu Rozpocznij pracę. Przycisk X ma osobne ustawienie w Zaawansowanych.")
        self._bind_settings_wrapping()
        self._refresh_behavior_preference_hints()
        yield

    def _settings_appearance_steps(self):
        frame = self._create_settings_section("Wygląd")
        yield
        ctk.CTkLabel(frame, text="Wygląd aplikacji", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(2, 8))
        yield
        self._section_hint(frame, "Wybierz jasny, ciemny lub systemowy wygląd panelu.")
        yield
        theme_menu = ctk.CTkOptionMenu(frame, values=["Jasny", "Ciemny", "Systemowy"], variable=self.app_theme_var)
        yield
        theme_menu.configure(width=SETTINGS_FIELD_WIDTH)
        yield
        theme_menu.pack(anchor="w", pady=(0, 14))
        yield
        self._add_tooltip(theme_menu, "Zmienia wygląd głównego panelu. Ekran przerwy ma osobne ustawienia tła.")
        yield
        ctk.CTkButton(frame, text="Przywróć ustawienia aplikacji", height=38, width=240, fg_color=COLORS["secondary"], command=self.reset_app_settings).pack(anchor="w", pady=(6, 4))
        yield

        ctk.CTkLabel(frame, text="Wygląd przerwy", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(22, 8))
        yield
        self._section_hint(
            frame,
            "Ustaw tło i elementy ekranu przerwy.",
        )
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
        self.preview_state_caption.pack(side="left", padx=(0, 8))
        self.preview_state_menu = ctk.CTkOptionMenu(
            preview_options, values=["W trakcie", "Po ukończeniu"], variable=self.preview_state_var, width=150)
        self.preview_state_menu.pack(side="right")
        self._add_tooltip(self.preview_state_menu, "Wybierz ekran podczas odliczania albo po ukończeniu przerwy.")
        yield
        self.preview_btn = ctk.CTkButton(frame, text="Podgląd przerwy", command=self.trigger_test_break)
        self.preview_btn.pack(anchor="w", pady=(0, 12))
        self._add_tooltip(self.preview_btn, "Pokazuje bieżący wygląd bez zapisu zmian i statystyk. Podgląd trwa 10 sekund. Esc go zamyka.")
        yield

        self._bind_settings_wrapping()
        self._refresh_behavior_preference_hints()
        yield

    def _settings_advanced_steps(self):
        frame = self._create_settings_section("Zaawansowane")
        yield
        advanced_frame = frame
        ctk.CTkLabel(frame, text="Aktualizacje", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(2, 8))
        yield
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            status = (
                "Aktualizacje tej wersji obsługuje kanał, z którego ją zainstalowano."
                if self._package_update_status == "packaged" else
                "Nie można ustalić sposobu instalacji. Sprawdzanie aktualizacji w aplikacji jest niedostępne."
            )
            self._section_hint(frame, f"Zainstalowana wersja: {self.brand.app_version}. {status}")
            yield
        else:
            self._section_hint(
                frame,
                "Aplikacja sprawdza, czy jest nowa wersja, i zapyta przed instalacją.",
            )
            yield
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
                frame, text="Sprawdzimy dostępność na eplecy.pl. ZIP rozpakujesz do osobnego folderu; przechowuje własne ustawienia i dane.",
                wraplength=SETTINGS_WRAP, justify="left", anchor="w",
            )
            yield
            self.portable_status_lbl.pack(fill="x", pady=(0, 12))
            yield
        ctk.CTkLabel(frame, text="Bezczynność (AFK)", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(2, 8))
        yield
        self._section_hint(frame, "Kontroluj, czy timer ma reagować na to, że odchodzisz od biurka.")
        yield
        
        afk_sw = ctk.CTkSwitch(frame, text="Wstrzymuj timer podczas bezczynności (AFK)", variable=self.afk_enabled_var)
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
        self._section_hint(frame, "Odpoczynek musi trwać tyle, ile cała przerwa, lub uzupełnić przerwę, która już trwa.")
        yield
        ctk.CTkLabel(frame, text="Licznik pracy po odblokowaniu lub wznowieniu",
                     wraplength=SETTINGS_WRAP).pack(anchor="w", pady=(8, 2))
        yield
        ctk.CTkOptionMenu(frame, values=list(SYSTEM_RETURN_MODES.values()),
                          variable=self.system_return_mode_var, width=260).pack(anchor="w", pady=4)
        yield
        self._section_hint(frame, "Tryb dopasowany zachowuje czas po krótkiej blokadzie i zaczyna nowy blok po pełnym odpoczynku. Po powrocie masz co najmniej 30 s do przerwy.")
        yield

        ctk.CTkLabel(frame, text="Tryb prezentacji (Pełny ekran)", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(16, 8))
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
        self._section_hint(frame, "Chroniona jest aplikacja na pierwszym planie. Na spotkanie z przełączaniem okien wybierz Wstrzymaj pracę w zasobniku.")
        yield

        ctk.CTkLabel(frame, text="Skupienie", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(16, 8))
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

        ctk.CTkLabel(frame, text="Ochrona wzroku (Reguła 20-20-20)", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(16, 8))
        yield
        self._section_hint(frame, EYE_CARE_DESCRIPTION)
        yield
        eye_sw = ctk.CTkSwitch(frame, text="Powiadomienia o ochronie wzroku", variable=self.eye_care_enabled_var)
        yield
        eye_sw.pack(anchor="w", pady=6)
        yield
        self._add_tooltip(eye_sw, "Co 20 minut aktywnej pracy pokaże mały baner na górze ekranu informujący, żeby spojrzeć w dal na 20 sekund.")
        yield

        ctk.CTkLabel(frame, text="Uruchamianie z Windows", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(22, 8))
        yield
        self._section_hint(
            frame,
            "Najlepiej działa, gdy startuje sam po włączeniu komputera. Wtedy nie musisz pamiętać o aplikacji.",
        )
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
        ctk.CTkLabel(advanced_frame, text="Materiały eplecy", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(16, 8))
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
        self._section_hint(advanced_frame, "Każdy przełącznik ma osobny skutek. Podpis marki na ekranie przerwy ustawiasz w zakładce Wygląd.")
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

        yield from self._privacy_settings_steps(frame)

        self.update_result_lbl = ctk.CTkLabel(frame, text="", wraplength=SETTINGS_WRAP, justify="left", anchor="w")
        yield
        self.update_result_lbl.pack(fill="x", pady=(0, 8))
        yield
        self._refresh_update_result()
        yield
        ctk.CTkButton(frame, text="Otwórz lokalny dziennik", fg_color=COLORS["secondary"], command=self.open_local_log).pack(anchor="w", pady=(0, 12))
        yield
        self._section_hint(frame, "Dziennik pozostaje na tym komputerze. Ten przycisk go otwiera; niczego nie wysyła do eplecy.pl.")
        yield

        ctk.CTkLabel(frame, text="O aplikacji", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(14, 8))
        self._section_hint(frame, self._about_details())
        ctk.CTkButton(frame, text="Otwórz stronę aplikacji", height=36,
                      fg_color=COLORS["secondary"],
                      command=lambda: self._open_tracked_link(self.brand.project_url, "settings_project")).pack(anchor="w", pady=(0, 8))
        yield

        self._bind_settings_wrapping()
        self._refresh_behavior_preference_hints()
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
        if hasattr(self, "settings_dirty_lbl"):
            dirty = self.settings_dirty()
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

    def _build_privacy_settings(self, frame) -> None:
        for _step in self._privacy_settings_steps(frame):
            pass

    def _privacy_settings_steps(self, frame):
        ctk.CTkLabel(frame, text="Prywatność i rozwój aplikacji", font=("Segoe UI", 17, "bold")).pack(anchor="w", pady=(22, 8))
        yield
        self._section_hint(frame, "Diagnostyka jest nieaktywna. Możesz usunąć wcześniej wysłane dane; lokalne statystyki pozostaną.")
        yield
        self.telemetry_status_lbl = ctk.CTkLabel(frame, text="", wraplength=SETTINGS_WRAP, justify="left", anchor="w")
        yield
        self.telemetry_status_lbl.pack(fill="x", pady=(4, 8))
        yield
        ctk.CTkButton(frame, text="Usuń wysłane dane", fg_color=COLORS["secondary"], command=self.delete_telemetry_data).pack(anchor="w", pady=4)
        yield
        self._refresh_telemetry_status()
        yield

    @staticmethod
    def _feedback_choices() -> dict[str, str]:
        return {"Rytm jest w sam raz": "rhythm_ok", "Przerwy są za często": "too_often",
                "Przerwy są za rzadko": "too_rare", "Ekran przerwy wymaga poprawy": "screen",
                "Mam problem techniczny": "technical"}

    def _telemetry_dimensions(self) -> dict:
        behavior = effective_behavior(self.config)
        switches = (behavior.get("auto_close_break_screen", False), behavior.get("afk_enabled", True),
                    behavior.get("presentation_mode_enabled", True), self.config.get("sound_enabled", False),
                    bool(self.config.get("notifications_seconds_before", [])), behavior.get("eye_care_enabled", False),
                    self.config.get("appearance", {}).get("show_timer", True))
        preset = self.config.get("presets", {}).get("active", "custom")
        return {"features": sum(1 << bit for bit, value in enumerate(switches) if value),
                "preset": PRESETS[preset].telemetry if preset in PRESETS else "custom"}

    def _telemetry_event(self, event: str, **details) -> bool:
        return False

    def change_telemetry_choice(self) -> bool:
        enabled = bool(self.telemetry_enabled_var.get())
        was_enabled = self.telemetry.enabled
        success = self.telemetry.set_enabled(enabled, explicit=enabled)
        self.telemetry_enabled_var.set(self.telemetry.enabled)
        if success and enabled and not was_enabled:
            self._telemetry_event("gui_opened", stage="gui")
        self._refresh_telemetry_status()
        if not success:
            if self.telemetry.summary()["status"] == "delete_unverified":
                message = "Nie możemy potwierdzić usunięcia danych starszej zgody. Analityka pozostaje wyłączona. Ponów usunięcie; jeśli komunikat wróci, skontaktuj się z pomocą eplecy.pl."
            else:
                message = "Nie udało się utrwalić wyboru. Sprawdź status poniżej i dostęp do folderu danych. Jeśli oczekuje usunięcie danych, poczekaj na jego potwierdzenie."
            self._messagebox("showwarning", "Wybór nie został zapisany", message, parent=self.root)
        return success

    def _refresh_telemetry_status(self) -> None:
        client = getattr(self, "telemetry", None)
        if client is None or not hasattr(self, "telemetry_status_lbl"):
            return
        summary = client.summary()
        if summary["status"] == "delete_unverified":
            text = "Wysyłka wyłączona. Nie możemy potwierdzić usunięcia danych starszej zgody. Ponów usunięcie; jeśli problem wróci, skontaktuj się z pomocą eplecy.pl."
        elif summary["deletion_pending"]:
            text = "Wysyłka wyłączona. Usunięcie oczekuje na potwierdzenie serwera; ponowimy je po uzyskaniu połączenia."
        elif summary["status"] in {"storage_error", "clock_error", "delete_required"}:
            text = {"storage_error": "Problem z zapisem wyboru lub podsumowania. Sprawdź dostęp do folderu danych.",
                    "clock_error": "Podsumowania czekają na poprawną datę systemową.",
                    "delete_required": "Przed ponownym włączeniem usuń dane poprzednich zgód."}[summary["status"]]
        elif summary["enabled"]:
            text = "Diagnostyka jest nieaktywna. Zapisany wcześniej wybór pozostaje na tym urządzeniu."
        else:
            text = "Wyłączone. Przerywnik nie wysyła podsumowań użycia."
        if summary["lost_days"]:
            text += " Niektóre starsze dni nie zostały dostarczone; nie są liczone jako zerowe użycie."
        if getattr(self, "_telemetry_status_text", None) != text:
            self.telemetry_status_lbl.configure(text=text)
            self._telemetry_status_text = text
        feedback_button = getattr(self, "telemetry_feedback_btn", None)
        try:
            if feedback_button is not None and feedback_button.winfo_exists():
                feedback_button.configure(state="normal" if summary["enabled"] else "disabled")
        except tk.TclError:
            pass

    def show_telemetry_preview(self) -> None:
        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        apply_window_icon(dialog)
        dialog.title("Co wysyła Przerywnik")
        dialog.geometry("620x500")
        ctk.CTkLabel(dialog, text="Zebrane lokalnie podsumowania. Wysyłka dodaje losowy identyfikator zgody, tydzień i numer korekty. Nie pokazujemy tu klucza dostępu.", wraplength=560, justify="left").pack(padx=20, pady=16)
        body = ctk.CTkTextbox(dialog, wrap="word")
        body.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        body.insert("1.0", json.dumps(self.telemetry.preview(), ensure_ascii=False, indent=2))
        body.configure(state="disabled")
        ctk.CTkButton(dialog, text="Zamknij", command=dialog.destroy).pack(pady=(0, 16))
        self._center_owned_dialog(dialog)

    def delete_telemetry_data(self) -> None:
        if not self._messagebox("askyesno", "Usunąć wysłane dane?", "Wyłączymy analitykę i poprosimy serwer o usunięcie danych powiązanych z zapisanymi tutaj zgodami. Lokalne statystyki przerw pozostaną. Bez połączenia żądanie poczeka na wysłanie. Zestawień zbiorczych, których nie można już powiązać z tą zgodą, nie da się odtworzyć ani wyodrębnić.", parent=self.root, default="no"):
            return
        success = self.telemetry.delete()
        self.telemetry_enabled_var.set(self.telemetry.enabled)
        self._refresh_telemetry_status()
        if not success:
            self._messagebox("showwarning", "Nie udało się zapisać żądania", "Sprawdź dostęp do folderu danych i ponów usunięcie. Nie potwierdzamy jeszcze usunięcia na serwerze.", parent=self.root)

    def send_product_feedback(self) -> None:
        choice = self._feedback_choices().get(self.feedback_choice_var.get())
        if choice and self._telemetry_event("feedback_response", feedback=choice):
            self._messagebox("showinfo", "Dziękujemy za opinię", "Odpowiedź została dodana do małego podsumowania. Zostanie wysłana razem z nim.", parent=self.root)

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
            font=("Segoe UI", 12),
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

    def _refresh_autorun_status(self) -> None:
        if not hasattr(self, "autorun_status_lbl"):
            return
        if getattr(self, "_read_only_profile", False) is True:
            self.autorun_status_lbl.configure(text="Autostart sprawdzę po zakończeniu aktualizacji.")
            self.autorun_enable_btn.configure(state="disabled")
            self.autorun_disable_btn.configure(state="disabled")
            return
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            self.autorun_status_lbl.configure(text="Autostart tej wersji ustawisz w Ustawieniach Windows.")
            self.autorun_enable_btn.configure(text="Otwórz autostart Windows", state="normal", width=220)
            self.autorun_disable_btn.grid_remove()
            return
        self.autorun_status_lbl.configure(text=self.autorun_manager.status_text())
        if not self.autorun_manager.is_supported():
            self.autorun_enable_btn.configure(state="disabled", text="Niedostępne")
            self.autorun_disable_btn.configure(state="disabled")
            return
        if self.autorun_manager.is_current():
            self.autorun_enable_btn.configure(text="Napraw autostart", state="normal")
            self.autorun_disable_btn.configure(state="normal")
        elif self.autorun_manager.is_enabled():
            self.autorun_enable_btn.configure(text="Napraw autostart", state="normal")
            self.autorun_disable_btn.configure(state="normal")
        else:
            self.autorun_enable_btn.configure(text="Dodaj do autostartu", state="normal")
            self.autorun_disable_btn.configure(state="disabled")

    def enable_autorun(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            try:
                os.startfile("ms-settings:startupapps")
            except OSError:
                self._set_status_feedback(text="Otwórz Ustawienia Windows → Aplikacje → Autostart.")
            return
        import sys
        from tkinter import messagebox
        from breakkeeper.autorun import (
            EXISTING_INSTALLATION_MESSAGE, copy_executable_for_autorun, is_stable_path,
        )
        
        current_exe = Path(sys.executable)
        is_frozen = getattr(sys, "frozen", False)
        
        def do_enable(exe_path=None):
            result = self.autorun_manager.enable(executable=exe_path)
            self._refresh_autorun_status()
            self._set_status_feedback(text=result.message)
            if "autorun" not in self.config:
                self.config["autorun"] = {}
            self.config["autorun"]["enabled"] = bool(result.success)
            self.config_manager.save(self.config)
            
        # Check if stabilization is needed
        if is_frozen and is_portable_mode(current_exe.parent):
            do_enable(current_exe)
        elif is_frozen and not is_stable_path(current_exe):
            dest_dir = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Przerywnik"
            dest_exe = dest_dir / "Przerywnik.exe"
            
            # Propose stabilization
            dialog = ctk.CTkToplevel(self.root)
            dialog.withdraw()
            dialog.attributes("-alpha", 0)
            apply_window_icon(dialog)
            dialog.title("Autostart - stabilna lokalizacja")
            dialog.geometry("480x280")
            dialog.attributes("-topmost", True)
            dialog.resizable(False, False)
            dialog._center_grab_requested = True
            
            ctk.CTkLabel(dialog, text="Zapisz w stałym miejscu", font=("Segoe UI", 18, "bold")).pack(pady=(20, 8))
            msg = (
                "Uruchamiasz aplikację z pobranych lub folderu tymczasowego. "
                "Aby autostart Windows działał niezawodnie po restarcie komputera, "
                "skopiujemy Przerywnika do stałej lokalizacji:\n\n"
                f"{dest_exe}\n\n"
                "Czy chcesz zapisać Przerywnika w tym miejscu i włączyć autostart?"
            )
            ctk.CTkLabel(dialog, text=msg, font=("Segoe UI", 11), text_color=COLORS["muted"], wraplength=420, justify="left").pack(pady=(0, 16))
            
            buttons = ctk.CTkFrame(dialog, fg_color="transparent")
            buttons.pack()
            
            def copy_and_enable():
                try:
                    copy_executable_for_autorun(current_exe, dest_exe)
                    dialog.destroy()
                    do_enable(dest_exe)
                except FileExistsError:
                    self._messagebox("showwarning", "Autostart", EXISTING_INSTALLATION_MESSAGE)
                    self._set_status_feedback(text=EXISTING_INSTALLATION_MESSAGE)
                    dialog.destroy()
                except Exception as exc:
                    log_error("Nie udało się skopiować aplikacji do stabilnej lokalizacji", exc)
                    self._messagebox("showerror",
                        "Nie udało się włączyć autostartu",
                        "Aplikacja nie mogła zapisać kopii w stałym miejscu. Uruchom ją ponownie i spróbuj jeszcze raz.",
                    )
                    dialog.destroy()
                    
            ctk.CTkButton(buttons, text="Tak, zapisz i dodaj", height=38, width=160, command=copy_and_enable).pack(side="left", padx=8)
            ctk.CTkButton(buttons, text="Anuluj", height=38, width=120, fg_color=COLORS["secondary"], command=dialog.destroy).pack(side="left", padx=8)
            self._center_owned_dialog(dialog)
        else:
            # Already stable or not frozen
            do_enable()

    def disable_autorun(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            self.enable_autorun()
            return
        result = self.autorun_manager.disable()
        self._refresh_autorun_status()
        self._set_status_feedback(text=result.message)
        if "autorun" not in self.config:
            self.config["autorun"] = {}
        self.config["autorun"]["enabled"] = False
        self.config_manager.save(self.config)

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

    def _maybe_ask_autorun_first_run(self) -> None:
        if bool(self.config.get("onboarding", {}).get("completed", False)):
            return
        if self.first_run_wizard is not None:
            try:
                if self.first_run_wizard.winfo_exists():
                    return
            except tk.TclError:
                pass
        self.root.withdraw()
        self.first_run_wizard = FirstRunWizard(self)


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
        )
        return {name: getattr(self, name) for name in names if hasattr(self, name)}

    def _settings_form_values(self) -> dict:
        return {name: variable.get() for name, variable in self._settings_variables().items()}

    def settings_dirty(self) -> bool:
        saved = getattr(self, "_settings_saved_values", None)
        return saved is not None and self._settings_form_values() != saved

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
        self._settings_selected_alerts = saved.get("notif_var", self.notif_var.get())
        self._refresh_profile_delete_button()
        self._settings_changed()

    def _ask_settings_changes(self) -> str:
        existing = getattr(self, "_settings_changes_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return "stay"
        dialog = ctk.CTkToplevel(self.root)
        dialog.withdraw()
        self._settings_changes_dialog = dialog
        apply_window_icon(dialog)
        dialog.title("Zapisać zmiany?")
        dialog.geometry("420x180")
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
            button = ctk.CTkButton(buttons, text=caption, width=100, command=lambda value=value: choose(value))
            button.grid(row=0, column=col, sticky="ew", padx=4)
        enable_keyboard_navigation(dialog)
        self._center_owned_dialog(dialog)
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

    def _refresh_profile_delete_button(self):
        if hasattr(self, "delete_profile_btn"):
            key = self._preset_key(self.settings_preset_var.get())
            self.delete_profile_btn.configure(state="normal" if _private_rhythm_profile(self.config, key) else "disabled")

    def _edit_settings_preset(self, label: str) -> None:
        self.settings_preset_var.set(label)
        key = self._preset_key(label)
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

    def _settings_candidate(self, *, overwrite_id=None) -> dict:
        candidate = self._settings_time_candidate()
        # A staged copy must never mutate its source profile.
        candidate["presets"]["user_profiles"] = deepcopy(self.config["presets"].get("user_profiles", []))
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
        candidate["notification_duration_seconds"] = max(1, int(self.notif_dur_var.get()))
        candidate["sound_enabled"] = bool(self.sound_var.get())
        entered_alerts = sorted([int(x.strip()) for x in self.notif_var.get().split(",") if x.strip()], reverse=True)
        baseline = getattr(self, "_settings_selected_alerts", getattr(self, "_settings_saved_values", {}).get("notif_var"))
        alerts_edited = baseline is None or self.notif_var.get() != baseline
        if alerts_edited:
            if any(value <= 0 or value >= candidate["work_time_minutes"] * 60 for value in entered_alerts):
                raise ValueError("Przypomnienia muszą być dodatnie i krótsze od okresu pracy.")
            if len(set(entered_alerts)) != len(entered_alerts):
                raise ValueError("Usuń powtórzone wyprzedzenia przypomnień.")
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
            or (alerts_edited and not keep_unnamed_custom)
        )
        if keep_unnamed_custom:
            if alerts_edited:
                candidate["presets"]["custom"]["notifications_mode"] = "manual"
                candidate["presets"]["custom"]["notifications_seconds_before"] = entered_alerts
            apply_preset(candidate, "custom")
        elif private:
            seed = profile or candidate["presets"]["custom"]
            mode = "manual" if alerts_edited else seed.get("notifications_mode", "auto")
            values = entered_alerts if alerts_edited else seed.get("notifications_seconds_before", [])
            profile_id = selected_key if profile and not self.profile_save_new_var.get() and overwrite_id is None else None
            key = save_user_profile(candidate, name, candidate["work_time_minutes"], candidate["break_time_seconds"],
                mode, values, profile_id=profile_id, overwrite_id=overwrite_id)
            apply_preset(candidate, key)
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
            self.config = candidate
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

    def _support_panel_unmapped(self, event) -> None:
        if event.widget is self.root:
            self._hide_support_prompt()

    def _support_panel_focused(self, event) -> None:
        self._schedule_support_prompt()

    def _hide_support_prompt(self) -> None:
        card = getattr(self, "_support_prompt_card", None)
        if card is not None:
            try:
                card.destroy()
            except tk.TclError:
                pass
            self._support_prompt_card = None
        self._support_prompt_kind = None

    def _respond_support_prompt(self, url=None) -> None:
        self._hide_support_prompt()
        if url:
            self._open_link_safe(url)

    def _schedule_support_prompt(self) -> None:
        if not hasattr(self, "root") or getattr(self, "_closing", False) or getattr(self, "_support_prompt_after", None) is not None:
            return
        self._support_prompt_after = self.root.after_idle(self._show_eligible_support_prompt)

    def _show_eligible_support_prompt(self) -> None:
        self._support_prompt_after = None
        if (getattr(self, "_support_prompt_kind", None) or getattr(self, "_read_only_profile", False)
                or getattr(self, "is_break", False) or not self.root.winfo_viewable()
                or float(self.root.attributes("-alpha")) < 0.9 or not _panel_is_foreground(self.root)
                or not hasattr(self, "tabview")):
            return
        stats_config = self.config.get("stats", {})
        if stats_config.get("support_prompt_dismissed", False):
            return
        main = self.tabview.get()
        if main == "Statystyki" and hasattr(self, "stats_view_var") and self.stats_view_var.get() == "Przegląd" and hasattr(self, "stats_grid") and self.stats_overview.winfo_viewable() and self.stats_scroll._parent_canvas.yview()[0] <= 0.01:
            kind, key, threshold, parent, before = "star", "star_prompt_seen", 5, self.stats_overview, self.stats_grid
        elif (main == "Status" and getattr(self, "is_running", False) and self.timer_engine.state == TimerState.WORKING
              and hasattr(self, "status_scroll") and self.status_scroll.winfo_viewable() and self.status_scroll._parent_canvas.yview()[0] <= 0.01
              and not self.config.get("appearance", {}).get("checklist_received", False)
              and self.config.get("content", {}).get("educational_materials_enabled", True)):
            kind, key, threshold, parent, before = "checklist", "checklist_prompt_seen", 10, self.status_scroll, self.status_greeting_lbl
        else:
            return
        if stats_config.get(key, False):
            return
        snapshot = self.stats.snapshot()
        if snapshot.get("total_breaks_completed", 0) < threshold or (kind == "checklist" and snapshot.get("total_work_returns", 0) < 10):
            return
        card = ctk.CTkFrame(parent, border_width=1, border_color=COLORS["border"])
        if kind == "star":
            title, text, action, url = "Podoba Ci się Przerywnik?", "Możesz dać mu gwiazdkę na GitHubie.", "Gwiazdka na GitHubie", "https://github.com/eplecy-pl/przerywnik"
        else:
            title, text, action, url = "Ściągawka do pracy przy biurku", "Zapisz się do newslettera i pobierz ściągawkę.", "Zobacz ściągawkę", "https://eplecy.pl/przerywnik/#newsletter"
        ctk.CTkLabel(card, text=title, font=("Segoe UI", 14, "bold"), anchor="w").pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(card, text=text, anchor="w", wraplength=480, justify="left").pack(fill="x", padx=12)
        actions = ctk.CTkFrame(card, fg_color="transparent")
        actions.pack(fill="x", padx=8, pady=8)
        ctk.CTkButton(actions, text=action, command=lambda: self._respond_support_prompt(url)).pack(side="left", padx=4)
        ctk.CTkButton(actions, text="Ukryj", fg_color=COLORS["secondary"], command=self._respond_support_prompt).pack(side="left", padx=4)
        enable_keyboard_navigation(card)
        candidate = deepcopy(self.config)
        candidate.setdefault("stats", {})[key] = True
        try:
            self.config_manager.save(candidate)
        except (OSError, ValueError):
            card.destroy()
            return
        self.config = candidate
        self._support_prompt_card = card
        self._support_prompt_kind = kind
        card.pack(fill="x", padx=4, pady=(0, 12), before=before)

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
            "today_minutes": summary["today"]["minutes"],
            "week_breaks": summary["week"]["breaks_completed"],
            "week_minutes": summary["week"]["minutes"],
            "break_day_streak": summary["break_day_streak"],
            "best_break_day_streak": summary["best_break_day_streak"],
            "completion_rate": f"{round(summary["completion_rate"] * 100)}%",
        }
        for key, label in self.stat_labels.items():
            value = str(stat_values.get(key, 0)) + (" min" if key in {"today_minutes", "week_minutes"} else "")
            if key in {"break_day_streak", "best_break_day_streak"}:
                count = int(stat_values.get(key, 0))
                value = f"{count} {polish_plural(count, 'dzień', 'dni', 'dni')}"
            if label.cget("text") != value:
                label.configure(text=value)
        if hasattr(self, "week_summary_lbl"):
            done = summary["week"]["breaks_completed"]
            goal = summary["weekly_goal"]
            left = summary["week_left"]
            if left:
                week_text = f"Ten tydzień: {done}/{goal} przerw. Jeszcze {left} do spokojnego celu."
            else:
                week_text = f"Ten tydzień: {done}/{goal} przerw. Cel zrobiony."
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

    def _refresh_next_result(self, snapshot: dict | None = None) -> None:
        if not hasattr(self, "next_result_lbl"):
            return
        now = dt.datetime.now()
        if snapshot is None:
            snapshot = self.stats.snapshot()
        today = bucket(snapshot, "daily", now.date().isoformat())
        result = f"Przerwy dzisiaj: {today['breaks_completed']} · {today['minutes']} min"
        if self.next_result_lbl.cget("text") != result:
            self.next_result_lbl.configure(text=result)
        if hasattr(self, "status_greeting_lbl"):
            message = status_message(snapshot, working=self.is_running, on_break=self.is_break)
            if self.status_greeting_lbl.cget("text") != message:
                self.status_greeting_lbl.configure(text=message)
        self._status_result_key = (now.date(), self.is_running, self.is_break)

    # ---------- Timer ----------

    def toggle_timer(self) -> None:
        if self.is_running:
            self.stop_timer()
        else:
            self.start_timer()

    def start_timer(self, *, show_choice_dialog: bool = True) -> None:
        if self.is_break or self.is_running or getattr(self, "_updating", False):
            return
        self.is_running = True
        self.is_break = False
        self._session_started_monotonic = self.timer_engine.clock()
        self.work_time_left = int(self.config["work_time_minutes"]) * 60
        self.timer_engine.start_work(self.work_time_left)
        self._protection_buffer = False
        self._reset_notification_tracking()
        self._status_snoozed = False
        self._telemetry_event("timer_started", stage="timer")
        self._sync_status_buttons()
        self._update_time_displays()
        self._schedule_support_prompt()
        if show_choice_dialog:
            panel_behavior = self.config.get("appearance", {}).get("panel_after_manual_start", "ask")
            if not self.config.get("onboarding", {}).get("manual_start_intro_seen", False):
                self._show_start_choice_dialog()
            elif panel_behavior != "keep":
                self._hide_panel_after_start()
        else:
            self.started_from_autostart = False

    def pause_work(self) -> None:
        if not self.is_running or self.is_break or getattr(self, "_updating", False):
            return
        self.timer_engine.pause_work()
        self._clear_flow_activity(keep_grant=True)
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._sync_status_buttons()
        self._update_time_displays()
        self._set_tray_title(self._tray_title_text())

    def resume_work(self) -> None:
        if (self.timer_engine.state != TimerState.MANUAL_PAUSED or not self.is_running
                or self.is_break or getattr(self, "_updating", False)):
            return
        self.timer_engine.resume_work(manual=True)
        self._session_started_monotonic = self.timer_engine.clock()
        self._is_user_afk = False
        self._afk_start_time = None
        self._afk_last_observed_at = None
        self._is_waiting_fullscreen_exit = False
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._sync_status_buttons()
        self._update_time_displays()
        self._set_tray_title(self._tray_title_text())
        self._schedule_support_prompt()

    def stop_timer(self) -> None:
        if getattr(self, "_updating", False):
            return
        self._clear_flow_activity()
        if self.is_running and not self.is_test_break:
            self._telemetry_event("stop", stage="timer")
        if self.is_break:
            self._close_break_windows()
        self.is_break = False
        self.is_test_break = False
        self._preview_config = None
        self._break_ready_to_return = False
        self.current_high_priority = None
        self.is_running = False
        self.timer_engine.stop()
        self._protection_buffer = False
        self._quiet_system_break = False
        self._status_snoozed = False
        self._update_time_displays()
        self._set_tray_title(self._tray_title_text())
        self._sync_status_buttons()
        self._refresh_next_result()

    def force_break_now(self) -> None:
        if getattr(self, "_updating", False):
            return
        if self.is_break:
            if getattr(self, "_quiet_system_break", False):
                self._reset_after_system_return()
            else:
                self._update_time_displays()
                self._refocus_break_window()
            return
        self._protection_buffer = False
        self.is_running = True
        self.is_test_break = False
        self.work_time_left = 0
        self._update_time_displays()
        self._sync_status_buttons()
        self._set_tray_title(self._tray_title_text())
        self.trigger_break()
        self._sync_status_buttons()

    def _sync_status_buttons(self) -> None:
        if not hasattr(self, "start_btn") or not hasattr(self, "stop_btn"):
            return
        self.start_btn.grid_remove()
        self.stop_btn.grid_remove()
        self.force_break_btn.grid_remove()
        pause = getattr(self, "pause_work_btn", None)
        if pause is not None:
            pause.grid_remove()
        active = self.is_running or self.is_break
        primary = self.force_break_btn if active else self.start_btn
        break_label = "Wróć do pracy" if getattr(self, "_quiet_system_break", False) else "Wróć do przerwy"
        self.force_break_btn.configure(text=break_label if self.is_break else "Zrób przerwę teraz")
        primary.grid(row=0, column=0, sticky="ew")
        working = self.is_running and not self.is_break
        if hasattr(self, "status_buttons"):
            self.status_buttons.configure(height=134 if working else 92)
        if working and pause is not None:
            pause.configure(text="Kontynuuj blok pracy" if self.timer_engine.state == TimerState.MANUAL_PAUSED else "Wstrzymaj pracę")
            pause.grid(row=1, column=0, sticky="ew", pady=(8, 0))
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

    def _schedule_tick(self, delay_ms: int = 1000) -> None:
        if self._closing or self._tick_after_id is not None:
            return
        self._tick_after_id = self.root.after(delay_ms, self._tick)

    def _tick(self) -> None:
        self._tick_after_id = None
        if self._closing:
            return
        try:
            if hasattr(self, "_view_warmup_after_id"):
                self._schedule_view_warmup()
            idle_seconds = get_idle_seconds()
            idle_sampled_at = self.timer_engine.clock()
            continuity = getattr(self, "_runtime_continuity", None)
            if continuity is not None:
                monitor = getattr(self, "_sleep_clock_monitor", None)
                resume_clocks = None
                if monitor is not None:
                    resume_clocks = get_resume_clocks()
                    slept, input_return = monitor.observe(resume_clocks, idle_seconds)
                    if slept:
                        continuity.notify("sleep_clock_gap", sleep_duration=monitor.last_sleep_duration)
                    if input_return:
                        continuity.notify("input_after_sleep")
                away, reset, absence = continuity.consume_with_absence()
                if reset:
                    if monitor is not None:
                        monitor.acknowledge_return(clocks_known=resume_clocks is not None)
                    self._reset_after_system_return(absence)
                if away or reset:
                    self._clear_flow_activity()
                    return
            self.stats.retry_pending_save()
            self._refresh_storage_notice()
            if getattr(self, "_telemetry_runtime_enabled", False) and not self.is_test_break:
                try:
                    if self.telemetry.deletion_pending:
                        self.telemetry.poll()
                except (OSError, ValueError, RuntimeError):
                    pass  # Optional measurement must never interrupt the timer.
                self._refresh_telemetry_status()
            if not hasattr(self, "_flow_activity"):
                self._flow_activity = FlowActivity()
            if self.is_running and not self.is_break:
                if (getattr(self, "_protection_buffer", False)
                        and self.timer_engine.state == TimerState.WORKING
                        and (protection := self._break_protection())):
                    self._listed_app_deferred = protection == "app"
                    self.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
                if self.timer_engine.state == TimerState.MANUAL_PAUSED:
                    self._clear_flow_activity(keep_grant=True)
                    self._update_time_displays()
                    return
                if self._handle_afk_state(idle_seconds, sampled_at=idle_sampled_at):
                    self._clear_flow_activity(keep_grant=True)
                    return
                if self._handle_fullscreen_pause():
                    self._clear_flow_activity(keep_grant=True)
                    return
                flow_active = self._flow_activity.observe(self.timer_engine.clock(), idle_seconds, sampled_at=idle_sampled_at)

                previous = self.work_time_left
                events = self.timer_engine.tick()
                self.work_time_left = self.timer_engine.remaining_seconds()
                self._update_time_displays()
                self._show_crossed_notification(previous, self.work_time_left)

                if (TimerEvent.EYE_CARE_DUE in events
                        and effective_behavior(self.config).get("eye_care_enabled", False)
                        and not self._listed_app_has_focus()):
                    self.show_notification_custom(
                        EYE_CARE_DESCRIPTION
                    )

                if TimerEvent.WORK_DUE in events:
                    if protection := self._break_protection():
                        self._listed_app_deferred = protection == "app"
                        self._is_waiting_fullscreen_exit = True
                        self.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
                        self._clear_flow_activity()
                        self.work_time_left = self.timer_engine.remaining_seconds()
                        self._update_time_displays()
                        return

                    flow_enabled = effective_behavior(self.config).get("flow_detection_enabled", True)
                    fixed_snooze = (getattr(self, "_status_snoozed", False)
                                    and getattr(self, "_fixed_snooze", False))
                    if flow_enabled and not fixed_snooze and flow_active:
                        postpone = int(effective_behavior(self.config).get("flow_postpone_seconds", 10))
                        maximum = int(effective_behavior(self.config).get("flow_max_postpone_total_seconds", 90))
                        applied = self.timer_engine.postpone_work(postpone, maximum)
                        if applied:
                            first_postponement = self.timer_engine.flow_accumulated_seconds == applied
                            self._flow_activity.consume()
                            self._flow_grant_active = True
                            self._flow_accumulated_seconds = self.timer_engine.flow_accumulated_seconds
                            if first_postponement:
                                deadline = self.timer_engine.work_deadline
                                remaining = max(0.0, deadline - self.timer_engine.clock())
                                message = (f"Przerwa odłożona o {applied} s, bo nadal pracujesz." if math.ceil(remaining) == applied else
                                           f"Przerwa przesunięta o {applied} s; pozostało {math.ceil(remaining)} s.")
                                self.show_notification_custom(message, sound=False,
                                    duration_seconds=min(6, remaining), expires_at=deadline)
                            self.work_time_left = self.timer_engine.remaining_seconds()
                            self._update_time_displays()
                            return

                    self._flow_accumulated_seconds = 0
                    self._protection_buffer = False
                    self.trigger_break()

            elif self.is_running and self.is_break:
                self._clear_flow_activity()
                events = self.timer_engine.tick()
                self._handle_break_tick(events)
            else:
                self._clear_flow_activity()
        finally:
            self._schedule_tick()

    def _reset_after_system_return(self, absence: tuple[float | None, float | None, float] | None = None) -> None:
        """Resolve the interruption on Tk's thread without reviving an old overlay."""
        self._clear_flow_activity()
        preview = self.is_test_break
        if preview:
            self._finish_preview()
        before = self.timer_engine.snapshot_before_absence(absence[0] if absence else None)
        behavior = effective_behavior(self.config)
        required = int(self.config.get("break_time_seconds", int(self.config["break_time_minutes"]) * 60))
        duration = absence[2] if absence and not preview else 0.0
        credit = behavior.get("system_break_credit_enabled", True)
        if self.is_break:
            self._close_break_windows()
        for overlay in tuple(getattr(self, "overlay_windows", ())):
            self._destroy_overlay(overlay)
        self._is_user_afk = False
        self._afk_start_time = None
        self._afk_last_observed_at = None
        self._is_waiting_fullscreen_exit = False
        self._protection_buffer = False
        self.current_high_priority = None
        self._session_started_monotonic = self.timer_engine.clock()

        if self.is_break and before.state == TimerState.BREAK_ACTIVE and credit and absence and not preview:
            remaining = max(0.0, before.remaining_seconds - duration)
            self._quiet_system_break = True
            if remaining == 0:
                self._complete_break()
                return
            self.timer_engine.restore(replace(before, remaining_seconds=remaining))
            self.break_time_left = self.timer_engine.remaining_seconds()
        else:
            self.is_break = False
            self._quiet_system_break = False
            self._break_ready_to_return = False
            self.break_time_left = 0
            if self.is_running and before.state != TimerState.MANUAL_PAUSED:
                can_credit = before.state in {TimerState.WORKING, TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED}
                if credit and can_credit and duration >= required:
                    self.stats.mark_natural_break_completed(required)
                    self._telemetry_event("natural_break_completed", stage="return")
                    self._refresh_stats_labels()
                    self._schedule_support_prompt()
                    milestone = next_unseen_milestone(self.stats.snapshot())
                    if milestone:
                        self._queue_milestone(milestone)
                mode = behavior.get("system_return_mode", "adaptive")
                keep = can_credit and absence is not None and not preview and (
                    mode == "continue" or (mode == "adaptive" and duration < required)
                )
                if keep:
                    self.timer_engine.restore(replace(
                        before, state=TimerState.WORKING, remaining_seconds=max(30.0, before.remaining_seconds),
                    ))
                else:
                    self._status_snoozed = False
                    self._fixed_snooze = False
                    self._flow_accumulated_seconds = 0
                    self._eye_care_elapsed_seconds = 0
                    self.timer_engine.restart_after_system_return(int(self.config["work_time_minutes"]) * 60)
                self.work_time_left = self.timer_engine.remaining_seconds()
                self._reset_notification_tracking(preserve_fired=keep)
            elif self.is_running:
                self.work_time_left = self.timer_engine.remaining_seconds()
            else:
                self._status_snoozed = False
                self._fixed_snooze = False
                self.timer_engine.stop()
                self.work_time_left = 0
        self._sync_status_buttons()
        self._update_time_displays()

    def _handle_break_tick(self, events: list[TimerEvent]) -> None:
        self.break_time_left = self.timer_engine.remaining_seconds()
        self.update_break_ui()
        self._update_time_displays()
        if TimerEvent.BREAK_DUE in events:
            self._complete_break()

    def _handle_afk_state(self, idle_seconds=_IDLE_NOT_SAMPLED, *, sampled_at: float | None = None) -> bool:
        if self.timer_engine.state == TimerState.BREAK_READY:
            return True
        if not effective_behavior(self.config).get("afk_enabled", True):
            if self.timer_engine.state == TimerState.AFK_PAUSED:
                self.timer_engine.resume_work()
                self._session_started_monotonic = self.timer_engine.clock()
            self._is_user_afk = False
            self._afk_start_time = None
            self._afk_last_observed_at = None
            return False

        idle_sec = get_idle_seconds() if idle_seconds is _IDLE_NOT_SAMPLED else idle_seconds
        waiting = (self.timer_engine.state == TimerState.AFK_PAUSED or
                   (self.timer_engine.state == TimerState.FULLSCREEN_PAUSED and getattr(self, "_is_user_afk", False)))
        if (not isinstance(idle_sec, (int, float)) or isinstance(idle_sec, bool)
                or not math.isfinite(idle_sec) or idle_sec < 0):
            return waiting
        now = self.timer_engine.clock()
        observed_at = now if sampled_at is None else sampled_at
        previous_observation = getattr(self, "_afk_last_observed_at", None)
        if (not math.isfinite(now) or not math.isfinite(observed_at) or observed_at > now
                or (previous_observation is not None and observed_at < previous_observation)):
            # Unknown clock continuity cannot establish a completed natural break.
            self._afk_start_time = None
            self._afk_last_observed_at = None
            return waiting
        last_input_at = observed_at - idle_sec
        threshold_sec = int(effective_behavior(self.config).get("afk_threshold_minutes", 10)) * 60
        if idle_sec >= threshold_sec:
            if self.timer_engine.state == TimerState.FULLSCREEN_PAUSED and not getattr(self, "_is_user_afk", False):
                session_start = now if self._session_started_monotonic is None else self._session_started_monotonic
                self._afk_start_time = max(session_start, last_input_at)
            if self.timer_engine.state == TimerState.WORKING:
                session_start = now if self._session_started_monotonic is None else self._session_started_monotonic
                self._afk_start_time = max(session_start, last_input_at)
                self.timer_engine.pause(TimerState.AFK_PAUSED, effective_at=self._afk_start_time)
            self._afk_last_observed_at = observed_at
            self._is_user_afk = True
            self.work_time_left = self.timer_engine.remaining_seconds()
            self._update_time_displays()
            return True

        fullscreen_afk = self.timer_engine.state == TimerState.FULLSCREEN_PAUSED and getattr(self, "_is_user_afk", False)
        if self.timer_engine.state != TimerState.AFK_PAUSED and not fullscreen_afk:
            self._is_user_afk = False
            self._afk_last_observed_at = None
            return False

        self._is_user_afk = False
        # LASTINPUTINFO identifies the latest input, not UI processing time.
        # Earlier inputs between samples cannot be reconstructed from this API.
        away_duration = max(0.0, last_input_at - float(last_input_at if self._afk_start_time is None else self._afk_start_time))
        self._afk_start_time = None
        self._afk_last_observed_at = None
        required_break = int(self.config.get("break_time_seconds", int(self.config["break_time_minutes"]) * 60))
        if effective_behavior(self.config).get("afk_credit_enabled", True) and away_duration >= required_break:
            self.stats.mark_natural_break_completed(required_break)
            self._telemetry_event("natural_break_completed", stage="return")
            self.work_time_left = int(self.config["work_time_minutes"]) * 60
            self.timer_engine.start_work(self.work_time_left)
            self._reset_notification_tracking()
            self._status_snoozed = False
            self._fixed_snooze = False
            self._is_waiting_fullscreen_exit = False
            self._protection_buffer = False
            self._session_started_monotonic = now
            self._update_time_displays()
            self.show_notification_custom("Naturalna przerwa. Timer pracy zresetowany.")
            self._refresh_stats_labels()
            self._schedule_support_prompt()
            self._refresh_next_result()
            milestone = next_unseen_milestone(self.stats.snapshot())
            if milestone:
                self._queue_milestone(milestone)
            return True

        if fullscreen_afk:
            return False  # The existing fullscreen owner decides when to resume.
        self.timer_engine.resume_work()
        self._session_started_monotonic = self.timer_engine.clock()
        self.work_time_left = self.timer_engine.remaining_seconds()
        self._update_time_displays()
        self._schedule_support_prompt()
        return False

    def _listed_app_has_focus(self) -> bool:
        behavior = effective_behavior(self.config)
        if not behavior.get("protected_apps_enabled", True):
            return False
        disabled = behavior.get("protected_apps_disabled", [])
        enabled = {app.id for app in protected_apps.CATALOG if app.id not in disabled}
        custom = behavior.get("protected_apps_custom", [])
        return bool((enabled or custom) and protected_apps.matches(
            protected_apps.foreground_identity(), enabled, custom
        ))

    def _break_protection(self) -> str | None:
        if self._listed_app_has_focus():
            return "app"
        if effective_behavior(self.config).get("presentation_mode_enabled", True) and is_foreground_window_fullscreen():
            return "presentation"
        return None

    def _handle_fullscreen_pause(self) -> bool:
        if self.timer_engine.state != TimerState.FULLSCREEN_PAUSED:
            return False
        if protection := self._break_protection():
            self._listed_app_deferred = protection == "app" or getattr(self, "_listed_app_deferred", False)
            self.work_time_left = self.timer_engine.remaining_seconds()
            self._update_time_displays()
            return True
        behavior = effective_behavior(self.config)
        protection = behavior.get("presentation_mode_enabled", True) or behavior.get("protected_apps_enabled", True)
        self._is_waiting_fullscreen_exit = False
        remaining = self.timer_engine.remaining_seconds()
        self._protection_buffer = protection and (remaining == 0 or getattr(self, "_protection_buffer", False))
        self.timer_engine.resume_work(delay_seconds=30 if self._protection_buffer else None)
        self._session_started_monotonic = self.timer_engine.clock()
        self.work_time_left = self.timer_engine.remaining_seconds()
        if self._protection_buffer:
            self._fired_notifications = set(getattr(self, "_fired_notifications", ())) | {30}
            if getattr(self, "_listed_app_deferred", False):
                self.show_notification_custom("Przerwa za 30 s. Możesz dokończyć bieżącą czynność.", sound=False)
            else:
                self.show_notification_custom("Powrót z prezentacji. Masz 30 s na zapisanie pracy.")
        self._update_time_displays()
        self._schedule_support_prompt()
        return False

    def _reset_notification_tracking(self, *, preserve_fired: bool = False) -> None:
        """Do not replay consumed alerts when editing an ongoing work block."""
        values = tuple(normalize_notification_times(self.config.get("notifications_seconds_before", []), self.config["work_time_minutes"]))
        self._notification_signature = values
        fired = set(getattr(self, "_fired_notifications", ())) if preserve_fired else set()
        self._fired_notifications = fired | {value for value in values if value >= self.work_time_left}
        if not preserve_fired:
            self._clear_flow_activity()

    def _show_crossed_notification(self, previous: int, current: int) -> None:
        values = tuple(normalize_notification_times(self.config.get("notifications_seconds_before", []), self.config["work_time_minutes"]))
        fired = set(getattr(self, "_fired_notifications", ()))
        if getattr(self, "_notification_signature", values) != values:
            fired.update(value for value in values if value >= previous)
        self._notification_signature = values
        crossed = [value for value in values if current <= value < previous and value not in fired]
        fired.update(crossed)
        self._fired_notifications = fired
        if crossed and current > 0 and not self._listed_app_has_focus():
            self.show_notification(min(crossed))

    def _clear_flow_activity(self, *, keep_grant: bool = False) -> None:
        activity = getattr(self, "_flow_activity", None)
        if activity is not None:
            activity.reset()
        if not keep_grant:
            self._flow_grant_active = False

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
        if self.time_left_lbl.cget("text") != value:
            self.time_left_lbl.configure(text=value)
        self._set_tray_title(self._tray_title_text())
        # Stats mutations refresh the result separately. A steady countdown
        # only needs a new greeting on state change or a new day's result.
        if getattr(self, "_status_result_key", None) != (dt.date.today(), self.is_running, self.is_break):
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
        self._settings_selected_alerts = values["notif_var"]
        self._refresh_status_rhythm_controls()
        self._refresh_profile_delete_button()
        self._apply_changed_work_interval(previous_work_seconds)
        self._reset_notification_tracking(preserve_fired=True)
        self._settings_changed()
        self._set_status_feedback(text=f"Zmieniono rytm: {label}")
        return True

    def _apply_changed_work_interval(self, previous_work_seconds: int) -> None:
        self._clear_flow_activity(keep_grant=int(self.config["work_time_minutes"]) * 60 == previous_work_seconds)
        if self.is_break:
            return
        seconds = int(self.config["work_time_minutes"]) * 60
        if self.is_running:
            if not getattr(self, "_status_snoozed", False):
                self.timer_engine.change_work_interval(previous_work_seconds, seconds)
            self.work_time_left = self.timer_engine.remaining_seconds()
        else:
            self.work_time_left = seconds
        self._update_time_displays()

    # ---------- Feed / updates ----------

    def start_background_services_if_allowed(self) -> None:
        if (
            not self._background_services_enabled
            or self._background_threads_started
            or not self.config.get("onboarding", {}).get("completed", False)
        ):
            return
        self._background_threads_started = True
        self._start_brand_profile_loop()
        self._start_feed_loop()
        self._start_update_loop()

    def _wait_for_service_refresh(self, hours_key: str, default_hours: int, *, seconds: int | None = None) -> bool:
        seconds = max(1, int(self.config.get(hours_key, default_hours))) * 3600 if seconds is None else seconds
        self._service_wakeup.wait(seconds)
        self._service_wakeup.clear()
        return self._closing

    def _start_feed_loop(self) -> None:
        def worker() -> None:
            while not self._closing:
                if should_fetch_remote_content(self.config):
                    generation = self._remote_content_generation
                    result = self._fetch_feed_with_fallback()
                    if not self._closing and should_fetch_remote_content(self.config):
                        try:
                            self.root.after(0, lambda result=result, generation=generation: self._apply_feed_result(result, generation=generation))
                        except Exception:
                            return
                if self._wait_for_service_refresh("feed_refresh_hours", 6):
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _start_brand_profile_loop(self) -> None:
        def worker() -> None:
            while not self._closing:
                if should_fetch_remote_content(self.config):
                    generation = self._remote_content_generation
                    profile = self._fetch_brand_profile_with_fallback()
                    if profile and not self._closing and should_fetch_remote_content(self.config):
                        try:
                            self.root.after(0, lambda profile=profile, generation=generation: self._apply_brand_profile(profile, generation=generation))
                        except Exception:
                            return
                if self._wait_for_service_refresh("feed_refresh_hours", 6):
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _remote_result_is_current(self, generation: int | None) -> bool:
        return (
            not getattr(self, "_closing", False)
            and should_fetch_remote_content(self.config)
            and (generation is None or generation == getattr(self, "_remote_content_generation", 0))
        )

    def _apply_brand_profile(self, profile: BrandProfile, *, generation: int | None = None) -> None:
        if not self._remote_result_is_current(generation):
            return
        try:
            self.brand_manager.save(profile.data)
        except OSError as exc:
            log_error("Nie udało się zapisać zdalnego profilu marki", exc)
            return
        self.brand = profile
        self.root.title(display_text(self.brand.app_name))

    def _apply_feed_result(self, result, *, generation: int | None = None) -> None:
        if result.error and not (result.quotes or result.materials or result.high_priority):
            log_error("Feed niedostępny. Aplikacja zostaje przy lokalnych albo ostatnich poprawnych materiałach.", result.error)
            return
        if not self._remote_result_is_current(generation):
            return
        self.quote_repo.set_remote_quotes(result.quotes)
        self.remote_materials = result.materials
        self.high_priority_messages = result.high_priority
        if result.error:
            log_error("Feed zwrócił błąd, ale część materiałów została zachowana.", result.error)

    def _fetch_feed_with_fallback(self):
        last_result = None
        allowed_domains = self.config["content"]["allowed_domains"]
        for url in endpoint_candidates(
            self.config, "remote_feed_url", allowed_domains, self.brand.app_version
        ):
            result = self.feed_client.fetch(url)
            last_result = result
            if not result.error:
                return result
        return last_result or self.feed_client.fetch("")

    def _fetch_brand_profile_with_fallback(self) -> BrandProfile | None:
        allowed_domains = self.config["content"]["allowed_domains"]
        for url in endpoint_candidates(
            self.config, "brand_profile_url", allowed_domains, self.brand.app_version
        ):
            profile = self.brand_manager.fetch_remote(url, allowed_domains, persist=False)
            if profile is not None:
                return profile
        return None

    def _check_updates_with_fallback(self) -> UpdateCheckResult:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return UpdateCheckResult(False, error="Aktualizacje w aplikacji są niedostępne dla tej instalacji.")
        allowed_domains = self.config["content"]["allowed_domains"]
        last_result = UpdateCheckResult(False, error="Brak poprawnego manifestu aktualizacji.")
        first_valid_result: UpdateCheckResult | None = None
        for url in endpoint_candidates(
            self.config, "update_manifest_url", allowed_domains, self.brand.app_version
        ):
            result = self.update_checker.check_endpoint(url)
            last_result = result
            if result.info is not None:
                if getattr(sys, "frozen", False):
                    try:
                        from .release_signatures import load_release_keys
                        from .release_state import verify_available_offer
                        if load_release_keys():
                            verify_available_offer(USER_DATA_DIR, result.info, self.brand.app_version,
                                                   self.update_checker.current_channel)
                    except Exception as exc:
                        log_error("Nie potwierdzono podpisu oferty aktualizacji", exc)
                        last_result = UpdateCheckResult(False, error="Nie można potwierdzić podpisu aktualizacji. Spróbuj ponownie później.")
                        continue
                return result
            if result.endpoint_valid and first_valid_result is None:
                first_valid_result = result
        return first_valid_result or last_result

    def _start_update_loop(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return

        def worker() -> None:
            while not self._closing:
                if should_check_updates_automatically(self.config) and self.update_schedule.due():
                    generation = self._automatic_update_generation
                    try:
                        self.root.after(0, self._begin_update_check, generation)
                    except Exception:
                        return
                if self._wait_for_service_refresh("update_check_hours", 24,
                                                  seconds=min(3600, max(30, self.update_schedule.remaining_seconds()))):
                    return

        threading.Thread(target=worker, daemon=True).start()

    def _remember_available_release(self, release: UpdateInfo | None, generation: int | None = None) -> None:
        if generation is not None and (generation != self._automatic_update_generation or not should_check_updates_automatically(self.config)):
            return
        self._available_release = release if isinstance(release, UpdateInfo) else None
        if not hasattr(self, "portable_download_btn"):
            return
        portable = self._available_release.portable if self._available_release is not None else None
        self.portable_download_btn.configure(text="Pobierz portable ZIP" if portable else "Sprawdź portable ZIP")
        self.portable_status_lbl.configure(text=(
            f"Dostępna wersja {portable.version}, {portable.size_bytes / 1048576:.1f} MB. Rozpakuj cały folder i uruchom Przerywnik.exe. Dane portable pozostaną w tym folderze."
            if portable else "Dla tego wydania nie ma teraz potwierdzonego pliku ZIP. Pełny instalator pozostaje osobnym wariantem."
        ))

    def open_portable_download(self) -> None:
        release = getattr(self, "_available_release", None)
        if isinstance(release, UpdateInfo) and release.portable is not None:
            self._open_link_safe(release.portable.download_url)
        else:
            self.check_updates_now()

    def _refresh_update_result(self) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        if not hasattr(self, "update_result_lbl"):
            return
        from .update_transaction import read_record
        text = "Nie ma zapisanego wyniku aktualizacji wykonanej w aplikacji."
        try:
            result = read_record(USER_DATA_DIR / "updates" / "last-result.json")
            if (type(result.get("schema")) is int and result["schema"] == 1
                    and isinstance(result.get("version"), str) and valid_version(result["version"])
                    and result.get("status") in {"updated", "recovered"}):
                text = ("Przywrócono poprzednią wersję " if result["status"] == "recovered" else "Potwierdzono aktualizację do wersji ") + result["version"] + "."
        except (OSError, ValueError, RuntimeError):
            pass
        self.update_result_lbl.configure(text=text)

    def open_local_log(self) -> None:
        try:
            from .app_paths import _reject_reparse_path
            _reject_reparse_path(LOG_FILE)
            if not LOG_FILE.is_file():
                self._settings_feedback("Nie ma jeszcze lokalnego dziennika błędów.")
            elif sys.platform == "win32":
                os.startfile(LOG_FILE)
            else:
                self._settings_feedback(f"Lokalny dziennik: {LOG_FILE}")
        except (OSError, ValueError):
            self._settings_feedback("Nie udało się otworzyć dziennika. Spróbuj ponownie.")

    def check_updates_now(self) -> None:
        self._begin_update_check()

    def _fit_update_action_buttons(self, event) -> None:
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        width = max(1, (int(event.width / scale) - 8) // 2)
        for button in (self.check_update_btn, self.install_update_btn):
            if button.cget("width") != width:
                button.configure(width=width)

    def _begin_update_check(self, automatic_generation: int | None = None) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        # Both entry points run on Tk: one check/offer owner, no stale competing
        # worker result, and no update feedback in the greeting/timer area.
        if self._closing or getattr(self, "_update_check_busy", False):
            return
        if automatic_generation is not None and (
            automatic_generation != self._automatic_update_generation
            or not should_check_updates_automatically(self.config)
        ):
            return
        self._update_check_busy = True
        self._refresh_update_controls()

        def worker() -> None:
            try:
                result = self._check_updates_with_fallback()
            except Exception as exc:
                log_error("Nie udało się sprawdzić aktualizacji", exc)
                result = UpdateCheckResult(False, error="Nie udało się teraz sprawdzić aktualizacji.")
            try:
                self.update_schedule.mark_checked(result.endpoint_valid, interval_hours=int(self.config.get("update_check_hours", 24)))
            except OSError:
                pass
            if self._closing:
                return
            self.root.after(0, self._finish_update_check, result, automatic_generation)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_update_check(self, result: UpdateCheckResult, automatic_generation: int | None) -> None:
        self._update_check_busy = False
        if self._closing:
            return
        if automatic_generation is not None and (
            automatic_generation != self._automatic_update_generation
            or not should_check_updates_automatically(self.config)
        ):
            self._refresh_update_controls()
            return
        if result.endpoint_valid:
            self._remember_available_release(result.available_release)
        # A failed/new no-offer result cannot keep an outdated actionable offer.
        self.pending_update = None
        if result.endpoint_valid and isinstance(result.info, UpdateInfo) and is_newer_version(result.info.version, self.brand.app_version):
            self._update_check_message = ""
            self._show_update_available(result.info)
        else:
            self._update_check_message = (
                f"Zainstalowana wersja: {self.brand.app_version}. Nie znaleziono nowszej."
                if result.endpoint_valid else "Nie udało się teraz sprawdzić aktualizacji. Spróbuj ponownie."
            )
            self._refresh_update_controls()

    def _refresh_update_controls(self) -> None:
        info = getattr(self, "pending_update", None)
        available = isinstance(info, UpdateInfo) and is_newer_version(info.version, self.brand.app_version)
        busy = getattr(self, "_update_check_busy", False)
        if hasattr(self, "check_update_btn"):
            self.check_update_btn.configure(text="Sprawdzam…" if busy else "Sprawdź aktualizację\nteraz",
                                            state="disabled" if busy else "normal")
        if hasattr(self, "install_update_btn"):
            self.install_update_btn.configure(state="normal" if available and not busy else "disabled")
        if hasattr(self, "update_settings_status_lbl"):
            self.update_settings_status_lbl.configure(text=(
                f"Dostępna wersja {info.version}." if available else
                getattr(self, "_update_check_message", "") or f"Zainstalowana wersja: {self.brand.app_version}."
            ))
        if hasattr(self, "update_lbl"):
            if available:
                self.update_lbl.configure(text=f"Dostępna aktualizacja {info.version}. Kliknij, żeby zobaczyć szczegóły.",
                                          text_color=COLORS["accent_text"], cursor="hand2")
                self.update_lbl.pack(fill="x", padx=12, pady=(6, 4))
                self.update_lbl.bind("<Button-1>", lambda _e: self._open_pending_update())
                self.update_footer.grid()
            else:
                self.update_lbl.configure(text="", cursor="")
                self.update_lbl.pack_forget()
                self.update_footer.grid_remove()

    def _open_pending_update(self) -> None:
        info = getattr(self, "pending_update", None)
        if (isinstance(info, UpdateInfo) and is_newer_version(info.version, self.brand.app_version)
                and not getattr(self, "_update_check_busy", False)):
            self._open_update_dialog(info)

    def _show_automatic_update_available(self, info: UpdateInfo, generation: int) -> None:
        if (
            self._closing
            or not should_check_updates_automatically(self.config)
            or generation != self._automatic_update_generation
        ):
            return
        self._show_update_available(info)

    def _show_update_available(self, info: UpdateInfo) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        if not isinstance(info, UpdateInfo) or not is_newer_version(info.version, self.brand.app_version):
            return
        self.pending_update = info
        self._update_check_message = ""
        self._refresh_update_controls()
        if info.required or info.severity == "critical":
            self._open_update_dialog(info)

    def _open_update_dialog(self, info: UpdateInfo) -> None:
        if getattr(self, "_package_update_status", "unpackaged") != "unpackaged":
            return
        from .update_dialog import UpdateDialog

        previous = getattr(self, "_update_dialog", None)
        if previous is not None and previous.exists():
            previous.show()
            return
        if self.root.state() != "normal":
            self.show_window()
        self._update_dialog = UpdateDialog(self, info)
        return

    # ---------- Break screen ----------

    def trigger_test_break(self) -> None:
        if self.is_break or getattr(self, "_updating", False) or getattr(self, "_maintenance_busy", False) or getattr(self, "_read_only_profile", False) is True:
            self._settings_feedback("Podgląd będzie dostępny po zakończeniu przerwy lub aktualizacji.")
            return
        try:
            candidate = self._settings_candidate()
        except (ValueError, TypeError) as exc:
            self._settings_feedback(f"Popraw ustawienia przed podglądem. {exc}")
            return
        self._preview_config = deepcopy(candidate)
        self.quote_cycles_left = 3
        self._test_break_restore_running = self.is_running
        self._test_break_restore_work_time = self.work_time_left
        self._test_break_restore_engine = self.timer_engine.snapshot()
        self._test_break_restore_flow_grant = getattr(self, "_flow_grant_active", False)
        self.is_running = True
        self.is_test_break = True
        self.break_time_left = 10
        self.is_break = True
        self._preview_focus = self.root.focus_get()
        self._set_status_feedback(text="Testuję ekran przerwy przez 10 sekund.")
        self._sync_status_buttons()
        try:
            self.trigger_break(test=True)
            mode = getattr(self, "preview_state_var", None)
            if mode is not None and mode.get() == "Po ukończeniu":
                self._break_ready_to_return = True
                self.timer_engine.mark_break_ready()
                self._show_break_ready()
        except Exception as exc:
            log_error("Nie udało się otworzyć podglądu", exc)
            self._finish_preview()
            self._settings_feedback("Nie udało się wyświetlić podglądu. Zmiany pozostały w ustawieniach; spróbuj ponownie.")

    def trigger_break(self, test: bool = False) -> None:
        self._clear_flow_activity()
        if not test:
            self.stats.mark_break_started()
            self._telemetry_event("break_started", stage="break")
        self.is_break = True
        self.is_test_break = test
        self._sync_status_buttons()
        self.break_time_left = self.break_time_left if test else int(
            self.config.get("break_time_seconds", int(self.config["break_time_minutes"]) * 60)
        )
        self.timer_engine.begin_break(self.break_time_left)
        if not test:
            self._status_snoozed = False
        self._update_time_displays()
        self._active_break_seconds = self.break_time_left
        self._break_auto_close = bool(effective_behavior(self.config).get("auto_close_break_screen", False))
        self._return_key_down = False
        self._space_key_down = False
        self._break_space_armed = False
        self._break_ready_to_return = False
        self._break_pointer_down = False
        self._break_pointer_armed = False
        self._escape_key_down = False
        self._break_exit_requested = False
        self._break_exit_after_id = None
        self._break_ready_elements = []
        self._break_legal_labels = []
        self._refresh_next_result()
        self.quote_cycles_left = 3
        behavior = self._break_view_config.get("behavior", {})
        full_pass_through = not test and bool(behavior.get("full_pass_through_break", False))
        self._pass_through_break = not test and (full_pass_through or bool(behavior.get("pass_through_break", False)))
        if self._pass_through_break:
            self.current_quote = None
            self.current_brand_nudge = None
        else:
            self._install_break_input_bindings()
            self.current_quote = self._select_primary_quote(test=test)
            self.current_brand_nudge = self._select_brand_nudge(test=test)
        self._rendered_brand_nudge = None
        # Zdalne komunikaty high-priority nie mogą wejść do powierzchni,
        # której użytkownik nie może swobodnie opuścić.
        self.current_high_priority = None

        if not test:
            self._play_sound("SystemExclamation")
        self.break_windows = []
        self._break_completion_labels = []
        self.main_break_window = None
        self._logo_image_refs = []
        self._background_refs = []

        if self._pass_through_break:
            self._break_auto_close = True
            if not (self._show_full_passthrough_break() if full_pass_through else self._show_pass_through_break()):
                self._set_status_feedback(text="Nie udało się pokazać przerwy bez blokowania. Przerwa zakończy się automatycznie.")
            self.update_break_ui()
            return

        monitors = get_safe_monitors(self.root)
        for i, monitor in enumerate(monitors):
            bw = tk.Toplevel(self.root)
            bw.withdraw()
            self.break_windows.append(bw)
            bw.overrideredirect(True)
            bw.attributes("-topmost", True)
            bw.configure(bg=self._break_bg_color())
            bw.geometry(f"{monitor.width}x{monitor.height}+{monitor.x}+{monitor.y}")
            self._apply_break_background(bw, monitor)

            is_main = is_primary_monitor(monitor, i, monitors)
            if is_main:
                self._build_main_break_window(bw, monitor)
            else:
                label = tk.Label(bw, text="Przerwa - odpocznij od ekranu", fg=self._break_fg("#eeeeee"), bg=self._break_bg_color(),
                                 font=("Segoe UI", 22), wraplength=max(200, monitor.width - 80))
                label.place(relx=0.5, rely=0.5, anchor="center")
                self._break_completion_labels.append(label)
            bw._breakkeeper_monitor = monitor
            self._bind_break_refocus_tree(bw)
        self._render_legal()
        self.update_break_ui()
        # Geometry and content are complete before any display shows a break.
        for window in self.break_windows:
            window.deiconify()
        if self.main_break_window is not None:
            self.main_break_window.grab_set()
            self.main_break_window.focus_force()
        self._schedule_break_refocus(delays=(80, 250, 700))

    def _show_pass_through_break(self) -> bool:
        monitors = get_safe_monitors(self.root)
        monitor = next((item for i, item in enumerate(monitors) if is_primary_monitor(item, i, monitors)), monitors[0])
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.geometry(f"260x78+{monitor.x + max(0, monitor.width - 280)}+{monitor.y + 20}")
        bg = self._break_bg_color()
        fg = self._break_fg("white")
        window.configure(bg=bg)
        tk.Label(window, text="Przerwa", bg=bg, fg=fg, font=("Segoe UI", 12, "bold")).pack(pady=(6, 0))
        self.break_timer_lbl = tk.Label(window, text="", bg=bg, fg=fg, font=("Consolas", 23, "bold"))
        self.break_timer_lbl.pack()
        window.update_idletasks()
        if not placement.prepare_passthrough_window(window.winfo_id()):
            window.destroy()
            self.break_timer_lbl = None
            return False
        window._breakkeeper_monitor = monitor
        self.break_windows = [window]
        self.main_break_window = window
        self.break_action_btn = None
        self.break_snooze_buttons = ()
        # Unlike wm deiconify, Tk's normal state does not request focus.
        window.state("normal")
        return True

    def _show_full_passthrough_break(self) -> bool:
        from .break_hotkey import BreakHotkey
        hotkey = BreakHotkey()
        if not hotkey.start():
            return False
        windows = []
        try:
            monitors = get_safe_monitors(self.root)
            signature = tuple((m.x, m.y, m.width, m.height) for m in monitors)
            if not signature:
                raise RuntimeError("Brak monitorów")
            bg = self._break_bg_color()
            timer_label = None
            for monitor in monitors:
                window = tk.Toplevel(self.root)
                windows.append(window)
                window.withdraw()
                window.overrideredirect(True)
                window.attributes("-topmost", True)
                window.geometry(f"{monitor.width}x{monitor.height}+0+0")
                window.configure(bg=bg)
                window._breakkeeper_monitor = monitor
                tk.Label(window, text="Przerwa", bg=bg, fg=self._break_fg("white"), font=("Segoe UI", 32, "bold")).pack(expand=True)
                if timer_label is None:
                    timer_label = tk.Label(window, text="", bg=bg, fg=self._break_fg("white"), font=("Consolas", 44, "bold"))
                    timer_label.pack()
                tk.Label(window, text=f"Aby odłożyć: {HOTKEY_LABEL}", bg=bg, fg=self._break_fg("white"), font=("Segoe UI", 16)).pack(pady=32)
            # Flush all unmapped windows together before preparing their native
            # handles. None may become visible until every monitor is ready.
            self.root.update_idletasks()
            for window, monitor in zip(windows, monitors):
                if not placement.prepare_passthrough_window(window.winfo_id()):
                    raise RuntimeError("Nie udało się przygotować okna")
                bounds = placement.Rect(monitor.x, monitor.y, monitor.x + monitor.width, monitor.y + monitor.height)
                if not placement.apply_placement(window.winfo_id(), bounds) or placement.window_rect(placement.root_window_handle(window.winfo_id())) != bounds:
                    raise RuntimeError("Nie udało się ustawić okna na monitorze")
            self.break_windows = windows
            self.main_break_window = windows[0]
            self.break_timer_lbl = timer_label
            self.break_action_btn = None
            self.break_snooze_buttons = ()
            self._full_break_hotkey = hotkey
            self._full_break_monitors = signature
            self._full_break_poll_count = 0
            for window in windows:
                window.state("normal")
            self._full_break_poll_id = self.root.after(200, self._poll_full_passthrough_break)
            return True
        except (tk.TclError, RuntimeError, OSError):
            for window in windows:
                try:
                    window.destroy()
                except tk.TclError:
                    pass
            self.break_windows = []
            self.main_break_window = None
            self.break_timer_lbl = None
            self._full_break_hotkey = None
            hotkey.stop()
            return False

    def _poll_full_passthrough_break(self) -> None:
        self._full_break_poll_id = None
        hotkey = getattr(self, "_full_break_hotkey", None)
        if not hotkey or not self.is_break:
            return
        self._full_break_poll_count = getattr(self, "_full_break_poll_count", 0) + 1
        changed = False
        if self._full_break_poll_count >= 5:
            self._full_break_poll_count = 0
            signature = tuple((m.x, m.y, m.width, m.height) for m in get_safe_monitors(self.root))
            changed = signature != self._full_break_monitors
        if not hotkey.thread.is_alive() or hotkey.consume() or changed:
            self.snooze_break()
            return
        self._full_break_poll_id = self.root.after(200, self._poll_full_passthrough_break)

    def _build_main_break_window(self, bw: tk.Toplevel, monitor) -> None:
        self.main_break_window = bw
        if not getattr(self, "_break_input_tag", None):
            self._install_break_input_bindings()
        bw._breakkeeper_monitor = monitor

        bg = self._break_bg_color()
        layout = break_layout_metrics(monitor)
        widget_scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        scale = min(max(.70, min(1.42, min(monitor.width / 1920, monitor.height / 1080))) * widget_scale,
                    monitor.height / 850, monitor.width / 950)
        compact = (monitor.height <= 720 or monitor.width <= 1000
                   or monitor.height / max(scale, .1) < 850 or monitor.width / max(scale, .1) < 1100)
        layout["compact"] = int(compact)
        layout["content_width"] = min(monitor.width - 48, round(1400 * scale))
        self._break_layout = layout
        # Native labels retain a deliberate solid reading surface while the
        # configured, already dimmed image remains visible around them.
        container = bw
        self._break_content_container = None

        def label(text, pixels, color="white", weight="normal", family="Segoe UI"):
            return tk.Label(container, text=text, bg=bg, fg=self._break_fg(color),
                            font=(family, -max(12, round(pixels * scale)), weight),
                            wraplength=layout["content_width"], justify="center")

        context = label(self._text("break_context"), 16, "#929c96")
        if not compact:
            context.place(relx=.5, rely=.14, anchor="center")
        title = label(self._text("break_title"), 70, weight="bold")
        title.place(relx=.5, rely=.245, anchor="center")
        quote_zone = tk.Frame(container, bg=bg)
        quote_height = round(monitor.height * .09)
        quote_zone.place(relx=.5, rely=.355, anchor="n", width=layout["content_width"], height=quote_height)
        self._break_quote_height = quote_height
        self.quote_lbl = tk.Label(quote_zone, text="", bg=bg, fg=self._break_fg("#d0d0d0"),
                                  font=("Segoe UI", -max(17, round(28 * scale)), "italic"),
                                  wraplength=layout["content_width"] - 24, justify="center")
        self.quote_lbl.pack(fill="x", padx=12)
        self.action_lbl = label("", 14)

        if self._break_view_config["appearance"].get("show_timer", True):
            self.break_timer_lbl = label("", 128, "#ff5555", "bold", "Consolas")
            self.break_timer_lbl.place(relx=.5, rely=.545, anchor="center")
        else:
            self.break_timer_lbl = None
        self.break_inst_lbl = label(self._text("break_instruction_active"), 24, "#44ff44", "bold")
        self.break_inst_lbl.place(relx=.5, rely=.715, anchor="center")

        material_zone = tk.Frame(container, bg=bg)
        material_zone.place(relx=.5, rely=.805, anchor="n", width=layout["content_width"],
                            height=round(monitor.height * .08))
        self.material_frame = tk.Frame(material_zone, bg=bg)
        self.material_frame.pack(fill="both", expand=True)
        self.material_body_lbl = tk.Label(self.material_frame, text="", bg=bg, fg=self._break_fg("#98a29c"),
                                          font=("Segoe UI", -max(12, round(15 * scale))),
                                          wraplength=layout["content_width"] - 24, justify="center")
        self.material_body_lbl.pack(fill="x", padx=12)
        self.material_link_lbl = label("", 12)
        self.legal_lbl = self._create_break_legal_label(bw, monitor)
        self.link_feedback_lbl = label("", 12, "#b8c2cc")
        self.link_feedback_lbl.place(x=24, y=monitor.height - 76, anchor="sw")
        if self._break_view_config["appearance"].get("show_space_hint", True) and not compact:
            self.space_hint_lbl = label(self._text("space_hint_default"), 14, "#929c96")
            self.space_hint_lbl.place(x=24, y=monitor.height - 52, anchor="sw")
        else:
            self.space_hint_lbl = None
        self._break_active_elements = dict(context=context, title=title, quote_slot=quote_zone,
                                            quote=self.quote_lbl, timer=self.break_timer_lbl,
                                            instruction=self.break_inst_lbl, material_slot=material_zone,
                                            feedback=self.link_feedback_lbl, hint=self.space_hint_lbl)

        self._render_current_quote()
        self._render_current_brand_nudge()
        self._render_brand_footer(bw, bg, layout)

        snooze_actions = ctk.CTkFrame(bw, width=layout["snooze_width"],
                                    height=layout["snooze_height"], fg_color="transparent",
                                    corner_radius=0)
        snooze_actions.grid_propagate(False)
        snooze_actions.grid_rowconfigure(0, weight=1)
        snooze_buttons = []
        for column, key, fallback in ((0, "snooze_short_seconds", 30), (1, "snooze_long_seconds", 300)):
            seconds = int(self._break_view_config.get(key, fallback))
            minutes, rest = divmod(seconds, 60)
            caption = (f"{minutes} min {rest} s" if rest else f"{minutes} min") if minutes else f"{seconds} s"
            snooze_actions.grid_columnconfigure(column, weight=1, uniform="snooze")
            button = ctk.CTkButton(
                snooze_actions, text=f"Jeszcze\n{caption}",
                font=("Segoe UI", layout["snooze_font"], "bold"), width=1,
                height=layout["snooze_height"], fg_color=COLORS["secondary"],
                hover_color=COLORS["action_hover"],
                command=lambda seconds=seconds: self.snooze_break(seconds),
            )
            button.grid(row=0, column=column, sticky="nsew",
                        padx=(0, 2) if column == 0 else (2, 0))
            tooltip = ("Zamyka podgląd bez zapisywania zmian." if self.is_test_break else
                       f"Odkłada tę przerwę o {caption}. Nie zalicza jej jako ukończonej.")
            button._breakkeeper_tooltip = ToolTip(button, tooltip)
            snooze_buttons.append(button)
        snooze_actions.place(relx=0.98, rely=0.025, anchor="ne")
        self.break_action_btn = snooze_actions
        self.break_snooze_buttons = tuple(snooze_buttons)
        if self.is_test_break:
            tk.Label(bw, text="Podgląd - nie zapisuje zmian", fg=self._break_fg("#dddddd"), bg=bg,
                     font=("Segoe UI", 14)).place(relx=0.02, rely=0.025, anchor="nw")


    def _bind_break_refocus_tree(self, widget: tk.Misc) -> None:
        try:
            tag = getattr(self, "_break_input_tag", None)
            if tag:
                widget.bindtags((tag, *(item for item in widget.bindtags() if item != tag)))
        except tk.TclError:
            return
        for child in widget.winfo_children():
            self._bind_break_refocus_tree(child)

    def _create_break_legal_label(self, window, monitor):
        if window is not self.main_break_window:
            return None
        scale = min(max(.70, min(1.42, min(monitor.width / 1920, monitor.height / 1080)))
                    * ctk.ScalingTracker.get_widget_scaling(self.root), monitor.height / 700)
        margin = max(16, round(24 * scale))
        label = tk.Label(window, text="", font=("Segoe UI", -max(12, round(14 * scale))),
                         fg=self._break_fg("#b8c2cc"), bg=self._break_bg_color(), justify="left",
                         wraplength=max(240, monitor.width - 2 * margin - round(190 * scale)))
        label.place(x=margin, y=monitor.height - margin, anchor="sw")
        if not hasattr(self, "_break_legal_labels"):
            self._break_legal_labels = []
        self._break_legal_labels.append(label)
        return label

    def _break_footer_logo(self, target_w: int) -> ImageTk.PhotoImage:
        logo_path = ASSETS_DIR / self.brand.logo_file
        stat = logo_path.stat()
        logo_source = (logo_path, stat.st_mtime_ns, stat.st_size)
        key = (*logo_source, target_w)
        cached = getattr(self, "_break_footer_logo_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        original = (self._header_logo_image.cget("light_image")
                    if getattr(self, "_header_logo_source", None) == logo_source
                    else None)
        with (nullcontext(original) if original is not None else Image.open(logo_path)) as pil_img:
            target_h = int(pil_img.height * (target_w / max(1, pil_img.width)))
            size = (target_w, target_h)
            if pil_img.mode in ("RGBA", "LA"):
                # Pillow's RGBA resize drops reducing_gap in its
                # internal alpha-premultiplied conversion.
                mode = {"RGBA": "RGBa", "LA": "La"}[pil_img.mode]
                resized = pil_img.convert(mode).resize(
                    size, Image.Resampling.LANCZOS, reducing_gap=3.0
                ).convert(pil_img.mode)
            else:
                resized = pil_img.resize(size, Image.Resampling.LANCZOS, reducing_gap=3.0)
        logo_img = ImageTk.PhotoImage(resized, master=self.root)
        self._break_footer_logo_cache = (key, logo_img)
        return logo_img

    def _prepare_break_assets(self) -> None:
        """Prepare configured static images without creating break windows."""
        try:
            monitors = get_safe_monitors(self.root)
            appearance = self.config["appearance"]
            if appearance.get("show_brand_footer", True):
                primary = next((monitor for i, monitor in enumerate(monitors)
                                if is_primary_monitor(monitor, i, monitors)), None)
                if primary is not None:
                    try:
                        self._break_footer_logo(break_layout_metrics(primary)["footer_logo_width"])
                    except (OSError, ValueError, tk.TclError):
                        pass  # The normal renderer can fall back to the brand name.
            path = str(appearance.get("background_image", "")).strip()
            if path:
                bg = self._break_bg_color()
                for monitor in monitors:
                    self._break_background_cache.load_resized(path, monitor.width, monitor.height,
                                                              background_color=bg)
        except (OSError, ValueError, tk.TclError):
            pass  # A break still has its ordinary lazy image and fallback path.

    def _render_brand_footer(self, bw: tk.Toplevel, bg: str, layout: dict[str, int]) -> None:
        if not self._break_view_config["appearance"].get("show_brand_footer", True):
            return
        logo_path = ASSETS_DIR / self.brand.logo_file
        footer = tk.Frame(bw, bg=bg)
        self._break_brand_footer = footer
        footer.place(relx=0.985, rely=0.985, anchor="se")
        tk.Label(footer, text=self.brand.copy("signature"), font=("Segoe UI", layout["footer_font"], "italic"), fg=self._break_fg("#b8c2cc"), bg=bg).pack(pady=(0, 4))
        if logo_path.exists():
            try:
                logo_img = self._break_footer_logo(layout["footer_logo_width"])
                self._logo_image_refs.append(logo_img)
                logo = tk.Label(footer, image=logo_img, bg=bg)
                logo.pack()
            except Exception:
                tk.Label(footer, text=self.brand.brand_name, font=("Segoe UI", layout["footer_font"]), fg=self._break_fg("#b8c2cc"), bg=bg).pack()
        else:
            tk.Label(footer, text=self.brand.brand_name, font=("Segoe UI", layout["footer_font"]), fg=self._break_fg("#b8c2cc"), bg=bg).pack()

    def _select_brand_nudge(self, test: bool = False) -> dict | None:
        if test:
            candidates = [self.current_quote.get("brand_nudge")]
            candidates.extend(self.quote_repo.brand_nudges)
            prepared = [item for nudge in candidates if isinstance(nudge, dict)
                        and (item := self._prepare_brand_nudge(nudge, 25))]
            if not prepared or int(self._break_view_config.get("brand_ad_frequency", 4)) <= 0:
                return None
            index = getattr(self, "_preview_nudge_index", -1) + 1
            self._preview_nudge_index = index
            return prepared[index % len(prepared)]
        started = max(0, int(self.stats.snapshot().get("total_breaks_started", 0)))
        if getattr(self, "_brand_nudge_break_id", None) == started:
            cached = getattr(self, "_brand_nudge_for_break", None)
            return cached if self._prepare_brand_nudge(cached, started) else None
        self._brand_nudge_break_id = started
        self._brand_nudge_for_break = None
        if not brand_material_due(started, self.config.get("brand_ad_frequency", 4)):
            return None

        quote_nudge = (self.current_quote or {}).get("brand_nudge")
        prepared = self._prepare_brand_nudge(quote_nudge, started)
        if prepared:
            self._brand_nudge_for_break = prepared
            return prepared

        for material in self.remote_materials if should_fetch_remote_content(self.config) else []:
            prepared = self._prepare_brand_nudge(self._material_to_nudge(material), started)
            if prepared:
                self._brand_nudge_for_break = prepared
                return prepared

        for _ in range(max(1, len(getattr(self.quote_repo, "brand_nudges", [])))):
            prepared = self._prepare_brand_nudge(self.quote_repo.next_brand_nudge(started), started)
            if prepared:
                self._brand_nudge_for_break = prepared
                return prepared
        return None

    def _material_to_nudge(self, material: dict) -> dict:
        if not isinstance(material, dict):
            return {}
        return {
            "id": material.get("id", ""),
            "text": material.get("text") or material.get("body") or material.get("title", ""),
            "action_text": material.get("action_text") or material.get("cta_text", ""),
            "action_link": material.get("action_link") or material.get("url", ""),
            "action_link_key": material.get("action_link_key", ""),
            "content_kind": material.get("content_kind", ""),
            "_remote_material": True,
            "active_from": material.get("active_from", ""),
            "active_to": material.get("active_to", ""),
            "utm_campaign": material.get("utm_campaign", str(material.get("id", "break_material"))),
            "min_breaks_started": material.get("min_breaks_started", 6),
            "requires_mdr": bool(material.get("requires_mdr", False)),
            "requires_educational_disclaimer": bool(material.get("requires_educational_disclaimer", False)),
        }

    def _prepare_brand_nudge(self, nudge: dict | None, breaks_started: int) -> dict | None:
        if not isinstance(nudge, dict):
            return None
        view_config = self._break_view_config
        if nudge.get("_remote_material") and (
            not should_fetch_remote_content(view_config)
            or not active_between(nudge, dt.date.today().isoformat())
        ):
            return None
        if int(nudge.get("min_breaks_started", 0) or 0) > breaks_started:
            return None
        material_kind = brand_material_kind(nudge)
        content_config = view_config.get("content", {})
        if material_kind == "promotion" and not content_config.get("promotional_materials_enabled", True):
            return None
        if material_kind == "education" and not content_config.get("educational_materials_enabled", True):
            return None
        fingerprint = " ".join(
            str(nudge.get(key, ""))
            for key in ("id", "text", "action_text", "action_link", "action_link_key")
        ).lower()
        if self._is_checklist_material(nudge) and (
            view_config["appearance"].get("checklist_received") or not view_config["appearance"].get("show_checklist")
        ):
            return None
        if ("koszulka" in fingerprint) and breaks_started < 25:
            return None

        prepared = dict(nudge)
        prepared["content_kind"] = material_kind
        link_key = str(prepared.get("action_link_key", "")).strip()
        if link_key:
            prepared["action_link"] = getattr(self.brand, link_key, "")
        if not str(prepared.get("text", "")).strip():
            return None
        return prepared

    def _select_primary_quote(self, test: bool = False) -> dict:
        if test:
            config = self._break_view_config
            candidates = [quote for quote in self.quote_repo.all_quotes(config.get("content", {}).get("tone_mode"))
                          if self._primary_quote_allowed(quote)
                          and (not quote.get("_remote_quote") or should_fetch_remote_content(config))]
            if candidates:
                index = getattr(self, "_preview_quote_index", -1) + 1
                self._preview_quote_index = index
                return candidates[index % len(candidates)]
            return {"text": "Zmień pozycję i daj oczom odpocząć."}
        self.quote_repo.remote_enabled = should_fetch_remote_content(self.config)
        started = self.stats.snapshot().get("total_breaks_started", 0)
        quote_count = max(1, len(self.quote_repo.all_quotes()))
        for _ in range(quote_count):
            quote = self.quote_repo.next_quote(None if test else started)
            if self._primary_quote_allowed(quote):
                return quote
        return {
            "text": self._text("break_context"),
            "requires_educational_disclaimer": False,
        }

    def _primary_quote_allowed(self, quote: dict) -> bool:
        view_config = self._break_view_config
        content = view_config.get("content", {})
        kind = brand_material_kind(quote)
        if kind == "promotion" and not content.get("promotional_materials_enabled", True):
            return False
        material = kind == "promotion" or any(quote.get(key) for key in (
            "action_text", "action_link", "action_link_key")) or self._is_checklist_material(quote)
        if not material:
            return True
        if int(view_config.get("brand_ad_frequency", 4)) <= 0:
            return False
        if kind == "education" and not content.get("educational_materials_enabled", True):
            return False
        appearance = view_config.get("appearance", {})
        if self._is_checklist_material(quote) and (appearance.get("checklist_received")
                                                  or not appearance.get("show_checklist", True)):
            return False
        return True

    @staticmethod
    def _is_checklist_material(item: dict) -> bool:
        if item.get("action_link_key") == "checklist_url" or item.get("material_id") == "checklista-zdrowego-biurka":
            return True
        if item.get("id") in {"materialy-eplecy-checklista-49", "checklista-zdrowego-biurka"}:
            return True
        if item.get("id") in {"biurko-monitor-01", "biurko-laptop-stanowisko-48"}:
            return bool(item.get("action_link") or item.get("action_text"))
        # Already cached legacy records may lack the explicit material marker.
        from urllib.parse import urlsplit
        try:
            link = urlsplit(str(item.get("action_link", "")))
        except ValueError:
            return False
        return link.hostname in {"eplecy.pl", "www.eplecy.pl"} and link.path.rstrip("/") == "/checklista-zdrowego-biurka"

    def _open_checklist_from_settings(self) -> None:
        # Opening the delivery page does not prove receipt. Only the existing
        # explicit user preference changes checklist_received on Save.
        self._open_link_safe(self.brand.checklist_url)

    def _remove_checklist_panel_trace(self) -> None:
        previous = getattr(self, "_checklist_received_trace", None)
        if previous is not None:
            variable, trace = previous
            variable.trace_remove("write", trace)
            self._checklist_received_trace = None

    def _render_current_quote(self) -> None:
        if not self.current_quote or not hasattr(self, "quote_lbl"):
            return
        self.quote_lbl.config(text=display_text(self.current_quote.get("text", "")))
        height = getattr(self, "_break_quote_height", None)
        if height is not None:
            self.quote_lbl.update_idletasks()
            if self.quote_lbl.winfo_reqheight() > height:
                # Never crop a remote wall of text or move the timer. Local
                # candidates are measured in the very same font and fixed slot.
                candidates = [quote for quote in self.quote_repo.all_quotes(self._break_view_config.get("content", {}).get("tone_mode"))
                              if not quote.get("_remote_quote") and self._primary_quote_allowed(quote)]
                candidates.append({"text": "Zmień pozycję i daj oczom odpocząć."})
                for quote in candidates:
                    self.quote_lbl.config(text=display_text(quote.get("text", "")))
                    self.quote_lbl.update_idletasks()
                    if self.quote_lbl.winfo_reqheight() <= height:
                        self.current_quote = quote
                        break
        if hasattr(self, "action_lbl"):
            self.action_lbl.pack_forget()
        self._render_legal()

    def _render_current_brand_nudge(self) -> None:
        self._rendered_brand_nudge = None
        if not hasattr(self, "material_frame"):
            return
        if not self.current_brand_nudge or getattr(self, "_break_layout", {}).get("compact"):
            self.material_frame.pack_forget()
            self._render_legal()
            return
        if not self.material_frame.winfo_ismapped():
            self.material_frame.pack(fill="both", expand=True)
        self._rendered_brand_nudge = self.current_brand_nudge
        self.material_body_lbl.config(text=display_text(self.current_brand_nudge.get("text", "")))
        self.material_body_lbl.update_idletasks()
        if self.material_body_lbl.winfo_reqheight() > self.material_frame.master.winfo_height():
            self.material_frame.pack_forget()
            self._rendered_brand_nudge = None
        # Wymuszony ekran przerwy nie otwiera stron. Materiał zostaje spokojnym,
        # pasywnym kontekstem, a użytkownik zachowuje pełną kontrolę nad wyjściem.
        self.material_link_lbl.pack_forget()
        self._render_legal()

    def _render_legal(self) -> None:
        labels = list(getattr(self, "_break_legal_labels", []))
        if hasattr(self, "legal_lbl") and self.legal_lbl not in labels:
            labels.append(self.legal_lbl)
        if not labels:
            return
        disclaimers = []
        for item in (self.current_quote or {}, getattr(self, "_rendered_brand_nudge", {}) or {}):
            if item.get("requires_educational_disclaimer"):
                disclaimers.append(self.brand.copy("educational_disclaimer"))
            if item.get("requires_mdr"):
                disclaimers.append(self.brand.copy("mdr_disclaimer"))
        unique = []
        for item in disclaimers:
            if item and item not in unique:
                unique.append(item)
        for label in labels:
            label.config(text=display_text(" ".join(unique)))
        self._position_break_auxiliary()

    def _position_break_auxiliary(self) -> None:
        legal = getattr(self, "legal_lbl", None)
        window = getattr(self, "main_break_window", None)
        if legal is None or window is None or not hasattr(window, "_breakkeeper_monitor"):
            return
        if getattr(self, "_break_ready_to_return", False):
            for widget in (legal, getattr(self, "space_hint_lbl", None), getattr(self, "link_feedback_lbl", None)):
                if widget is not None:
                    widget.place_forget()
            return
        monitor = window._breakkeeper_monitor
        scale = min(max(.70, min(1.42, min(monitor.width / 1920, monitor.height / 1080)))
                    * ctk.ScalingTracker.get_widget_scaling(self.root), monitor.height / 700)
        margin = max(16, round(24 * scale))
        gap = max(8, round(8 * scale))
        footer = getattr(self, "_break_brand_footer", None)
        footer_width = 0
        if footer is not None and footer.winfo_exists() and footer.master is window:
            footer.update_idletasks()
            footer_width = footer.winfo_reqwidth() + gap
        wrap = max(100, monitor.width - 2 * margin - footer_width)
        # One bottom-left column, including after content/setting changes.
        bottom = monitor.height - margin
        widgets = [legal]
        for name in ("space_hint_lbl", "link_feedback_lbl"):
            widget = getattr(self, name, None)
            if widget is not None:
                if getattr(self, "_break_ready_to_return", False):
                    widget.place_forget()
                else:
                    widgets.append(widget)
        visible = []
        for widget in widgets:
            if widget.cget("text"):
                widget.configure(justify="left", anchor="w", wraplength=wrap)
                visible.append(widget)
            else:
                widget.place_forget()
        if visible:
            window.update_idletasks()
        for widget in visible:
            widget.place(x=margin, y=bottom, anchor="sw")
            bottom -= widget.winfo_reqheight() + gap

    def update_break_ui(self) -> None:
        if not self.is_break:
            return
        if getattr(self, "_break_ready_to_return", False):
            self._show_break_ready()
            return
        if getattr(self, "break_timer_lbl", None) is not None:
            mins = max(0, self.break_time_left) // 60
            secs = max(0, self.break_time_left) % 60
            self.break_timer_lbl.config(text=f"{mins:02d}:{secs:02d}")
        self._set_tray_title(self._tray_title_text())

    def cycle_quote(self, _event: tk.Event | None = None) -> str | None:
        if not self.is_break:
            return None
        if getattr(self, "_break_ready_to_return", False):
            return "break"
        if self.quote_cycles_left <= 0:
            messages = self.stop_messages or STOP_MESSAGES
            self.current_quote = {
                "text": messages[self.stats.snapshot().get("total_breaks_started", 0) % len(messages)],
                "requires_educational_disclaimer": False,
            }
            self.current_brand_nudge = None
            if hasattr(self, "quote_lbl"):
                self.quote_lbl.config(text=display_text(self.current_quote["text"]))
            if hasattr(self, "action_lbl"):
                self.action_lbl.pack_forget()
            self._render_current_brand_nudge()
            self._render_legal()
            return "break"
        self.quote_cycles_left -= 1
        self.current_quote = self._select_primary_quote(test=self.is_test_break)
        self.current_brand_nudge = self._select_brand_nudge(test=self.is_test_break)
        self._render_current_quote()
        self._render_current_brand_nudge()
        return "break"

    def _install_break_input_bindings(self) -> None:
        # First bindtag consumes READY input before CTk button, logo and window
        # handlers. A single tag also covers secondary monitors and child canvases.
        tag = f"PrzerywnikBreak{id(self)}"
        self._break_input_tag = tag
        self._break_input_commands = []
        bindings = {
            "<ButtonPress-1>": lambda event: self._on_break_pointer(True),
            "<ButtonRelease-1>": lambda event: self._on_break_pointer(False),
            "<KeyPress-Return>": self.on_enter_break,
            "<KeyRelease-Return>": self.on_return_key_release,
            "<KeyPress-Escape>": lambda event: self._on_break_key("escape", True),
            "<KeyRelease-Escape>": lambda event: self._on_break_key("escape", False),
            "<KeyPress-space>": lambda event: self._on_break_key("space", True),
            "<KeyRelease-space>": lambda event: self._on_break_key("space", False),
        }
        for sequence, callback in bindings.items():
            command = self.root.bind_class(tag, sequence, callback)
            self._break_input_commands.append((sequence, command))

    def _cancel_break_after(self, attribute: str) -> None:
        after_id = getattr(self, attribute, None)
        if after_id is not None:
            self.root.after_cancel(after_id)
            setattr(self, attribute, None)

    @staticmethod
    def _break_double_click_ms() -> int:
        if sys.platform == "win32":
            import ctypes
            return max(1, min(5000, int(ctypes.windll.user32.GetDoubleClickTime())))
        return 500

    def _mark_break_return_intent(self) -> None:
        self._break_exit_requested = True
        self._cancel_break_after("_break_exit_after_id")
        self._cancel_break_refocus()
        for item in getattr(self, "_break_ready_elements", []):
            item["action"].configure(text=self._text("break_ready_pending"), fg_color="#106b38")

    def _queue_break_return(self) -> None:
        self._cancel_break_after("_break_exit_after_id")
        if not getattr(self, "_break_exit_requested", False):
            return
        def finish() -> None:
            self._break_exit_after_id = None
            held = any(getattr(self, name, False) for name in (
                "_return_key_down", "_escape_key_down", "_space_key_down", "_break_pointer_down"))
            if self.is_break and self._break_ready_to_return and not held:
                self.return_to_work()
        # Keep the overlay alive through the native double-click interval, so
        # the second click cannot reach an application underneath it.
        self._break_exit_after_id = self.root.after(self._break_double_click_ms(), finish)

    def _on_break_pointer(self, pressed: bool) -> str | None:
        ready = getattr(self, "_break_ready_to_return", False)
        if pressed:
            fresh = not getattr(self, "_break_pointer_down", False)
            self._break_pointer_down = True
            self._break_pointer_armed = ready and fresh
            if ready:
                self._cancel_break_after("_break_exit_after_id")
                if fresh:
                    self._mark_break_return_intent()
        else:
            armed = getattr(self, "_break_pointer_armed", False)
            self._break_pointer_down = False
            self._break_pointer_armed = False
            if ready and (armed or getattr(self, "_break_exit_requested", False)):
                self._queue_break_return()
            elif not ready:
                self._schedule_break_refocus(delays=(80, 250))
        return "break" if ready else None

    def _on_break_key(self, key: str, pressed: bool) -> str:
        down_attr = {"return": "_return_key_down", "escape": "_escape_key_down",
                     "space": "_space_key_down"}[key]
        release_attr = {"return": "_return_release_id", "escape": "_escape_release_id",
                        "space": "_space_release_id"}[key]
        armed_attr = f"_break_{key}_armed"
        ready = getattr(self, "_break_ready_to_return", False)
        if pressed:
            self._cancel_break_after(release_attr)
            if getattr(self, down_attr, False):
                return "break"
            setattr(self, down_attr, True)
            setattr(self, armed_attr, ready)
            if ready:
                self._mark_break_return_intent()
            elif key == "escape":
                self.snooze_break()
            elif key == "space":
                self.cycle_quote()
        else:
            self._cancel_break_after(release_attr)
            def release() -> None:
                setattr(self, release_attr, None)
                setattr(self, down_attr, False)
                armed = getattr(self, armed_attr, False)
                setattr(self, armed_attr, False)
                if (armed or getattr(self, "_break_exit_requested", False)) and self.is_break and self._break_ready_to_return:
                    self._queue_break_return()
            # Tk/Windows autorepeat can produce release/press pairs. A press
            # cancels this reset, retaining the latch across the READY boundary.
            setattr(self, release_attr, self.root.after(60, release))
        return "break"

    def on_enter_break(self, _event: tk.Event | None = None) -> str:
        return self._on_break_key("return", True)

    def on_return_key_release(self, _event: tk.Event | None = None) -> str:
        return self._on_break_key("return", False)

    def _finish_preview(self) -> None:
        try:
            self._close_break_windows()
        finally:
            self.is_break = False
            self.is_test_break = False
            self._break_ready_to_return = False
            self._preview_config = None
            self.current_high_priority = None
            self.is_running = self._test_break_restore_running
            self.work_time_left = self._test_break_restore_work_time if self.is_running else 0
            if self._test_break_restore_engine is not None:
                self.timer_engine.restore(self._test_break_restore_engine)
                self.work_time_left = self.timer_engine.remaining_seconds()
                self._session_started_monotonic = self.timer_engine.clock()
                if self.timer_engine.state == TimerState.AFK_PAUSED:
                    self._afk_start_time = self._session_started_monotonic
            self._flow_grant_active = bool(getattr(self, "_test_break_restore_flow_grant", False))
            self._set_status_feedback(text="Podgląd zamknięty. Zmiany pozostały w ustawieniach.")
            self._sync_status_buttons()
            self._update_time_displays()
            focus = getattr(self, "_preview_focus", None)
            if focus is not None:
                try:
                    focus.focus_set()
                except tk.TclError:
                    pass

    def snooze_break(self, seconds: int | None = None) -> None:
        if not self.is_break:
            return
        if self.is_test_break:
            self._finish_preview()
            return
        if getattr(self, "_break_ready_to_return", False):
            self.return_to_work()
            return
        # Explicit duration choices override automatic Flow extension.
        # The existing snoozed state gates this flag across normal transitions;
        # preview returns above and preserves the interrupted countdown's policy.
        self._fixed_snooze = True
        self.stats.mark_snooze()
        self._telemetry_event("snooze", stage="break")
        self._close_break_windows()
        self.is_break = False
        self._break_ready_to_return = False
        self.current_high_priority = None
        self.work_time_left = (int(self.config.get("snooze_long_seconds", 300))
                               if seconds is None else seconds)
        self.timer_engine.start_work(self.work_time_left, reset_flow=False, preserve_worked=True)
        self._reset_notification_tracking()
        self._status_snoozed = True
        self._session_started_monotonic = self.timer_engine.clock()
        self._refresh_stats_labels()
        self._sync_status_buttons()
        self._update_time_displays()

    def _complete_break(self) -> None:
        if not self.is_break:
            return
        if self.is_test_break:
            self._finish_preview()
            return
        if getattr(self, "_break_ready_to_return", False):
            return
        # Transition before touching persistent counters: a retry must not
        # credit the same deadline twice, including after a save failure.
        self._break_ready_to_return = True
        if sys.platform == "win32":
            import ctypes
            for name, virtual_key in (("_return_key_down", 0x0D),
                                      ("_escape_key_down", 0x1B),
                                      ("_space_key_down", 0x20),
                                      ("_break_pointer_down", 0x01)):
                if ctypes.windll.user32.GetAsyncKeyState(virtual_key) & 0x8000:
                    setattr(self, name, True)
        self.break_time_left = 0
        self.timer_engine.mark_break_ready()
        break_seconds = getattr(self, "_active_break_seconds", int(self.config.get("break_time_seconds", 120)))
        self.stats.mark_break_completed(break_seconds)
        self._telemetry_event("break_completed", stage="break")
        if (getattr(self, "_quiet_system_break", False)
                or getattr(self, "_break_auto_close", effective_behavior(self.config).get("auto_close_break_screen", False))):
            self.return_to_work()
            return
        self._update_time_displays()
        self._show_break_ready()
        self._refresh_stats_labels()
        self._sync_status_buttons()

    def _show_break_ready(self) -> None:
        if getattr(self, "_break_ready_elements", []):
            return
        if getattr(self, "_break_content_container", None) is not None:
            self._break_content_container.place_forget()
        for widget in getattr(self, "_break_active_elements", {}).values():
            if widget is not None:
                widget.place_forget()
        old_action = getattr(self, "break_action_btn", None)
        self._hide_break_snooze_tooltips()
        if old_action is not None:
            old_action.place_forget()
            tooltip = getattr(old_action, "_breakkeeper_tooltip", None)
            if tooltip is not None:
                tooltip._hide()
        for label in getattr(self, "_break_completion_labels", []):
            label.place_forget()
        for label in getattr(self, "_break_legal_labels", []):
            label.place_forget()
        self._break_ready_elements = []
        for window in getattr(self, "break_windows", []):
            monitor = window._breakkeeper_monitor
            width, height = monitor.width, monitor.height
            base = max(.68, min(1.5, min(width / 1920, height / 1080)))
            bg = self._break_bg_color()
            panel = tk.Frame(window, bg=bg)
            action = ctk.CTkButton(panel, command=self._request_break_return)
            # CTk dimensions are logical; native Tk labels below use pixels.
            widget_scale = ctk.ScalingTracker.get_widget_scaling(action)
            scale = min(base * widget_scale, height / 700, width / 600)
            gap_scale = scale * (.65 if height <= 720 or width <= 1000 else 1)
            content_width = min(width - 48, round(1400 * scale))
            def label(text, size, color="white", bold=False):
                return tk.Label(panel, text=text, bg=bg, fg=self._break_fg(color),
                                font=("Segoe UI", -round(size * scale), "bold" if bold else "normal"),
                                wraplength=content_width, justify="center")
            title = label(self._text("break_ready_title"), 46, bold=True)
            action.configure(text=self._text("break_ready_action"), width=400 * scale / widget_scale,
                                  height=112 * scale / widget_scale, corner_radius=10 * scale / widget_scale,
                                  fg_color="#157f43", hover_color="#106b38", text_color="white",
                                  font=("Segoe UI", round(28 * scale / widget_scale), "bold"),
                                  )
            hint = label(self._text("break_ready_hint"), 18, "#c4cdd6")
            panel.update_idletasks()
            gap = round(48 * gap_scale)
            action_y = title.winfo_reqheight() + gap
            hint_y = action_y + action.winfo_reqheight() + gap
            panel_height = hint_y + hint.winfo_reqheight()
            panel.place(relx=.5, y=round(height * .485) - panel_height // 2,
                        anchor="n", width=content_width, height=panel_height)
            title.place(x=(content_width - title.winfo_reqwidth()) // 2, y=0)
            action.place(x=((content_width - action.winfo_reqwidth()) // 2) / widget_scale,
                         y=action_y / widget_scale)
            hint.place(x=(content_width - hint.winfo_reqwidth()) // 2, y=hint_y)
            self._break_ready_elements.append(dict(window=window, panel=panel, title=title,
                                                   action=action, hint=hint))
            self._bind_break_refocus_tree(window)
        if self._break_ready_elements:
            self.break_action_btn = self._break_ready_elements[0]["action"]
            try:
                self.break_action_btn.focus_set()
            except tk.TclError:
                pass
            self._schedule_break_refocus(delays=(80, 250, 700))

    def _request_break_return(self) -> None:
        if self.is_break and getattr(self, "_break_ready_to_return", False):
            self._mark_break_return_intent()
            self._queue_break_return()

    def return_to_work(self) -> None:
        if not self.is_break or not getattr(self, "_break_ready_to_return", False):
            return
        if self.is_test_break:
            self._finish_preview()
            return
        self._break_ready_to_return = False
        self._quiet_system_break = False
        self._close_break_windows()
        self.is_break = False
        self.is_test_break = False
        self.current_high_priority = None
        self.is_running = True
        self.work_time_left = int(self.config["work_time_minutes"]) * 60
        self.timer_engine.start_work(self.work_time_left)
        self._session_started_monotonic = self.timer_engine.clock()
        self._reset_notification_tracking()
        self.stats.mark_work_return()
        self._status_snoozed = False
        self._telemetry_event("work_return", stage="return")
        self._refresh_stats_labels()
        self._schedule_support_prompt()
        self._sync_status_buttons()
        self._update_time_displays()
        milestone = next_unseen_milestone(self.stats.snapshot())
        if milestone:
            self._queue_milestone(milestone)

    def _queue_milestone(self, milestone: Milestone) -> None:
        if self.pending_milestone is not None:
            return
        self.pending_milestone = milestone
        self._set_tray_title(self._tray_title_text())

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

    def _hide_break_snooze_tooltips(self) -> None:
        for button in getattr(self, "break_snooze_buttons", ()):
            tooltip = getattr(button, "_breakkeeper_tooltip", None)
            if tooltip is not None:
                tooltip._hide()

    def _close_break_windows(self) -> None:
        poll = getattr(self, "_full_break_poll_id", None)
        if poll is not None:
            self.root.after_cancel(poll)
            self._full_break_poll_id = None
        hotkey = getattr(self, "_full_break_hotkey", None)
        if hotkey is not None:
            hotkey.stop()
            self._full_break_hotkey = None
        self._hide_break_snooze_tooltips()
        self._cancel_break_refocus()
        for attribute in ("_return_release_id", "_escape_release_id", "_space_release_id", "_break_exit_after_id"):
            self._cancel_break_after(attribute)
        tag = getattr(self, "_break_input_tag", None)
        if tag:
            for sequence, command in getattr(self, "_break_input_commands", []):
                self.root.unbind_class(tag, sequence)
                if command:
                    self.root.deletecommand(command)
            self._break_input_tag = None
            self._break_input_commands = []
        self._break_exit_requested = False
        for bw in self.break_windows:
            try:
                if bw.winfo_exists():
                    try:
                        bw.grab_release()
                    except tk.TclError:
                        pass
                    bw.destroy()
            except tk.TclError:
                # A window may already have been destroyed by Windows/Tk.
                # Continue releasing the remaining monitors.
                pass
        self.break_windows = []
        self.main_break_window = None
        self.break_action_btn = None
        self.break_snooze_buttons = ()
        self._break_completion_labels = []
        self._break_ready_elements = []
        self._break_legal_labels = []
        self._logo_image_refs.clear()
        self._background_refs.clear()

    @property
    def _break_view_config(self) -> dict:
        return (getattr(self, "_preview_config", None) or self.config) if getattr(self, "is_test_break", False) else self.config

    def _break_bg_color(self) -> str:
        appearance = self._break_view_config["appearance"]
        background = safe_break_background(appearance.get("background_color"))
        if (appearance.get("break_follows_theme", False) and appearance.get("app_theme") == "light"
                and background == "#050505" and not appearance.get("background_image")):
            return "#f4f6f4"
        return background

    def _break_fg(self, color: str) -> str:
        if self._break_bg_color() != "#f4f6f4":
            return color
        return {"#ff5555": "#ad2020", "#44ff44": "#12672c"}.get(color.lower(), "#303b34")

    def _apply_break_background(self, window: tk.Toplevel, monitor) -> None:
        path = str(self._break_view_config["appearance"].get("background_image", "")).strip()
        if not path:
            return
        image_path = Path(path)
        try:
            cache = getattr(self, "_break_background_cache", None)
            if cache is None:
                cache = ResizedImageCache()
                self._break_background_cache = cache
            image = cache.load_resized(image_path, monitor.width, monitor.height, background_color=self._break_bg_color())
            if image is None:
                return
            photo = ImageTk.PhotoImage(image)
            self._background_refs.append(photo)
            label = tk.Label(window, image=photo, borderwidth=0)
            label.place(x=0, y=0, relwidth=1, relheight=1)
        except Exception:
            pass

    # ---------- Notifications, tray, lifecycle ----------

    def show_notification(self, seconds_left: int) -> None:
        mins, secs = divmod(seconds_left, 60)
        text = f"Przerwa za {mins} min {secs} sek" if mins else f"Przerwa za {secs} sekund"
        self._show_notification_overlay(text)

    def show_notification_custom(self, text: str, *, sound: bool = True, duration_seconds: float | None = None, expires_at: float | None = None) -> None:
        self._show_notification_overlay(text, sound=sound, duration_seconds=duration_seconds, expires_at=expires_at)

    def _show_notification_overlay(self, text: str, *, sound: bool = True, duration_seconds: float | None = None, expires_at: float | None = None) -> None:
        """One emission, prepared invisibly and copied once onto every monitor."""
        generation = getattr(self, "_notification_generation", 0) + 1
        self._notification_generation = generation
        if sound:
            self._play_sound("SystemAsterisk")
        for overlay in tuple(self.overlay_windows):
            self._destroy_overlay(overlay)
        areas = placement.get_work_areas()
        if not areas:
            self._set_status_feedback(text=text)
            return
        lifetime = float(self.config["notification_duration_seconds"] if duration_seconds is None else duration_seconds)
        closes_at = self.timer_engine.clock() + lifetime
        if expires_at is not None:
            closes_at = min(closes_at, expires_at)
        prepared = []
        try:
            for area in areas:
                top = tk.Toplevel(self.root)
                top.withdraw()
                prepared.append(top)
                self.overlay_windows.append(top)
                top._breakkeeper_generation = generation
                top.overrideredirect(True)
                top.attributes("-alpha", 0)
                top.attributes("-topmost", True)
                top.configure(bg=COLORS["action"][0])
                apply_window_icon(top)
                scale = max(.5, area.dpi / 96)
                label = tk.Label(top, text=display_text(text), font=("Segoe UI", -max(1, round(16 * 96 / 72 * scale)), "bold"),
                                 bg=COLORS["action"][0], fg="white", padx=round(20*scale), pady=round(10*scale),
                                 wraplength=max(100, min(round(620*scale), area.bounds.width - round(80*scale))))
                label.pack()
                top.update_idletasks()
                if generation != self._notification_generation:
                    return
                width = min(top.winfo_reqwidth(), area.bounds.width)
                height = min(top.winfo_reqheight(), area.bounds.height - 20)
                rect = placement.Rect(area.bounds.left + (area.bounds.width-width)//2, area.bounds.top+20,
                                      area.bounds.left + (area.bounds.width-width)//2 + width, area.bounds.top+20+height)
                top.geometry(f"{width}x{height}+0+0")
                top.update_idletasks()
                if not placement.prepare_notification_window(top.winfo_id()):
                    raise OSError("Cannot prepare passive notification")
                placement.apply_placement(top.winfo_id(), rect)
                top.deiconify()
                top.update_idletasks()
                if generation != self._notification_generation:
                    return
                if not placement.align_notification_window(top.winfo_id(), area):
                    raise OSError("Cannot position notification")
                top._breakkeeper_message = text
                top._breakkeeper_label = label
                top._breakkeeper_area = area
                top._breakkeeper_rect = placement.visible_window_rect(placement.root_window_handle(top.winfo_id()))
            def reveal():
                prepared[0]._breakkeeper_reveal_after_id = None
                if generation != self._notification_generation:
                    return
                try:
                    # Map/Expose events must reach Tk before its drawing idles.
                    # Draining only idles here paints the labels without pumping
                    # input, timers or a second application event loop.
                    self.root.update_idletasks()
                    if generation != self._notification_generation:
                        return
                    for window in prepared:
                        if not placement.align_notification_window(window.winfo_id(), window._breakkeeper_area):
                            raise OSError("Cannot finalize notification position")
                        window._breakkeeper_rect = placement.visible_window_rect(placement.root_window_handle(window.winfo_id()))
                    if closes_at <= self.timer_engine.clock():
                        self._destroy_overlay(prepared[0])
                        return
                    for window in prepared:
                        window.attributes("-alpha", 0.88)
                        if generation != self._notification_generation:
                            return
                    delay = max(1, math.floor((closes_at-self.timer_engine.clock())*1000))
                    prepared[0]._breakkeeper_close_after_id = prepared[0].after(
                        delay, lambda overlay=prepared[0]: self._destroy_overlay(overlay))
                except (tk.TclError, OSError):
                    if generation == self._notification_generation:
                        self._destroy_overlay(prepared[0])
                        self._set_status_feedback(text=text)
            # Return to Tk's normal window-event processing before revealing;
            # the idle is for painting, never for deciding or extending Flow.
            prepared[0]._breakkeeper_reveal_after_id = prepared[0].after_idle(reveal)
        except (tk.TclError, OSError):
            if generation == self._notification_generation:
                if prepared:
                    self._destroy_overlay(prepared[0])
                self._set_status_feedback(text=text)
        finally:
            if generation != self._notification_generation:
                for top in prepared:
                    self._destroy_overlay(top)

    def _destroy_overlay(self, overlay: tk.Toplevel) -> None:
        # Copies form one logical message; closing any current copy closes all.
        targets = tuple(self.overlay_windows) if overlay in self.overlay_windows else (overlay,)
        for target in targets:
            for attribute in ("_breakkeeper_reveal_after_id", "_breakkeeper_close_after_id"):
                callback = getattr(target, attribute, None)
                if callback is not None:
                    setattr(target, attribute, None)
                    try:
                        target.after_cancel(callback)
                    except tk.TclError:
                        pass
            try:
                self.overlay_windows.remove(target)
            except ValueError:
                pass
            try:
                if target.winfo_exists():
                    target.destroy()
            except tk.TclError:
                pass

    def _play_sound(self, alias: str) -> None:
        if not self.config.get("sound_enabled") or winsound is None:
            return
        try:
            winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC)
        except Exception:
            pass

    def _setup_tray(self) -> None:
        self._publish_tray_snapshot()
        def run_tray() -> None:
            try:
                self._last_tray_menu_key = self._tray_menu_spec[0]
                self.tray_icon = native_tray.Icon(
                    "przerywnik",
                    self._create_tray_image(),
                    self._tray_title_text(),
                    self._build_tray_menu(),
                    on_system_event=self._runtime_continuity.notify,
                )
                self.tray_icon.run()
            except Exception as exc:
                self.tray_icon = None
                log_error("Nie udało się uruchomić zasobnika systemowego", exc)
                try:
                    self.root.after(0, self._notify_tray_unavailable)
                except Exception:
                    pass

        threading.Thread(target=run_tray, daemon=True).start()

    def _build_tray_menu(self) -> native_tray.Menu:
        # Snapshot and immutable command spec are published on Tk's thread;
        # native menu callbacks never query Tk or the mutable timer engine.
        state_key, commands = self._tray_menu_spec
        items = []
        for index, (label, command) in enumerate(commands):
            if index == 1:
                items.append(native_tray.Menu.SEPARATOR)
            if command == "quit":
                if state_key[0] == TimerState.WORKING.value:
                    items.append(native_tray.MenuItem(lambda _item: self._tray_snapshot[0], None, enabled=False))
                items.append(native_tray.Menu.SEPARATOR)
            items.append(native_tray.MenuItem(
                label, lambda _icon, _item, command=command, expected=state_key:
                    self.root.after(0, self._dispatch_tray_command, expected, command),
                default=command == "panel"))
        return native_tray.Menu(*items, state_key=state_key)

    def _tray_state_key(self) -> tuple:
        return (self.timer_engine.state.value, self.is_running, self.is_break,
                bool(getattr(self, "_break_ready_to_return", False)),
                bool(getattr(self, "_quiet_system_break", False)),
                getattr(self, "_tray_menu_epoch", 0))

    def _dispatch_tray_command(self, expected_state: tuple, command: str) -> None:
        # A native selection can wait in Tk's event queue after the popup closed.
        # Recheck here as well as in the backend's open-popup generation guard.
        if (getattr(self, "_closing", False) or getattr(self, "_updating", False)
                or (command != "quit" and expected_state != self._tray_state_key())):
            return
        actions = {"panel": self.show_window, "start": lambda: self.start_timer(show_choice_dialog=False),
                   "break": self.force_break_now, "pause": self.pause_work,
                   "resume": self.resume_work, "reset": self.stop_timer,
                   "return": self.return_to_work, "snooze": self.snooze_break, "quit": self._confirm_tray_exit}
        action = actions.get(command)
        if action:
            action()

    def _publish_tray_snapshot(self) -> None:
        # Only Tk's thread computes runtime state. Native callbacks read strings.
        key = self._tray_state_key()
        if key[:-1] != getattr(self, "_tray_last_mode", None):
            self._tray_last_mode = key[:-1]
            self._tray_menu_epoch = getattr(self, "_tray_menu_epoch", 0) + 1
            key = self._tray_state_key()
        panel = ("Pokaż panel", "panel")
        reset = ("Zakończ blok pracy", "reset")
        if not self.is_running and not self.is_break:
            commands = (panel, ("Rozpocznij pracę", "start"))
        elif self.is_break:
            break_label = "Wróć do pracy" if getattr(self, "_quiet_system_break", False) else "Wróć do przerwy"
            commands = (panel, ("Odłóż przerwę", "snooze") if getattr(self, "_pass_through_break", False)
                        else (("Wróć do pracy", "return") if self._break_ready_to_return else (break_label, "break")), reset)
        elif self.timer_engine.state == TimerState.MANUAL_PAUSED:
            commands = (panel, ("Kontynuuj blok pracy", "resume"), reset)
        elif self.timer_engine.state in (TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED):
            commands = (panel, ("Zrób przerwę teraz", "break"), ("Wstrzymaj pracę", "pause"), reset)
        else:
            commands = (panel, ("Zrób przerwę teraz", "break"), ("Wstrzymaj pracę", "pause"), reset)
        status = self._tray_status_text()
        self._tray_snapshot = (status, status)
        self._tray_menu_spec = (key, (*commands, ("Zamknij aplikację", "quit")))

    def _tray_status_text(self) -> str:
        if not self.is_break:
            remaining = format_clock(self.work_time_left)
            if not self.is_running:
                return "Licznik zatrzymany"
            if self.timer_engine.state == TimerState.MANUAL_PAUSED:
                return f"Praca wstrzymana: {remaining}"
            if self.timer_engine.state == TimerState.AFK_PAUSED:
                return f"Bezczynność — do przerwy: {remaining}"
            if self.timer_engine.state == TimerState.FULLSCREEN_PAUSED:
                reason = "Ochrona aplikacji" if getattr(self, "_listed_app_deferred", False) else "Prezentacja"
                return f"{reason} — do przerwy: {remaining}"
            return f"Do przerwy: {remaining}"
        return tray_status_text(
            self.is_running,
            self.is_break,
            self.work_time_left,
            self.break_time_left,
            self._break_ready_to_return,
        )

    def _tray_title_text(self) -> str:
        achievement = "osiągnięcie · " if getattr(self, "pending_milestone", None) is not None else ""
        return f"Przerywnik ({achievement}{self._tray_status_text()})"

    def _refresh_tray_menu(self) -> None:
        self._publish_tray_snapshot()
        if not self.tray_icon:
            return
        key = self._tray_menu_spec[0]
        try:
            # Countdown text is read from the latest snapshot. Only changed
            # actions require a new menu and stale-command guards.
            if key != self._last_tray_menu_key:
                self.tray_icon.menu = self._build_tray_menu()
                self._last_tray_menu_key = key
            self.tray_icon.update_menu()
        except Exception as exc:
            log_error("Nie udało się odświeżyć menu zasobnika", exc)

    def _notify_tray_unavailable(self) -> None:
        if hasattr(self, "status_lbl"):
            self._set_status_feedback(text="Zasobnik systemowy niedostępny. Zostawiam panel aplikacji na ekranie.")
        if not getattr(self, "_closing", False) and hasattr(self, "root"):
            try:
                self._show_panel_positioned()
                self.root.lift()
            except (tk.TclError, AttributeError):
                pass

    def _create_tray_image(self) -> Image.Image:
        return create_app_icon(64)

    def _set_tray_title(self, title: str) -> None:
        if self.tray_icon:
            if self.tray_icon.title != title:
                self.tray_icon.title = title
            self._refresh_tray_menu()

    def minimize_to_tray(self) -> None:
        if self.tray_icon is None or not self.tray_icon.visible:
            self._notify_tray_unavailable()
            return
        self.root.withdraw()

    def show_window(self) -> None:
        if self.root.state() != "normal":
            self._show_panel_positioned()
        self.root.lift()
        self.root.focus_force()
        self._refresh_stats_labels()
        self._refresh_next_result()
        self._present_pending_milestone()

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
                if self._main_gui_ready and not self._read_only_profile:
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
            if parent is None:
                dialog.attributes("-alpha", 1)
                return
            monitor = placement.choose_work_area(parent.rect, monitors)
        if monitor:
            placement.center_window(dialog.winfo_id(), monitor)
        dialog.attributes("-alpha", 1)
        if getattr(dialog, "_center_grab_requested", False):
            dialog.grab_set()

    def _messagebox(self, method: str, *args, **kwargs):
        parent = kwargs.setdefault("parent", self.root)
        with placement.centered_native_dialog(parent.winfo_id()):
            return getattr(messagebox, method)(*args, **kwargs)

    def _confirm_tray_exit(self) -> None:
        if getattr(self, "_closing", False) or getattr(self, "_updating", False):
            return
        existing = getattr(self, "_tray_exit_dialog", None)
        if existing is not None and existing.winfo_exists():
            existing.lift()
            return
        previous_focus = self.root.focus_get()
        previous_grab = self.root.grab_current()
        dialog = ctk.CTkToplevel(self.root)
        self._tray_exit_dialog = dialog
        dialog.withdraw()
        dialog.attributes("-alpha", 0)
        apply_window_icon(dialog)
        dialog.title("Przerywnik")
        dialog.geometry("440x175")
        dialog.resizable(False, False)
        if self.root.state() == "normal":
            dialog.transient(self.root)
        dialog.attributes("-topmost", True)
        dialog._center_grab_requested = True

        def finish(confirmed=False):
            if not dialog.winfo_exists():
                return
            dialog.grab_release()
            dialog.destroy()
            self._tray_exit_dialog = None
            # Returning the prior grab also preserves an active break overlay.
            for widget, action in ((previous_grab, "grab_set"), (previous_focus, "focus_set")):
                try:
                    if widget is not None and widget.winfo_exists():
                        getattr(widget, action)()
                except tk.TclError:
                    pass
            if confirmed:
                self.quit_app()

        ctk.CTkLabel(dialog, text=self._text("tray_exit_question"),
                     font=("Segoe UI", 17, "bold"), wraplength=400).pack(padx=20, pady=(24, 20))
        buttons = ctk.CTkFrame(dialog, fg_color="transparent")
        buttons.pack(fill="x", padx=20)
        buttons.grid_columnconfigure((0, 1), weight=1)
        confirm = ctk.CTkButton(buttons, text=self._text("tray_exit_confirm"),
                                height=38, command=lambda: finish(True))
        confirm.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        cancel = ctk.CTkButton(buttons, text=self._text("tray_exit_cancel"),
                               height=38, command=finish)
        cancel.grid(row=0, column=1, sticky="ew", padx=(6, 0))
        dialog.protocol("WM_DELETE_WINDOW", finish)
        dialog.bind("<Escape>", lambda _event: finish())
        enable_keyboard_navigation(dialog)
        self._center_owned_dialog(dialog, primary=True)
        dialog.lift()
        cancel._canvas.focus_force()
        # Windows can finish activating the native toplevel after mapping it.
        # Restore the safe default only when focus landed on that toplevel,
        # never over a button the user selected.
        def default_focus(event):
            if event.widget is dialog:
                def focus_cancel():
                    if dialog.winfo_exists() and dialog.focus_get() is dialog:
                        cancel._canvas.focus_set()
                dialog.after_idle(focus_cancel)
        dialog.bind("<FocusIn>", default_focus, add="+")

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

    def _open_link_safe(self, url: str) -> None:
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

    def _schedule_break_refocus(self, delays: tuple[int, ...] = (250, 900, 1800)) -> None:
        if (getattr(self, "_pass_through_break", False) or not getattr(self, "is_break", False) or not getattr(self, "break_windows", [])
                or getattr(self, "_break_exit_requested", False)):
            return
        if not hasattr(self, "_break_refocus_ids"):
            self._break_refocus_ids = set()
        for delay in delays:
            try:
                def refocus(token=None):
                    self._break_refocus_ids.discard(token[0])
                    if self.is_break and not getattr(self, "_break_exit_requested", False):
                        self._refocus_break_window()
                token = []
                token.append(self.root.after(delay, lambda token=token: refocus(token)))
                self._break_refocus_ids.add(token[0])
            except tk.TclError:
                break

    def _cancel_break_refocus(self) -> None:
        for after_id in getattr(self, "_break_refocus_ids", set()):
            self.root.after_cancel(after_id)
        self._break_refocus_ids = set()

    def _active_break_window(self):
        candidates = []
        if getattr(self, "main_break_window", None) is not None:
            candidates.append(self.main_break_window)
        candidates.extend(self.break_windows)
        for bw in candidates:
            try:
                if bw and bw.winfo_exists():
                    return bw
            except tk.TclError:
                continue
        return None

    def _refocus_break_window(self) -> None:
        if getattr(self, "_pass_through_break", False):
            return
        for name in ("_tray_exit_dialog", "_settings_changes_dialog"):
            dialog = getattr(self, name, None)
            if dialog is not None and dialog.winfo_exists():
                dialog.lift()
                return
        bw = self._active_break_window()
        if bw is None:
            return
        try:
            bw.attributes("-topmost", True)
            bw.lift()
            bw.focus_force()
            bw.grab_set()
        except tk.TclError:
            pass

    def export_share_card(self) -> None:
        # Existing programmatic entry point now opens the ready-to-share view.
        if not self._main_view_ready("Statystyki"):
            self._request_prepared_view("Statystyki", callback=self.export_share_card)
            return
        self._show_stats_view("Udostępnij")

    def _share_snapshot(self):
        snapshot = deepcopy(self.stats.snapshot())
        # Export bookkeeping does not change the card and must not invalidate
        # the very image whose materialization increments this counter.
        snapshot.pop("exported_share_cards", None)
        week = dt.date.today().isocalendar()
        snapshot["_share_week_key"] = f"{week.year}-W{week.week:02d}"
        return snapshot

    def _prepare_visible_share(self) -> None:
        # Recheck at dispatch: a newer click can change the view before idle.
        if (not self._closing and self.tabview.get() == "Statystyki"
                and self.stats_view_var.get() == "Udostępnij"):
            self._start_share_prepare()

    def _start_share_prepare(self, pending=None, *, synchronous: bool = False) -> bool:
        if self._closing:
            return False
        snapshot = self._share_snapshot()
        if (getattr(self, "_share_pending_snapshot", None) is None
                and snapshot == getattr(self, "_share_ready_snapshot", None)):
            if pending is not None:
                pending()
            return True
        if self._read_only_profile:
            self.share_status_lbl.configure(text="Karta będzie dostępna po zakończeniu aktualizacji.")
            return False
        if snapshot == getattr(self, "_share_pending_snapshot", None):
            if pending is not None:
                self._share_pending_action = pending
            return False
        self._share_generation = getattr(self, "_share_generation", 0) + 1
        generation = self._share_generation
        self._share_pending_snapshot = snapshot
        if pending is not None:
            self._share_pending_action = pending
        elif not hasattr(self, "_share_pending_action"):
            self._share_pending_action = None
        self._share_stats = snapshot
        template = getattr(self, "_share_template", "default")
        try:
            share_text = build_share_text(snapshot, self.brand, template)
        except Exception as exc:
            self._share_pending_snapshot = None
            self._share_pending_action = None
            log_error("Nie udało się przygotować opisu wyniku", exc)
            self.share_status_lbl.configure(text="Nie udało się przygotować opisu. Spróbuj ponownie.")
            return False
        previous = getattr(self, "_share_generated_text", None)
        current = self.share_textbox.get("1.0", "end-1c") if previous is not None else None
        if previous is None or current == previous:
            self.share_textbox.delete("1.0", "end")
            self.share_textbox.insert("1.0", share_text)
            self._share_generated_text = share_text
        self._share_template = template
        self.share_status_lbl.configure(text="Przygotowuję aktualny obraz…")
        results = queue.SimpleQueue()
        brand = BrandProfile(deepcopy(self.brand.data))

        def worker():
            try:
                image = render_share_card(snapshot, brand)
                encoded = io.BytesIO()
                image.save(encoded, format="PNG")
                results.put((image, encoded.getvalue(), None))
            except Exception as exc:
                results.put((None, None, exc))

        if synchronous:
            worker()
            self._poll_share_prepare(generation, snapshot, results)
            return getattr(self, "_share_ready_snapshot", None) == snapshot
        threading.Thread(target=worker, daemon=True).start()
        self.root.after(40, lambda: self._poll_share_prepare(generation, snapshot, results))
        return False

    def _poll_share_prepare(self, generation, snapshot, results) -> None:
        if self._closing or generation != getattr(self, "_share_generation", 0):
            return
        try:
            image, data, error = results.get_nowait()
        except queue.Empty:
            self.root.after(40, lambda: self._poll_share_prepare(generation, snapshot, results))
            return
        self._share_pending_snapshot = None
        if error is not None:
            log_error("Nie udało się przygotować karty wyniku", error)
            self._share_pending_action = None
            self.share_status_lbl.configure(text="Nie udało się przygotować obrazu. Spróbuj ponownie.")
            return
        self._share_ready_snapshot = snapshot
        self._share_png_bytes = data
        self._share_image_path = None
        self._share_preview_pil = image
        preview_ok = self._resize_share_preview(force=True)
        self.share_status_lbl.configure(text="Obraz gotowy. Możesz zmienić opis i wybrać serwis.")
        pending = self._share_pending_action
        self._share_pending_action = None
        if pending is not None:
            self._start_share_prepare(pending)
        if preview_ok is False:
            self.share_status_lbl.configure(text=self.share_status_lbl.cget("text") +
                " Nie udało się odświeżyć podglądu. Obraz jest gotowy.")

    def _resize_share_preview(self, _event=None, *, force=False) -> bool | None:
        image = getattr(self, "_share_preview_pil", None)
        if image is None:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        width = max(1, int(self.share_preview_lbl.winfo_width() / scale))
        if width <= 1 or (not force and width == getattr(self, "_share_preview_width", None)
                          and image is getattr(self, "_share_preview_source", None)):
            return
        try:
            preview = ctk.CTkImage(light_image=image, dark_image=image,
                size=(width, max(1, round(width * image.height / image.width))))
            self.share_preview_lbl.configure(text="", image=preview)
        except (OSError, ValueError, RuntimeError, tk.TclError) as exc:
            log_error("Nie udało się odświeżyć podglądu karty", exc)
            self.share_status_lbl.configure(text="Nie udało się odświeżyć podglądu. Obraz jest gotowy.")
            return False
        self._share_preview_width = width
        self._share_preview_image = preview
        self._share_preview_source = image
        return True

    def _share_text_modified(self, _event=None) -> None:
        textbox = self.share_textbox._textbox
        if textbox.edit_modified():
            textbox.edit_modified(False)
            self._schedule_share_text_height()

    def _share_text_width_changed(self, event) -> None:
        if event.width != getattr(self, "_share_text_width", None):
            self._share_text_width = event.width
            self._schedule_share_text_height()

    def _schedule_share_text_height(self) -> None:
        if getattr(self, "_share_text_height_after", None) is None and not self._closing:
            self._share_text_height_after = self.root.after_idle(self._fit_share_text_height)

    def _fit_share_text_height(self) -> None:
        self._share_text_height_after = None
        if self._closing:
            return
        field = self.share_textbox
        textbox = field._textbox
        if textbox.winfo_width() <= 20:
            return
        pixels = textbox.count("1.0", "end", "ypixels")
        if not pixels:
            return
        scale = ctk.ScalingTracker.get_widget_scaling(self.root)
        chrome = max(0, field.winfo_height() - textbox.winfo_height())
        padding = 2 * int(textbox.cget("pady"))
        height = max(96, min(320, int((pixels[0] + chrome + padding + 4) / scale + 0.999)))
        if field.cget("height") != height:
            field.configure(height=height)

    def _queue_share_action(self, action) -> None:
        def run_when_ready():
            counter_error = False
            if self._share_image_path is None:
                try:
                    SHARE_DIR.mkdir(parents=True, exist_ok=True)
                    path = SHARE_DIR / f"przerywnik-{uuid.uuid4().hex}.png"
                    path.write_bytes(self._share_png_bytes)
                    self._share_image_path = path
                except OSError as exc:
                    log_error("Nie udało się zapisać karty wyniku", exc)
                    self.share_status_lbl.configure(text="Nie udało się zapisać obrazu. Spróbuj ponownie.")
                    return
                try:
                    self.stats.mark_share_exported()
                    counter_error = bool(self.stats.save_error)
                except Exception as exc:
                    log_error("Nie udało się zapisać licznika kart", exc)
                    counter_error = True
            action()
            if counter_error:
                self.share_status_lbl.configure(text=self.share_status_lbl.cget("text") +
                    " Nie udało się zaktualizować licznika kart.")
        self._start_share_prepare(run_when_ready)
    def _update_share_text(self) -> None:
        text = build_share_text(self._share_stats, self.brand, self._share_template)
        self.share_textbox.configure(state="normal")
        self.share_textbox.delete("1.0", "end")
        self.share_textbox.insert("1.0", text)
        self._share_generated_text = text

    def _randomize_share_text(self) -> None:
        self._share_template = next_share_template(self._share_template)
        self._update_share_text()

    def _copy_share_text(self) -> bool:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.share_textbox.get("1.0", "end-1c"))
            self.share_status_lbl.configure(text="Opis skopiowany. Możesz wkleić go w poście.")
            return True
        except tk.TclError as exc:
            log_error("Nie udało się skopiować opisu", exc)
            self.share_status_lbl.configure(text="Nie udało się skopiować opisu. Zaznacz go i skopiuj ręcznie.")
            return False

    def _copy_share_image(self) -> None:
        try:
            copied = sys.platform == "win32" and copy_image_to_clipboard(
                self._share_image_path, owner_hwnd=self.root.winfo_id())
        except Exception as exc:
            log_error("Nie udało się skopiować obrazu", exc)
            copied = False
        self.share_status_lbl.configure(text=("Obraz skopiowany. Opis nadal znajdziesz poniżej." if copied else
            "Nie udało się skopiować obrazu. Wybierz Zapisz obraz i dodaj plik w serwisie."))

    def _save_share_image(self) -> None:
        target = filedialog.asksaveasfilename(defaultextension=".png", filetypes=[("Obraz PNG", "*.png")],
                                              initialfile="przerywnik-wynik.png")
        if not target:
            return
        try:
            if Path(target).resolve() != self._share_image_path.resolve():
                shutil.copyfile(self._share_image_path, target)
            self.share_status_lbl.configure(text="Obraz zapisany. Możesz dodać go do posta.")
        except OSError as exc:
            log_error("Nie udało się zapisać obrazu", exc)
            self.share_status_lbl.configure(text="Nie udało się zapisać obrazu. Wybierz inne miejsce i spróbuj ponownie.")

    def _share_to_platform(self, platform: str) -> None:
        text = self.share_textbox.get("1.0", "end-1c")
        if platform == "X" and len(text) > 280:
            if not self._messagebox("askyesno", "Długi opis na X",
                "Ten opis ma ponad 280 znaków i może przekroczyć standardowy limit X. "
                "Możesz skrócić go w polu opisu albo wylosować inny. "
                "Otworzyć X z tym opisem mimo to?", parent=self.root):
                return
        try:
            with external_launch_environment():
                opened = webbrowser.open(share_url(platform, text))
        except Exception as exc:
            log_error("Nie udało się otworzyć serwisu", exc)
            opened = False
        if not opened:
            self.share_status_lbl.configure(text="Nie udało się otworzyć przeglądarki. Skopiuj opis i zapisz obraz, a następnie otwórz serwis ręcznie.")
            return
        self.share_status_lbl.configure(text=self.ui_text["share_platform_opening"])

        def copy_image_when_ready():
            try:
                copied = sys.platform == "win32" and copy_image_to_clipboard(
                    self._share_image_path, owner_hwnd=self.root.winfo_id())
            except Exception as exc:
                log_error("Nie udało się skopiować obrazu", exc)
                copied = False
            key = "share_platform_image_ready" if copied else "share_platform_image_failed"
            self.share_status_lbl.configure(text=self.ui_text[key])

        self._queue_share_action(copy_image_when_ready)

    def open_share_folder(self, folder: Path | None = None) -> None:
        target = folder or SHARE_DIR
        target.mkdir(parents=True, exist_ok=True)
        try:
            with external_launch_environment():
                os.startfile(str(target))  # type: ignore[attr-defined]
        except Exception:
            with external_launch_environment():
                webbrowser.open(target.as_uri())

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
            text="Passa, drzemki i milestone'y zaczną się od nowa. Aplikacja nie będzie robić wyrzutów.",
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

    def run(self) -> None:
        self.root.mainloop()
