from __future__ import annotations

import os
from pathlib import Path
import stat
import sys
from dataclasses import dataclass

from .local_data_recovery import atomic_new_file, copy_local_file_new, local_file_exists
from .win_utils import current_package_family_name


def resolve_runtime_dirs(
    *,
    frozen: bool | None = None,
    executable: str | Path | None = None,
    meipass: str | Path | None = None,
    source_dir: str | Path | None = None,
) -> tuple[Path, Path]:
    """Return ``(resource_dir, install_dir)`` for source and frozen builds."""

    source = Path(source_dir or Path(__file__).resolve().parents[1]).resolve()
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if not is_frozen:
        return source, source

    install = Path(executable or sys.executable).resolve().parent
    bundle = meipass if meipass is not None else getattr(sys, "_MEIPASS", None)
    resource = Path(bundle).resolve() if bundle else install
    return resource, install


RESOURCE_DIR, INSTALL_DIR = resolve_runtime_dirs()
# Alias kompatybilnosci dla modulow, ktore potrzebuja katalogu zasobow.
APP_DIR = RESOURCE_DIR

ASSETS_DIR = RESOURCE_DIR / "assets"
CONTENT_DIR = RESOURCE_DIR / "content"
LOCAL_QUOTES_FILE = RESOURCE_DIR / "cytaty.json"
DEFAULT_CONFIG_FILE = RESOURCE_DIR / "config.yaml"
DEFAULT_BRAND_FILE = RESOURCE_DIR / "brand_profile.yaml"


def is_portable_mode(install_dir: Path | None = None) -> bool:
    root = Path(install_dir or INSTALL_DIR)
    return (root / "portable.flag").exists() or (root / "data").exists()


@dataclass(frozen=True)
class ProfilePaths:
    install_dir: Path
    data_dir: Path
    legacy_data_dir: Path
    portable: bool


def resolve_profile_paths(
    install_dir: Path | None = None,
    *,
    local_appdata: Path | str | None = None,
) -> ProfilePaths:
    """Resolve owned paths without creating directories or migrating data."""

    raw_install_root = Path(install_dir or INSTALL_DIR)
    _reject_reparse_path(raw_install_root)
    install_root = raw_install_root.resolve(strict=False)
    family = current_package_family_name()
    if family is None and is_portable_mode(install_root):
        return ProfilePaths(install_root, install_root / "data", install_root / "data", True)
    base_value = local_appdata or os.environ.get("LOCALAPPDATA")
    root = Path(base_value) if base_value else Path.home() / ".local" / "share"
    if family is not None:
        if not family.isascii() or not family.replace(".", "").replace("-", "").replace("_", "").isalnum():
            raise OSError("Windows zwrócił nieprawidłową rodzinę pakietu.")
        root = root / "Packages" / family / "LocalState"
    owner_root = root / "eplecy"
    return ProfilePaths(
        install_root,
        owner_root / "Przerywnik",
        owner_root / "WymuszaczPrzerw",
        False,
    )


def initialize_user_data_dir(
    install_dir: Path | None = None,
    *,
    local_appdata: Path | str | None = None,
) -> Path:
    """Create the resolved profile and explicitly run the legacy migration.

    Call only after the caller owns the per-profile single-instance lock.
    Path discovery and module import use ``resolve_profile_paths`` instead.
    """

    paths = resolve_profile_paths(install_dir, local_appdata=local_appdata)
    path = paths.data_dir
    legacy_path = paths.legacy_data_dir
    if paths.portable:
        _reject_reparse_path(paths.install_dir / "portable.flag")
        _reject_reparse_path(path)
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise OSError(
                f"Nie można otworzyć folderu danych wersji portable: {path}. "
                "Przenieś cały folder aplikacji do miejsca, w którym możesz zapisywać pliki."
            ) from exc
        return path
    _reject_reparse_path(path)
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OSError(
            f"Nie można otworzyć folderu danych Przerywnika: {path}. "
            "Sprawdź dostęp do tego folderu i uruchom aplikację ponownie."
        ) from exc
    _reject_reparse_path(path)
    _reject_reparse_path(legacy_path)

    migration_marker = path / "migration_from_wymuszacz_przerw.json"
    _reject_reparse_path(migration_marker)
    if local_file_exists(legacy_path) and not local_file_exists(migration_marker):
        try:
            _reject_reparse_tree(legacy_path)
            import json
            import time

            # Kopiuj pliki płaskie
            files_to_copy = [
                ("config.yaml", "config.yaml"),
                ("stats.json", "stats.json"),
                ("quote_state.json", "quote_state.json"),
                ("brand_profile.yaml", "brand_profile.yaml"),
                ("wymuszacz-przerw.log", "przerywnik.log"),
            ]
            for src_name, dst_name in files_to_copy:
                src = legacy_path / src_name
                dst = path / dst_name
                _reject_reparse_path(src)
                _reject_reparse_path(dst)
                if local_file_exists(src) and not local_file_exists(dst):
                    copy_local_file_new(src, dst)

            # Kopiuj foldery
            src_share = legacy_path / "share_cards"
            dst_share = path / "share_cards"
            if local_file_exists(src_share):
                _reject_reparse_path(dst_share)
                if local_file_exists(dst_share):
                    _reject_reparse_tree(dst_share)
                def fail_walk(error: OSError) -> None:
                    raise error

                for directory, folders, files in os.walk(src_share, onerror=fail_walk):
                    current = Path(directory)
                    target = dst_share / current.relative_to(src_share)
                    target.mkdir(parents=True, exist_ok=True)
                    for folder in folders:
                        if (current / folder).is_symlink():
                            raise OSError(f"Folder kart zawiera dowiązanie: {current / folder}")
                    for filename in files:
                        destination = target / filename
                        if not local_file_exists(destination):
                            copy_local_file_new(current / filename, destination)

            # Zapisz marker migracji
            marker_data = {
                "migrated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "source": str(legacy_path),
                "destination": str(path),
                "status": "success",
            }
            with atomic_new_file(migration_marker) as f:
                f.write(json.dumps(marker_data, indent=2).encode("utf-8"))

            # Zaloguj do nowego logu
            try:
                with open(path / "przerywnik.log", "a", encoding="utf-8") as lf:
                    lf.write(f"[MIGRATION] Pomyślnie przeniesiono dane z {legacy_path} do {path}\n")
            except OSError:
                pass  # The completed copy does not depend on the diagnostic log.

        except Exception as exc:
            try:
                with open(path / "przerywnik.log", "a", encoding="utf-8") as lf:
                    lf.write(f"[MIGRATION ERROR] Błąd podczas migracji danych: {exc}\n")
            except Exception:
                pass
            raise OSError(
                f"Nie udało się dokończyć kopiowania poprzednich danych z {legacy_path} do {path}. "
                "Oryginały pozostały w poprzednim folderze. Sprawdź dostęp i wolne miejsce "
                "na dysku, a następnie uruchom aplikację ponownie."
            ) from exc

    return path


def _reject_reparse_tree(root: Path) -> None:
    """Reject links in legacy content before copying any part of it."""

    if root.is_symlink():
        raise OSError(f"Poprzedni profil zawiera dowiązanie: {root}")
    if not root.is_dir():
        return
    def fail_walk(error: OSError) -> None:
        raise error

    for directory, folders, files in os.walk(root, followlinks=False, onerror=fail_walk):
        current = Path(directory)
        for name in (*folders, *files):
            item = current / name
            try:
                item_stat = item.lstat()
            except OSError as exc:
                raise OSError(f"Nie można sprawdzić poprzedniego pliku: {item}") from exc
            is_dir = stat.S_ISDIR(item_stat.st_mode)
            is_file = stat.S_ISREG(item_stat.st_mode)
            if (
                stat.S_ISLNK(item_stat.st_mode)
                or getattr(item_stat, "st_file_attributes", 0) & 0x400
                or not (is_dir or is_file)
            ):
                raise OSError(f"Poprzedni profil zawiera dowiązanie lub nieprawidłowy plik: {item}")


def _reject_reparse_path(path: Path) -> None:
    """Reject symlinks/junctions in an exact path's existing components."""

    absolute = Path(os.path.abspath(path))
    chain = list(reversed(absolute.parents)) + [absolute]
    for item in chain:
        try:
            item_stat = item.lstat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise OSError(f"Nie można bezpiecznie sprawdzić ścieżki: {item}") from exc
        if stat.S_ISLNK(item_stat.st_mode) or getattr(item_stat, "st_file_attributes", 0) & 0x400:
            raise OSError(f"Ścieżka zawiera dowiązanie lub junction: {item}")


def user_data_dir(install_dir: Path | None = None) -> Path:
    """Compatibility initializer; startup code calls it only after locking."""

    return initialize_user_data_dir(install_dir)


USER_DATA_DIR = resolve_profile_paths().data_dir
USER_CONFIG_FILE = USER_DATA_DIR / "config.yaml"
USER_STATS_FILE = USER_DATA_DIR / "stats.json"
USER_QUOTE_STATE_FILE = USER_DATA_DIR / "quote_state.json"
USER_BRAND_FILE = USER_DATA_DIR / "brand_profile.yaml"
LOG_FILE = USER_DATA_DIR / "przerywnik.log"
SHARE_DIR = USER_DATA_DIR / "share_cards"
UPDATES_DIR = USER_DATA_DIR / "updates"
LOCK_FILE = USER_DATA_DIR / "app.lock"


class SingleInstanceLock:
    """Prosty lock plikowy dla Windows, z łagodnym fallbackiem poza Windows."""

    def __init__(self, lock_file: Path = LOCK_FILE) -> None:
        self.lock_file = lock_file
        self._handle = None
        self._activation_event = None
        self._activation_error = None
        self._activation_error_reported = False

    def _event_api(self):
        import ctypes
        from ctypes import wintypes

        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        api.CreateEventW.restype = wintypes.HANDLE
        api.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        api.OpenEventW.restype = wintypes.HANDLE
        api.SetEvent.argtypes = [wintypes.HANDLE]
        api.SetEvent.restype = wintypes.BOOL
        api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        api.WaitForSingleObject.restype = wintypes.DWORD
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle.restype = wintypes.BOOL
        return api

    def _event_name(self) -> str:
        import hashlib

        profile = os.path.normcase(str(self.lock_file.resolve())).encode("utf-8")
        return "Local\\Przerywnik.Activate." + hashlib.sha256(profile).hexdigest()

    def request_activation(self, timeout: float = 2.0) -> bool:
        """Signal only this profile's owner; startup races get a bounded wait."""
        if os.name != "nt":
            return False
        import time

        try:
            api = self._event_api()
        except (OSError, AttributeError) as exc:
            self._activation_error = exc
            return False
        deadline = time.monotonic() + timeout
        while True:
            event = api.OpenEventW(0x0002, False, self._event_name())  # EVENT_MODIFY_STATE
            if event:
                try:
                    # The user opened this process from Explorer; permit the
                    # existing GUI to receive foreground focus on that action.
                    import ctypes
                    try:
                        # Byte zero stays locked. Unbuffered reading from byte
                        # one obtains only this exact profile owner's PID.
                        with open(self.lock_file, "rb", buffering=0) as owner:
                            owner.seek(1)
                            pid = int(owner.read(32).strip())
                        if 0 < pid < 0xFFFFFFFF:
                            ctypes.windll.user32.AllowSetForegroundWindow(pid)
                    except (OSError, ValueError):
                        pass
                    return bool(api.SetEvent(event))
                finally:
                    api.CloseHandle(event)
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.025)

    def consume_activation(self) -> bool:
        return bool(self._activation_event is not None and
                    self._event_api().WaitForSingleObject(self._activation_event, 0) == 0)

    def watch_activation(self, app) -> None:
        """Run on Tk's thread; preserve the current modal and timer state."""
        import tkinter as tk

        def report_error(exc):
            if self._activation_error_reported:
                return
            self._activation_error_reported = True
            try:
                from .logging_utils import log_error
                log_error("Nie udało się przywołać istniejącego panelu Przerywnika", exc)
            except Exception:
                pass

        if self._activation_error is not None:
            report_error(self._activation_error)
        def poll():
            if app._closing:
                return
            try:
                if self.consume_activation() and not getattr(app, "_updating", False):
                    modal = app.root.grab_current()
                    wizard = getattr(app, "first_run_wizard", None)
                    if wizard is not None and wizard.winfo_exists():
                        # Onboarding intentionally has no constructed panel.
                        modal = wizard
                    else:
                        app.show_window()
                    if modal is not None and modal.winfo_exists():
                        modal.deiconify()
                        modal.lift()
                        modal.focus_force()
            except (tk.TclError, OSError, AttributeError) as exc:
                report_error(exc)
            try:
                app.root.after(100, poll)
            except tk.TclError:
                pass  # The owned root has already been destroyed.

        poll()

    def acquire(self) -> bool:
        _reject_reparse_path(self.lock_file.parent)
        _reject_reparse_path(self.lock_file)
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        _reject_reparse_path(self.lock_file.parent)
        _reject_reparse_path(self.lock_file)
        self._handle = open(self.lock_file, "a+", encoding="utf-8")
        try:
            self._handle.seek(0, os.SEEK_END)
            if self._handle.tell() == 0:
                self._handle.write("0")
                self._handle.flush()
            self._handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._handle.close()
            self._handle = None
            return False

        self._handle.seek(0)
        self._handle.truncate()
        self._handle.write("0\n" + str(os.getpid()))
        self._handle.flush()
        if os.name == "nt":
            try:
                self._activation_event = self._event_api().CreateEventW(None, False, False, self._event_name()) or None
                if self._activation_event is None:
                    import ctypes
                    self._activation_error = ctypes.WinError(ctypes.get_last_error())
            except (OSError, AttributeError) as exc:
                self._activation_error = exc
        return True

    def release(self) -> None:
        if self._activation_event is not None:
            self._event_api().CloseHandle(self._activation_event)
            self._activation_event = None
        if not self._handle:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        self._handle.close()
        self._handle = None
