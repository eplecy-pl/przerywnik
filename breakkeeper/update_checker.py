from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.error
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .feed_client import USER_AGENT
from .logging_utils import log_error
from .networking import JSON_CONTENT_TYPES, is_allowed_url, open_allowed_https, require_content_type


@dataclass(frozen=True)
class PortableInfo:
    release_pack_id: str
    version: str
    platform: str
    channel: str
    download_url: str
    sha256: str
    size_bytes: int
    inventory_sha256: str


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    channel: str
    severity: str
    published_at: str
    release_notes: str
    download_url: str
    sha256: str
    min_supported_version: str
    package_type: str = "auto"
    required: bool = False
    release_pack_id: str = ""
    platform: str = "windows-x64"
    size_bytes: int = 0
    portable: PortableInfo | None = None


@dataclass(frozen=True)
class UpdateCheckResult:
    endpoint_valid: bool
    info: UpdateInfo | None = None
    error: str = ""
    available_release: UpdateInfo | None = None


def parse_version(version: str) -> tuple[int, ...]:
    parts = []
    for part in version.split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    return tuple(parts)


SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9A-Za-z-][0-9A-Za-z-]*))*))?$"
)
RELEASE_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{5,127}$")
UPDATE_SCHEMA_VERSION = 1
UPDATE_PLATFORM = "windows-x64"
UPDATE_PRODUCTION_HOST = "eplecy.pl"
MAX_UPDATE_MANIFEST_BYTES = 128_000
MAX_UPDATE_CACHE_BYTES = 128 * 1024


def valid_version(value: str) -> bool:
    return bool(SEMVER_RE.fullmatch(str(value).strip()))


def compare_versions(left: str, right: str) -> int:
    left_match = SEMVER_RE.fullmatch(str(left).strip())
    right_match = SEMVER_RE.fullmatch(str(right).strip())
    if left_match is None or right_match is None:
        raise ValueError("Porównanie wymaga dwóch poprawnych wersji SemVer.")

    left_release = tuple(int(part) for part in left_match.groups()[:3])
    right_release = tuple(int(part) for part in right_match.groups()[:3])
    if left_release != right_release:
        return 1 if left_release > right_release else -1

    left_pre = left_match.group(4)
    right_pre = right_match.group(4)
    if left_pre is None or right_pre is None:
        if left_pre is right_pre:
            return 0
        return 1 if left_pre is None else -1

    left_ids = left_pre.split(".")
    right_ids = right_pre.split(".")
    for left_id, right_id in zip(left_ids, right_ids):
        if left_id == right_id:
            continue
        left_numeric = left_id.isdigit()
        right_numeric = right_id.isdigit()
        if left_numeric and right_numeric:
            return 1 if int(left_id) > int(right_id) else -1
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return 1 if left_id > right_id else -1
    if len(left_ids) == len(right_ids):
        return 0
    return 1 if len(left_ids) > len(right_ids) else -1


def is_newer_version(candidate: str, current: str) -> bool:
    if not valid_version(candidate) or not valid_version(current):
        return False
    return compare_versions(candidate, current) > 0


def version_is_prerelease(value: str) -> bool:
    matched = SEMVER_RE.fullmatch(str(value).strip())
    return matched is not None and matched.group(4) is not None


def valid_sha256(value: str) -> bool:
    return bool(re.fullmatch(r"[a-fA-F0-9]{64}", str(value).strip()))


def normalize_package_type(value: str, download_url: str) -> str:
    package_type = str(value or "auto").strip().lower()
    if package_type not in {"auto", "zip", "installer", "download", "exe", "msi"}:
        package_type = "auto"
    if package_type == "exe":
        return "installer"
    if package_type == "msi":
        return "installer"
    if package_type != "auto":
        return package_type
    url = download_url.lower().split("?", 1)[0]
    if url.endswith(".zip"):
        return "zip"
    if url.endswith(".exe") or url.endswith(".msi"):
        return "installer"
    return "download"


class UpdateChecker:
    def __init__(
        self,
        current_version: str,
        allowed_domains: list[str],
        current_channel: str | None = None,
        cache_path: Path | None = None,
    ) -> None:
        self.current_version = current_version
        self.allowed_domains = allowed_domains
        inferred_channel = "beta" if version_is_prerelease(current_version) else "stable"
        self.current_channel = (
            str(current_channel).strip().lower()
            if str(current_channel or "").strip().lower() in {"stable", "beta"}
            else inferred_channel
        )
        self.cache_path = Path(cache_path) if cache_path is not None else None

    def check(self, manifest_url: str) -> UpdateInfo | None:
        return self.check_endpoint(manifest_url).info

    def check_endpoint(self, manifest_url: str) -> UpdateCheckResult:
        if not manifest_url:
            return UpdateCheckResult(False, error="Brak adresu manifestu aktualizacji.")
        if not is_allowed_url(manifest_url, self.allowed_domains, exact_host=UPDATE_PRODUCTION_HOST):
            log_error("Manifest aktualizacji jest poza dozwoloną domeną", manifest_url)
            return UpdateCheckResult(False, error="Manifest musi być dostępny pod dokładnym adresem produkcyjnym HTTPS.")
        cached = self._cached_entry(manifest_url)
        etag = cached.get("etag") if cached is not None else None
        try:
            try:
                response_context = open_allowed_https(
                    manifest_url,
                    self.allowed_domains,
                    timeout=5,
                    user_agent=USER_AGENT,
                    exact_host=UPDATE_PRODUCTION_HOST,
                    if_none_match=etag,
                )
            except urllib.error.HTTPError as exc:
                if exc.code != 304:
                    raise
                response_context = exc
            with response_context as response:
                status = getattr(response, "status", None) or getattr(response, "code", None)
                not_modified = status == 304
                if not_modified:
                    if cached is None:
                        return UpdateCheckResult(False, error="Serwer zwrócił 304 bez poprawnej kopii manifestu.")
                    data = cached["manifest"]
                    response_etag = self._safe_etag(self._header(response, "ETag")) or etag
                else:
                    require_content_type(response, JSON_CONTENT_TYPES, allow_json_suffix=True)
                    raw = response.read(MAX_UPDATE_MANIFEST_BYTES + 1)
                    if len(raw) > MAX_UPDATE_MANIFEST_BYTES:
                        log_error("Manifest aktualizacji jest zbyt duży", manifest_url)
                        return UpdateCheckResult(False, error="Manifest jest zbyt duży.")
                    data = json.loads(raw.decode("utf-8"))
                    response_etag = self._safe_etag(self._header(response, "ETag"))
            if not isinstance(data, dict):
                return UpdateCheckResult(False, error="Manifest ma niepoprawny format.")
            info = self._parse(data)
            if info is None:
                return UpdateCheckResult(False, error="Manifest nie spełnia kontraktu aktualizacji.")
            if not_modified and (cached is None or self._parse(cached.get("manifest", {})) is None):
                return UpdateCheckResult(False, error="Kopia manifestu nie spełnia bieżącego kontraktu.")
            if not not_modified:
                self._save_cache_entry(manifest_url, data, response_etag)
            return self._select_applicable(info)
        except Exception as exc:
            log_error("Nie udało się sprawdzić aktualizacji", exc)
            return UpdateCheckResult(False, error="Nie udało się pobrać poprawnego manifestu aktualizacji.")

    @staticmethod
    def _header(response, name: str) -> str | None:
        headers = getattr(response, "headers", None)
        if headers is None:
            return None
        value = headers.get(name)
        return str(value) if value is not None else None

    @staticmethod
    def _safe_etag(value: str | None) -> str | None:
        if value is None or not value or len(value) > 1024:
            return None
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
            return None
        return value

    def _read_cache(self) -> dict[str, Any]:
        if self.cache_path is None:
            return {}
        try:
            with self.cache_path.open("rb") as handle:
                raw = handle.read(MAX_UPDATE_CACHE_BYTES + 1)
            if len(raw) > MAX_UPDATE_CACHE_BYTES:
                return {}
            payload = json.loads(raw.decode("utf-8"))
            if (
                not isinstance(payload, dict)
                or isinstance(payload.get("schema_version"), bool)
                or payload.get("schema_version") != 1
                or not isinstance(payload.get("entries"), dict)
            ):
                return {}
            return payload["entries"]
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError):
            return {}

    def _cached_entry(self, endpoint: str) -> dict[str, Any] | None:
        entry = self._read_cache().get(endpoint)
        if not isinstance(entry, dict) or not isinstance(entry.get("manifest"), dict):
            return None
        raw_etag = entry.get("etag")
        etag = self._safe_etag(raw_etag) if isinstance(raw_etag, str) else None
        return {"manifest": entry["manifest"], "etag": etag}

    def _save_cache_entry(self, endpoint: str, manifest: dict[str, Any], etag: str | None) -> None:
        if self.cache_path is None:
            return
        entries = self._read_cache()
        entries[endpoint] = {"manifest": manifest, "etag": etag}
        encoded = (json.dumps({"schema_version": 1, "entries": entries}, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(encoded) > MAX_UPDATE_CACHE_BYTES:
            # Do not leave a stale validator for this endpoint if its fresh
            # representation cannot be retained within the cache cap.
            entries.pop(endpoint, None)
            encoded = (json.dumps({"schema_version": 1, "entries": entries}, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        temporary: str | None = None
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{self.cache_path.name}.", suffix=".tmp", dir=self.cache_path.parent)
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.cache_path)
        except OSError as exc:
            log_error("Nie udało się zapisać kopii manifestu aktualizacji", exc)
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass

    def _select_applicable(self, info: UpdateInfo) -> UpdateCheckResult:
        if not self._channel_is_applicable(info.channel):
            return UpdateCheckResult(True)
        if is_newer_version(info.version, self.current_version):
            required = is_newer_version(info.min_supported_version, self.current_version)
            return UpdateCheckResult(True, info=replace(info, required=required), available_release=info)
        return UpdateCheckResult(True, available_release=info if info.version == self.current_version else None)

    def _parse(self, data: dict[str, Any]) -> UpdateInfo | None:
        allowed_fields = {
            "schema_version", "release_pack_id", "version", "platform", "channel",
            "published_at", "severity", "release_notes", "download_url", "sha256",
            "min_supported_version", "package_type", "size_bytes", "public_beta_policy", "portable",
        }
        if set(data) - allowed_fields:
            return None
        if isinstance(data.get("schema_version"), bool) or not isinstance(data.get("schema_version"), int):
            return None
        release_pack_id = data.get("release_pack_id")
        platform = data.get("platform")
        if (
            data.get("schema_version") != UPDATE_SCHEMA_VERSION
            or not isinstance(release_pack_id, str)
            or RELEASE_PACK_ID_RE.fullmatch(release_pack_id) is None
            or platform != UPDATE_PLATFORM
        ):
            return None
        if any(not isinstance(data.get(key), str) for key in ("version", "download_url", "sha256")):
            return None
        version = data["version"].strip()
        min_supported_version = data.get("min_supported_version", "0.0.0")
        download_url = data["download_url"].strip()
        sha256 = data["sha256"].strip()
        if not isinstance(min_supported_version, str):
            return None
        min_supported_version = min_supported_version.strip()
        size_bytes = data.get("size_bytes", 0)
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0 or size_bytes > 2**63 - 1:
            return None
        if not valid_version(version) or not valid_version(min_supported_version) or not download_url or not sha256:
            return None
        if is_newer_version(min_supported_version, version):
            return None
        if not valid_sha256(sha256):
            return None
        if not is_allowed_url(download_url, self.allowed_domains, exact_host=UPDATE_PRODUCTION_HOST):
            return None
        severity_value = data.get("severity", "optional")
        if not isinstance(severity_value, str):
            return None
        severity = severity_value.lower()
        if severity not in {"optional", "recommended", "critical"}:
            severity = "optional"
        channel_value = data.get("channel", "stable")
        if not isinstance(channel_value, str):
            return None
        channel = channel_value.strip().lower()
        if channel not in {"stable", "beta"}:
            return None
        if (channel == "beta") != version_is_prerelease(version):
            return None
        package_type = data.get("package_type", "auto")
        if not isinstance(package_type, str) or package_type.lower() not in {
            "auto", "zip", "installer", "download", "exe", "msi",
        }:
            return None
        published_at = data.get("published_at", "")
        release_notes = data.get("release_notes", "")
        if not isinstance(published_at, str) or not isinstance(release_notes, str):
            return None
        info = UpdateInfo(
            version=version,
            channel=channel,
            severity=severity,
            published_at=published_at[:64],
            release_notes=release_notes[:1200],
            download_url=download_url,
            sha256=sha256,
            min_supported_version=min_supported_version,
            package_type=normalize_package_type(package_type, download_url),
            release_pack_id=release_pack_id,
            platform=platform,
            size_bytes=size_bytes,
        )
        return replace(info, portable=self._parse_portable(data.get("portable"), info))

    def _parse_portable(self, data: object, release: UpdateInfo) -> PortableInfo | None:
        # An absent/invalid optional ZIP never invalidates a valid Setup offer.
        fields = {"release_pack_id", "version", "platform", "channel", "download_url", "sha256", "size_bytes", "inventory_sha256"}
        if not isinstance(data, dict) or set(data) != fields:
            return None
        if any(data[key] != getattr(release, key) for key in ("release_pack_id", "version", "platform", "channel")):
            return None
        if (type(data["size_bytes"]) is not int or not 0 < data["size_bytes"] <= 250 * 1024 * 1024
                or not isinstance(data["sha256"], str) or not valid_sha256(data["sha256"])
                or not isinstance(data["inventory_sha256"], str) or not valid_sha256(data["inventory_sha256"])
                or not isinstance(data["download_url"], str)):
            return None
        try:
            url = urlparse(data["download_url"])
            if (url.scheme != "https" or url.netloc != UPDATE_PRODUCTION_HOST or url.query or url.fragment or url.params
                    or url.path != f"/wp-content/uploads/przerywnik-releases/Przerywnik-portable-{release.version}.zip"):
                return None
        except ValueError:
            return None
        return PortableInfo(**data)

    def _channel_is_applicable(self, candidate_channel: str) -> bool:
        if self.current_channel == "stable":
            return candidate_channel == "stable"
        return candidate_channel in {"stable", "beta"}
