from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any
import urllib.parse

import yaml

from . import APP_VERSION
from .app_paths import DEFAULT_BRAND_FILE, USER_BRAND_FILE
from .config import deep_merge
from .feed_client import USER_AGENT
from .logging_utils import log_error
from .networking import (
    JSON_CONTENT_TYPES,
    YAML_CONTENT_TYPES,
    is_allowed_url,
    open_allowed_https,
    require_content_type,
)


DEFAULT_BRAND: dict[str, Any] = {
    "app_name": "Przerywnik",
    "app_version": APP_VERSION,
    "brand_name": "eplecy.pl",
    "domain": "eplecy.pl",
    "homepage_url": "https://eplecy.pl",
    "project_url": "https://eplecy.pl/przerywnik",
    "checklist_url": "https://eplecy.pl/newsletter/?utm_source=przerywnik&utm_medium=app&utm_campaign=checklista",
    "product_url": "https://eplecy.pl/koszulka-prostujaca/?utm_source=przerywnik&utm_medium=app&utm_campaign=koszulka",
    "logo_file": "eplecy_logo_pion.png",
    "colors": {
        "primary": "#2ecc71",
        "accent": "#1f6aa5",
        "danger": "#C21807",
        "background": "#050505",
        "text": "#ffffff",
        "muted": "#aaaaaa",
    },
    "copy": {
        "signature": "z pozdrowieniami,",
        "educational_disclaimer": "Treści mają charakter edukacyjny i nie zastępują konsultacji medycznej.",
        "mdr_disclaimer": "Koszulka Prostująca jest wyrobem medycznym. Używaj jej zgodnie z instrukcją używania lub etykietą.",
    },
}

URL_FIELDS = ("homepage_url", "project_url", "checklist_url", "product_url")
REMOTE_MUTABLE_FIELDS = frozenset((*URL_FIELDS, "colors"))
REMOTE_COLOR_FIELDS = frozenset(DEFAULT_BRAND["colors"])
DEFAULT_ALLOWED_DOMAINS = ("eplecy.pl",)
DEFAULT_ALLOWED_HOSTS = ("eplecy.pl", "www.eplecy.pl")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
SEMVER_RE = re.compile(
    r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-(?:0|[1-9A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9A-Za-z-][0-9A-Za-z-]*))*)?$"
)


class BrandProfile:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    @property
    def app_name(self) -> str:
        return str(self.data.get("app_name", DEFAULT_BRAND["app_name"]))

    @property
    def app_version(self) -> str:
        return str(self.data.get("app_version", DEFAULT_BRAND["app_version"]))

    @property
    def brand_name(self) -> str:
        return str(self.data.get("brand_name", DEFAULT_BRAND["brand_name"]))

    @property
    def homepage_url(self) -> str:
        return str(self.data.get("homepage_url", DEFAULT_BRAND["homepage_url"]))

    @property
    def project_url(self) -> str:
        return str(self.data.get("project_url", DEFAULT_BRAND["project_url"]))

    @property
    def checklist_url(self) -> str:
        value = str(self.data.get("checklist_url", DEFAULT_BRAND["checklist_url"]))
        # Older local/remote profiles used a redirect that drops the campaign.
        # Normalize only this known alias; retain the caller's exact query.
        if is_allowed_url(value, DEFAULT_ALLOWED_DOMAINS, allowed_hosts=DEFAULT_ALLOWED_HOSTS):
            parts = urllib.parse.urlsplit(value)
            if parts.path.rstrip("/") == "/checklista-zdrowego-biurka":
                return urllib.parse.urlunsplit(parts._replace(path="/newsletter/"))
        return value

    @property
    def product_url(self) -> str:
        return str(self.data.get("product_url", DEFAULT_BRAND["product_url"]))

    @property
    def logo_file(self) -> str:
        return str(self.data.get("logo_file", DEFAULT_BRAND["logo_file"]))

    def color(self, name: str) -> str:
        fallback = DEFAULT_BRAND["colors"].get(name, "#ffffff")
        value = str(self.data.get("colors", {}).get(name, fallback)).strip()
        return value if is_safe_hex_color(value) else fallback

    def copy(self, name: str) -> str:
        return str(self.data.get("copy", {}).get(name, DEFAULT_BRAND["copy"].get(name, "")))


class BrandProfileManager:
    def __init__(
        self,
        user_file: Path = USER_BRAND_FILE,
        allowed_domains: list[str] | tuple[str, ...] = DEFAULT_ALLOWED_DOMAINS,
        allowed_hosts: list[str] | tuple[str, ...] = DEFAULT_ALLOWED_HOSTS,
    ) -> None:
        self.user_file = user_file
        self.allowed_domains = list(allowed_domains)
        self.allowed_hosts = tuple(allowed_hosts)

    def load(self, *, include_remote: bool = True) -> BrandProfile:
        packaged = self._read_yaml(DEFAULT_BRAND_FILE)
        data = deep_merge(deepcopy(DEFAULT_BRAND), packaged)
        persisted = self._read_yaml(self.user_file) if include_remote else {}
        cached = sanitize_remote_brand_payload(
            persisted, self.allowed_domains, allowed_hosts=self.allowed_hosts,
        ) if include_remote else None
        if cached:
            data = deep_merge(data, cached)
        data["app_version"] = self._installed_app_version(packaged)
        if include_remote and data != persisted:
            self.save(data)
        return BrandProfile(data)

    def fetch_remote(self, url: str, allowed_domains: list[str], *, persist: bool = True) -> BrandProfile | None:
        if not url or not is_allowed_url(
            url, allowed_domains, allowed_hosts=self.allowed_hosts
        ):
            return None
        try:
            with open_allowed_https(
                url,
                allowed_domains,
                timeout=5,
                user_agent=USER_AGENT,
                exact_host=urllib.parse.urlsplit(url).hostname,
            ) as response:
                if url.lower().split("?", 1)[0].endswith(".json"):
                    require_content_type(response, JSON_CONTENT_TYPES, allow_json_suffix=True)
                else:
                    require_content_type(response, YAML_CONTENT_TYPES)
                raw = response.read(128_001)
            if len(raw) > 128_000:
                return None
            text = raw.decode("utf-8")
            payload = json.loads(text) if url.lower().endswith(".json") else yaml.safe_load(text)
            if not isinstance(payload, dict):
                return None
            payload = sanitize_remote_brand_payload(
                payload, allowed_domains, allowed_hosts=self.allowed_hosts
            )
            if payload is None:
                return None
            packaged = self._read_yaml(DEFAULT_BRAND_FILE)
            data = deep_merge(deepcopy(DEFAULT_BRAND), packaged)
            data = deep_merge(data, payload)
            data["app_version"] = self._installed_app_version(packaged)
            if persist:
                self.save(data)
            return BrandProfile(data)
        except Exception as exc:
            log_error("Nie udało się pobrać zdalnego profilu marki", exc)
            return None

    def save(self, data: dict[str, Any]) -> None:
        self.user_file.parent.mkdir(parents=True, exist_ok=True)
        with open(self.user_file, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)

    @staticmethod
    def _read_yaml(path: Path) -> dict[str, Any]:
        if not path.exists():
            return {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            log_error(f"Nie udało się odczytać profilu marki: {path}", exc)
            return {}

    @staticmethod
    def _installed_app_version(packaged: dict[str, Any]) -> str:
        candidate = str(packaged.get("app_version", APP_VERSION)).strip()
        return candidate if SEMVER_RE.fullmatch(candidate) else APP_VERSION


def sanitize_remote_brand_payload(
    payload: dict[str, Any],
    allowed_domains: list[str],
    *,
    allowed_hosts: tuple[str, ...] | list[str] | None = None,
) -> dict[str, Any] | None:
    # Identity, version, logo and all visible/legal copy are package-owned.
    # The remote profile may only update a small set of presentation URLs and
    # known colors. The same sanitizer is used for legacy on-disk caches.
    clean = {
        str(key): deepcopy(value)
        for key, value in payload.items()
        if str(key) in REMOTE_MUTABLE_FIELDS
    }
    for field in URL_FIELDS:
        if field in clean and not is_allowed_url(
            str(clean.get(field, "")),
            allowed_domains,
            allowed_hosts=allowed_hosts,
        ):
            clean.pop(field)

    if "colors" in clean:
        if not isinstance(clean["colors"], dict):
            clean.pop("colors")
        else:
            clean["colors"] = {
                str(key): str(value).strip()
                for key, value in clean["colors"].items()
                if str(key) in REMOTE_COLOR_FIELDS and is_safe_hex_color(str(value))
            }
    return clean


def is_safe_hex_color(value: str) -> bool:
    return bool(HEX_COLOR_RE.fullmatch(str(value).strip()))
