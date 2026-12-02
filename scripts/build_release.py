from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import platform
import re
import shutil
import ssl
import struct
import subprocess
import sys
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

import yaml


APP_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_ROOT))

from breakkeeper import APP_VERSION  # noqa: E402
from breakkeeper.app_icon import export_app_icons  # noqa: E402
from breakkeeper.networking import is_allowed_url  # noqa: E402
from breakkeeper.update_checker import is_newer_version, valid_version, version_is_prerelease  # noqa: E402
from breakkeeper.release_inventory import (  # noqa: E402
    inventory_payload,
    _validate_regular_source,
    write_inno_include,
    write_maintenance_inno_include,
    write_inventory,
    write_recovery,
)
from scripts.dependency_inventory import (  # noqa: E402
    license_files,
    normalized_name,
    read_runtime_pins,
    validate_hashed_lock,
    validate_installed_pins,
    write_sbom,
)
from scripts.authenticode import (  # noqa: E402
    ARTIFACT_SIGNING_TIMESTAMP_URL,
    DEFAULT_TIMESTAMP_URL,
    AuthenticodeOptions,
    inno_sign_tool_argument,
    normalized_options,
    sign_authenticode,
    verify_authenticode,
)


DEFAULT_DOWNLOAD_BASE = "https://eplecy.pl/wp-content/uploads/przerywnik-releases"
DEFAULT_PROJECT_URL = "https://eplecy.pl/przerywnik/"
DEFAULT_RELEASE_NOTES = "Usprawniono działanie aplikacji."
DEFAULT_PLATFORM = "windows-x64"
EXPECTED_PYINSTALLER_VERSION = "6.22.3"
EXPECTED_PYTHON_VERSION = "3.14.8"
RELEASE_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{5,127}$")
RELEASE_PROFILE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")

ROOT_FILES = [
    "brand_profile.yaml",
    "release_keys.json",
    "config.yaml",
    "requirements.txt",
    "requirements-lock.txt",
    "LICENSE.txt",
    "TERMS.txt",
    "THIRD_PARTY_NOTICES.md",
    "run_przerywnik.bat",
    "przerywnik.pyw",
    "cytaty.json",
    "docs/INSTRUKCJA-UZYTKOWNIKA.md",
    "docs/ZMIANY-UZYTKOWNIKA.md",
]

ROOT_DIRS = [
    "breakkeeper",
    "content",
    "assets",
]

EXCLUDED_DIR_NAMES = {".git", ".venv", ".runtime", "__pycache__", ".mypy_cache", ".pytest_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".log", ".tmp"}


@dataclass(frozen=True)
class ReleaseOptions:
    version: str
    output_dir: Path
    download_base: str = DEFAULT_DOWNLOAD_BASE
    release_pack_id: str = ""
    platform: str = DEFAULT_PLATFORM
    channel: str = "stable"
    severity: str = "recommended"
    release_notes: str = DEFAULT_RELEASE_NOTES
    min_supported_version: str = "0.0.0"
    build_exe: bool = False
    build_installer: bool = False
    profile: str = "pl-przerywnik"
    project_url: str = DEFAULT_PROJECT_URL
    iscc_path: Path | None = None
    authenticode: AuthenticodeOptions | None = None
    approved_publishers: tuple[str, ...] = ()
    allow_unsigned_stable: bool = False
    release_signing_keys: tuple[Path, ...] = ()


@dataclass(frozen=True)
class ReleaseArtifact:
    kind: str
    path: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class ReleaseResult:
    update_zip: ReleaseArtifact
    portable_zip: ReleaseArtifact
    manifest_path: Path
    checksums_path: Path
    sbom_path: Path
    one_file_exe: ReleaseArtifact | None = None
    installer: ReleaseArtifact | None = None
    release_signature: ReleaseArtifact | None = None


@dataclass(frozen=True)
class BuildPreflight:
    runtime: dict[str, object] | None
    pyinstaller_version: str | None
    installer_compiler: Path | None
    inno_setup_version: str | None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def release_sources(app_root: Path = APP_ROOT, profile_path: Path | None = None) -> list[tuple[Path, Path]]:
    entries: list[tuple[Path, Path]] = []

    for relative in ROOT_FILES:
        source = profile_path if relative == "brand_profile.yaml" and profile_path is not None else app_root / relative
        if not source.exists():
            raise FileNotFoundError(f"Brak wymaganego pliku release: {relative}")
        entries.append((source, Path(relative)))

    for dirname in ROOT_DIRS:
        root = app_root / dirname
        if not root.exists():
            raise FileNotFoundError(f"Brak wymaganego folderu release: {dirname}")
        for source in sorted(path for path in root.rglob("*") if path.is_file()):
            relative = source.relative_to(app_root)
            if any(part in EXCLUDED_DIR_NAMES for part in relative.parts):
                continue
            if source.suffix.lower() in EXCLUDED_SUFFIXES:
                continue
            entries.append((source, relative))

    return sorted(entries, key=lambda item: item[1].as_posix().casefold())


def validate_archive_name(name: Path) -> None:
    text = name.as_posix()
    if name.is_absolute() or text.startswith("../") or "/../" in text or text == "..":
        raise ValueError(f"Niebezpieczna sciezka w paczce release: {text}")


def validate_source_entries(entries: list[tuple[Path, Path]], app_root: Path = APP_ROOT) -> None:
    """Reject packaged app files whose symlink target escapes the app tree.

    Explicit build outputs and dependency licenses may live outside app_root and
    remain valid; this boundary applies only to paths lexically sourced there.
    """
    lexical_root = app_root.absolute()
    canonical_root = app_root.resolve()
    for source, _archive_name in entries:
        lexical_source = source.absolute()
        try:
            lexical_source.relative_to(lexical_root)
        except ValueError:
            continue
        canonical_source = source.resolve(strict=True)
        try:
            canonical_source.relative_to(canonical_root)
        except ValueError as exc:
            raise ValueError(
                f"Źródło paczki wskazuje poza katalogiem aplikacji: {source}"
            ) from exc


def resolve_release_profile(name: str, app_root: Path = APP_ROOT) -> Path:
    if not RELEASE_PROFILE_NAME_RE.fullmatch(name):
        raise ValueError("Profil wydania musi być nazwą profilu, np. pl-przerywnik, bez ścieżki ani rozszerzenia.")
    canonical_root = app_root.resolve(strict=True)
    profile_path = app_root / "release_profiles" / f"{name}.yaml"
    canonical_profile = profile_path.resolve(strict=True)
    if not canonical_profile.is_relative_to(canonical_root):
        raise ValueError(f"Profil wydania wskazuje poza katalogiem aplikacji: {profile_path}")
    if not canonical_profile.is_file():
        raise FileNotFoundError(f"Brak profilu wydania: {profile_path}")
    return canonical_profile


def write_zip(path: Path, entries: list[tuple[Path, Path]], prefix: str | None = None) -> ReleaseArtifact:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for source, relative in entries:
            archive_name = Path(prefix) / relative if prefix else relative
            validate_archive_name(archive_name)
            archive.write(source, archive_name.as_posix())

    return ReleaseArtifact(
        kind="zip",
        path=path,
        sha256=sha256_file(path),
        size_bytes=path.stat().st_size,
    )


def normalized_release_pack_id(options: ReleaseOptions) -> str:
    release_pack_id = str(options.release_pack_id).strip()
    if not release_pack_id:
        release_pack_id = f"przerywnik-{options.channel}-{options.platform}-{options.version}".lower()
    if not RELEASE_PACK_ID_RE.fullmatch(release_pack_id):
        raise ValueError(
            "Identyfikator paczki release musi mieć 6-128 małych znaków: litery, cyfry, kropka, podkreślenie lub myślnik."
        )
    return release_pack_id


def validate_release_notes(notes: str) -> str:
    """Validate the editorial format for newly generated release offers."""
    message = (
        "Nota musi zaczynać się od „Usprawniono działanie aplikacji.”; "
        "opcjonalne zmiany podaj po pustym wierszu, każdą jako „- treść”. "
        "Maksymalna długość: 1200 znaków."
    )
    if not isinstance(notes, str):
        raise ValueError(message)
    notes = notes.replace("\r\n", "\n").replace("\r", "\n")
    if len(notes) > 1200:
        raise ValueError(message)
    if notes == DEFAULT_RELEASE_NOTES:
        return notes
    prefix = DEFAULT_RELEASE_NOTES + "\n\n"
    if not notes.startswith(prefix):
        raise ValueError(message)
    lines = notes[len(prefix):].split("\n")
    if any(not line.startswith("- ") or not line[2:].strip() or line[2:] != line[2:].strip()
           for line in lines):
        raise ValueError(message)
    return notes


def build_manifest(options: ReleaseOptions, primary_artifact: ReleaseArtifact) -> dict[str, object]:
    base = options.download_base.rstrip("/")
    return {
        "schema_version": 1,
        "release_pack_id": normalized_release_pack_id(options),
        "version": options.version,
        "platform": options.platform,
        "channel": options.channel,
        "published_at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "severity": options.severity,
        "release_notes": validate_release_notes(options.release_notes),
        "download_url": f"{base}/{primary_artifact.path.name}",
        "sha256": primary_artifact.sha256,
        "size_bytes": primary_artifact.size_bytes,
        "min_supported_version": options.min_supported_version,
        "package_type": (
            "zip"
            if primary_artifact.path.suffix.casefold() == ".zip"
            else "installer"
            if primary_artifact.kind == "installer"
            else "download"
        ),
    }


def write_windows_version_file(path: Path, version: str) -> Path:
    release = tuple(int(part) for part in version.split("-", 1)[0].split("."))
    numeric = tuple((*release, 0, 0, 0, 0)[:4])
    dotted = ".".join(str(part) for part in numeric)
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={numeric}, prodvers={numeric}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('041504B0', [
      StringStruct('CompanyName', 'eplecy.pl'),
      StringStruct('FileDescription', 'Przerywnik od eplecy.pl'),
      StringStruct('FileVersion', '{dotted}'),
      StringStruct('InternalName', 'Przerywnik'),
      StringStruct('LegalCopyright', 'Copyright eplecy.pl. Licensed under GNU GPLv3.'),
      StringStruct('OriginalFilename', 'Przerywnik.exe'),
      StringStruct('ProductName', 'Przerywnik'),
      StringStruct('ProductVersion', '{version}')
    ])]),
    VarFileInfo([VarStruct('Translation', [1045, 1200])])
  ]
)\n"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8") as handle:
        handle.write(content)
    return path


def write_release_profile(source: Path, destination: Path, version: str) -> Path:
    with open(source, "r", encoding="utf-8") as handle:
        payload = yaml.safe_load(handle)
    if not isinstance(payload, dict):
        raise ValueError(f"Profil wydania ma niepoprawny format: {source}")
    payload["app_version"] = version
    destination.parent.mkdir(parents=True, exist_ok=False)
    with open(destination, "x", encoding="utf-8") as handle:
        yaml.safe_dump(payload, handle, sort_keys=False, allow_unicode=True)
    return destination


def find_iscc(explicit_path: Path | None = None) -> Path:
    candidates: list[Path] = []
    if explicit_path is not None:
        candidates.append(explicit_path)
    located = shutil.which("ISCC.exe") or shutil.which("ISCC")
    if located:
        candidates.append(Path(located))
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs" / "Inno Setup 7" / "ISCC.exe")
    candidates.extend(
        [
            Path("C:/Program Files/Inno Setup 7/ISCC.exe"),
            Path("C:/Program Files (x86)/Inno Setup 7/ISCC.exe"),
        ]
    )
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved.is_file():
            return resolved
    raise FileNotFoundError("Nie znaleziono ISCC.exe z Inno Setup 7. Podaj --iscc-path.")


def validate_windows_x64_build_environment() -> dict[str, object]:
    runtime = {
        "python_implementation": platform.python_implementation(),
        "python_version": platform.python_version(),
        "python_bits": struct.calcsize("P") * 8,
        "platform": sys.platform,
        "machine": platform.machine(),
        "openssl_version": ssl.OPENSSL_VERSION,
    }
    machine = str(runtime["machine"]).casefold()
    if runtime["platform"] != "win32" or machine not in {"amd64", "x86_64"}:
        raise RuntimeError(
            "Build EXE windows-x64 wymaga interpretera uruchomionego na Windows x64; "
            f"wykryto {runtime['platform']} / {runtime['machine']}."
        )
    if runtime["python_bits"] != 64:
        raise RuntimeError(
            "Build EXE windows-x64 wymaga 64-bitowego interpretera Python; "
            f"wykryto {runtime['python_bits']} bity."
        )
    if runtime["python_implementation"] != "CPython" or runtime["python_version"] != EXPECTED_PYTHON_VERSION:
        raise RuntimeError(
            f"Build EXE wymaga sprawdzonego CPython {EXPECTED_PYTHON_VERSION} x64; "
            f"wykryto {runtime['python_implementation']} {runtime['python_version']}. "
            "Przy zmianie runtime zaktualizuj pin dopiero po regresji i odbiorze paczki."
        )
    return runtime


def validate_pyinstaller_version() -> str:
    installed = importlib.metadata.version("pyinstaller")
    if installed != EXPECTED_PYINSTALLER_VERSION:
        raise RuntimeError(
            f"Build wymaga PyInstaller {EXPECTED_PYINSTALLER_VERSION}, zainstalowano {installed}."
        )
    return installed


def validate_inno_setup_7(compiler: Path) -> str:
    try:
        result = subprocess.run(
            [str(compiler), "/?"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Nie można odczytać wersji Inno Setup z {compiler}: {exc}") from exc
    output = f"{result.stdout}\n{result.stderr}"
    # ISCC 7 uses exit code 1 for /? as well as printing its help banner.
    # A normal compilation still requires exit code 0 in run_inno_installer.
    if result.returncode not in (0, 1) or "Inno Setup 7 Command-Line Compiler" not in output:
        raise RuntimeError(
            "Build instalatora wymaga Inno Setup 7; odpowiedź ISCC /? nie potwierdziła "
            "'Inno Setup 7 Command-Line Compiler'."
        )
    return "Inno Setup 7"


def preflight_build_environment(
    *,
    build_exe: bool,
    build_installer: bool,
    iscc_path: Path | None = None,
) -> BuildPreflight:
    runtime = validate_windows_x64_build_environment() if build_exe else None
    pyinstaller_version = validate_pyinstaller_version() if build_exe else None
    compiler = find_iscc(iscc_path) if build_installer else None
    inno_setup_version = validate_inno_setup_7(compiler) if compiler is not None else None
    return BuildPreflight(runtime, pyinstaller_version, compiler, inno_setup_version)


def record_build_environment(sbom_path: Path, preflight: BuildPreflight) -> None:
    if preflight.runtime is None or preflight.pyinstaller_version is None:
        return
    payload = json.loads(sbom_path.read_text(encoding="utf-8"))
    properties = [
        {"name": "build:runtime_layout", "value": "onedir"},
        {"name": "build:python:implementation", "value": str(preflight.runtime["python_implementation"])},
        {"name": "build:python:version", "value": str(preflight.runtime["python_version"])},
        {"name": "build:python:bits", "value": str(preflight.runtime["python_bits"])},
        {"name": "build:host:platform", "value": str(preflight.runtime["platform"])},
        {"name": "build:host:machine", "value": str(preflight.runtime["machine"])},
        {"name": "build:pyinstaller:version", "value": preflight.pyinstaller_version},
    ]
    if preflight.inno_setup_version is not None:
        properties.append({"name": "build:inno-setup:version", "value": preflight.inno_setup_version})
    if "openssl_version" in preflight.runtime:
        properties.append({"name": "build:openssl:version", "value": str(preflight.runtime["openssl_version"])})
    payload["metadata"]["properties"] = properties
    sbom_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_inno_installer(
    output_dir: Path,
    app_root: Path,
    version: str,
    exe_path: Path,
    project_url: str,
    compiler: Path,
    authenticode: AuthenticodeOptions | None = None,
    approved_publishers: tuple[str, ...] = (),
    bundle_files_include: Path | None = None,
    maintenance_files_include: Path | None = None,
) -> ReleaseArtifact:
    if not is_allowed_url(project_url, ["eplecy.pl"], allow_empty=False):
        raise ValueError("Adres projektu instalatora musi używać HTTPS w domenie eplecy.pl.")
    script = app_root / "installer" / "Przerywnik.iss"
    if not script.is_file():
        raise FileNotFoundError(f"Brak skryptu instalatora: {script}")
    installer_path = output_dir / f"Przerywnik-Setup-{version}.exe"
    if installer_path.exists():
        raise FileExistsError(f"Artefakt release już istnieje: {installer_path}")

    release = tuple(int(part) for part in version.split("-", 1)[0].split("."))
    numeric = tuple((*release, 0, 0, 0, 0)[:4])
    numeric_version = ".".join(str(part) for part in numeric)
    work_root = output_dir / ".build-work" / uuid.uuid4().hex
    work_root.mkdir(parents=True, exist_ok=False)
    installer_work_dir = work_root / "dist"
    installer_work_dir.mkdir(parents=True, exist_ok=False)
    _png_path, icon_path = export_app_icons(work_root)
    command = [
        str(compiler),
        "/Qp",
        f"/DMyAppVersion={version}",
        f"/DMyNumericVersion={numeric_version}",
        f"/DSourceExe={exe_path.resolve()}",
        f"/DOutputDir={installer_work_dir.resolve()}",
        f"/DSetupIcon={icon_path.resolve()}",
        f"/DProjectUrl={project_url}",
    ]
    if bundle_files_include is not None:
        command.append(f"/DBundleFilesInclude={bundle_files_include.resolve()}")
    if maintenance_files_include is not None:
        command.append(f"/DMaintenanceFilesInclude={maintenance_files_include.resolve()}")
    command.append(str(script))
    if authenticode is not None:
        command.insert(-1, "/DAuthenticodeSignTool=BreakKeeperAuthenticode")
        command.insert(-1, inno_sign_tool_argument(authenticode))
    result = subprocess.run(command, cwd=str(app_root), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            "Inno Setup nie zbudował instalatora.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )
    staged_installer = installer_work_dir / installer_path.name
    if not staged_installer.is_file():
        raise FileNotFoundError(f"Inno Setup nie wygenerował pliku {staged_installer}")
    if authenticode is not None:
        verify_authenticode(authenticode, staged_installer)
        from breakkeeper.windows_trust import verify_installer

        verify_installer(staged_installer, approved_publishers, expected_version=version, expected_product_name="Przerywnik")
    copy_exclusive(staged_installer, installer_path)
    if authenticode is not None:
        verify_authenticode(authenticode, installer_path)
        from breakkeeper.windows_trust import verify_installer

        verify_installer(installer_path, approved_publishers, expected_version=version, expected_product_name="Przerywnik")
    return ReleaseArtifact("installer", installer_path, sha256_file(installer_path), installer_path.stat().st_size)


def copy_exclusive(source: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with open(source, "rb") as input_handle, open(destination, "xb") as output_handle:
        shutil.copyfileobj(input_handle, output_handle, length=1024 * 1024)
    shutil.copystat(source, destination)
    return destination


def stage_release_entries(
    entries: list[tuple[Path, Path]], bundle_root: Path, version: str
) -> tuple[list[tuple[Path, Path]], dict[str, object]]:
    inventory_payload([(source, relative) for source, relative in entries], version)
    bundle_root.mkdir(parents=True, exist_ok=False)
    staged: list[tuple[Path, Path]] = []
    for source, relative in entries:
        destination = bundle_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy_exclusive(source, destination)
        staged.append((destination, relative))
    inventory_path = bundle_root / "inventory.json"
    inventory = write_inventory(inventory_path, [(source, relative) for source, relative in staged], version)
    staged.append((inventory_path, Path("inventory.json")))
    return staged, inventory


def normalized_approved_publishers(values: tuple[str, ...]) -> tuple[str, ...]:
    if not isinstance(values, tuple):
        raise TypeError("approved_publishers musi być tuple[str, ...].")
    cleaned: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            raise ValueError("Nazwa zatwierdzonego wydawcy musi być tekstem.")
        publisher = value.strip()
        if not publisher or len(publisher) > 256 or any(ord(char) < 32 or ord(char) == 127 for char in publisher):
            raise ValueError("Nazwa zatwierdzonego wydawcy jest pusta lub niepoprawna.")
        folded = publisher.casefold()
        if folded in seen:
            raise ValueError("Lista zatwierdzonych wydawców zawiera duplikat.")
        seen.add(folded)
        cleaned.append(publisher)
    return tuple(cleaned)


def run_pyinstaller(
    output_dir: Path,
    app_root: Path,
    version: str,
    profile_path: Path,
    authenticode: AuthenticodeOptions | None = None,
    approved_publishers: tuple[str, ...] = (),
) -> ReleaseArtifact:
    validate_pyinstaller_version()

    work_root = output_dir / ".build-work" / uuid.uuid4().hex
    resource_root = work_root / "resources"
    dist_root = work_root / "dist"
    build_root = work_root / "build"
    spec_root = work_root / "spec"
    resource_root.mkdir(parents=True, exist_ok=False)
    dist_root.mkdir(parents=True, exist_ok=False)
    build_root.mkdir(parents=True, exist_ok=False)
    spec_root.mkdir(parents=True, exist_ok=False)
    build_profile = resource_root / "brand_profile.yaml"
    shutil.copy2(profile_path, build_profile)
    runtime_policy = resource_root / "runtime_policy.json"
    with open(runtime_policy, "x", encoding="utf-8") as handle:
        json.dump({"schema": 1, "environment": "production"}, handle)
    release_trust = resource_root / "release_trust.json"
    with release_trust.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump({"schema": 1, "publishers": list(approved_publishers)}, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    build_version = resource_root / "build_version.json"
    with build_version.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump({"schema": 1, "version": version}, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    _png_path, icon_path = export_app_icons(resource_root)
    version_file = write_windows_version_file(resource_root / "version_info.txt", version)

    add_data_configs = [
        (build_profile, "."),
        (runtime_policy, "."),
        (release_trust, "."),
        (build_version, "."),
        (app_root / "release_keys.json", "."),
        (app_root / "config.yaml", "."),
        (app_root / "cytaty.json", "."),
        (app_root / "assets", "assets"),
        (app_root / "content", "content"),
    ]
    add_data_args: list[str] = []
    for source, destination in add_data_configs:
        if not source.exists():
            raise FileNotFoundError(f"Brak pliku lub katalogu dla --add-data: {source}")
        add_data_args.append(f"--add-data={source}{os.pathsep}{destination}")

    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onedir",
        "--contents-directory=_internal",
        "--windowed",
        "--noupx",
        "--name=Przerywnik",
        f"--distpath={dist_root}",
        f"--workpath={build_root}",
        f"--specpath={spec_root}",
        f"--icon={icon_path}",
        f"--version-file={version_file}",
        "--collect-all=customtkinter",
        "--exclude-module=pip_system_certs",
        "--exclude-module=requests",
        "--exclude-module=urllib3",
        "--exclude-module=certifi",
        *add_data_args,
        str(app_root / "przerywnik.pyw"),
    ]
    result = subprocess.run(command, cwd=str(app_root), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            "PyInstaller nie zbudował aplikacji. Szczegóły są w wyjściu procesu build.\n"
            f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
        )

    built_root = dist_root / "Przerywnik"
    built_exe = built_root / "Przerywnik.exe"
    if not built_exe.exists():
        raise FileNotFoundError(f"PyInstaller nie wygenerował pliku {built_exe}")
    if authenticode is not None:
        sign_authenticode(authenticode, built_exe)
        verify_authenticode(authenticode, built_exe)
    release_root = output_dir / f"Przerywnik-{version}"
    runtime_entries = compiled_runtime_sources(built_exe)
    release_root.mkdir(parents=True, exist_ok=False)
    for source, relative in runtime_entries:
        copy_exclusive(source, release_root / relative)
    release_exe = release_root / "Przerywnik.exe"
    if authenticode is not None:
        verify_authenticode(authenticode, release_exe)
    return ReleaseArtifact("onedir-exe", release_exe, sha256_file(release_exe), release_exe.stat().st_size)


def third_party_license_sources(distributions) -> list[tuple[Path, Path]]:  # noqa: ANN001
    entries: list[tuple[Path, Path]] = []
    for distribution in distributions:
        distribution_name = normalized_name(distribution.metadata.get("Name", "unknown"))
        for index, source in enumerate(license_files(distribution), start=1):
            filename = source.name if index == 1 else f"{index}-{source.name}"
            entries.append((source, Path("third_party_licenses") / distribution_name / filename))
    return sorted(entries, key=lambda item: item[1].as_posix().casefold())


def compiled_runtime_sources(exe_path: Path) -> list[tuple[Path, Path]]:
    """Read the exact compiler output; runtime layout is selected by caller kind."""
    root = exe_path.parent
    if exe_path.name != "Przerywnik.exe" or not (root / "_internal").is_dir():
        raise ValueError("Build onedir wymaga Przerywnik.exe i pełnego _internal.")
    entries = []
    pending = [root]
    count = 0
    while pending:
        directory = pending.pop()
        for child in directory.iterdir():
            count += 1
            if count > 8192:
                raise ValueError("Runtime przekracza limit wpisów.")
            if child.is_symlink() or getattr(child.lstat(), "st_file_attributes", 0) & 0x400:
                raise ValueError("Runtime nie może zawierać reparse points.")
            relative = child.relative_to(root)
            if child.is_dir():
                if relative.parts[0] != "_internal":
                    raise ValueError("Nieznany katalog wyniku PyInstaller.")
                pending.append(child)
            elif child.is_file() and (relative.as_posix() == "Przerywnik.exe" or relative.parts[0] == "_internal"):
                entries.append((_validate_regular_source(child), relative))
            else:
                raise ValueError("Nieznany plik wyniku PyInstaller.")
    inventory_payload(entries, "runtime")
    return sorted(entries, key=lambda item: item[1].as_posix().casefold())


def compiled_release_sources(
    exe_path: Path,
    sbom_path: Path,
    license_entries: list[tuple[Path, Path]],
    app_root: Path = APP_ROOT,
    runtime_layout: str = "onefile",
) -> list[tuple[Path, Path]]:
    entries: list[tuple[Path, Path]] = []
    if runtime_layout == "onedir":
        entries.extend(compiled_runtime_sources(exe_path))
    elif runtime_layout == "onefile":
        entries.append((exe_path, Path("Przerywnik.exe")))
    else:
        raise ValueError("Nieobsługiwany runtime_layout.")
    docs_to_include = [
        "LICENSE.txt",
        "TERMS.txt",
        "THIRD_PARTY_NOTICES.md",
        "docs/INSTRUKCJA-UZYTKOWNIKA.md",
        "docs/ZMIANY-UZYTKOWNIKA.md",
    ]
    for rel_path in docs_to_include:
        full_path = app_root / rel_path
        if not full_path.is_file():
            raise FileNotFoundError(f"Brak wymaganego dokumentu publicznego release: {rel_path}")
        entries.append((full_path, Path(rel_path)))
    entries.append((sbom_path, Path("sbom.cdx.json")))
    entries.extend(license_entries)
    return sorted(entries, key=lambda item: item[1].as_posix().casefold())


def _validated_release_signers(options: ReleaseOptions, app_root: Path) -> tuple[Path, ...]:
    """Validate all private inputs and the source trust pin before any build write."""
    if not options.release_signing_keys:
        return ()
    from breakkeeper.release_signatures import load_release_keys, public_key_id, proof_filename
    from scripts.release_signing import load_signer
    if not options.build_exe or not options.build_installer:
        raise ValueError("Podpis wydania wymaga pełnego builda EXE i Setup.")
    if options.download_base != DEFAULT_DOWNLOAD_BASE:
        raise ValueError("Podpis wydania wymaga kanonicznego produkcyjnego download_base.")
    proof_filename(options.version)  # Reject noncanonical versions before output.
    paths = tuple(Path(path) for path in options.release_signing_keys)
    if not 1 <= len(paths) <= 4:
        raise ValueError("Podpis wydania wymaga od 1 do 4 kluczy.")
    _validate_regular_source(app_root / "release_keys.json")
    trusted = load_release_keys(app_root)
    pinned = False
    seen = set()
    for path in paths:
        key_id, signer = load_signer(path)
        raw = signer.public_key().public_bytes_raw()
        if key_id != public_key_id(raw) or key_id in seen:
            raise ValueError("Nieprawidłowy albo powtórzony signer wydania.")
        seen.add(key_id)
        pinned |= trusted.get(key_id) == raw
    if not pinned:
        raise ValueError("Żaden signer nie odpowiada publicznemu kluczowi source release_keys.json.")
    return paths


def _write_release_signature(options, output_dir, setup, portable, update, image, inventory_path, key_paths):
    from breakkeeper.release_signatures import load_release_keys, proof_filename, verify_release_proof
    from scripts.release_signing import sign_payload
    payload = {
        "schema": 1, "context": "eplecy.przerywnik.release.v1", "product": "Przerywnik",
        "version": options.version, "channel": options.channel, "platform": options.platform,
        "release_pack_id": normalized_release_pack_id(options), "download_base": DEFAULT_DOWNLOAD_BASE,
        "artifacts": {name: {"filename": artifact.path.name, "size_bytes": artifact.path.stat().st_size,
                              "sha256": sha256_file(artifact.path)}
                      for name, artifact in (("setup", setup), ("portable", portable), ("update", update))},
        "runtime": {"filename": "Przerywnik.exe", "sha256": sha256_file(image.path),
                    "inventory_sha256": sha256_file(inventory_path)},
    }
    raw = sign_payload(payload, key_paths)
    # Verify against the same public resource included in the built inventory.
    resource = image.path.parent / "_internal"
    verify_release_proof(raw, trusted_keys=load_release_keys(resource), expected_version=options.version)
    path = output_dir / proof_filename(options.version)
    with path.open("xb") as handle:
        handle.write(raw)
    return ReleaseArtifact("release-signature", path, sha256_file(path), path.stat().st_size)


def build_release(options: ReleaseOptions, app_root: Path = APP_ROOT) -> ReleaseResult:
    validate_release_notes(options.release_notes)
    if not valid_version(options.version):
        raise ValueError("Wersja release musi być poprawną wersją SemVer, np. 1.0.0 albo 1.0.0-beta.1.")
    if options.channel not in {"stable", "beta"}:
        raise ValueError("Kanał release musi mieć wartość stable albo beta.")
    if options.platform != DEFAULT_PLATFORM:
        raise ValueError("Publiczny profil Przerywnika obsługuje obecnie wyłącznie platformę windows-x64.")
    normalized_release_pack_id(options)
    if (options.channel == "beta") != version_is_prerelease(options.version):
        raise ValueError("Kanał beta wymaga wersji prerelease, a kanał stable wersji bez sufiksu prerelease.")
    if not valid_version(options.min_supported_version):
        raise ValueError("Minimalna wspierana wersja musi być poprawną wersją SemVer.")
    if is_newer_version(options.min_supported_version, options.version):
        raise ValueError("Minimalna wspierana wersja nie może być nowsza od wydawanej wersji.")
    if not is_allowed_url(options.download_base.rstrip("/") + "/artifact", ["eplecy.pl"], allow_empty=False):
        raise ValueError("Publiczny katalog pobierania musi używać HTTPS w domenie eplecy.pl.")
    if options.build_installer and not options.build_exe:
        raise ValueError("Instalator wymaga równoczesnego build_exe=True.")
    if options.authenticode is not None and not options.build_exe:
        raise ValueError("Podpis Authenticode wymaga równoczesnego build_exe=True.")
    approved_publishers = normalized_approved_publishers(options.approved_publishers)
    if options.authenticode is not None and not approved_publishers:
        raise ValueError("Podpisany build wymaga --approved-publisher z dokładną nazwą prawdziwego certyfikatu.")
    if options.authenticode is None and approved_publishers:
        raise ValueError("--approved-publisher wymaga podpisanego builda Authenticode.")
    if options.allow_unsigned_stable:
        raise ValueError("--allow-unsigned-stable zostało wycofane; wymagany podpis wydania Ed25519 albo Authenticode.")
    signing_keys = _validated_release_signers(options, app_root)
    if options.channel == "stable" and options.build_exe and options.authenticode is None and not signing_keys:
        raise ValueError("Stabilny publiczny build EXE wymaga podpisu wydania Ed25519 albo Authenticode.")
    authenticode = normalized_options(options.authenticode) if options.authenticode is not None else None
    preflight = preflight_build_environment(
        build_exe=options.build_exe,
        build_installer=options.build_installer,
        iscc_path=options.iscc_path,
    )
    profile_path = resolve_release_profile(options.profile, app_root)
    source_entries = release_sources(app_root)
    compiled_docs = []
    trust_pack = app_root / "docs/RELEASE TRUST PACK.md"
    if trust_pack.exists():
        compiled_docs.append((trust_pack, Path("docs/RELEASE TRUST PACK.md")))
    validate_source_entries([*source_entries, *compiled_docs], app_root)
    output_dir = options.output_dir.resolve()
    requested_outputs = [
        output_dir / f"sbom-{options.version}.cdx.json",
        output_dir / f"Przerywnik-update-{options.version}.zip",
        output_dir / f"Przerywnik-portable-{options.version}.zip",
        output_dir / f"update-{options.version}.json",
        output_dir / f"checksums-{options.version}.txt",
        output_dir / f"Przerywnik-{options.version}.exe",
        output_dir / f"Przerywnik-{options.version}",
        output_dir / f"Przerywnik-Setup-{options.version}.exe",
    ]
    if signing_keys:
        from breakkeeper.release_signatures import proof_filename
        requested_outputs.append(output_dir / proof_filename(options.version))
    collisions = [path.name for path in requested_outputs if path.exists()]
    if collisions:
        raise FileExistsError(
            "Artefakty tej wersji już istnieją; build nie nadpisze ani nie uzupełni częściowo: "
            + ", ".join(collisions)
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    release_profile_path = write_release_profile(
        profile_path,
        output_dir / ".build-work" / uuid.uuid4().hex / "brand_profile.yaml",
        options.version,
    )

    pins = read_runtime_pins(app_root / "requirements.txt")
    validate_hashed_lock(app_root / "requirements-lock.txt", pins)
    distributions = validate_installed_pins(pins)
    license_entries = third_party_license_sources(distributions)

    safe_version = options.version
    sbom_path = output_dir / f"sbom-{safe_version}.cdx.json"
    if sbom_path.exists():
        raise FileExistsError(f"Artefakt release już istnieje: {sbom_path}")
    write_sbom(sbom_path, distributions)

    exe_artifact = None
    installer_artifact = None
    if options.build_exe:
        exe_artifact = run_pyinstaller(
            output_dir, app_root, options.version, release_profile_path, authenticode, approved_publishers
        )
        record_build_environment(sbom_path, preflight)
        entries = compiled_release_sources(exe_artifact.path, sbom_path, license_entries, app_root,
                                           "onedir" if exe_artifact.kind == "onedir-exe" else "onefile")
    else:
        entries = release_sources(app_root, release_profile_path)
        entries.append((sbom_path, Path("sbom.cdx.json")))
        entries.extend(license_entries)

    bundle_root = output_dir / ".build-work" / uuid.uuid4().hex / "bundle"
    bundle_entries, inventory = stage_release_entries(entries, bundle_root, options.version)
    include_path = bundle_root / "bundle-files.iss"
    write_inno_include(include_path, inventory, bundle_root)
    maintenance_include = None
    if exe_artifact is not None and exe_artifact.kind == "onedir-exe":
        maintenance_include = bundle_root.parent / "maintenance-runtime.iss"
        write_maintenance_inno_include(maintenance_include, inventory, bundle_root)
        # Retain a complete runnable distribution, including the same inventory.
        for source, relative in bundle_entries:
            target = exe_artifact.path.parent / relative
            if target.exists():
                if sha256_file(target) != sha256_file(source):
                    raise ValueError("Raw runtime nie odpowiada staged bundle.")
            else:
                copy_exclusive(source, target)
    if options.build_installer:
        installer_artifact = run_inno_installer(
            output_dir,
            app_root,
            options.version,
            bundle_root / "Przerywnik.exe",
            options.project_url,
            preflight.installer_compiler,
            authenticode,
            approved_publishers,
            include_path,
            **({"maintenance_files_include": maintenance_include} if maintenance_include is not None else {}),
        )
    update_zip = write_zip(output_dir / f"Przerywnik-update-{safe_version}.zip", bundle_entries)
    portable_flag = bundle_root / "portable.flag"
    with open(portable_flag, "x", encoding="utf-8") as handle:
        handle.write("Przerywnik portable\n")
    portable_entries = [*bundle_entries, (portable_flag, Path("portable.flag"))]
    if installer_artifact is not None and (authenticode is not None or signing_keys):
        recovery_path = bundle_root / "recovery.json"
        write_recovery(
            recovery_path,
            version=options.version,
            release_pack_id=normalized_release_pack_id(options),
            download_url=f"{options.download_base.rstrip('/')}/{installer_artifact.path.name}",
            size_bytes=installer_artifact.size_bytes,
            sha256=installer_artifact.sha256,
            platform=options.platform,
            channel=options.channel,
        )
        portable_entries.append((recovery_path, Path("recovery.json")))
    portable_zip = write_zip(
        output_dir / f"Przerywnik-portable-{safe_version}.zip",
        portable_entries,
        prefix="Przerywnik",
    )

    primary_artifact = installer_artifact or (portable_zip if exe_artifact is not None and exe_artifact.kind == "onedir-exe" else exe_artifact) or update_zip
    manifest = build_manifest(options, primary_artifact)
    if exe_artifact is not None:
        manifest["portable"] = {
            "release_pack_id": manifest["release_pack_id"],
            "version": options.version,
            "platform": options.platform,
            "channel": options.channel,
            "download_url": f"{options.download_base.rstrip('/')}/{portable_zip.path.name}",
            "sha256": portable_zip.sha256,
            "size_bytes": portable_zip.size_bytes,
            "inventory_sha256": sha256_file(bundle_root / "inventory.json"),
        }
    manifest_path = output_dir / f"update-{safe_version}.json"
    with open(manifest_path, "x", encoding="utf-8") as handle:
        handle.write(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    release_signature = None
    if signing_keys:
        release_signature = _write_release_signature(
            options, output_dir, installer_artifact, portable_zip, update_zip, exe_artifact,
            bundle_root / "inventory.json", signing_keys,
        )

    checksums_path = output_dir / f"checksums-{safe_version}.txt"
    checksum_lines = [
        f"{update_zip.sha256}  {update_zip.path.name}",
        f"{portable_zip.sha256}  {portable_zip.path.name}",
        f"{sha256_file(manifest_path)}  {manifest_path.name}",
        f"{sha256_file(sbom_path)}  {sbom_path.name}",
    ]
    if exe_artifact:
        if exe_artifact.kind == "onedir-exe":
            checksum_lines.extend(
                f"{sha256_file(exe_artifact.path.parent / relative)}  {(exe_artifact.path.parent / relative).relative_to(output_dir).as_posix()}"
                for _source, relative in bundle_entries
            )
        else:
            checksum_lines.append(f"{exe_artifact.sha256}  {exe_artifact.path.name}")
    if installer_artifact:
        checksum_lines.append(f"{installer_artifact.sha256}  {installer_artifact.path.name}")

    if release_signature is not None:
        checksum_lines.append(f"{release_signature.sha256}  {release_signature.path.name}")

    with open(checksums_path, "x", encoding="utf-8") as handle:
        handle.write("\n".join(checksum_lines) + "\n")

    return ReleaseResult(
        update_zip=update_zip,
        portable_zip=portable_zip,
        manifest_path=manifest_path,
        checksums_path=checksums_path,
        sbom_path=sbom_path,
        one_file_exe=exe_artifact,
        installer=installer_artifact,
        release_signature=release_signature,
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Buduje paczki release Przerywnika.")
    parser.add_argument("--version", default=APP_VERSION, help="Wersja release, np. 1.0.1.")
    parser.add_argument("--profile", default="pl-przerywnik", help="Profil wydania, np. pl-przerywnik.")
    parser.add_argument("--output-dir", default="dist", help="Folder wynikowy. Domyslnie: dist.")
    parser.add_argument("--download-base", default=DEFAULT_DOWNLOAD_BASE, help="Publiczny katalog downloadow.")
    parser.add_argument(
        "--release-pack-id",
        default="",
        help="Opcjonalny niezmienny identyfikator paczki; domyślnie powstaje z kanału, platformy i wersji.",
    )
    parser.add_argument(
        "--platform",
        default=DEFAULT_PLATFORM,
        choices=[DEFAULT_PLATFORM],
        help="Platforma artefaktu zapisywana w publicznym manifeście.",
    )
    parser.add_argument("--channel", default="stable", choices=["stable", "beta"], help="Kanal manifestu aktualizacji.")
    parser.add_argument(
        "--severity",
        default="recommended",
        choices=["optional", "recommended", "critical"],
        help="Waznosc aktualizacji w manifestcie.",
    )
    parser.add_argument("--min-supported-version", default="0.0.0", help="Minimalna wspierana wersja.")
    parser.add_argument("--release-notes", default=DEFAULT_RELEASE_NOTES, help="Nota: zdanie podstawowe i opcjonalnie po pustym wierszu lista zmian (- treść).")
    parser.add_argument("--build-exe", action="store_true", help="Buduje kompletny runtime onedir za pomoca PyInstaller przed zrobieniem paczek.")
    parser.add_argument("--build-installer", action="store_true", help="Buduje instalator per-user przez Inno Setup 7 (wymaga EXE).")
    parser.add_argument(
        "--allow-unsigned-stable",
        action="store_true",
        help="Wycofana flaga; użyj podpisu wydania Ed25519 albo Authenticode.",
    )
    parser.add_argument("--release-signing-key", type=Path, action="append", default=[], help="Prywatny klucz Ed25519 operatora poza repo/runtime; można powtórzyć dla rotacji.")
    parser.add_argument("--project-url", default=DEFAULT_PROJECT_URL, help="Adres strony projektu zapisywany w instalatorze.")
    parser.add_argument("--iscc-path", help="Opcjonalna jawna sciezka do ISCC.exe z Inno Setup 7.")
    parser.add_argument(
        "--sign-thumbprint",
        help="40-znakowy odcisk certyfikatu code signing z magazynu CurrentUser\\My.",
    )
    parser.add_argument(
        "--approved-publisher",
        action="append",
        default=[],
        help="Dokładna nazwa wyświetlana podpisującego certyfikatu; można powtórzyć dla rotacji certyfikatów.",
    )
    parser.add_argument("--signtool-path", help="Opcjonalna jawna sciezka do x64 SignTool.exe z Windows SDK.")
    parser.add_argument(
        "--artifact-signing-dlib",
        help="Opcjonalna ścieżka do x64 Azure.CodeSigning.Dlib.dll; bez niej builder użyje bezpiecznej autodetekcji.",
    )
    parser.add_argument(
        "--artifact-signing-metadata",
        help="Ścieżka do lokalnego metadata JSON Azure Artifact Signing; plik nie może zawierać sekretów.",
    )
    parser.add_argument(
        "--timestamp-url",
        default="",
        help=(
            "Opcjonalny adres HTTPS serwera RFC 3161. Domyślnie Microsoft Artifact Signing używa "
            f"{ARTIFACT_SIGNING_TIMESTAMP_URL}, a lokalny certyfikat {DEFAULT_TIMESTAMP_URL}."
        ),
    )
    return parser.parse_args(argv)


def authenticode_options_from_args(args: argparse.Namespace) -> AuthenticodeOptions | None:
    has_thumbprint = bool(str(args.sign_thumbprint or "").strip())
    has_metadata = bool(str(args.artifact_signing_metadata or "").strip())
    has_dlib = bool(str(args.artifact_signing_dlib or "").strip())
    if has_thumbprint and (has_metadata or has_dlib):
        raise ValueError("Wybierz jeden tryb podpisu: --sign-thumbprint albo Azure Artifact Signing.")
    if has_dlib and not has_metadata:
        raise ValueError("--artifact-signing-dlib wymaga równoczesnego --artifact-signing-metadata.")
    if args.signtool_path and not (has_thumbprint or has_metadata):
        raise ValueError("--signtool-path wymaga konfiguracji lokalnego albo chmurowego podpisu.")
    if args.timestamp_url and not (has_thumbprint or has_metadata):
        raise ValueError("--timestamp-url wymaga konfiguracji lokalnego albo chmurowego podpisu.")
    if has_thumbprint:
        return AuthenticodeOptions(
            thumbprint=args.sign_thumbprint,
            signtool_path=Path(args.signtool_path) if args.signtool_path else None,
            timestamp_url=args.timestamp_url or DEFAULT_TIMESTAMP_URL,
        )
    if has_metadata:
        return AuthenticodeOptions(
            signtool_path=Path(args.signtool_path) if args.signtool_path else None,
            timestamp_url=args.timestamp_url or ARTIFACT_SIGNING_TIMESTAMP_URL,
            artifact_signing_dlib=Path(args.artifact_signing_dlib) if args.artifact_signing_dlib else None,
            artifact_signing_metadata=Path(args.artifact_signing_metadata),
        )
    return None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = APP_ROOT / output_dir
    authenticode = authenticode_options_from_args(args)

    result = build_release(
        ReleaseOptions(
            version=args.version,
            output_dir=output_dir,
            download_base=args.download_base,
            release_pack_id=args.release_pack_id,
            platform=args.platform,
            channel=args.channel,
            severity=args.severity,
            release_notes=args.release_notes,
            min_supported_version=args.min_supported_version,
            build_exe=args.build_exe or args.build_installer,
            build_installer=args.build_installer,
            profile=args.profile,
            project_url=args.project_url,
            iscc_path=Path(args.iscc_path) if args.iscc_path else None,
            authenticode=authenticode,
            approved_publishers=tuple(args.approved_publisher),
            allow_unsigned_stable=args.allow_unsigned_stable,
            release_signing_keys=tuple(args.release_signing_key),
        )
    )

    print(f"Update ZIP: {result.update_zip.path}")
    print(f"Update SHA256: {result.update_zip.sha256}")
    print(f"Portable ZIP: {result.portable_zip.path}")
    print(f"Portable SHA256: {result.portable_zip.sha256}")
    print(f"Manifest: {result.manifest_path}")
    print(f"Checksums: {result.checksums_path}")
    print(f"SBOM: {result.sbom_path}")
    if result.release_signature is not None:
        print(f"Release signature: {result.release_signature.path}")
    if result.one_file_exe:
        print(f"Application entry ({result.one_file_exe.kind}): {result.one_file_exe.path}")
    if result.installer:
        print(f"Installer: {result.installer.path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
