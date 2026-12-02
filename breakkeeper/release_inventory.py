"""Deterministic public release inventory and Inno Setup file-list helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlparse
from typing import Iterable


INVENTORY_SCHEMA = 1
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")
_VERSION_RE = re.compile(r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{5,127}$")
_RESERVED_WINDOWS = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_ROOT_PUBLIC_FILES = {
    "Przerywnik.exe", "przerywnik.pyw", "brand_profile.yaml", "config.yaml", "requirements.txt",
    "requirements-lock.txt", "cytaty.json", "run_przerywnik.bat", "LICENSE.txt", "TERMS.txt",
    "THIRD_PARTY_NOTICES.md", "sbom.cdx.json", "inventory.json", "portable.flag", "recovery.json", "release_keys.json",
}
_PUBLIC_DOCS = {"docs/INSTRUKCJA-UZYTKOWNIKA.md", "docs/ZMIANY-UZYTKOWNIKA.md"}


def validate_inventory_path(value: str | Path) -> str:
    text = value.as_posix() if isinstance(value, Path) else value
    if not isinstance(text, str) or not text or "\\" in text or "\x00" in text or any(ord(ch) < 32 for ch in text):
        raise ValueError("Niepoprawna ścieżka pliku release.")
    if text.startswith("/") or _DRIVE_RE.match(text) or text.startswith("//"):
        raise ValueError(f"Ścieżka release musi być względna: {text!r}")
    parts = text.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Ścieżka release zawiera niedozwolony segment: {text!r}")
    if any(part.endswith((".", " ")) or ":" in part or '"' in part for part in parts):
        raise ValueError(f"Ścieżka release nie jest bezpieczna w Windows/Inno Setup: {text!r}")
    if any(part.split(".", 1)[0].upper() in _RESERVED_WINDOWS for part in parts):
        raise ValueError(f"Ścieżka release używa zarezerwowanej nazwy Windows: {text!r}")
    return text


def _public_path(path: str) -> bool:
    if path in _ROOT_PUBLIC_FILES or path in _PUBLIC_DOCS:
        return True
    first, _, remainder = path.partition("/")
    if first in {"breakkeeper", "content", "assets", "third_party_licenses", "_internal"}:
        return bool(remainder) and not any(part.casefold() in {"staging", "developer", "internal", "__pycache__"} for part in path.split("/"))
    return False


def _is_reparse(path: Path) -> bool:
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _validate_regular_source(source: Path) -> Path:
    candidate = source.expanduser().absolute()
    for ancestor in (candidate, *candidate.parents):
        if _is_reparse(ancestor):
            raise ValueError(f"Źródło paczki przechodzi przez dowiązanie lub reparse point: {ancestor}")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"Źródło paczki nie jest zwykłym plikiem: {source}")
    return resolved


def inventory_payload(entries: Iterable[tuple[Path, str | Path]], version: str) -> dict[str, object]:
    files: list[dict[str, object]] = []
    seen: set[str] = set()
    for source, relative in entries:
        name = validate_inventory_path(relative)
        folded = name.casefold()
        if folded in seen:
            raise ValueError(f"Powtórzona ścieżka (bez rozróżniania wielkości liter): {name}")
        if name == "inventory.json":
            raise ValueError("inventory.json nie może zawierać własnego wpisu.")
        if not _public_path(name):
            raise ValueError(f"Ścieżka nie należy do publicznej allowlisty release: {name}")
        resolved = _validate_regular_source(Path(source))
        digest = hashlib.sha256()
        size = 0
        with resolved.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                size += len(chunk)
                digest.update(chunk)
        seen.add(folded)
        files.append({"path": name, "size_bytes": size, "sha256": digest.hexdigest()})
    files.sort(key=lambda item: str(item["path"]).casefold())
    if not isinstance(version, str) or not version or any(ord(ch) < 32 for ch in version):
        raise ValueError("Niepoprawna wersja inventory.")
    return {"schema": INVENTORY_SCHEMA, "version": version, "files": files}


def write_inventory(path: Path, entries: Iterable[tuple[Path, str | Path]], version: str) -> dict[str, object]:
    payload = inventory_payload(entries, version)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return payload


def validate_inventory(payload: object) -> dict[str, object]:
    if not isinstance(payload, dict) or set(payload) != {"schema", "version", "files"}:
        raise ValueError("Niepoprawny schemat inventory.")
    if type(payload["schema"]) is not int or payload["schema"] != INVENTORY_SCHEMA:
        raise ValueError("Nieobsługiwana wersja schematu inventory.")
    if not isinstance(payload["version"], str) or not payload["version"]:
        raise ValueError("Niepoprawna wersja inventory.")
    files = payload["files"]
    if not isinstance(files, list) or len(files) > 4096:
        raise ValueError("Pole files inventory musi być listą.")
    names: set[str] = set()
    normalized: list[dict[str, object]] = []
    for item in files:
        if not isinstance(item, dict) or set(item) != {"path", "size_bytes", "sha256"}:
            raise ValueError("Niepoprawny wpis inventory.")
        name = validate_inventory_path(item["path"])
        if not _public_path(name) or name == "inventory.json":
            raise ValueError(f"Ścieżka nie należy do publicznej allowlisty inventory: {name}")
        if name.casefold() in names:
            raise ValueError(f"Powtórzona ścieżka inventory: {name}")
        if type(item["size_bytes"]) is not int or item["size_bytes"] < 0:
            raise ValueError("Niepoprawny rozmiar pliku inventory.")
        if not isinstance(item["sha256"], str) or not _SHA256_RE.fullmatch(item["sha256"]):
            raise ValueError("Niepoprawny SHA-256 inventory.")
        names.add(name.casefold())
        normalized.append({"path": name, "size_bytes": item["size_bytes"], "sha256": item["sha256"]})
    if normalized != sorted(normalized, key=lambda item: str(item["path"]).casefold()):
        raise ValueError("Wpisy inventory muszą być deterministycznie posortowane.")
    return {"schema": INVENTORY_SCHEMA, "version": payload["version"], "files": normalized}


def verify_installed_inventory(root: Path, version: str, image_sha256: str) -> dict[str, object]:
    """Verify the complete installed public bundle, never enumerate profile data."""
    root = Path(root).absolute()
    inventory_path = _validate_regular_source(root / "inventory.json")
    with inventory_path.open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Inventory przekracza dopuszczalny rozmiar.")
    inventory = validate_inventory(json.loads(raw))
    if inventory["version"] != version:
        raise ValueError("Inventory opisuje inną wersję aplikacji.")
    images = [item for item in inventory["files"] if item["path"] == "Przerywnik.exe"]
    if len(images) != 1 or images[0]["sha256"] != image_sha256:
        raise ValueError("Inventory nie odpowiada zweryfikowanemu programowi.")
    if sum(item["size_bytes"] for item in inventory["files"]) > 500 * 1024 * 1024:
        raise ValueError("Pakiet przekracza dopuszczalny rozmiar.")
    _verify_runtime_tree(root, inventory)
    for item in inventory["files"]:
        path = _validate_regular_source(root / item["path"])
        if path.stat().st_size != item["size_bytes"]:
            raise ValueError(f"Niepełny plik aplikacji: {item['path']}")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != item["sha256"]:
            raise ValueError(f"Niezgodny plik aplikacji: {item['path']}")
    return inventory


def _verify_runtime_tree(root: Path, inventory: dict[str, object]) -> None:
    """An onedir import tree must contain exactly its inventoried files and folders."""
    names = {item["path"] for item in inventory["files"] if item["path"].startswith("_internal/")}
    runtime = root / "_internal"
    if _is_reparse(runtime):
        raise ValueError("Runtime aplikacji jest dowiązaniem lub reparse point.")
    if not runtime.exists():
        if names:
            raise ValueError("Brak runtime aplikacji.")
        return
    if not names or not runtime.is_dir():
        raise ValueError("Nieoczekiwany runtime aplikacji.")
    expected_dirs = {str(parent) for name in names for parent in Path(name).parents if str(parent) != "."}
    expected_dirs = {name.replace("\\", "/") for name in expected_dirs}
    pending = [runtime]
    seen: set[str] = set()
    visited = 0
    while pending:
        folder = pending.pop()
        with os.scandir(folder) as entries:
            for entry in entries:
                visited += 1
                if visited > 8192:
                    raise ValueError("Runtime przekracza dozwoloną liczbę elementów.")
                path = Path(entry.path)
                relative = path.relative_to(root).as_posix()
                if _is_reparse(path):
                    raise ValueError("Runtime zawiera dowiązanie lub reparse point.")
                if entry.is_dir(follow_symlinks=False):
                    if relative not in expected_dirs:
                        raise ValueError(f"Nieznany katalog runtime: {relative}")
                    pending.append(path)
                elif entry.is_file(follow_symlinks=False) and relative in names:
                    seen.add(relative)
                else:
                    raise ValueError(f"Nieznany plik runtime: {relative}")
    if seen != names:
        raise ValueError("Niepełny runtime aplikacji.")


def write_inno_include(path: Path, inventory: dict[str, object], staged_root: Path) -> Path:
    checked = validate_inventory(inventory)
    root = staged_root.resolve(strict=True)
    lines: list[str] = []
    for item in checked["files"]:
        relative = str(item["path"])
        source = root.joinpath(*relative.split("/"))
        resolved = _validate_regular_source(source)
        try:
            resolved.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"Źródło Inno wskazuje poza katalog bundle: {source}") from exc
        dest_dir = relative.rpartition("/")[0].replace("/", "\\")
        destination = '"{app}' + (f'\\{dest_dir}' if dest_dir else "") + '"'
        if relative == "Przerywnik.exe":
            lines.extend(
                [
                    "#ifdef AuthenticodeSignTool",
                    f'Source: "{resolved}"; DestDir: {destination}; Flags: ignoreversion signcheck',
                    "#else",
                    f'Source: "{resolved}"; DestDir: {destination}; Flags: ignoreversion',
                    "#endif",
                ]
            )
        else:
            lines.append(f'Source: "{resolved}"; DestDir: {destination}; Flags: ignoreversion')
    inventory_file = root / "inventory.json"
    resolved_inventory = _validate_regular_source(inventory_file)
    lines.append(f'Source: "{resolved_inventory}"; DestDir: "{{app}}"; Flags: ignoreversion')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    return path


def write_maintenance_inno_include(path: Path, inventory: dict[str, object], staged_root: Path) -> Path:
    """Explicit, isolated temporary runtime for pre-install maintenance commands."""
    checked = validate_inventory(inventory)
    root = staged_root.resolve(strict=True)
    image = next((item for item in checked["files"] if item["path"] == "Przerywnik.exe"), None)
    if image is None:
        raise ValueError("Maintenance runtime wymaga Przerywnik.exe.")
    verify_installed_inventory(root, checked["version"], image["sha256"])
    lines = []
    for relative in [item["path"] for item in checked["files"]] + ["inventory.json"]:
        source = _validate_regular_source(root / relative)
        source.relative_to(root)
        directory = relative.rpartition("/")[0].replace("/", "\\")
        destination = "{tmp}\\Przerywnik-maintenance" + ("\\" + directory if directory else "")
        lines.append(f'Source: "{source}"; DestDir: "{destination}"; Flags: dontcopy noencryption')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + "\n")
    return path


def recovery_payload(
    *, version: str, release_pack_id: str, download_url: str, size_bytes: int, sha256: str,
    platform: str, channel: str,
) -> dict[str, object]:
    if (
        not isinstance(version, str)
        or not _VERSION_RE.fullmatch(version)
        or not isinstance(release_pack_id, str)
        or not _PACK_ID_RE.fullmatch(release_pack_id)
        or not isinstance(download_url, str)
        or not download_url
        or type(size_bytes) is not int
        or size_bytes < 1
    ):
        raise ValueError("Niepoprawne dane recovery.")
    if not _SHA256_RE.fullmatch(sha256):
        raise ValueError("Niepoprawny SHA-256 recovery.")
    if platform != "windows-x64" or channel not in {"beta", "stable"}:
        raise ValueError("Nieobsługiwana platforma lub kanał recovery.")
    parsed = urlparse(download_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in {"eplecy.pl", "www.eplecy.pl"}
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
        or parsed.path.rsplit("/", 1)[-1] != f"Przerywnik-Setup-{version}.exe"
    ):
        raise ValueError("Recovery wymaga wersjonowanego URL instalatora HTTPS eplecy.pl.")
    return {
        "schema": 1,
        "version": version,
        "release_pack_id": release_pack_id,
        "download_url": download_url,
        "sha256": sha256,
        "size_bytes": size_bytes,
        "platform": platform,
        "channel": channel,
        "inventory_schema": INVENTORY_SCHEMA,
    }


def write_recovery(path: Path, **kwargs: object) -> Path:
    payload = recovery_payload(**kwargs)  # type: ignore[arg-type]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path
