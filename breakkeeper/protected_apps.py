"""Local foreground application identity and protected application matching."""
from __future__ import annotations

import ctypes
import ntpath
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class AppIdentity:
    exe_path: str = ""
    package_family: str = ""


@dataclass(frozen=True)
class CatalogApp:
    id: str
    name: str
    executables: tuple[str, ...] = ()
    packages: tuple[str, ...] = ()


# Custom executable names are normalized as basenames by normalize_exe_name().
CATALOG = (
    CatalogApp("teams", "Microsoft Teams", ("teams.exe", "ms-teams.exe"), ("MSTeams_8wekyb3d8bbwe",)),
    CatalogApp("zoom", "Zoom", ("zoom.exe",)),
    CatalogApp("webex", "Webex", ("webex.exe", "ciscocollabhost.exe", "atmgr.exe")),
    CatalogApp("slack", "Slack", ("slack.exe",)),
    CatalogApp("discord", "Discord", ("discord.exe",)),
    CatalogApp("goto", "GoTo", ("goto.exe",)),
    CatalogApp("whatsapp", "WhatsApp", packages=("5319275A.WhatsAppDesktop_cv1g1gvanyjgm",)),
    CatalogApp("signal", "Signal", ("signal.exe",)),
    CatalogApp("telegram", "Telegram", ("telegram.exe",)),
)


def _path(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path)) if path else ""


def normalize_exe_name(value: object) -> str | None:
    """Normalize a manually supplied executable basename; reject paths and non-EXEs."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or ntpath.basename(name) != name or not name.casefold().endswith(".exe"):
        return None
    return name.casefold()


def custom_entry_key(entry: dict) -> tuple[str, str] | None:
    """Stable identity for a custom protection entry, independent of enabled state."""
    package = entry.get("package_family")
    if isinstance(package, str) and package.strip():
        return "package_family", package.strip().casefold()
    path = entry.get("exe_path")
    if isinstance(path, str) and path.strip():
        return "exe_path", _path(path.strip())
    name = normalize_exe_name(entry.get("exe_name"))
    if name:
        return "exe_name", name
    return None


def matches(identity: AppIdentity | None, enabled_ids, custom_entries) -> bool:
    """Custom entries may match an executable path, package, or executable name."""
    if identity is None:
        return False
    path = _path(identity.exe_path)
    package = identity.package_family.casefold()
    name = ntpath.basename(path)
    for app in CATALOG:
        if app.id in enabled_ids and ((name and name in app.executables) or
                                      (package and package in (p.casefold() for p in app.packages))):
            return True
    for entry in custom_entries:
        if not isinstance(entry, dict) or entry.get("enabled", True) is False:
            continue
        candidate_package = entry.get("package_family")
        candidate_path = entry.get("exe_path")
        candidate_name = normalize_exe_name(entry.get("exe_name"))
        if isinstance(candidate_package, str) and candidate_package and package == candidate_package.casefold():
            return True
        if isinstance(candidate_path, str) and candidate_path and path and path == _path(candidate_path):
            return True
        if candidate_name and name and candidate_name == name.casefold():
            return True
    return False


@dataclass(frozen=True)
class WindowApp:
    identity: AppIdentity
    label: str


if os.name == "nt":
    from ctypes import wintypes
    _user = ctypes.WinDLL("user32", use_last_error=True)
    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _user.GetForegroundWindow.restype = wintypes.HWND
    _user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user.IsWindowVisible.argtypes = [wintypes.HWND]
    _user.IsWindowVisible.restype = wintypes.BOOL
    _user.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user.GetWindow.restype = wintypes.HWND
    _callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user.EnumWindows.argtypes = [_callback, wintypes.LPARAM]
    _user.EnumChildWindows.argtypes = [wintypes.HWND, _callback, wintypes.LPARAM]
    _kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    _kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel.GetPackageFamilyName.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.UINT), wintypes.LPWSTR]
    _kernel.GetPackageFamilyName.restype = ctypes.c_long

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = (("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260))

    _kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel.Process32FirstW.restype = wintypes.BOOL
    _kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel.Process32NextW.restype = wintypes.BOOL

    def _process_identity(pid: int) -> AppIdentity | None:
        handle = _kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            size = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(size.value)
            if not _kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                return None
            length = wintypes.UINT(0)
            package = ""
            if _kernel.GetPackageFamilyName(handle, ctypes.byref(length), None) == 122 and length.value:
                buf = ctypes.create_unicode_buffer(length.value)
                if _kernel.GetPackageFamilyName(handle, ctypes.byref(length), buf) == 0:
                    package = buf.value
            return AppIdentity(path.value, package)
        finally:
            _kernel.CloseHandle(handle)

    def _window_identity(hwnd) -> AppIdentity | None:
        pid = wintypes.DWORD()
        if not hwnd or not _user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or pid.value == os.getpid():
            return None
        identity = _process_identity(pid.value)
        if not identity:
            return None
        if ntpath.basename(identity.exe_path).casefold() != "applicationframehost.exe":
            return identity
        # A hosted window is usable only when its child processes identify one
        # unambiguous packaged app; the generic host itself is never returned.
        children = set()
        @_callback
        def visit(child, _):
            child_pid = wintypes.DWORD()
            if _user.GetWindowThreadProcessId(child, ctypes.byref(child_pid)) and child_pid.value != pid.value:
                app = _process_identity(child_pid.value)
                if app and app.package_family:
                    children.add(app)
            return True
        _user.EnumChildWindows(hwnd, visit, 0)
        return next(iter(children)) if len(children) == 1 else None

    def foreground_identity() -> AppIdentity | None:
        return _window_identity(_user.GetForegroundWindow())

    def list_running_processes() -> list[str]:
        """Return unique process basenames from one explicit, short-lived snapshot."""
        snapshot = _kernel.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        invalid_handle = ctypes.c_void_p(-1).value
        if not snapshot or snapshot == invalid_handle:
            return []
        names: dict[str, str] = {}
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(entry)
            if _kernel.Process32FirstW(snapshot, ctypes.byref(entry)):
                while True:
                    name = ntpath.basename(entry.szExeFile).strip()
                    if name.casefold().endswith(".exe"):
                        names.setdefault(name.casefold(), name)
                    if not _kernel.Process32NextW(snapshot, ctypes.byref(entry)):
                        break
        finally:
            _kernel.CloseHandle(snapshot)
        return sorted(names.values(), key=str.casefold)

    def open_windows() -> list[WindowApp]:
        apps = {}
        @_callback
        def visit(hwnd, _):
            if _user.IsWindowVisible(hwnd) and not _user.GetWindow(hwnd, 4):  # GW_OWNER
                identity = _window_identity(hwnd)
                if identity:
                    key = (identity.package_family.casefold(), _path(identity.exe_path))
                    label = ntpath.basename(identity.exe_path) or identity.package_family
                    apps[key] = WindowApp(identity, label)
            return True
        _user.EnumWindows(visit, 0)
        return sorted(apps.values(), key=lambda app: app.label.casefold())
else:
    def foreground_identity() -> AppIdentity | None:
        return None

    def open_windows() -> list[WindowApp]:
        return []

    def list_running_processes() -> list[str]:
        return []
