from __future__ import annotations

import sys
import time
import tkinter as tk
from pathlib import Path
from types import SimpleNamespace

import customtkinter as ctk
from screeninfo import get_monitors

from . import window_placement as placement
from .milestones import achievement_read_model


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
    # Navigation lives outside the tab stack. Reserve no strip on resize or DPI change.
    _outer_spacing = 0
    _outer_button_overhang = 0

    def _configure_grid(self):
        super()._configure_grid()
        self.grid_rowconfigure(2, minsize=0)

    def _set_grid_segmented_button(self):
        self._segmented_button.grid_forget()
