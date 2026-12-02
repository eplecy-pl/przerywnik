from __future__ import annotations

import configparser
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from typing import Callable

from . import APP_VERSION
from .app_paths import (
    ProfilePaths,
    SingleInstanceLock,
    initialize_user_data_dir,
    resolve_profile_paths,
)
from .autorun import AutorunManager, AutorunState
from .local_data_recovery import copy_local_file_new


APPLICATION_ID = "Przerywnik"
RECEIPT_NAME = "maintenance.receipt.json"
JOURNAL_NAME = "maintenance.transaction.json"
RECOVERY_DIR_NAME = "maintenance-recovery"
TELEMETRY_STATE_NAME = "telemetry.json"
OPERATION_ID_RE = re.compile(r"^[a-f0-9]{32}$")
# APP_VERSION is accepted separately; only these exact older schemas may recover.
SETUP_RECOVERY_COMPATIBLE_VERSIONS = frozenset({"1.0.0", "1.0.0-beta.11"})
RESET_VALUES = frozenset({"none", "config", "history", "both"})
AUTOSTART_VALUES = frozenset({"keep", "on", "off"})
TELEMETRY_VALUES = frozenset({"keep", "on", "off"})
CONFIG_FILES = ("config.yaml",)
HISTORY_FILES = ("stats.json", "quote_state.json")
RESET_FILES = {
    "config": CONFIG_FILES,
    "history": HISTORY_FILES,
    "both": CONFIG_FILES + HISTORY_FILES,
    "none": (),
}


class MaintenanceError(RuntimeError):
    """A validation or recovery failure that must stop setup without mutation."""


class InvalidMaintenanceArgs(MaintenanceError):
    pass


class ProbeProfileBusy(MaintenanceError):
    """The installed app still owns its profile lock."""


class ProbeUpdateBusy(MaintenanceError):
    """An updater or another Setup still owns the update lock."""


class ProbePendingUpdate(MaintenanceError):
    """A signed update is waiting for its explicit recovery path."""


class ProbeStateInvalid(MaintenanceError):
    """Profile metadata is not safe for automatic Setup recovery."""


class ProbeConfigInvalid(MaintenanceError):
    """An existing user configuration cannot be decoded safely."""


class ProbeFilesystemFailure(MaintenanceError):
    """The operating system refused a profile/helper read or lock check."""


class ProbeLockBusy(MaintenanceError):
    """Windows or the byte-range lock reports a cooperating live owner."""


def _is_lock_contention(error: OSError) -> bool:
    if os.name == "nt":
        winerror = getattr(error, "winerror", None)
        # msvcrt maps ERROR_LOCK_VIOLATION to EACCES without retaining winerror
        # on some CPython builds. Other explicit Win32 errors remain I/O failures.
        return winerror == 33 or (winerror is None and error.errno == errno.EACCES)
    return error.errno in {errno.EACCES, errno.EAGAIN}


def _classify_win32_lock_open_error(lock_path: Path, error: int) -> None:
    if error in {2, 3}:
        return
    if error in {32, 33}:
        raise ProbeLockBusy(f"Plik blokady jest używany: {lock_path.name}.")
    raise ProbeFilesystemFailure(
        f"Nie można otworzyć pliku blokady {lock_path.name}; Win32 error {error}."
    )


def _open_lock_probe_stream(lock_path: Path):
    """Open an existing lock without confusing exclusive Setup sharing with ACL denial."""
    if os.name != "nt":
        _assert_plain_path(lock_path)
        try:
            info = lock_path.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise MaintenanceError("Plik blokady nie jest zwykłym plikiem.")
        try:
            return open(lock_path, "r+b")
        except OSError as exc:
            raise ProbeFilesystemFailure("Nie można bezpiecznie otworzyć pliku blokady.") from exc

    from ctypes import wintypes

    class FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("attributes", wintypes.DWORD),
            ("creation", FileTime),
            ("access", FileTime),
            ("write", FileTime),
            ("volume", wintypes.DWORD),
            ("size_high", wintypes.DWORD),
            ("size_low", wintypes.DWORD),
            ("links", wintypes.DWORD),
            ("index_high", wintypes.DWORD),
            ("index_low", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create_file.restype = wintypes.HANDLE
    handle = create_file(
        str(lock_path), 0xC0000000, 0x00000007, None, 3, 0x00200080, None
    )
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        _classify_win32_lock_open_error(lock_path, error)
        return None

    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL
    try:
        info = ByHandleFileInformation()
        get_information = kernel32.GetFileInformationByHandle
        get_information.argtypes = [wintypes.HANDLE, ctypes.POINTER(ByHandleFileInformation)]
        get_information.restype = wintypes.BOOL
        if not get_information(handle, ctypes.byref(info)):
            error = ctypes.get_last_error()
            raise ProbeFilesystemFailure(
                f"Nie można sprawdzić pliku blokady {lock_path.name}; Win32 error {error}."
            )
        if info.attributes & 0x00000400:
            raise MaintenanceError(f"Plik blokady jest dowiązaniem lub punktem ponownej analizy: {lock_path.name}.")
        if info.attributes & 0x00000010 or info.attributes & 0x00000040:
            raise MaintenanceError(f"Plik blokady nie jest zwykłym plikiem: {lock_path.name}.")
        import msvcrt

        fd = msvcrt.open_osfhandle(handle, os.O_RDWR | getattr(os, "O_BINARY", 0))
        if fd < 0:
            raise ProbeFilesystemFailure(f"Nie można otworzyć uchwytu blokady {lock_path.name}.")
        handle = None  # Ownership transferred to the CRT file descriptor.
        try:
            return os.fdopen(fd, "r+b", buffering=0)
        except OSError as exc:
            os.close(fd)
            raise ProbeFilesystemFailure(f"Nie można odczytać pliku blokady {lock_path.name}.") from exc
    finally:
        if handle not in (None, ctypes.c_void_p(-1).value):
            close_handle(handle)


def _runtime_install_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def _iter_existing_components(path: Path):
    absolute = Path(os.path.abspath(path))
    yield from reversed(absolute.parents)
    yield absolute


def _assert_plain_path(path: Path, *, allow_missing: bool = True) -> None:
    for item in _iter_existing_components(path):
        try:
            info = item.lstat()
        except FileNotFoundError:
            if allow_missing:
                continue
            raise MaintenanceError(f"Brakuje wymaganej ścieżki: {item}")
        except OSError as exc:
            raise ProbeFilesystemFailure(f"Nie można sprawdzić ścieżki: {item}") from exc
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise MaintenanceError(f"Ścieżka zawiera dowiązanie lub junction: {item}")


def _assert_owned_profile(paths: ProfilePaths) -> None:
    if paths.portable:
        raise MaintenanceError("Tryb maintenance nie działa na profilu portable.")
    _assert_plain_path(paths.data_dir)
    _assert_plain_path(paths.legacy_data_dir)
    if paths.data_dir == paths.legacy_data_dir or paths.data_dir.parent != paths.legacy_data_dir.parent:
        raise MaintenanceError("Nie można potwierdzić własności profilu użytkownika.")
    _assert_plain_path(paths.install_dir)


def _has_regular_file(root: Path, filename: str) -> bool:
    path = root / filename
    _assert_plain_path(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise MaintenanceError(f"Plik profilu nie jest zwykłym plikiem: {path.name}")
    return True


def detect_reset_categories(paths: ProfilePaths) -> int:
    """Read-only probe: bit 0 = config, bit 1 = history/statistics."""

    _assert_owned_profile(paths)
    _assert_update_idle(paths, allow_setup_pending=True)
    _assert_profile_idle(paths)
    journal = paths.data_dir / JOURNAL_NAME
    journal_config_present = False
    journal_history_present = False
    if _has_regular_file(paths.data_dir, JOURNAL_NAME):
        try:
            record = _read_json(journal, max_bytes=32_768)
            # The probe runs from Setup's extracted helper, so its executable
            # directory is neither the previous nor the selected app directory.
            # Completed journals are inert; pending reset journals are only
            # inspected here and can be applied later under Setup's lock.
            if record.get("phase") in {"complete", "rolled_back"}:
                _validate_journal_header(
                    paths, record, verify_target=False, allow_terminal_history=True
                )
            else:
                _validate_journal_header(
                    paths, record, verify_target=False, allow_setup_compatibility=True
                )
        except MaintenanceError as exc:
            if isinstance(exc, ProbeFilesystemFailure):
                raise
            raise ProbeStateInvalid("Dziennik odzyskiwania jest uszkodzony albo nie pasuje do profilu.") from exc
        if record.get("phase") not in {"complete", "rolled_back"}:
            # Probe remains read-only. The post-copy maintenance apply owns the
            # app lock and performs the existing verified journal recovery.
            entries = record.get("files")
            if not isinstance(entries, list) or len(entries) > len(CONFIG_FILES + HISTORY_FILES):
                raise ProbeStateInvalid("Dziennik odzyskiwania ma nieprawidłowy format.")
            recovery_root = paths.data_dir / RECOVERY_DIR_NAME / record["operation_id"]
            seen: set[str] = set()
            for entry in entries:
                if (not isinstance(entry, dict) or entry.get("name") not in CONFIG_FILES + HISTORY_FILES
                        or entry["name"] in seen or type(entry.get("existed")) is not bool):
                    raise ProbeStateInvalid("Dziennik odzyskiwania zawiera nieznany plik.")
                name = entry["name"]
                seen.add(name)
                if entry["existed"]:
                    if entry.get("backup") != f"{name}.bak" or not isinstance(entry.get("sha256"), str):
                        raise ProbeStateInvalid("Dziennik odzyskiwania nie wskazuje bezpiecznej kopii.")
                    backup = recovery_root / entry["backup"]
                    if not _has_regular_file(recovery_root, entry["backup"]):
                        raise ProbeStateInvalid("Brakuje kopii potrzebnej do odzyskania danych.")
                    digest = hashlib.sha256(backup.read_bytes()).hexdigest()
                    if digest != entry["sha256"]:
                        raise ProbeStateInvalid("Kopia odzyskania nie zgadza się z dziennikiem.")
                    journal_config_present |= name in CONFIG_FILES
                    journal_history_present |= name in HISTORY_FILES
    for root in (paths.data_dir, paths.legacy_data_dir):
        if _has_regular_file(root, "config.yaml"):
            try:
                from .config import ConfigManager

                ConfigManager(root / "config.yaml", read_only=True).load()
            except OSError as exc:
                raise ProbeFilesystemFailure("System odmówił odczytu pliku ustawień.") from exc
            except Exception as exc:
                raise ProbeConfigInvalid("Istniejących ustawień nie można bezpiecznie odczytać.") from exc
    config_present = any(
        _has_regular_file(root, name)
        for root in (paths.data_dir, paths.legacy_data_dir)
        for name in CONFIG_FILES
    )
    history_present = any(
        _has_regular_file(root, name)
        for root in (paths.data_dir, paths.legacy_data_dir)
        for name in HISTORY_FILES
    )
    return int(config_present or journal_config_present) | (int(history_present or journal_history_present) << 1)


def _assert_profile_idle(paths: ProfilePaths) -> None:
    """Check an existing app lock without creating or modifying its file."""
    lock_path = paths.data_dir / "app.lock"
    try:
        stream = _open_lock_probe_stream(lock_path)
    except ProbeLockBusy as exc:
        raise ProbeProfileBusy("Profil jest używany przez inną instancję.") from exc
    if stream is None:
        return
    try:
        with stream:
            if os.name == "nt":
                import msvcrt
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    if _is_lock_contention(exc):
                        raise ProbeProfileBusy("Profil jest używany przez inną instancję.") from exc
                    raise ProbeFilesystemFailure("Nie można bezpiecznie sprawdzić blokady profilu.") from exc
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                try:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    if _is_lock_contention(exc):
                        raise ProbeProfileBusy("Profil jest używany przez inną instancję.") from exc
                    raise ProbeFilesystemFailure("Nie można bezpiecznie sprawdzić blokady profilu.") from exc
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
    except MaintenanceError:
        raise
    except OSError as exc:
        raise ProbeFilesystemFailure("Nie można bezpiecznie sprawdzić blokady profilu.") from exc


def _assert_update_idle(paths: ProfilePaths, *, allow_setup_pending: bool = False) -> None:
    """Reject a running or pending updater; never create or clean its state."""
    updates = paths.data_dir / "updates"
    lock_path = updates / "update.lock"
    pending_path = updates / "pending.json"
    _assert_plain_path(updates)
    try:
        stream = _open_lock_probe_stream(lock_path)
    except ProbeLockBusy as exc:
        raise ProbeUpdateBusy("Trwa aktualizacja Przerywnika.") from exc
    if stream is not None:
        try:
            with stream:
                if os.name == "nt":
                    import msvcrt
                    stream.seek(0)
                    try:
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    except OSError as exc:
                        if _is_lock_contention(exc):
                            raise ProbeUpdateBusy("Trwa aktualizacja Przerywnika.") from exc
                        raise ProbeFilesystemFailure("Nie można bezpiecznie sprawdzić blokady aktualizacji.") from exc
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    stream.seek(0)
                    try:
                        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError as exc:
                        if _is_lock_contention(exc):
                            raise ProbeUpdateBusy("Trwa aktualizacja Przerywnika.") from exc
                        raise ProbeFilesystemFailure("Nie można bezpiecznie sprawdzić blokady aktualizacji.") from exc
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        except MaintenanceError:
            raise
        except OSError as exc:
            raise ProbeFilesystemFailure("Nie można bezpiecznie sprawdzić blokady aktualizacji.") from exc
    _assert_plain_path(pending_path)
    if not allow_setup_pending and _has_regular_file(updates, "setup-pending.ini"):
        raise MaintenanceError("Poprzednia instalacja nie została dokończona. Uruchom ponownie pełny instalator Przerywnika i wskaż ten sam folder. Ustawienia i historia pozostają zachowane.")
    if _has_regular_file(updates, "pending.json"):
        try:
            pointer = _read_json(pending_path, max_bytes=1024)
        except MaintenanceError as exc:
            if isinstance(exc, ProbeFilesystemFailure):
                raise
            raise ProbeStateInvalid("Zapis oczekującej aktualizacji jest uszkodzony.") from exc
        nonce = pointer.get("nonce")
        if set(pointer) == {"schema", "nonce"} and pointer.get("schema") == 1 and isinstance(nonce, str) and OPERATION_ID_RE.fullmatch(nonce):
            helper = updates / nonce / "helper" / "Przerywnik.exe"
            _assert_plain_path(helper)
            raise ProbePendingUpdate("Wykryto oczekującą aktualizację. Poczekaj na jej zakończenie albo użyj lokalnej naprawy.")
        raise ProbeStateInvalid("Zapis oczekującej aktualizacji jest uszkodzony. Nie można bezpiecznie kontynuować.")


def assert_no_pending_update(paths: ProfilePaths) -> None:
    """Startup guard called before acquiring the application profile lock."""
    if paths.portable:
        _assert_plain_path(paths.install_dir)
        _assert_plain_path(paths.data_dir)
    else:
        _assert_owned_profile(paths)
    _assert_update_idle(paths)


def _read_json(path: Path, *, max_bytes: int) -> dict:
    try:
        raw = path.read_bytes()
        if len(raw) > max_bytes:
            raise MaintenanceError(f"Zbyt duży plik stanu maintenance: {path.name}")
        value = json.loads(raw.decode("utf-8"))
    except MaintenanceError:
        raise
    except OSError as exc:
        raise ProbeFilesystemFailure(f"Nie można odczytać pliku stanu maintenance: {path.name}.") from exc
    except (UnicodeError, ValueError) as exc:
        raise MaintenanceError(f"Nie można bezpiecznie odczytać {path.name}.") from exc
    if not isinstance(value, dict):
        raise MaintenanceError(f"Nieprawidłowy format pliku {path.name}.")
    return value


def _safe_relative_file(root: Path, value: object, allowed: set[str]) -> Path:
    if not isinstance(value, str) or value not in allowed:
        raise MaintenanceError("Dziennik maintenance zawiera nieznany plik.")
    result = root / value
    _assert_plain_path(result)
    return result


def _validate_journal_header(
    paths: ProfilePaths,
    journal: dict,
    *,
    verify_target: bool = True,
    allow_setup_compatibility: bool = False,
    allow_terminal_history: bool = False,
) -> None:
    operation_id = journal.get("operation_id")
    version = journal.get("version")
    version_matches = version == APP_VERSION or (
        allow_setup_compatibility and version in SETUP_RECOVERY_COMPATIBLE_VERSIONS
    ) or (allow_terminal_history and _is_terminal_journal_version(version))
    recorded_target = journal.get("target")
    target_matches = (not verify_target or recorded_target == str(paths.install_dir))
    if allow_setup_compatibility and version in SETUP_RECOVERY_COMPATIBLE_VERSIONS:
        target_matches = isinstance(recorded_target, str) and Path(recorded_target).is_absolute()
    if allow_terminal_history:
        target_matches = isinstance(recorded_target, str) and Path(recorded_target).is_absolute()
    if (
        type(journal.get("schema")) is not int
        or journal.get("schema") != 1
        or journal.get("application") != APPLICATION_ID
        or not version_matches
        or journal.get("profile") != str(paths.data_dir)
        or not target_matches
        or journal.get("reset") not in RESET_VALUES
        or journal.get("phase") not in {"prepared", "data_applied", "complete", "rolled_back"}
        or not isinstance(operation_id, str)
        or not OPERATION_ID_RE.fullmatch(operation_id)
    ):
        raise MaintenanceError("Nie można potwierdzić tożsamości kopii odzyskania.")


def _is_terminal_journal_version(version: object) -> bool:
    if not isinstance(version, str) or version != version.strip():
        return False
    try:
        from .update_checker import compare_versions, valid_version

        return valid_version(version) and compare_versions(version, APP_VERSION) <= 0
    except (TypeError, ValueError):
        return False


def _atomic_write(path: Path, raw: bytes, *, nonce: str) -> None:
    _assert_plain_path(path)
    temporary = path.with_name(f".{path.name}.{nonce}.tmp")
    _assert_plain_path(temporary)
    if temporary.exists():
        raise MaintenanceError(f"Pozostał niepełny plik tymczasowy: {temporary.name}")
    try:
        with open(temporary, "xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError as exc:
        # Preserve a partial temp file for diagnosis/recovery; never erase it.
        raise MaintenanceError(f"Nie udało się bezpiecznie zapisać {path.name}.") from exc


def _write_json(path: Path, value: dict, *, nonce: str) -> None:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    _atomic_write(path, raw, nonce=nonce)


def _restore_from_journal(
    paths: ProfilePaths,
    journal_path: Path,
    journal: dict,
    *,
    allow_setup_compatibility: bool = False,
) -> None:
    if journal.get("phase") in {"complete", "rolled_back"}:
        _validate_journal_header(
            paths, journal, verify_target=False, allow_terminal_history=True
        )
        return
    _validate_journal_header(
        paths, journal, verify_target=True,
        allow_setup_compatibility=allow_setup_compatibility,
    )
    entries = journal.get("files")
    if not isinstance(entries, list) or len(entries) > len(CONFIG_FILES + HISTORY_FILES):
        raise MaintenanceError("Dziennik odzyskania ma nieprawidłową listę plików.")
    recovery_root = paths.data_dir / RECOVERY_DIR_NAME / journal["operation_id"]
    _assert_plain_path(recovery_root)
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise MaintenanceError("Dziennik odzyskania zawiera nieprawidłowy wpis.")
        active = _safe_relative_file(paths.data_dir, entry.get("name"), set(CONFIG_FILES + HISTORY_FILES))
        existed = entry.get("existed")
        if type(existed) is not bool:
            raise MaintenanceError("Dziennik odzyskania ma nieprawidłowy stan pliku.")
        if existed:
            backup_name = entry.get("backup")
            if backup_name != f"{entry['name']}.bak":
                raise MaintenanceError("Dziennik odzyskania wskazuje nieznaną kopię.")
            backup = _safe_relative_file(recovery_root, backup_name, {f"{name}.bak" for name in CONFIG_FILES + HISTORY_FILES})
            try:
                data = backup.read_bytes()
            except OSError as exc:
                raise MaintenanceError(f"Brakuje kopii pliku {active.name}.") from exc
            digest = hashlib.sha256(data).hexdigest()
            if digest != entry.get("sha256"):
                raise MaintenanceError(f"Kopia pliku {active.name} jest niezgodna.")
            _atomic_write(active, data, nonce=f"recover-{journal['operation_id']}-{index}-{time.time_ns()}")
        elif active.exists():
            # An absent-before file is never created by reset; an unexpected
            # file belongs to another writer and must remain untouched.
            raise MaintenanceError(f"Nieoczekiwany plik profilu po przerwanym resecie: {active.name}")
    journal["phase"] = "rolled_back"
    _write_json(journal_path, journal, nonce=f"recover-{journal['operation_id']}-{time.time_ns()}")


def recover_pending(paths: ProfilePaths, *, allow_setup_compatibility: bool = False) -> None:
    """Recover a prior interrupted reset before application data is loaded."""

    _assert_owned_profile(paths)
    journal_path = paths.data_dir / JOURNAL_NAME
    if not _has_regular_file(paths.data_dir, JOURNAL_NAME):
        return
    journal = _read_json(journal_path, max_bytes=32_768)
    _restore_from_journal(
        paths, journal_path, journal,
        allow_setup_compatibility=allow_setup_compatibility,
    )


def _config_defaults_bytes() -> bytes:
    from .config import validate_config
    import yaml

    config = validate_config({})
    config.setdefault("onboarding", {})["completed"] = False
    return yaml.safe_dump(config, sort_keys=False, allow_unicode=True).encode("utf-8")


def _history_defaults() -> dict[str, bytes]:
    from .quote_repository import TONE_MODES
    from .stats_store import DEFAULT_STATS

    stats = json.dumps(DEFAULT_STATS, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    quote_state = {
        "language": "pl",
        "tone_mode": "balanced",
        "tone_state": {mode: {"next_index": 0, "last_key": ""} for mode in TONE_MODES},
        "next_index": 0,
        "nudge_next_index": 0,
        "last_key": "",
    }
    quotes = json.dumps(quote_state, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return {"stats.json": stats, "quote_state.json": quotes}


def _verified_setup_marker(
    paths: ProfilePaths,
    *,
    operation_id: str,
    reset: str,
    autostart: str,
    telemetry: str,
) -> dict[str, str] | None:
    marker = paths.data_dir / "updates" / "setup-pending.ini"
    if not _has_regular_file(paths.data_dir / "updates", marker.name):
        return None
    parser = configparser.ConfigParser(interpolation=None, strict=True)
    try:
        with marker.open("r", encoding="utf-8") as stream:
            parser.read_file(stream)
        if parser.sections() != ["Install"] or parser.defaults():
            return None
        values = dict(parser.items("Install", raw=True))
    except (OSError, UnicodeError, configparser.Error):
        return None
    expected = {"target", "version", "operationid", "reset", "autostart", "telemetry"}
    allowed = expected | {"newprofile"}
    if (set(values) - allowed or not expected.issubset(values)
            or values.get("operationid") != operation_id
            or values.get("version") != APP_VERSION
            or values.get("reset") != reset
            or values.get("autostart") != autostart
            or values.get("telemetry") != telemetry
            or os.path.normcase(os.path.abspath(values.get("target", "")))
            != os.path.normcase(os.path.abspath(paths.install_dir))):
        return None
    return values


def _setup_marker_is_fresh_profile(paths: ProfilePaths, marker: dict[str, str] | None) -> bool:
    try:
        if marker is None or marker.get("newprofile") != "1" or paths.legacy_data_dir.exists():
            return False
        if {entry.name for entry in paths.data_dir.iterdir()} != {"app.lock", "updates"}:
            return False
        if {entry.name for entry in (paths.data_dir / "updates").iterdir()} != {
            "update.lock", "setup-pending.ini"
        }:
            return False
        for path in (
            paths.data_dir / "app.lock",
            paths.data_dir / "updates" / "update.lock",
            paths.data_dir / "updates" / "setup-pending.ini",
        ):
            _assert_plain_path(path)
            if not path.is_file():
                return False
    except OSError:
        return False
    return True


def _reset_bytes(reset: str) -> dict[str, bytes]:
    values: dict[str, bytes] = {}
    if reset in {"config", "both"}:
        values["config.yaml"] = _config_defaults_bytes()
    if reset in {"history", "both"}:
        values.update(_history_defaults())
    return values


def _write_receipt(
    paths: ProfilePaths,
    *,
    operation_id: str,
    reset: str,
    autostart: str,
    telemetry: str,
    status: str,
    reset_complete: bool,
    autorun_state: str,
) -> None:
    receipt = {
        "schema": 1,
        "application": APPLICATION_ID,
        "version": APP_VERSION,
        "operation_id": operation_id,
        "profile": str(paths.data_dir),
        "target": str(paths.install_dir),
        "reset": reset,
        "autostart": autostart,
        "telemetry": telemetry,
        "status": status,
        "reset_complete": reset_complete,
        "autorun_state": autorun_state,
        "completed_at": int(time.time()),
    }
    _write_json(paths.data_dir / RECEIPT_NAME, receipt, nonce=f"receipt-{operation_id}-{time.time_ns()}")


def _receipt_matches(paths: ProfilePaths, operation_id: str, reset: str, autostart: str, telemetry: str) -> dict | None:
    receipt_path = paths.data_dir / RECEIPT_NAME
    if not _has_regular_file(paths.data_dir, RECEIPT_NAME):
        return None
    receipt = _read_json(receipt_path, max_bytes=8_192)
    if receipt.get("operation_id") != operation_id:
        return None
    if (
        receipt.get("schema") != 1
        or receipt.get("application") != APPLICATION_ID
        or receipt.get("version") != APP_VERSION
        or receipt.get("profile") != str(paths.data_dir)
        or receipt.get("target") != str(paths.install_dir)
    ):
        raise MaintenanceError("Receipt dotyczy innego profilu, wydania lub katalogu instalacji.")
    if receipt.get("reset") != reset or receipt.get("autostart") != autostart or receipt.get("telemetry") != telemetry:
        raise MaintenanceError("Ten operation-id został już użyty z innymi parametrami.")
    return receipt


def _save_reset_transaction(
    paths: ProfilePaths,
    *,
    operation_id: str,
    reset: str,
    telemetry_revoke: Callable[[Path], bool] | None = None,
) -> dict:
    files = RESET_FILES[reset]
    payloads = _reset_bytes(reset)
    recovery_root = paths.data_dir / RECOVERY_DIR_NAME / operation_id
    if recovery_root.exists():
        raise MaintenanceError("Kopia dla tej operacji już istnieje; wymagana jest kontrola recovery.")
    recovery_root.mkdir(parents=True, exist_ok=False)
    entries: list[dict] = []
    for filename in files:
        active = paths.data_dir / filename
        _assert_plain_path(active)
        exists = _has_regular_file(paths.data_dir, filename)
        entry = {"name": filename, "existed": exists}
        if exists:
            backup = recovery_root / f"{filename}.bak"
            copy_local_file_new(active, backup)
            data = backup.read_bytes()
            entry.update(backup=backup.name, sha256=hashlib.sha256(data).hexdigest())
        entries.append(entry)

    journal_path = paths.data_dir / JOURNAL_NAME
    journal = {
        "schema": 1,
        "application": APPLICATION_ID,
        "version": APP_VERSION,
        "operation_id": operation_id,
        "profile": str(paths.data_dir),
        "target": str(paths.install_dir),
        "reset": reset,
        "phase": "prepared",
        "files": entries,
    }
    _write_json(journal_path, journal, nonce=f"journal-{operation_id}-prepared-{time.time_ns()}")
    try:
        for index, filename in enumerate(files):
            entry = entries[index]
            if not entry["existed"]:
                # Missing data already represents the reset state. Keeping it
                # absent avoids an unsafe delete during crash recovery.
                continue
            _atomic_write(
                paths.data_dir / filename,
                payloads[filename],
                nonce=f"reset-{operation_id}-{index}-{time.time_ns()}",
            )
        journal["phase"] = "data_applied"
        _write_json(journal_path, journal, nonce=f"journal-{operation_id}-applied-{time.time_ns()}")
        if reset in {"config", "both"} and not _revoke_telemetry(paths, telemetry_revoke):
            raise MaintenanceError("Nie udało się trwale wycofać zgody na analitykę.")
        journal["phase"] = "complete"
        _write_json(journal_path, journal, nonce=f"journal-{operation_id}-complete-{time.time_ns()}")
        return journal
    except Exception:
        # A crash or failure is rolled back by the next normal start or apply.
        # Try once now while the lock is held; preserve every recovery copy.
        try:
            _restore_from_journal(paths, journal_path, journal)
        except Exception as recovery_error:
            raise MaintenanceError("Reset nie został ukończony; kopie odzyskania pozostają w profilu.") from recovery_error
        raise


def apply_maintenance(
    paths: ProfilePaths,
    *,
    operation_id: str,
    reset: str,
    autostart: str,
    telemetry: str = "keep",
    autorun_manager: AutorunManager | None = None,
    telemetry_revoke: Callable[[Path], bool] | None = None,
) -> int:
    if not OPERATION_ID_RE.fullmatch(operation_id):
        raise InvalidMaintenanceArgs("Nieprawidłowy operation-id.")
    if reset not in RESET_VALUES or autostart not in AUTOSTART_VALUES or telemetry not in TELEMETRY_VALUES:
        raise InvalidMaintenanceArgs("Nieprawidłowy wariant resetu lub autostartu.")
    _assert_owned_profile(paths)
    if _has_regular_file(paths.data_dir / "updates", "pending.json"):
        raise MaintenanceError("Najpierw dokończ oczekującą aktualizację.")
    lock = SingleInstanceLock(paths.data_dir / "app.lock")
    if not lock.acquire():
        raise MaintenanceError("Profil jest używany przez inną instancję.")
    try:
        setup_marker = _verified_setup_marker(
            paths,
            operation_id=operation_id,
            reset=reset,
            autostart=autostart,
            telemetry=telemetry,
        )
        new_profile = _setup_marker_is_fresh_profile(paths, setup_marker)
        _assert_owned_profile(paths)
        if _has_regular_file(paths.data_dir / "updates", "pending.json"):
            raise MaintenanceError("Najpierw dokończ oczekującą aktualizację.")
        recover_pending(paths, allow_setup_compatibility=setup_marker is not None)
        # Legacy import is intentionally after the maintenance lock and before
        # resetting selected data. This is the same initializer used by normal startup.
        initialize_user_data_dir(paths.install_dir, local_appdata=paths.data_dir.parent.parent)
        _assert_owned_profile(paths)
        existing = _receipt_matches(paths, operation_id, reset, autostart, telemetry)
        journal_path = paths.data_dir / JOURNAL_NAME
        journal = _read_json(journal_path, max_bytes=32_768) if _has_regular_file(paths.data_dir, JOURNAL_NAME) else None
        reset_complete = bool(
            existing and existing.get("reset_complete") is True
        ) or bool(
            journal
            and journal.get("operation_id") == operation_id
            and journal.get("reset") == reset
            and journal.get("phase") == "complete"
        )
        if existing and existing.get("status") == "success":
            return 0
        if reset != "none" and not reset_complete:
            # Reset config revokes consent while preserving the delete credential.
            _save_reset_transaction(
                paths,
                operation_id=operation_id,
                reset=reset,
                telemetry_revoke=telemetry_revoke,
            )

        manager = autorun_manager or AutorunManager()
        if autostart == "on":
            result = manager.enable(paths.install_dir / "Przerywnik.exe")
            if not result.success:
                snapshot = manager.inspect(paths.install_dir / "Przerywnik.exe")
                _write_receipt(
                    paths, operation_id=operation_id, reset=reset, autostart=autostart,
                    telemetry=telemetry,
                    status="reset_complete_autostart_failed", reset_complete=reset != "none" or reset_complete,
                    autorun_state=snapshot.state.value,
                )
                return 15
        elif autostart == "off":
            result = manager.disable()
            if not result.success:
                snapshot = manager.inspect(paths.install_dir / "Przerywnik.exe")
                _write_receipt(
                    paths, operation_id=operation_id, reset=reset, autostart=autostart,
                    telemetry=telemetry,
                    status="reset_complete_autostart_failed", reset_complete=reset != "none" or reset_complete,
                    autorun_state=snapshot.state.value,
                )
                return 15
        snapshot = manager.inspect(paths.install_dir / "Przerywnik.exe")
        telemetry_client = _telemetry_client(paths, new_profile=new_profile)
        if new_profile and not telemetry_client.enabled:
            raise MaintenanceError("Nie udało się bezpiecznie zapisać domyślnego stanu nowego profilu.")
        if reset not in {"config", "both"} and telemetry == "off" and not telemetry_client.revoke():
            raise MaintenanceError("Nie udało się wycofać zgody na analitykę.")
        if telemetry == "on" and not telemetry_client.set_enabled(True, explicit=True):
            raise MaintenanceError("Nie udało się zapisać jawnej zgody na analitykę.")
        _apply_installer_choices(paths, manager, paths.install_dir / "Przerywnik.exe")
        if snapshot.state == AutorunState.ERROR:
            status = "autostart_read_error"
            _write_receipt(
                paths, operation_id=operation_id, reset=reset, autostart=autostart,
                telemetry=telemetry,
                status=status, reset_complete=reset != "none" or reset_complete,
                autorun_state=snapshot.state.value,
            )
            return 15
        _write_receipt(
            paths,
            operation_id=operation_id,
            reset=reset,
            autostart=autostart,
            telemetry=telemetry,
            status="success",
            reset_complete=True,
            autorun_state=snapshot.state.value,
        )
        return 0
    finally:
        lock.release()


def _revoke_telemetry(paths: ProfilePaths, hook: Callable[[Path], bool] | None) -> bool:
    if hook is not None:
        return bool(hook(paths.data_dir / TELEMETRY_STATE_NAME))
    from .telemetry import TelemetryClient

    client = TelemetryClient(paths.data_dir / TELEMETRY_STATE_NAME)
    return client.revoke()


def _telemetry_client(paths: ProfilePaths, *, new_profile: bool = False):
    from .telemetry import TelemetryClient

    return TelemetryClient(paths.data_dir / TELEMETRY_STATE_NAME, new_profile=new_profile)

def _apply_installer_choices(paths: ProfilePaths, manager: AutorunManager, executable: Path) -> None:
    from .config import ConfigManager

    config = ConfigManager(paths.data_dir / "config.yaml").load()
    snapshot = manager.inspect(executable)
    enabled = getattr(snapshot, "enabled", None)
    state = getattr(snapshot, "state", None)
    if enabled is None and state not in {AutorunState.OFF, AutorunState.CURRENT, AutorunState.PREVIOUS, AutorunState.PORTABLE}:
        raise MaintenanceError("Nie można potwierdzić rzeczywistego stanu autostartu.")
    if enabled is None:
        enabled = state != AutorunState.OFF
    config.setdefault("onboarding", {})["installer_choices_applied"] = True
    config["onboarding"]["pending_autorun_enabled"] = bool(enabled)
    config.setdefault("autorun", {})["enabled"] = bool(enabled)
    ConfigManager(paths.data_dir / "config.yaml").save(config)

def _parse_args(argv: list[str]) -> tuple[str, dict[str, str]]:
    if argv == ["probe"]:
        return "probe", {}
    if argv == ["recover-update"]:
        return "recover-update", {}
    if not argv or argv[0] != "apply":
        raise InvalidMaintenanceArgs("Oczekiwano maintenance probe albo apply.")
    values: dict[str, str] = {}
    index = 1
    while index < len(argv):
        key = argv[index]
        if key not in {"--reset", "--autostart", "--telemetry", "--operation-id"} or key in values:
            raise InvalidMaintenanceArgs("Nieznany lub powtórzony argument maintenance.")
        if index + 1 >= len(argv):
            raise InvalidMaintenanceArgs("Brakuje wartości argumentu maintenance.")
        values[key] = argv[index + 1]
        index += 2
    if set(values) != {"--reset", "--autostart", "--telemetry", "--operation-id"}:
        raise InvalidMaintenanceArgs("Apply wymaga reset, autostart, telemetry i operation-id.")
    reset, autostart, telemetry, operation_id = (
        values["--reset"], values["--autostart"], values["--telemetry"], values["--operation-id"]
    )
    if reset not in RESET_VALUES or autostart not in AUTOSTART_VALUES or telemetry not in TELEMETRY_VALUES or not OPERATION_ID_RE.fullmatch(operation_id):
        raise InvalidMaintenanceArgs("Nieprawidłowy wariant maintenance.")
    return "apply", {"reset": reset, "autostart": autostart, "telemetry": telemetry, "operation_id": operation_id}


def run_cli(
    argv: list[str],
    *,
    install_dir: Path | None = None,
    local_appdata: Path | str | None = None,
    autorun_manager: AutorunManager | None = None,
) -> int:
    action = ""
    try:
        action, options = _parse_args(argv)
        paths = resolve_profile_paths(install_dir or _runtime_install_dir(), local_appdata=local_appdata)
        _assert_owned_profile(paths)
        if action == "probe":
            return detect_reset_categories(paths)
        if action == "recover-update":
            from .maintenance_update_recovery import recover_pending_update

            recovery = recover_pending_update(paths)
            if (recovery.attempted and recovery.completed and recovery.code == "completed"
                    and recovery.exit_code in {0, 3}):
                return 0
            if (not recovery.attempted and not recovery.completed
                    and recovery.code == "no_pending"):
                return 9
            if (recovery.attempted and not recovery.completed
                    and recovery.code == "recovery_in_progress"):
                return 17
            return 16
        if not (paths.install_dir / "Przerywnik.exe").is_file():
            raise MaintenanceError("Nie znaleziono własnego programu po skopiowaniu plików Setup.")
        return apply_maintenance(
            paths,
            operation_id=options["operation_id"],
            reset=options["reset"],
            autostart=options["autostart"],
            telemetry=options["telemetry"],
            autorun_manager=autorun_manager,
        )
    except ProbeProfileBusy:
        return 4 if action == "probe" else 10
    except ProbeUpdateBusy:
        return 5 if action == "probe" else 10
    except ProbePendingUpdate:
        return 6 if action == "probe" else 10
    except ProbeStateInvalid:
        return 7 if action == "probe" else 10
    except ProbeConfigInvalid:
        return 8 if action == "probe" else 10
    except ProbeFilesystemFailure:
        return 14 if action == "probe" else 10
    except InvalidMaintenanceArgs:
        return 64
    except MaintenanceError:
        return 7 if action == "probe" else 10
    except OSError:
        return 14
    except Exception:
        # Maintenance has no GUI or verbose channel; every unexpected failure
        # remains a non-success code for Setup and normal startup recovery.
        return 14


def recover_and_initialize(paths: ProfilePaths) -> Path:
    """Common locked startup sequence before importing the application UI."""

    if paths.portable:
        return initialize_user_data_dir(paths.install_dir)
    _assert_owned_profile(paths)
    recover_pending(paths)
    return initialize_user_data_dir(paths.install_dir)
