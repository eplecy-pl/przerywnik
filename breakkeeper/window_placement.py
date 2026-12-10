"""Physical-pixel window placement helpers for Windows work areas.

The pure helpers are platform independent. Native monitor enumeration is kept
behind ``get_work_areas`` so callers can fall back cleanly when Windows APIs
are unavailable.
"""
from __future__ import annotations

import ctypes
import sys
import uuid
from dataclasses import dataclass
from typing import Iterable
from contextlib import contextmanager


def current_boot_id() -> str | None:
    """Read the loader's boot GUID without privileges or clock-derived guesses.

    SystemBootEnvironmentInformation (0x5A) uses the native structure described
    by System Informer's phnt/ntexapi.h. An unavailable API yields unknown;
    callers must not confirm an unknown boot in persistent settings.
    """
    if not sys.platform.startswith("win"):
        return None

    class BootEnvironment(ctypes.Structure):
        _fields_ = [("identifier", ctypes.c_ubyte * 16),
                    ("firmware_type", ctypes.c_uint32),
                    ("boot_flags", ctypes.c_uint64)]

    try:
        query = ctypes.WinDLL("ntdll").NtQuerySystemInformation
        query.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                          ctypes.POINTER(ctypes.c_uint32)]
        query.restype = ctypes.c_long
        value = BootEnvironment()
        returned = ctypes.c_uint32()
        status = query(0x5A, ctypes.byref(value), ctypes.sizeof(value), ctypes.byref(returned))
        if status < 0 or returned.value < 20:
            return None
        identifier = uuid.UUID(bytes_le=bytes(value.identifier))
        return str(identifier) if identifier.int else None
    except (OSError, AttributeError, ValueError):
        return None


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


@dataclass(frozen=True)
class WorkArea:
    device: str
    bounds: Rect
    work: Rect
    dpi: int = 96
    primary: bool = False


@dataclass(frozen=True)
class WindowPlacement:
    """Saved physical-pixel rectangle and the DPI at capture time."""
    rect: Rect
    dpi: int = 96
    device: str = ""


def clamp_rect(rect: Rect, work_area: Rect) -> Rect:
    """Fit a rectangle in a work area, shrinking it only when it cannot fit."""
    if work_area.width <= 0 or work_area.height <= 0:
        return rect
    width = min(max(1, rect.width), work_area.width)
    height = min(max(1, rect.height), work_area.height)
    left = min(max(rect.left, work_area.left), work_area.right - width)
    top = min(max(rect.top, work_area.top), work_area.bottom - height)
    return Rect(left, top, left + width, top + height)


def center_rect(width: int, height: int, work_area: Rect) -> Rect:
    width = min(max(1, int(width)), work_area.width)
    height = min(max(1, int(height)), work_area.height)
    left = work_area.left + (work_area.width - width) // 2
    top = work_area.top + (work_area.height - height) // 2
    return Rect(left, top, left + width, top + height)


def _intersection_area(a: Rect, b: Rect) -> int:
    return max(0, min(a.right, b.right) - max(a.left, b.left)) * max(
        0, min(a.bottom, b.bottom) - max(a.top, b.top)
    )


def choose_work_area(rect: Rect, monitors: Iterable[WorkArea], device: str = "") -> WorkArea | None:
    monitors = tuple(monitors)
    if not monitors:
        return None
    exact = next((m for m in monitors if device and m.device == device), None)
    if exact:
        return exact
    # Prefer the monitor with the largest intersection; when fully off-screen,
    # use the nearest monitor to the saved window center.
    return max(monitors, key=lambda m: (_intersection_area(rect, m.bounds),
                                        -_distance_to_rect_center(rect, m.bounds),
                                        m.primary))


def _distance_to_rect_center(a: Rect, b: Rect) -> int:
    ax, ay = (a.left + a.right) // 2, (a.top + a.bottom) // 2
    bx = min(max(ax, b.left), b.right)
    by = min(max(ay, b.top), b.bottom)
    return (ax - bx) ** 2 + (ay - by) ** 2


def restore_placement(saved: WindowPlacement, monitors: Iterable[WorkArea]) -> tuple[Rect, WorkArea] | None:
    monitors = tuple(monitors)
    monitor = choose_work_area(saved.rect, monitors, saved.device)
    if monitor is None:
        return None
    base_dpi = max(1, int(saved.dpi or 96))
    scale = max(1, int(monitor.dpi or 96)) / base_dpi
    rect = Rect(saved.rect.left, saved.rect.top,
                saved.rect.left + max(1, round(saved.rect.width * scale)),
                saved.rect.top + max(1, round(saved.rect.height * scale)))
    return clamp_rect(rect, monitor.work), monitor


def capture_placement(hwnd: int, monitors: Iterable[WorkArea]) -> WindowPlacement | None:
    """Capture the outer native frame in screen coordinates and its monitor DPI."""
    outer = root_window_handle(hwnd)
    rect = window_rect(outer)
    if rect is None:
        return None
    monitor = choose_work_area(rect, monitors)
    return WindowPlacement(rect, window_dpi(outer), monitor.device if monitor else "")


def root_window_handle(hwnd: int) -> int:
    """Resolve a Tk child HWND to its top-level native window."""
    if type(hwnd) is not int:
        return 0
    if not sys.platform.startswith("win") or not hwnd:
        return int(hwnd or 0)
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    get_ancestor = user32.GetAncestor
    get_ancestor.argtypes = [wintypes.HWND, wintypes.UINT]
    get_ancestor.restype = wintypes.HWND
    # GA_ROOT = 2. Retain the supplied handle if Windows cannot resolve it.
    return int(get_ancestor(wintypes.HWND(hwnd), 2) or hwnd)


def visible_window_rect(hwnd: int) -> Rect | None:
    """DWM frame excludes invisible resize margins from visual centering."""
    if not sys.platform.startswith("win"):
        return None
    from ctypes import wintypes
    value = wintypes.RECT()
    try:
        get_bounds = ctypes.WinDLL("dwmapi").DwmGetWindowAttribute
        get_bounds.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        get_bounds.restype = ctypes.c_long
        if get_bounds(root_window_handle(hwnd), 9, ctypes.byref(value), ctypes.sizeof(value)) == 0:
            return Rect(value.left, value.top, value.right, value.bottom)
    except (OSError, AttributeError):
        pass
    return window_rect(root_window_handle(hwnd))


def _flush_compositor() -> None:
    try:
        flush = ctypes.WinDLL("dwmapi").DwmFlush
        flush.argtypes = []
        flush.restype = ctypes.c_long
        flush()
    except (OSError, AttributeError):
        pass


def center_window(hwnd: int, monitor: WorkArea, *, visible_frame: bool = True) -> bool:
    outer_hwnd = root_window_handle(hwnd)
    for attempt in range(2):
        outer = window_rect(outer_hwnd)
        visible = visible_window_rect(outer_hwnd) if visible_frame else outer
        current = window_rect(outer_hwnd)
        if outer is None or visible is None or current is None:
            return False
        border_limit = max(32, round(32 * window_dpi(outer_hwnd) / 96))
        insets = (visible.left - outer.left, visible.top - outer.top,
                  outer.right - visible.right, outer.bottom - visible.bottom)
        if outer == current and all(0 <= inset <= border_limit for inset in insets):
            break
        if attempt == 0:
            # DWM can still describe the frame preceding a native move/map.
            # Synchronize once, retaining the originally selected work area.
            _flush_compositor()
        else:
            # Composition unavailable/stale: center a reachable outer frame,
            # never combine coordinates from two different frames.
            outer = current
            visible = current
    if outer is None or visible is None or visible.width <= 1 or visible.height <= 1:
        return False
    desired = center_rect(visible.width, visible.height, monitor.work)
    dx, dy = desired.left - visible.left, desired.top - visible.top
    return apply_placement(hwnd, Rect(outer.left + dx, outer.top + dy, outer.right + dx, outer.bottom + dy))


@contextmanager
def centered_native_dialog(parent_hwnd: int):
    """Thread-local CBT hook lives only during one Windows modal dialog."""
    if type(parent_hwnd) is not int or not parent_hwnd:
        yield
        return
    areas = get_work_areas()
    parent = window_rect(root_window_handle(parent_hwnd))
    monitor = choose_work_area(parent, areas) if parent else None
    if not sys.platform.startswith("win") or monitor is None:
        yield
        return
    from ctypes import wintypes
    api = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32")
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
    api.SetWindowsHookExW.argtypes = [ctypes.c_int, callback_type, wintypes.HINSTANCE, wintypes.DWORD]
    api.SetWindowsHookExW.restype = wintypes.HANDLE
    api.CallNextHookEx.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    api.CallNextHookEx.restype = ctypes.c_ssize_t
    api.UnhookWindowsHookEx.argtypes = [wintypes.HANDLE]
    api.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    kernel.GetCurrentThreadId.restype = wintypes.DWORD
    positioned = set()

    def on_activate(code, hwnd, data):
        if code == 5:  # HCBT_ACTIVATE, before the dialog becomes interactive.
            class_name = ctypes.create_unicode_buffer(64)
            api.GetClassNameW(hwnd, class_name, len(class_name))
            if class_name.value == "#32770" and hwnd not in positioned:
                positioned.add(hwnd)
                center_window(hwnd, monitor)
        return api.CallNextHookEx(None, code, hwnd, data)

    callback = callback_type(on_activate)
    hook = api.SetWindowsHookExW(5, callback, None, kernel.GetCurrentThreadId())
    try:
        yield
    finally:
        if hook:
            api.UnhookWindowsHookEx(hook)


def apply_placement(hwnd: int, rect: Rect) -> bool:
    """Apply the complete outer-frame rectangle through the top-level HWND."""
    if not sys.platform.startswith("win") or not hwnd or rect.width <= 0 or rect.height <= 0:
        return False
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    set_window_pos = user32.SetWindowPos
    set_window_pos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, ctypes.c_int, wintypes.UINT]
    set_window_pos.restype = wintypes.BOOL
    # SWP_NOZORDER | SWP_NOACTIVATE
    return bool(set_window_pos(wintypes.HWND(root_window_handle(hwnd)), None,
                               rect.left, rect.top, rect.width, rect.height, 0x0014))


def get_work_areas() -> list[WorkArea]:
    """Enumerate physical monitor bounds, work areas and effective DPI on Windows."""
    if not sys.platform.startswith("win"):
        return []

    from ctypes import wintypes

    class NativeRect(ctypes.Structure):
        _fields_ = [(name, wintypes.LONG) for name in ("left", "top", "right", "bottom")]

    class MonitorInfoEx(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", NativeRect),
                    ("rcWork", NativeRect), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                      ctypes.POINTER(NativeRect), wintypes.LPARAM)
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfoEx)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    areas: list[WorkArea] = []

    def rect(value: NativeRect) -> Rect:
        return Rect(value.left, value.top, value.right, value.bottom)

    def callback(handle, _dc, _rect, _data):
        info = MonitorInfoEx()
        info.cbSize = ctypes.sizeof(info)
        if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            return True
        dpi = 96
        try:
            shcore = ctypes.WinDLL("shcore", use_last_error=True)
            get_dpi = shcore.GetDpiForMonitor
            get_dpi.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
            get_dpi.restype = ctypes.c_long
            dx, dy = wintypes.UINT(), wintypes.UINT()
            if get_dpi(handle, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0 and dx.value:
                dpi = int(dx.value)
        except (AttributeError, OSError):
            pass
        areas.append(WorkArea(info.szDevice, rect(info.rcMonitor), rect(info.rcWork),
                              dpi, bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(NativeRect),
                                           callback_type, wintypes.LPARAM]
    user32.EnumDisplayMonitors.restype = wintypes.BOOL
    if not user32.EnumDisplayMonitors(None, None, callback_type(callback), 0):
        return []
    return areas


def window_rect(hwnd: int) -> Rect | None:
    """Read a native window rectangle in physical screen coordinates."""
    if not sys.platform.startswith("win") or not hwnd:
        return None
    from ctypes import wintypes

    class NativeRect(ctypes.Structure):
        _fields_ = [(name, wintypes.LONG) for name in ("left", "top", "right", "bottom")]

    value = NativeRect()
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(NativeRect)]
    user32.GetWindowRect.restype = wintypes.BOOL
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(value)):
        return None
    return Rect(value.left, value.top, value.right, value.bottom)


def window_dpi(hwnd: int) -> int:
    if sys.platform.startswith("win") and hwnd:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            get_dpi = user32.GetDpiForWindow
            get_dpi.argtypes = [ctypes.c_void_p]
            get_dpi.restype = ctypes.c_uint
            value = get_dpi(hwnd)
            if value:
                return int(value)
        except (AttributeError, OSError):
            pass
    return 96


def move_window(hwnd: int, left: int, top: int) -> bool:
    """Position the outer native frame; negative coordinates are literal."""
    if not sys.platform.startswith("win"):
        return False
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    outer = user32.GetAncestor(hwnd, 2) or hwnd
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    user32.SetWindowPos.restype = wintypes.BOOL
    return bool(user32.SetWindowPos(outer, None, left, top, 0, 0, 0x0015))


def align_notification_window(hwnd: int, area: WorkArea) -> bool:
    """Align the visible frame in physical pixels without resizing or activation."""
    outer_hwnd = root_window_handle(hwnd)
    if not outer_hwnd or area.bounds.width <= 0 or area.bounds.height <= 0:
        return False
    for attempt in range(2):
        outer = window_rect(outer_hwnd)
        visible = visible_window_rect(outer_hwnd)
        current = window_rect(outer_hwnd)
        if outer is None or visible is None or current is None:
            return False
        insets = (visible.left - outer.left, visible.top - outer.top,
                  outer.right - visible.right, outer.bottom - visible.bottom)
        border_limit = max(32, round(32 * window_dpi(outer_hwnd) / 96))
        if outer == current and all(0 <= inset <= border_limit for inset in insets):
            break
        if attempt == 0:
            _flush_compositor()
        else:
            return False
    if visible.width <= 1 or visible.height <= 1:
        return False
    left = area.bounds.left + (area.bounds.width - visible.width) // 2
    top = area.bounds.top + 20
    return move_window(outer_hwnd, outer.left + left - visible.left,
                       outer.top + top - visible.top)


def prepare_notification_window(hwnd: int) -> bool:
    """Prevent a passive toast from activating or entering Alt+Tab."""
    if not sys.platform.startswith("win"):
        return True
    from ctypes import wintypes
    api = ctypes.WinDLL("user32", use_last_error=True)
    get_style = api.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else api.GetWindowLongW
    set_style = api.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else api.SetWindowLongW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_style.restype = ctypes.c_ssize_t
    outer = root_window_handle(hwnd)
    style = get_style(outer, -20)
    ctypes.set_last_error(0)
    previous = set_style(outer, -20, (style | 0x08000000 | 0x80) & ~0x40000)
    return bool(previous or not ctypes.get_last_error())


def prepare_passthrough_window(hwnd: int) -> bool:
    """Make a withdrawn break window non-activating and mouse transparent.

    Call before mapping, for every native top-level. The caller must avoid Tk
    grabs and explicit focus changes and provide another way to end the break.
    """
    if not sys.platform.startswith("win") or not hwnd:
        return False
    from ctypes import wintypes
    api = ctypes.WinDLL("user32", use_last_error=True)
    get_style = api.GetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else api.GetWindowLongW
    set_style = api.SetWindowLongPtrW if ctypes.sizeof(ctypes.c_void_p) == 8 else api.SetWindowLongW
    get_style.argtypes = [wintypes.HWND, ctypes.c_int]
    get_style.restype = ctypes.c_ssize_t
    set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    set_style.restype = ctypes.c_ssize_t
    outer = root_window_handle(hwnd)
    if not outer:
        return False
    ctypes.set_last_error(0)
    style = get_style(outer, -20)
    if not style and ctypes.get_last_error():
        return False
    # LAYERED + TRANSPARENT lets mouse input reach windows underneath; the
    # NOACTIVATE style prevents activation on show and TOOLWINDOW hides Alt+Tab.
    wanted = (style | 0x80000 | 0x20 | 0x08000000 | 0x80) & ~0x40000
    ctypes.set_last_error(0)
    previous = set_style(outer, -20, wanted)
    if not previous and ctypes.get_last_error():
        return False
    ctypes.set_last_error(0)
    actual = get_style(outer, -20)
    if (actual & wanted) != wanted or (actual & 0x40000):
        return False
    set_layer = api.SetLayeredWindowAttributes
    set_layer.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
    set_layer.restype = wintypes.BOOL
    return bool(set_layer(outer, 0, 255, 0x2))  # LWA_ALPHA
