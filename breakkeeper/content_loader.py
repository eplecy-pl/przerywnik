from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .app_paths import CONTENT_DIR
from .logging_utils import log_error


DEFAULT_LANGUAGE = "pl"
SCHEMA_VERSION = 1
LANGUAGE_RE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$")

DEFAULT_UI_STRINGS = {
    "language_label": "Język aplikacji",
    "language_help": "Polski jest domyślnym językiem dla tego profilu wydania.",
    "break_context": "Następna chwila jest dla oczu, ciała i głowy. Komputer da sobie radę.",
    "break_title": "CZAS NA PRZERWĘ",
    "break_ready_title": "Przerwa ukończona",
    "break_ready_description": "Nowy blok pracy zacznie się po Twoim powrocie.",
    "break_ready_action": "Wracam do pracy",
    "break_ready_pending": "Wracam do pracy…",
    "break_ready_hint": "Kliknij w dowolnym miejscu lub naciśnij Enter, Esc albo Spację.",
    "checklist_panel_title": "Checklista Zdrowego Biurka",
    "checklist_panel_description": "6 wskazówek o ustawieniu sprzętu i ruchu w ciągu dnia. PDF na telefon. Wybierz jedną zmianę na dziś.",
    "checklist_panel_delivery": "Odbiór po zapisie i potwierdzeniu e-maila.",
    "checklist_panel_action": "Odbierz checklistę",
    "checklist_panel_received_action": "Przejdź do checklisty",
    "break_instruction_active": "Wstań. Przejdź się. Wróć za chwilę.",
    "break_instruction_return": "Wciśnij ENTER, gdy naprawdę wróciłeś do pracy.",
    "space_hint_default": "Spacja: zmień myśl",
    "space_hint_limit": "Limit losowania wykorzystany.",
    "space_hint_remaining": "Jeszcze {count} losowania. Potem wstajemy.",
}


def sanitize_language(value: Any) -> str:
    language = str(value or DEFAULT_LANGUAGE).strip().lower()
    return language if LANGUAGE_RE.match(language) else DEFAULT_LANGUAGE


def content_file(filename: str, language: str = DEFAULT_LANGUAGE, content_dir: Path = CONTENT_DIR) -> Path:
    return content_dir / sanitize_language(language) / filename


def read_content_json(filename: str, language: str = DEFAULT_LANGUAGE, content_dir: Path = CONTENT_DIR) -> dict[str, Any]:
    requested = sanitize_language(language)
    for candidate in (requested, DEFAULT_LANGUAGE):
        path = content_file(filename, candidate, content_dir)
        if not path.exists():
            continue
        data = _read_json_file(path)
        if not _valid_payload(data, candidate):
            continue
        return data
    return {}


def load_ui_strings(language: str = DEFAULT_LANGUAGE, content_dir: Path = CONTENT_DIR) -> dict[str, str]:
    data = read_content_json("ui.json", language, content_dir)
    strings = data.get("strings", {}) if isinstance(data.get("strings"), dict) else {}
    merged = dict(DEFAULT_UI_STRINGS)
    for key, value in strings.items():
        if isinstance(value, str) and value.strip():
            merged[str(key)] = value.strip()
    return merged


def available_languages(content_dir: Path = CONTENT_DIR) -> list[dict[str, str]]:
    languages: list[dict[str, str]] = []
    if content_dir.exists():
        for item in sorted(content_dir.iterdir()):
            if not item.is_dir():
                continue
            code = sanitize_language(item.name)
            if code != item.name.lower():
                continue
            data = _read_json_file(item / "ui.json")
            if not _valid_payload(data, code):
                continue
            label = str(data.get("language_label") or code).strip()
            languages.append({"code": code, "label": label or code})
    if not any(item["code"] == DEFAULT_LANGUAGE for item in languages):
        languages.insert(0, {"code": DEFAULT_LANGUAGE, "label": "Polski"})
    return languages


def _read_json_file(path: Path) -> dict[str, Any]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        log_error(f"Nie udało się odczytać pliku treści: {path}", exc)
        return {}


def _valid_payload(data: dict[str, Any], language: str) -> bool:
    if not data:
        return False
    if int(data.get("schema_version", 0) or 0) != SCHEMA_VERSION:
        return False
    payload_language = sanitize_language(data.get("language"))
    return payload_language == sanitize_language(language)
