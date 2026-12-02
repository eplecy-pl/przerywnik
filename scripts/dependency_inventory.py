from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Iterable


PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;]+)$")
LOCK_PIN_RE = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)\s*\\?$")
LICENSE_NAMES = ("LICENSE", "LICENSE.txt", "LICENSE.md", "COPYING", "COPYING.txt", "NOTICE", "NOTICE.txt")


@dataclass(frozen=True)
class DependencyPin:
    name: str
    version: str


def normalized_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", str(value)).casefold()


def read_runtime_pins(requirements_file: Path) -> list[DependencyPin]:
    pins: list[DependencyPin] = []
    for raw_line in requirements_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = PIN_RE.fullmatch(line)
        if match is None:
            raise ValueError(f"Zależność runtime nie ma dokładnej wersji: {line}")
        pins.append(DependencyPin(match.group(1), match.group(2)))
    if not pins:
        raise ValueError("Lista zależności runtime jest pusta.")
    return pins


def validate_hashed_lock(lock_file: Path, pins: Iterable[DependencyPin]) -> None:
    expected = {normalized_name(pin.name): pin.version for pin in pins}
    locked: dict[str, str] = {}
    hashes: dict[str, int] = {}
    current_name: str | None = None

    for raw_line in lock_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = LOCK_PIN_RE.fullmatch(line)
        if match:
            current_name = normalized_name(match.group(1))
            if current_name in locked:
                raise ValueError(f"Zduplikowana zależność w requirements-lock.txt: {match.group(1)}")
            locked[current_name] = match.group(2)
            hashes[current_name] = 0
            continue
        if line.startswith("--hash=sha256:") and current_name is not None:
            hashes[current_name] += 1
            continue
        raise ValueError(f"Nieobsługiwana linia w requirements-lock.txt: {line}")

    if locked != expected:
        raise ValueError("requirements-lock.txt nie odpowiada dokładnie requirements.txt.")
    missing_hashes = sorted(name for name, count in hashes.items() if count < 1)
    if missing_hashes:
        raise ValueError(f"Brak hashy SHA-256 w requirements-lock.txt: {', '.join(missing_hashes)}")


def validate_installed_pins(pins: Iterable[DependencyPin]) -> list[metadata.Distribution]:
    distributions: list[metadata.Distribution] = []
    for pin in pins:
        try:
            distribution = metadata.distribution(pin.name)
        except metadata.PackageNotFoundError as exc:
            raise RuntimeError(f"Brak wymaganej zależności: {pin.name}=={pin.version}") from exc
        installed = str(distribution.version)
        if installed != pin.version:
            raise RuntimeError(
                f"Niezgodna wersja {pin.name}: zainstalowano {installed}, wymagane {pin.version}."
            )
        distributions.append(distribution)
    return distributions


def metadata_digest(distribution: metadata.Distribution) -> str:
    digest = hashlib.sha256()
    metadata_text = distribution.read_text("METADATA") or "\n".join(
        f"{key}: {value}" for key, value in sorted(distribution.metadata.items())
    )
    digest.update(metadata_text.encode("utf-8", errors="replace"))
    return digest.hexdigest()


def build_cyclonedx_sbom(distributions: Iterable[metadata.Distribution]) -> dict:
    components = []
    for distribution in sorted(distributions, key=lambda item: normalized_name(item.metadata.get("Name", ""))):
        name = str(distribution.metadata.get("Name") or "unknown")
        version = str(distribution.version)
        homepage = str(distribution.metadata.get("Home-page") or "")
        license_name = str(distribution.metadata.get("License-Expression") or distribution.metadata.get("License") or "NOASSERTION")
        component = {
            "type": "library",
            "name": name,
            "version": version,
            "bom-ref": f"pkg:pypi/{normalized_name(name)}@{version}",
            "purl": f"pkg:pypi/{normalized_name(name)}@{version}",
            "hashes": [{"alg": "SHA-256", "content": metadata_digest(distribution)}],
            "licenses": [{"license": {"name": license_name}}],
        }
        if homepage:
            component["externalReferences"] = [{"type": "website", "url": homepage}]
        components.append(component)
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {"component": {"type": "application", "name": "Przerywnik"}},
        "components": components,
    }


def write_sbom(path: Path, distributions: Iterable[metadata.Distribution]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = build_cyclonedx_sbom(distributions)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def license_files(distribution: metadata.Distribution) -> list[Path]:
    found: list[Path] = []
    files = distribution.files or []
    for relative in files:
        if Path(str(relative)).name.casefold() not in {name.casefold() for name in LICENSE_NAMES}:
            continue
        located = Path(distribution.locate_file(relative))
        if located.exists() and located.is_file():
            found.append(located)
    return sorted(set(found), key=lambda path: str(path).casefold())
