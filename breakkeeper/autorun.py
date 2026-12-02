from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .app_paths import APP_DIR
from .local_data_recovery import copy_local_file_new
from .runtime_bundle import copy_runtime_bundle, runtime_inventory
from .logging_utils import log_error


AUTORUN_NAME = "Przerywnik"
LEGACY_AUTORUN_NAME = "WymuszaczPrzerw"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
EXISTING_INSTALLATION_MESSAGE = (
    "W stałej lokalizacji jest już Przerywnik. Nie zastąpiliśmy tej instalacji "
    "ani nie zmieniliśmy autostartu. Użyj instalatora, aby zaktualizować aplikację, "
    "albo przenieś bieżący folder w stałe miejsce i tam włącz autostart."
)


def copy_executable_for_autorun(source: Path, destination: Path) -> None:
    """Publish a complete copy without replacing an existing installation."""
    if runtime_inventory(source) is None:
        copy_local_file_new(source, destination)
    else:
        copy_runtime_bundle(source, destination)


@dataclass(frozen=True)
class AutorunResult:
    success: bool
    message: str


class AutorunState(StrEnum):
    CURRENT = "current"
    PREVIOUS = "previous"
    PORTABLE = "portable"
    OTHER = "other"
    OFF = "off"
    ERROR = "error"


@dataclass(frozen=True)
class AutorunSnapshot:
    state: AutorunState
    enabled: bool | None
    selected_command: str = ""


def quote_windows_arg(value: str | Path) -> str:
    text = str(value).strip()
    return f'"{text.replace(chr(34), chr(92) + chr(34))}"'


def preferred_pythonw(executable: str | Path | None = None) -> Path:
    path = Path(executable or sys.executable)
    if path.name.lower() == "python.exe":
        pythonw = path.with_name("pythonw.exe")
        if pythonw.exists():
            return pythonw
    return path


def build_launch_command(
    executable: str | Path,
    script_path: str | Path | None = None,
    *,
    frozen: bool = False,
) -> str:
    if frozen or script_path is None:
        return quote_windows_arg(executable)
    return f"{quote_windows_arg(executable)} {quote_windows_arg(script_path)}"


def app_launch_command(
    script_path: str | Path | None = None,
    executable: str | Path | None = None,
    *,
    frozen: bool | None = None,
) -> str:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        cmd = build_launch_command(executable or sys.executable, frozen=True)
    else:
        cmd = build_launch_command(
            preferred_pythonw(executable),
            script_path or APP_DIR / "przerywnik.pyw",
        )
    return f"{cmd} --autostart"


def is_stable_path(executable_path: str | Path) -> bool:
    path_str = str(executable_path).lower()
    for folder in ("downloads", "temp", "desktop", "3d objects", "documents", "pictures", "videos", "music"):
        if f"\\{folder}\\" in path_str or f"/{folder}/" in path_str:
            return False
    if "appdata\\local\\temp" in path_str or "appdata/local/temp" in path_str:
        return False
    return True


def normalize_command(command: str) -> str:
    return " ".join(str(command or "").strip().split()).casefold()


def is_current_autorun_command(current: str, expected: str) -> bool:
    return normalize_command(current) == normalize_command(expected)


class AutorunManager:
    def __init__(
        self,
        name: str = AUTORUN_NAME,
        *,
        local_appdata: str | Path | None = None,
        registry=None,
    ) -> None:
        self.name = name
        self.local_appdata = Path(
            local_appdata or os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")
        )
        self._registry = registry

    def is_supported(self) -> bool:
        return os.name == "nt"

    def expected_command(self, executable: Path | None = None) -> str:
        return app_launch_command(executable=executable)

    def _registry_module(self):
        if self._registry is not None:
            return self._registry
        import winreg

        return winreg

    def _read_entries(self) -> dict[str, str] | None:
        """Read both owned names; ``None`` means access failed, not OFF."""

        if not self.is_supported():
            return None
        try:
            winreg = self._registry_module()
            values: dict[str, str] = {}
            try:
                key = winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ
                )
            except FileNotFoundError:
                return values
            with key:
                for name in (self.name, LEGACY_AUTORUN_NAME):
                    try:
                        value, _kind = winreg.QueryValueEx(key, name)
                    except FileNotFoundError:
                        continue
                    values[name] = str(value)
            return values
        except OSError as exc:
            log_error("Nie udało się odczytać autostartu Windows", exc)
            return None

    @staticmethod
    def _command_parts(command: str) -> tuple[Path, str] | None:
        text = str(command).strip()
        if not text:
            return None
        if text.startswith('"'):
            end = text.find('"', 1)
            if end < 0:
                return None
            executable, args = text[1:end], text[end + 1 :].strip()
        else:
            executable, separator, args = text.partition(" ")
            if not separator:
                args = ""
        return Path(executable), " ".join(args.split())

    def _classify_command(
        self,
        command: str,
        executable: Path | None = None,
    ) -> AutorunState:
        if is_current_autorun_command(command, self.expected_command(executable)):
            return AutorunState.CURRENT
        parts = self._command_parts(command)
        if parts is None or parts[1].casefold() != "--autostart":
            return AutorunState.OTHER
        target = parts[0].resolve(strict=False)
        install_root = (self.local_appdata / "Programs").resolve(strict=False)
        parent = target.parent.resolve(strict=False)
        try:
            if (parent / "portable.flag").exists() or (parent / "data").exists():
                return AutorunState.PORTABLE
        except OSError:
            return AutorunState.ERROR
        if not is_stable_path(target):
            return AutorunState.OTHER
        known_dirs = {
            str(install_root / "Przerywnik").casefold(),
            str(install_root / "WymuszaczPrzerw").casefold(),
        }
        known_names = {"przerywnik.exe", "wymuszaczprzerw.exe"}
        if str(parent).casefold() in known_dirs and target.name.casefold() in known_names:
            return AutorunState.PREVIOUS
        return AutorunState.OTHER

    def inspect(self, executable: Path | None = None) -> AutorunSnapshot:
        entries = self._read_entries()
        if entries is None:
            return AutorunSnapshot(AutorunState.ERROR, None)
        current = entries.get(self.name)
        if current is not None:
            state = self._classify_command(current, executable)
            enabled = (
                False if state == AutorunState.OFF
                else True if state in {AutorunState.CURRENT, AutorunState.PREVIOUS, AutorunState.PORTABLE}
                else None
            )
            return AutorunSnapshot(state, enabled, current)
        legacy = entries.get(LEGACY_AUTORUN_NAME)
        if legacy is not None:
            state = self._classify_command(legacy, executable)
            if state == AutorunState.CURRENT:
                state = AutorunState.PREVIOUS
            enabled = (
                True if state in {AutorunState.CURRENT, AutorunState.PREVIOUS, AutorunState.PORTABLE}
                else None
            )
            return AutorunSnapshot(state, enabled, legacy)
        return AutorunSnapshot(AutorunState.OFF, False)

    def get_current_command(self) -> str:
        entries = self._read_entries()
        return "" if entries is None else entries.get(self.name, "")

    def is_enabled(self) -> bool | None:
        return self.inspect().enabled

    def is_current(self, executable: Path | None = None) -> bool:
        return self.inspect(executable).state == AutorunState.CURRENT

    def enable(self, executable: Path | None = None) -> AutorunResult:
        if not self.is_supported():
            return AutorunResult(False, "Autostart jest dostępny tylko w Windows.")
        try:
            winreg = self._registry_module()
            snapshot = self.inspect(executable)
            if snapshot.state in {AutorunState.ERROR, AutorunState.OTHER, AutorunState.PORTABLE}:
                return AutorunResult(False, "Nie zmieniliśmy autostartu, bo nie można potwierdzić własności obecnego wpisu.")
            entries = self._read_entries()
            if entries is None:
                return AutorunResult(False, "Nie udało się odczytać obu wpisów autostartu; niczego nie zmieniliśmy.")
            for command in entries.values():
                if self._classify_command(command, executable) not in {
                    AutorunState.CURRENT,
                    AutorunState.PREVIOUS,
                }:
                    return AutorunResult(False, "Nie zmieniliśmy autostartu, bo drugi wpis nie należy do Przerywnika.")
            command = self.expected_command(executable=executable)
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, command)
                entries = self._read_entries()
                if entries is None:
                    return AutorunResult(False, "Nie udało się ponownie sprawdzić autostartu; stary wpis pozostawiono.")
                legacy = entries.get(LEGACY_AUTORUN_NAME)
                if legacy is not None and self._classify_command(legacy, executable) in {
                    AutorunState.CURRENT,
                    AutorunState.PREVIOUS,
                }:
                    winreg.DeleteValue(key, LEGACY_AUTORUN_NAME)
            return AutorunResult(True, "Gotowe. Przerywnik wystartuje razem z Windows.")
        except OSError as exc:
            log_error("Nie udało się włączyć autostartu Windows", exc)
            return AutorunResult(False, "Nie udało się dodać autostartu. Spróbuj uruchomić aplikację ponownie.")

    def disable(self) -> AutorunResult:
        if not self.is_supported():
            return AutorunResult(False, "Autostart jest dostępny tylko w Windows.")
        try:
            winreg = self._registry_module()
            entries = self._read_entries()
            if entries is None:
                return AutorunResult(False, "Nie udało się odczytać autostartu; istniejące wpisy pozostały bez zmian.")
            removable = []
            for name, command in entries.items():
                state = self._classify_command(command)
                if state in {AutorunState.CURRENT, AutorunState.PREVIOUS}:
                    removable.append(name)
                elif state != AutorunState.OFF:
                    return AutorunResult(False, "Nie zmieniliśmy autostartu, bo nie można potwierdzić własności obecnego wpisu.")
            if removable:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
                    for name in removable:
                        winreg.DeleteValue(key, name)
            return AutorunResult(True, "Autostart wyłączony. Aplikację nadal możesz uruchomić ręcznie.")
        except OSError as exc:
            log_error("Nie udało się wyłączyć autostartu Windows", exc)
            return AutorunResult(False, "Nie udało się wyłączyć autostartu. Spróbuj jeszcze raz.")

    def status_text(self) -> str:
        if not self.is_supported():
            return "Autostart działa tylko w Windows. Na tym systemie nic nie trzeba ustawiać."
        snapshot = self.inspect()
        if snapshot.state == AutorunState.ERROR:
            return "Nie udało się odczytać stanu autostartu Windows. Nie zmieniliśmy ustawienia."
        if snapshot.state == AutorunState.OFF:
            return "Autostart jest wyłączony. Jeśli chcesz, aplikacja może startować sama po włączeniu komputera."
        if snapshot.state == AutorunState.CURRENT:
            return "Autostart jest włączony. Nie musisz pamiętać o uruchamianiu aplikacji."
        if snapshot.state == AutorunState.PORTABLE:
            return "Autostart wskazuje wersję przenośną. Pozostawiliśmy ten wpis bez zmian."
        if snapshot.state == AutorunState.OTHER:
            return "Autostart wskazuje nieznane polecenie. Pozostawiliśmy ten wpis bez zmian."
        return "Autostart jest włączony, ale wskazuje starą lokalizację. Kliknij „Napraw autostart”."
