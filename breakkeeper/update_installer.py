from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import zipfile
import threading
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

from .app_paths import INSTALL_DIR, UPDATES_DIR
from .download_cache import DownloadCache, MAX_RECEIPT_BYTES
from .feed_client import USER_AGENT
from .logging_utils import log_error
from .networking import DOWNLOAD_CONTENT_TYPES, is_allowed_url, open_allowed_https, require_content_type
from .update_checker import UpdateInfo, valid_version


MAX_UPDATE_BYTES = 250 * 1024 * 1024
MAX_UPDATE_MEMBERS = 10_000


class UpdateCancelled(RuntimeError):
    pass


@dataclass(frozen=True)
class PreparedUpdate:
    version: str
    package_type: str
    package_path: Path
    staging_dir: Path | None = None
    apply_script: Path | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_filename_from_url(url: str, fallback: str) -> str:
    name = Path(urlparse(url).path).name
    if not name or name in {".", ".."}:
        name = fallback
    allowed = []
    for char in name:
        if char.isalnum() or char in {"-", "_", "."}:
            allowed.append(char)
    clean = "".join(allowed).strip(".")
    return clean or fallback


def path_is_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def safe_extract_zip(zip_path: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    total_size = 0
    extracted: set[str] = set()
    with zipfile.ZipFile(zip_path) as archive:
        if len(archive.infolist()) > MAX_UPDATE_MEMBERS:
            raise ValueError("Paczka aktualizacji zawiera zbyt wiele plików.")
        for member in archive.infolist():
            name = member.filename.replace("\\", "/")
            relative = PurePosixPath(name)
            if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
                raise ValueError("Paczka aktualizacji zawiera niebezpieczną ścieżkę.")
            if any(":" in part or "\x00" in part for part in relative.parts):
                raise ValueError("Paczka aktualizacji zawiera niebezpieczną nazwę pliku.")
            mode = (member.external_attr >> 16) & 0xFFFF
            if stat.S_ISLNK(mode):
                raise ValueError("Paczka aktualizacji nie może zawierać dowiązań.")
            total_size += max(0, int(member.file_size))
            if total_size > MAX_UPDATE_BYTES:
                raise ValueError("Paczka aktualizacji jest zbyt duża.")
            target = destination.joinpath(*relative.parts)
            if not path_is_inside(target, destination):
                raise ValueError("Paczka aktualizacji zawiera niebezpieczną ścieżkę.")
            target_key = str(target.resolve()).casefold()
            if target_key in extracted:
                raise ValueError("Paczka aktualizacji zawiera powtórzoną ścieżkę.")
            extracted.add(target_key)
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, open(target, "xb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)


class UpdateInstaller:
    def __init__(
        self,
        allowed_domains: list[str],
        updates_dir: Path = UPDATES_DIR,
        app_dir: Path = INSTALL_DIR,
    ) -> None:
        self.allowed_domains = allowed_domains
        self.updates_dir = updates_dir
        self.app_dir = app_dir
        self._held_downloads: set[Path] = set()

    def prepare(self, info: UpdateInfo) -> PreparedUpdate:
        package_path = self.download(info)
        return self.prepare_local_package(info, package_path)

    def download(self, info: UpdateInfo, *, cancel: threading.Event | None = None, progress=None) -> Path:
        if not isinstance(info.version, str) or len(info.version) > 128 or not valid_version(info.version):
            raise ValueError("Wersja aktualizacji ma niepoprawny format.")
        if not is_allowed_url(info.download_url, self.allowed_domains, allow_empty=False):
            raise ValueError("Link aktualizacji jest poza dozwoloną domeną.")
        if (
            not isinstance(info.sha256, str) or len(info.sha256) != 64
            or any(ch not in "0123456789abcdef" for ch in info.sha256.casefold())
            or type(info.size_bytes) is not int or not 0 <= info.size_bytes <= MAX_UPDATE_BYTES
        ):
            raise ValueError("Opis pobrania ma niepoprawny hash lub rozmiar.")
        if cancel is not None and cancel.is_set():
            raise UpdateCancelled("Pobieranie anulowane; aplikacja pozostała bez zmian.")
        cache = DownloadCache(self.updates_dir, MAX_UPDATE_BYTES)
        entry, ready = cache.begin(
            info.version, info.sha256.casefold(), info.size_bytes, Path(urlparse(info.download_url).path).suffix.casefold(),
            self._held_downloads,
        )
        if ready:
            self._held_downloads.add(entry.target)
            return entry.target
        written = 0
        try:
            with open_allowed_https(
                info.download_url, self.allowed_domains, timeout=15, user_agent=USER_AGENT,
                exact_host=urlparse(info.download_url).hostname,
            ) as response:
                require_content_type(response, DOWNLOAD_CONTENT_TYPES)
                with cache.open_partial(entry) as handle:
                    while True:
                        if cancel is not None and cancel.is_set():
                            raise UpdateCancelled("Pobieranie anulowane; aplikacja pozostała bez zmian.")
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        written += len(chunk)
                        if written > MAX_UPDATE_BYTES:
                            raise ValueError("Paczka aktualizacji jest zbyt duża.")
                        if info.size_bytes and written > info.size_bytes:
                            raise ValueError("Rozmiar pliku przekracza zatwierdzony opis aktualizacji.")
                        cache.ensure_capacity(len(chunk) + MAX_RECEIPT_BYTES)
                        handle.write(chunk)
                        if progress is not None:
                            progress(written, info.size_bytes)
                    handle.flush()
                    os.fsync(handle.fileno())
            if cancel is not None and cancel.is_set():
                raise UpdateCancelled("Pobieranie anulowane; aplikacja pozostała bez zmian.")
            target = cache.finish(entry)
        except BaseException:
            cache.abort(entry)
            raise
        self._held_downloads.add(target)
        return target

    def prepare_local_package(self, info: UpdateInfo, package_path: Path) -> PreparedUpdate:
        package_path = package_path.resolve()
        if sha256_file(package_path).casefold() != info.sha256.casefold():
            raise ValueError("Checksum aktualizacji się nie zgadza. Pobieranie przerwane.")

        if info.package_type == "zip":
            staging_root = self.updates_dir / "staged"
            staging_root.mkdir(parents=True, exist_ok=True)
            staging_dir = Path(tempfile.mkdtemp(prefix=f"{info.version}-", dir=staging_root))
            safe_extract_zip(package_path, staging_dir)
            return PreparedUpdate(info.version, "zip", package_path, staging_dir)

        return PreparedUpdate(info.version, info.package_type, package_path)

    def open_download_folder(self, prepared: PreparedUpdate) -> None:
        folder = prepared.package_path.parent
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except Exception as exc:
            log_error("Nie udało się otworzyć folderu aktualizacji", exc)
