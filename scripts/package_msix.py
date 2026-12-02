from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET

from PIL import Image


APP_NAME = "Przerywnik"
APP_EXECUTABLE = "Przerywnik.exe"
MIN_WINDOWS_VERSION = "10.0.17763.0"
MANIFEST_NS = "http://schemas.microsoft.com/appx/manifest/foundation/windows10"
UAP_NS = "http://schemas.microsoft.com/appx/manifest/uap/windows10"
DESKTOP_NS = "http://schemas.microsoft.com/appx/manifest/desktop/windows10"
RESCAP_NS = "http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
VISUAL_ASSETS = {
    "Square150x150Logo": "MSIXAssets/Square150x150Logo.png",
    "Square44x44Logo": "MSIXAssets/Square44x44Logo.png",
    "StoreLogo": "MSIXAssets/StoreLogo.png",
}
LOGO_DIMENSIONS = {
    "Square150x150Logo": (150, 150),
    "Square44x44Logo": (44, 44),
    "StoreLogo": (50, 50),
}
IDENTITY_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{1,48}[A-Za-z0-9])$")
VERSION_RE = re.compile(r"^(\d{1,5})\.(\d{1,5})\.(\d{1,5})\.(\d{1,5})$")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PackagingError(RuntimeError):
    pass


def parse_version(value: str) -> str:
    match = VERSION_RE.fullmatch(value.strip())
    if not match or any(int(part) > 65535 for part in match.groups()):
        raise PackagingError("Wersja paczki musi mieć format MAJOR.MINOR.BUILD.REVISION, np. 1.0.11.0.")
    return ".".join(str(int(part)) for part in match.groups())


def validate_identity_name(value: str) -> str:
    name = value.strip()
    if not IDENTITY_NAME_RE.fullmatch(name):
        raise PackagingError("Identity Name musi mieć 3–50 znaków: litery, cyfry, kropki lub łączniki.")
    return name


def _xml_element(parent: ET.Element, namespace: str, name: str, attributes: dict[str, str] | None = None) -> ET.Element:
    return ET.SubElement(parent, f"{{{namespace}}}{name}", attributes or {})


def create_manifest(
    *, identity_name: str, publisher: str, publisher_display_name: str, version: str,
) -> ET.ElementTree:
    identity_name = validate_identity_name(identity_name)
    publisher = publisher.strip()
    publisher_display_name = publisher_display_name.strip()
    if not publisher or not publisher_display_name:
        raise PackagingError("Publisher i Publisher Display Name muszą być jawnie podane.")
    if any(ord(char) < 32 for char in publisher + publisher_display_name):
        raise PackagingError("Dane Publisher zawierają niedozwolone znaki sterujące.")
    version = parse_version(version)

    ET.register_namespace("", MANIFEST_NS)
    ET.register_namespace("uap", UAP_NS)
    ET.register_namespace("desktop", DESKTOP_NS)
    ET.register_namespace("rescap", RESCAP_NS)
    root = ET.Element(
        f"{{{MANIFEST_NS}}}Package",
        {"IgnorableNamespaces": "uap desktop rescap"},
    )
    ET.SubElement(root, f"{{{MANIFEST_NS}}}Identity", {
        "Name": identity_name,
        "Publisher": publisher,
        "Version": version,
        "ProcessorArchitecture": "x64",
    })

    properties = _xml_element(root, MANIFEST_NS, "Properties")
    _xml_element(properties, MANIFEST_NS, "DisplayName").text = APP_NAME
    _xml_element(properties, MANIFEST_NS, "PublisherDisplayName").text = publisher_display_name
    _xml_element(properties, MANIFEST_NS, "Logo").text = VISUAL_ASSETS["StoreLogo"].replace("/", "\\")

    resources = _xml_element(root, MANIFEST_NS, "Resources")
    _xml_element(resources, MANIFEST_NS, "Resource", {"Language": "pl-PL"})

    dependencies = _xml_element(root, MANIFEST_NS, "Dependencies")
    _xml_element(dependencies, MANIFEST_NS, "TargetDeviceFamily", {
        "Name": "Windows.Desktop",
        "MinVersion": MIN_WINDOWS_VERSION,
        "MaxVersionTested": MIN_WINDOWS_VERSION,
    })

    capabilities = _xml_element(root, MANIFEST_NS, "Capabilities")
    _xml_element(capabilities, RESCAP_NS, "Capability", {"Name": "runFullTrust"})

    applications = _xml_element(root, MANIFEST_NS, "Applications")
    application = _xml_element(applications, MANIFEST_NS, "Application", {
        "Id": "Przerywnik",
        "Executable": APP_EXECUTABLE,
        "EntryPoint": "Windows.FullTrustApplication",
    })
    visual = _xml_element(application, UAP_NS, "VisualElements", {
        "DisplayName": APP_NAME,
        "Description": "Regularne przerwy od komputera.",
        "BackgroundColor": "#169B50",
        "Square150x150Logo": VISUAL_ASSETS["Square150x150Logo"].replace("/", "\\"),
        "Square44x44Logo": VISUAL_ASSETS["Square44x44Logo"].replace("/", "\\"),
    })
    extensions = _xml_element(application, MANIFEST_NS, "Extensions")
    startup = _xml_element(extensions, DESKTOP_NS, "Extension", {
        "Category": "windows.startupTask",
        "Executable": APP_EXECUTABLE,
        "EntryPoint": "Windows.FullTrustApplication",
    })
    _xml_element(startup, DESKTOP_NS, "StartupTask", {
        "TaskId": "PrzerywnikStartup",
        "Enabled": "false",
        "DisplayName": APP_NAME,
    })
    return ET.ElementTree(root)


def find_makeappx(explicit_path: str | None = None) -> Path:
    if explicit_path:
        candidate = Path(explicit_path).expanduser().resolve()
        if not candidate.is_file():
            raise PackagingError(f"Nie znaleziono MakeAppx.exe pod podaną ścieżką: {candidate}")
        return candidate

    from_path = shutil.which("MakeAppx.exe") or shutil.which("makeappx.exe")
    if from_path:
        return Path(from_path).resolve()

    roots: list[Path] = []
    for env_key in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env_key)
        if base:
            roots.append(Path(base) / "Windows Kits" / "10" / "bin")
    candidates: list[Path] = []
    for root in roots:
        if not root.is_dir():
            continue
        for version_dir in root.iterdir():
            candidate = version_dir / "x64" / "MakeAppx.exe"
            if candidate.is_file():
                candidates.append(candidate)
    if candidates:
        return sorted(candidates, key=lambda path: path.parts[-3], reverse=True)[0].resolve()
    raise PackagingError(
        "Nie znaleziono MakeAppx.exe. Zainstaluj Windows 10/11 SDK albo podaj --makeappx <pełna ścieżka>."
    )


def _png_dimensions(path: Path) -> tuple[int, int]:
    with path.open("rb") as handle:
        header = handle.read(24)
    if len(header) < 24 or header[:8] != PNG_SIGNATURE or header[12:16] != b"IHDR":
        raise PackagingError(f"Ikona nie jest poprawnym plikiem PNG: {path}")
    width, height = struct.unpack(">II", header[16:24])
    return width, height


def _write_logo_assets(icon: Path, payload_root: Path) -> None:
    try:
        with Image.open(icon) as source:
            image = source.convert("RGBA")
        if image.width != image.height or image.width < 150:
            raise PackagingError(f"Ikona MSIX musi być kwadratowym PNG o szerokości co najmniej 150 px: {icon}")
        for name, relative_path in VISUAL_ASSETS.items():
            width, height = LOGO_DIMENSIONS[name]
            target = payload_root / Path(relative_path)
            resized = image.resize((width, height), Image.Resampling.LANCZOS)
            resized.save(target, format="PNG")
            if _png_dimensions(target) != (width, height):
                raise PackagingError(f"Pillow zapisał nieoczekiwany rozmiar logo: {target}")
    except PackagingError:
        raise
    except (OSError, ValueError) as exc:
        raise PackagingError(f"Nie udało się przeskalować logo MSIX: {exc}") from exc


def _copy_payload(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise PackagingError(f"Katalog wejściowy onedir nie istnieje: {source}")
    source = source.resolve(strict=True)
    if not (source / APP_EXECUTABLE).is_file():
        raise PackagingError(f"Katalog onedir nie zawiera {APP_EXECUTABLE} w katalogu głównym.")
    # PyInstaller onedir stores bundled resources in _internal; older layouts
    # can keep the same asset directory beside the executable.
    icon_candidates = (
        source / "_internal" / "assets" / "Przerywnik.png",
        source / "assets" / "Przerywnik.png",
    )
    icon = next((candidate for candidate in icon_candidates if candidate.is_file()), icon_candidates[0])
    width, height = _png_dimensions(icon)
    if width != height or width < 150:
        raise PackagingError(f"Ikona MSIX musi być kwadratowym PNG o szerokości co najmniej 150 px: {icon}")
    for item in source.rglob("*"):
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise PackagingError(f"Paczka onedir zawiera dowiązanie lub junction: {item}")
        try:
            item.resolve(strict=True).relative_to(source)
        except ValueError as exc:
            raise PackagingError(f"Plik onedir wskazuje poza katalog źródłowy: {item}") from exc
    shutil.copytree(source, destination)
    assets_dir = destination / "MSIXAssets"
    if assets_dir.exists():
        raise PackagingError("Katalog wejściowy zawiera zarezerwowaną ścieżkę MSIXAssets.")
    assets_dir.mkdir()
    _write_logo_assets(icon, destination)


def package_msix(
    *, source_dir: Path, output_dir: Path, identity_name: str, publisher: str,
    publisher_display_name: str, version: str, makeappx_path: str | None = None,
) -> Path:
    if os.name != "nt":
        raise PackagingError("Budowanie MSIX wymaga Windows i MakeAppx.exe.")
    source = source_dir.resolve(strict=True)
    output = output_dir.resolve(strict=False)
    if source == output or output.is_relative_to(source) or source.is_relative_to(output):
        raise PackagingError("Katalog wyjściowy musi być odrębny od katalogu runtime onedir.")
    if output.exists():
        raise PackagingError(f"Katalog wyjściowy już istnieje; nie zostanie nadpisany: {output}")
    makeappx = find_makeappx(makeappx_path)
    output.mkdir(parents=True)
    payload = output / "payload"
    _copy_payload(source, payload)

    manifest_path = payload / "AppxManifest.xml"
    create_manifest(
        identity_name=identity_name, publisher=publisher,
        publisher_display_name=publisher_display_name, version=version,
    ).write(manifest_path, encoding="utf-8", xml_declaration=True)

    package_path = output / f"Przerywnik-{parse_version(version)}-x64.msix"
    pack = subprocess.run(
        [str(makeappx), "pack", "/d", str(payload), "/p", str(package_path)],
        check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if pack.returncode:
        detail = (pack.stdout + "\n" + pack.stderr).strip()
        raise PackagingError(f"MakeAppx pack nie powiódł się (kod {pack.returncode}).\n{detail}")
    if not package_path.is_file() or package_path.stat().st_size == 0:
        raise PackagingError("MakeAppx zakończył się bez błędu, ale nie utworzył niepustej paczki MSIX.")

    verify_dir = output / "verify-unpacked"
    unpack = subprocess.run(
        [str(makeappx), "unpack", "/p", str(package_path), "/d", str(verify_dir)],
        check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if unpack.returncode:
        detail = (unpack.stdout + "\n" + unpack.stderr).strip()
        raise PackagingError(f"MakeAppx unpack verification nie powiodła się (kod {unpack.returncode}).\n{detail}")
    try:
        verified_manifest = ET.parse(verify_dir / "AppxManifest.xml").getroot()
        identity = verified_manifest.find(f"{{{MANIFEST_NS}}}Identity")
        if identity is None or identity.attrib.get("Name") != identity_name.strip():
            raise PackagingError("Odczytany manifest MSIX nie zawiera oczekiwanego Identity Name.")
        if identity.attrib.get("Version") != parse_version(version):
            raise PackagingError("Odczytany manifest MSIX nie zawiera oczekiwanej wersji.")
    except ET.ParseError as exc:
        raise PackagingError(f"Odczytany manifest MSIX jest niepoprawnym XML: {exc}") from exc
    return package_path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Buduje osobny, niepodpisany kandydat MSIX z istniejącego katalogu runtime onedir."
    )
    parser.add_argument("--source-dir", type=Path, required=True, help="Istniejący katalog PyInstaller onedir z Przerywnik.exe.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Nowy, nieistniejący katalog wyjściowy dla kandydata MSIX.")
    parser.add_argument("--identity-name", required=True, help="Name dokładnie z Partner Center; skrypt nie zgaduje identity.")
    parser.add_argument("--publisher", required=True, help="Publisher dokładnie z Partner Center, zwykle w postaci DN.")
    parser.add_argument("--publisher-display-name", required=True, help="Widoczna nazwa wydawcy z Partner Center.")
    parser.add_argument("--version", required=True, help="Wersja paczki, cztery liczby, np. 1.0.11.0.")
    parser.add_argument("--makeappx", help="Pełna ścieżka do MakeAppx.exe; domyślnie wyszukuje PATH i Windows SDK.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        package = package_msix(
            source_dir=args.source_dir, output_dir=args.output_dir,
            identity_name=args.identity_name, publisher=args.publisher,
            publisher_display_name=args.publisher_display_name, version=args.version,
            makeappx_path=args.makeappx,
        )
    except (OSError, PackagingError, subprocess.SubprocessError) as exc:
        print(f"BŁĄD: {exc}", file=sys.stderr)
        return 2
    print(f"MSIX candidate: {package}")
    print("Pakiet jest niepodpisanym kandydatem; nie wykonano instalacji ani testu runtime.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
