from __future__ import annotations

import json
import datetime as dt
from pathlib import Path
from typing import Any

from .app_paths import CONTENT_DIR, LOCAL_QUOTES_FILE, USER_QUOTE_STATE_FILE
from .content_loader import DEFAULT_LANGUAGE, read_content_json, sanitize_language
from .feed_client import active_between
from .logging_utils import log_error


FALLBACK_QUOTES = [
    {
        "category": "Przerwa",
        "text": "Wstań. Rozciągnij się. Ekran poczeka.",
        "tones": ["balanced", "humorous", "serious"],
    },
    {
        "category": "Oczy",
        "text": "Popatrz daleko przez 20 sekund. Oczy też pracowały.",
        "tones": ["balanced", "humorous", "serious"],
    },
]

TONE_MODES = ("balanced", "humorous", "serious")

FALLBACK_BRAND_NUDGES = [
    {
        "id": "project-soft-fallback",
        "text": "Więcej spokojnych przerw i materiałów znajdziesz na eplecy.pl.",
        "action_text": "Odwiedź eplecy.pl",
        "action_link_key": "project_url",
        "content_kind": "education",
        "utm_campaign": "break_nudge_project_fallback",
        "min_breaks_started": 6,
    }
]


class QuoteRepository:
    def __init__(
        self,
        local_file: Path = LOCAL_QUOTES_FILE,
        state_file: Path = USER_QUOTE_STATE_FILE,
        content_dir: Path | None = None,
        language: str = DEFAULT_LANGUAGE,
        max_length: int = 240,
        tone_mode: str = "balanced",
    ) -> None:
        self.local_file = local_file
        self.state_file = state_file
        self.content_dir = content_dir
        if content_dir is None and Path(local_file) == LOCAL_QUOTES_FILE:
            self.content_dir = CONTENT_DIR
        self.language = sanitize_language(language)
        self.max_length = max_length
        self.tone_mode = self._sanitize_tone(tone_mode)
        self.local_quotes: list[dict[str, Any]] = []
        self.remote_quotes: list[dict[str, Any]] = []
        self.remote_enabled = True
        self.brand_nudges: list[dict[str, Any]] = []
        self._tone_indexes = {mode: 0 for mode in TONE_MODES}
        self._tone_last_keys = {mode: "" for mode in TONE_MODES}
        self._nudge_next_index = 0
        self._load_state()
        self.reload_local()

    def set_language(self, language: str) -> None:
        clean_language = sanitize_language(language)
        if clean_language == self.language:
            return
        self.language = clean_language
        self._tone_indexes = {mode: 0 for mode in TONE_MODES}
        self._tone_last_keys = {mode: "" for mode in TONE_MODES}
        self._nudge_next_index = 0
        self.reload_local()
        self._save_state()

    def set_tone(self, tone_mode: str) -> None:
        clean_tone = self._sanitize_tone(tone_mode)
        if clean_tone == self.tone_mode:
            return
        self.tone_mode = clean_tone
        self._normalize_indexes()
        self._save_state()

    def reload_local(self) -> None:
        self.local_quotes = self._read_content_quotes()
        if not self.local_quotes:
            self.local_quotes = self._read_legacy_quotes(self.local_file)
        self.brand_nudges = self._read_content_brand_nudges()
        if not self.brand_nudges:
            self.brand_nudges = self._clean_nudges(FALLBACK_BRAND_NUDGES)
        self._normalize_indexes()

    def set_remote_quotes(self, quotes: list[dict[str, Any]]) -> None:
        self.remote_quotes = self._clean_many([{**quote, "_remote_quote": True} for quote in quotes if isinstance(quote, dict)])
        self._normalize_indexes()

    def next_quote(self, breaks_started: int | None = None) -> dict[str, Any]:
        quotes = self.all_quotes()
        if not quotes:
            quote = dict(FALLBACK_QUOTES[0])
            self._remember_quote(quote, 0)
            return quote

        selected, index = self._next_sequential_item(
            quotes,
            self._tone_indexes[self.tone_mode],
            breaks_started=breaks_started,
            last_key=self._tone_last_keys[self.tone_mode],
        )
        if selected is None:
            quote = dict(FALLBACK_QUOTES[0])
            self._remember_quote(quote, 0)
            return quote

        self._remember_quote(selected, index + 1)
        return dict(selected)

    def next_brand_nudge(self, breaks_started: int | None = None) -> dict[str, Any] | None:
        selected, index = self._next_sequential_item(
            self.brand_nudges,
            self._nudge_next_index,
            breaks_started=breaks_started,
            last_key="",
        )
        if selected is None:
            return None
        self._nudge_next_index = (index + 1) % max(1, len(self.brand_nudges))
        self._save_state()
        return dict(selected)

    def all_quotes(self, tone_mode: str | None = None) -> list[dict[str, Any]]:
        seen = set()
        result = []
        active_tone = self._sanitize_tone(tone_mode or self.tone_mode)
        today = dt.date.today().isoformat()
        remote = [quote for quote in self.remote_quotes if active_between(quote, today)] if self.remote_enabled else []
        base_quotes = self.local_quotes + remote
        if not base_quotes:
            base_quotes = FALLBACK_QUOTES
        for quote in base_quotes:
            cleaned = self._clean(quote)
            if not cleaned:
                continue
            if active_tone not in cleaned.get("tones", ["balanced"]):
                continue
            key = self._quote_key(cleaned)
            if key in seen:
                continue
            seen.add(key)
            result.append(cleaned)
        return result

    def _next_sequential_item(
        self,
        items: list[dict[str, Any]],
        start_index: int,
        breaks_started: int | None,
        last_key: str,
    ) -> tuple[dict[str, Any] | None, int]:
        if not items:
            return None, 0
        current_breaks = max(0, int(breaks_started or 0))
        start = start_index % len(items)
        fallback: tuple[dict[str, Any], int] | None = None
        for offset in range(len(items)):
            index = (start + offset) % len(items)
            item = items[index]
            if int(item.get("min_breaks_started", 0) or 0) > current_breaks:
                continue
            key = self._quote_key(item)
            if not fallback:
                fallback = (item, index)
            if key != last_key or len(items) == 1:
                return item, index
        return fallback if fallback else (None, start)

    def _read_content_quotes(self) -> list[dict[str, Any]]:
        if not self.content_dir:
            return []
        data = read_content_json("break_quotes.json", self.language, self.content_dir)
        quotes = data.get("quotes", [])
        if not isinstance(quotes, list):
            return []
        tone_profiles = data.get("tone_profiles", {})
        ids_by_tone: dict[str, set[str]] = {}
        if isinstance(tone_profiles, dict):
            for mode in TONE_MODES:
                values = tone_profiles.get(mode, [])
                if isinstance(values, list):
                    ids_by_tone[mode] = {str(value).strip() for value in values if str(value).strip()}
        prepared: list[dict[str, Any]] = []
        for quote in quotes:
            if not isinstance(quote, dict):
                continue
            item = dict(quote)
            quote_id = str(item.get("id", "")).strip()
            tones = ["balanced"]
            tones.extend(mode for mode in ("humorous", "serious") if quote_id in ids_by_tone.get(mode, set()))
            item["tones"] = tones
            prepared.append(item)
        return self._clean_many(prepared)

    def _read_content_brand_nudges(self) -> list[dict[str, Any]]:
        if not self.content_dir:
            return []
        data = read_content_json("brand_nudges.json", self.language, self.content_dir)
        nudges = data.get("nudges", [])
        return self._clean_nudges(nudges) if isinstance(nudges, list) else []

    def _read_legacy_quotes(self, path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            return []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            quotes = data.get("quotes", [])
            return self._clean_many(quotes) if isinstance(quotes, list) else []
        except Exception as exc:
            log_error("Nie udało się odczytać cytatów", exc)
            return []

    def _clean_many(self, quotes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned_quotes = []
        for quote in quotes:
            cleaned = self._clean(quote)
            if cleaned:
                cleaned_quotes.append(cleaned)
        return cleaned_quotes

    def _clean_nudges(self, nudges: list[dict[str, Any]]) -> list[dict[str, Any]]:
        cleaned_nudges = []
        for nudge in nudges:
            cleaned = self._clean_nudge(nudge)
            if cleaned:
                cleaned_nudges.append(cleaned)
        return cleaned_nudges

    def _clean(self, quote: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(quote, dict):
            return None
        text = str(quote.get("text", "")).strip()
        if not text:
            return None
        if len(text) > self.max_length:
            text = text[: self.max_length - 1].rstrip() + "…"

        action_text = str(quote.get("action_text", "")).strip()
        action_link = str(quote.get("action_link", "")).strip()
        action_link_key = str(quote.get("action_link_key", "")).strip()
        brand_nudge = self._clean_nudge(quote.get("brand_nudge", {}))
        if not brand_nudge and action_text and (action_link or action_link_key):
            brand_nudge = self._clean_nudge(
                {
                    "text": "Materiał eplecy pasuje do tej przerwy.",
                    "action_text": action_text,
                    "action_link": action_link,
                    "action_link_key": action_link_key,
                    "material_id": str(quote.get("material_id", "")).strip(),
                    "utm_campaign": str(quote.get("utm_campaign", "")).strip(),
                    "content_kind": quote.get("content_kind", ""),
                    "requires_mdr": bool(quote.get("requires_mdr", False)),
                    "requires_educational_disclaimer": bool(quote.get("requires_educational_disclaimer", True)),
                    "min_breaks_started": (
                        13 if action_link_key == "checklist_url"
                        else 25 if action_link_key == "product_url"
                        else self._default_nudge_threshold(action_link)
                    ),
                }
            )

        if brand_nudge and quote.get("_remote_quote"):
            brand_nudge.update({
                "_remote_material": True,
                "active_from": quote.get("active_from", ""),
                "active_to": quote.get("active_to", ""),
            })
        return {
            "id": str(quote.get("id", "")).strip(),
            "category": str(quote.get("category", "Przerwa")),
            "text": text,
            "action_link": action_link,
            "action_link_key": action_link_key,
            "material_id": str(quote.get("material_id", "")).strip(),
            "utm_campaign": str(quote.get("utm_campaign", "")).strip(),
            "action_text": action_text,
            "content_kind": (
                str(quote.get("content_kind", "")).strip().lower()
                if str(quote.get("content_kind", "")).strip().lower() in {"education", "promotion"}
                else ""
            ),
            "brand_nudge": brand_nudge,
            "min_breaks_started": self._coerce_int(quote.get("min_breaks_started"), 0, 0, 1_000_000),
            "requires_mdr": bool(quote.get("requires_mdr", False)),
            "requires_educational_disclaimer": bool(quote.get("requires_educational_disclaimer", True)),
            "tones": self._clean_tones(quote.get("tones")),
            "_remote_quote": bool(quote.get("_remote_quote", False)),
            "active_from": quote.get("active_from", ""),
            "active_to": quote.get("active_to", ""),
        }

    def _clean_nudge(self, nudge: Any) -> dict[str, Any] | None:
        if not isinstance(nudge, dict) or nudge.get("enabled") is False:
            return None
        text = str(nudge.get("text", "")).strip()
        if not text:
            return None
        if len(text) > 110:
            text = text[:109].rstrip() + "…"
        action_text = str(nudge.get("action_text", "")).strip()
        if len(action_text) > 36:
            action_text = action_text[:35].rstrip() + "…"
        return {
            "id": str(nudge.get("id", "")).strip(),
            "text": text,
            "action_text": action_text,
            "action_link": str(nudge.get("action_link", "")).strip(),
            "action_link_key": str(nudge.get("action_link_key", "")).strip(),
            "material_id": str(nudge.get("material_id", "")).strip(),
            "content_kind": (
                str(nudge.get("content_kind", "")).strip().lower()
                if str(nudge.get("content_kind", "")).strip().lower() in {"education", "promotion"}
                else ""
            ),
            "utm_campaign": str(nudge.get("utm_campaign", "")).strip(),
            "min_breaks_started": self._coerce_int(nudge.get("min_breaks_started"), 0, 0, 1_000_000),
            "requires_mdr": bool(nudge.get("requires_mdr", False)),
            "requires_educational_disclaimer": bool(nudge.get("requires_educational_disclaimer", False)),
        }

    def _quote_key(self, quote: dict[str, Any]) -> str:
        quote_id = str(quote.get("id", "")).strip().lower()
        if quote_id:
            return quote_id
        return str(quote.get("text", "")).strip().lower()

    def _remember_quote(self, quote: dict[str, Any], next_index: int) -> None:
        self._tone_last_keys[self.tone_mode] = self._quote_key(quote)
        self._tone_indexes[self.tone_mode] = next_index % max(1, len(self.all_quotes()))
        self._save_state()

    def _normalize_indexes(self) -> None:
        quotes_count = max(1, len(self.all_quotes()))
        nudges_count = max(1, len(self.brand_nudges))
        self._tone_indexes[self.tone_mode] = self._tone_indexes[self.tone_mode] % quotes_count
        self._nudge_next_index = self._nudge_next_index % nudges_count

    def _load_state(self) -> None:
        if not self.state_file.exists():
            return
        try:
            with open(self.state_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            tone_state = data.get("tone_state", {})
            if not isinstance(tone_state, dict):
                tone_state = {}
            if isinstance(tone_state, dict):
                for mode in TONE_MODES:
                    state = tone_state.get(mode, {})
                    if isinstance(state, dict):
                        self._tone_indexes[mode] = self._coerce_int(state.get("next_index"), 0, 0, 1_000_000)
                        self._tone_last_keys[mode] = str(state.get("last_key", "")).strip()
            if "balanced" not in tone_state:
                self._tone_indexes["balanced"] = self._coerce_int(data.get("next_index"), 0, 0, 1_000_000)
                if not self._tone_indexes["balanced"] and isinstance(data.get("used_keys"), list):
                    self._tone_indexes["balanced"] = len(data.get("used_keys", []))
                self._tone_last_keys["balanced"] = str(data.get("last_key", "")).strip()
            self._nudge_next_index = self._coerce_int(data.get("nudge_next_index"), 0, 0, 1_000_000)
        except Exception as exc:
            log_error("Nie udało się odczytać stanu rotacji cytatów", exc)
            self._tone_indexes = {mode: 0 for mode in TONE_MODES}
            self._tone_last_keys = {mode: "" for mode in TONE_MODES}
            self._nudge_next_index = 0

    def _save_state(self) -> None:
        try:
            self.state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = self.state_file.with_suffix(".tmp")
            payload = {
                "language": self.language,
                "tone_mode": self.tone_mode,
                "tone_state": {
                    mode: {
                        "next_index": self._tone_indexes[mode],
                        "last_key": self._tone_last_keys[mode],
                    }
                    for mode in TONE_MODES
                },
                "next_index": self._tone_indexes["balanced"],
                "nudge_next_index": self._nudge_next_index,
                "last_key": self._tone_last_keys["balanced"],
            }
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            tmp_file.replace(self.state_file)
        except Exception as exc:
            log_error("Nie udało się zapisać stanu rotacji cytatów", exc)

    @staticmethod
    def _coerce_int(value: Any, default: int, minimum: int, maximum: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            return default
        return max(minimum, min(maximum, parsed))

    @staticmethod
    def _sanitize_tone(value: Any) -> str:
        clean = str(value or "balanced").strip().lower()
        return clean if clean in TONE_MODES else "balanced"

    @classmethod
    def _clean_tones(cls, value: Any) -> list[str]:
        if not isinstance(value, list):
            return ["balanced"]
        tones: list[str] = []
        for item in value:
            clean = str(item).strip().lower()
            if clean in TONE_MODES and clean not in tones:
                tones.append(clean)
        return tones or ["balanced"]

    @staticmethod
    def _default_nudge_threshold(action_link: str) -> int:
        lowered = action_link.lower()
        if "koszulka" in lowered:
            return 25
        if "checklista" in lowered:
            return 13
        return 6
