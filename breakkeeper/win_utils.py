from __future__ import annotations

import sys
import os
import ctypes
import io
import time
from pathlib import Path

from PIL import Image

IS_WINDOWS = sys.platform.startswith("win")


def has_package_identity() -> bool:
    """Detect the current Windows package identity; errors are not "unpackaged"."""
    if not IS_WINDOWS:
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel32.GetCurrentPackageFullName
    query.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
    query.restype = ctypes.c_long
    length = ctypes.c_uint32(0)
    result = query(ctypes.byref(length), None)
    if result == 122:  # ERROR_INSUFFICIENT_BUFFER
        return True
    if result == 15700:  # APPMODEL_ERROR_NO_PACKAGE
        return False
    raise OSError(result, "Nie udało się ustalić tożsamości pakietu Windows")


def current_package_family_name() -> str | None:
    """Get the stable Store package family, independent of the installed version."""
    if not IS_WINDOWS:
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    query = kernel32.GetCurrentPackageFamilyName
    query.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p]
    query.restype = ctypes.c_long
    length = ctypes.c_uint32(0)
    status = query(ctypes.byref(length), None)
    if status == 15700:  # APPMODEL_ERROR_NO_PACKAGE
        return None
    if status != 122 or not 1 <= length.value <= 256:
        raise OSError(status, "Nie udało się odczytać rodziny pakietu Windows")
    family = ctypes.create_unicode_buffer(length.value)
    status = query(ctypes.byref(length), family)
    if status != 0:
        raise OSError(status, "Nie udało się odczytać rodziny pakietu Windows")
    return family.value


class IdleSeconds(float):
    """Input age with its Windows timestamp, from the same OS sample."""

    def __new__(cls, seconds: float, input_tick: int):
        result = super().__new__(cls, seconds)
        result.input_tick = input_tick
        return result


def _image_file_to_dib_bytes(image_path: str | Path) -> bytes:
    with Image.open(image_path) as source:
        with io.BytesIO() as output:
            source.convert("RGB").save(output, format="BMP")
            return output.getvalue()[14:]

if not IS_WINDOWS:
    # Safe mockups for non-Windows platforms (e.g. testing environments)
    def get_idle_seconds() -> float | None:
        return None

    def get_resume_clocks() -> tuple[float, float] | None:
        return None

    def is_foreground_window_fullscreen() -> bool:
        return False

    def copy_image_to_clipboard(image_path: str | Path, *, owner_hwnd=None) -> bool:
        return False

else:
    from ctypes import wintypes
    _fullscreen_user32 = ctypes.WinDLL("user32", use_last_error=True)
    _fullscreen_user32.GetForegroundWindow.restype = wintypes.HWND
    _fullscreen_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _fullscreen_user32.MonitorFromWindow.restype = wintypes.HANDLE
    _fullscreen_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _fullscreen_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.c_void_p]
    _fullscreen_user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _fullscreen_user32.IsZoomed.argtypes = [wintypes.HWND]
    _resume_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _resume_kernel32.GetTickCount64.argtypes = []
    _resume_kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    _resume_kernel32.QueryUnbiasedInterruptTime.argtypes = [ctypes.POINTER(ctypes.c_ulonglong)]
    _resume_kernel32.QueryUnbiasedInterruptTime.restype = ctypes.c_int

    def get_resume_clocks() -> tuple[float, float] | None:
        """Uptime/awake seconds; no wall clock, system mutations or timer thread."""
        before = _resume_kernel32.GetTickCount64()
        awake = ctypes.c_ulonglong()
        if not _resume_kernel32.QueryUnbiasedInterruptTime(ctypes.byref(awake)):
            return None
        after = _resume_kernel32.GetTickCount64()
        # A descheduled sampling thread is not proof of system sleep. Bracket
        # the non-atomic API pair, and reject excessive sampling delay.
        if after < before or after - before > 50:
            return None
        return (before + after) / 2000.0, awake.value / 10_000_000.0

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long)
        ]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", ctypes.c_uint),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", ctypes.c_uint)
        ]

    MONITOR_DEFAULTTONEAREST = 2

    def get_idle_seconds() -> float | None:
        """Session input age, or None when Windows cannot supply it.

        Input includes mouse movement and synthetic input; this does not
        identify typing, concentration or microphone/dictation activity.
        """
        lii = LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(lii)):
            tick_now = ctypes.windll.kernel32.GetTickCount()
            # Handle 32-bit unsigned wrap-around mathematically using bitwise mask
            idle_ms = (tick_now - lii.dwTime) & 0xFFFFFFFF
            return IdleSeconds(idle_ms / 1000.0, lii.dwTime)
        return None

    def is_foreground_window_fullscreen() -> bool:
        """Returns True if the active foreground window covers the entire monitor."""
        hwnd = _fullscreen_user32.GetForegroundWindow()
        if not hwnd or _fullscreen_user32.IsZoomed(hwnd):
            return False

        # A panel, passive toast or break window must never pause its own timer.
        from ctypes import wintypes
        process_id = wintypes.DWORD()
        owner = _fullscreen_user32.GetWindowThreadProcessId
        owner.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        owner.restype = wintypes.DWORD
        if not owner(hwnd, ctypes.byref(process_id)):
            return False
        if process_id.value == os.getpid():
            return False

        # Exclude desktop backgrounds and taskbar from being treated as fullscreen apps
        buf = ctypes.create_unicode_buffer(256)
        _fullscreen_user32.GetClassNameW(hwnd, buf, 256)
        class_name = buf.value
        if class_name in ("Progman", "WorkerW", "Shell_TrayWnd"):
            return False

        monitor = _fullscreen_user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return False

        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not _fullscreen_user32.GetMonitorInfoW(monitor, ctypes.byref(mi)):
            return False

        rect = RECT()
        if not _fullscreen_user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False

        mon_rect = mi.rcMonitor

        # A window is considered fullscreen if it covers the monitor size with 10px boundary tolerance
        is_fullscreen = (
            rect.left <= mon_rect.left + 10 and
            rect.top <= mon_rect.top + 10 and
            rect.right >= mon_rect.right - 10 and
            rect.bottom >= mon_rect.bottom - 10
        )
        return is_fullscreen

    def copy_image_to_clipboard(image_path: str | Path, *, owner_hwnd=None) -> bool:
        """Publish a PNG and DIB; all handles remain owned by their proper owner."""
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.DWORD, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.OpenClipboard.argtypes = [wintypes.HWND]
        user32.OpenClipboard.restype = wintypes.BOOL
        user32.EmptyClipboard.argtypes = []
        user32.EmptyClipboard.restype = wintypes.BOOL
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = wintypes.BOOL
        user32.RegisterClipboardFormatW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterClipboardFormatW.restype = wintypes.UINT
        user32.SetClipboardData.argtypes = [wintypes.UINT, ctypes.c_void_p]
        user32.SetClipboardData.restype = ctypes.c_void_p
        kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = wintypes.BOOL
        kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
        kernel32.GlobalFree.restype = ctypes.c_void_p
        handles = []
        clipboard_open = False
        temporary_owner = None
        try:
            path = Path(image_path)
            with Image.open(path) as image:
                if image.format == "PNG":
                    png = path.read_bytes()
                else:
                    with io.BytesIO() as output:
                        image.save(output, format="PNG")
                        png = output.getvalue()
            dib = _image_file_to_dib_bytes(path)
            png_format = user32.RegisterClipboardFormatW("PNG")
            if not png_format:
                return False
            for data in (png, dib):
                handle = kernel32.GlobalAlloc(0x0002, len(data))  # GMEM_MOVEABLE
                if not handle:
                    return False
                handles.append(handle)
                pointer = kernel32.GlobalLock(handle)
                if not pointer:
                    return False
                try:
                    ctypes.memmove(pointer, data, len(data))
                finally:
                    kernel32.GlobalUnlock(handle)
            if not owner_hwnd or not user32.IsWindow(owner_hwnd):
                temporary_owner = user32.CreateWindowExW(0, "STATIC", "", 0, 0, 0, 0, 0,
                                                         None, None, None, None)
                if not temporary_owner:
                    return False
                owner_hwnd = temporary_owner
            for attempt in range(5):
                if user32.OpenClipboard(owner_hwnd):
                    clipboard_open = True
                    break
                if attempt < 4:
                    time.sleep(0.05)
            if not clipboard_open or not user32.EmptyClipboard():
                return False
            for index, fmt in enumerate((png_format, 8)):  # PNG first, CF_DIB fallback.
                if not user32.SetClipboardData(fmt, handles[index]):
                    return False
                handles[index] = None  # Windows owns a successfully submitted handle.
            return True
        except (OSError, ValueError, TypeError, ctypes.ArgumentError):
            return False
        finally:
            if clipboard_open:
                user32.CloseClipboard()
            for handle in handles:
                if handle:
                    kernel32.GlobalFree(handle)
            if temporary_owner:
                user32.DestroyWindow(temporary_owner)
