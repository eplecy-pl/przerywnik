from __future__ import annotations

import ctypes
import logging
import sys
import threading
from collections.abc import Callable
from typing import Any

from PIL import Image


def signed_word(value: int) -> int:
    word = int(value) & 0xFFFF
    return word - 0x10000 if word & 0x8000 else word


class MenuItem:
    def __init__(
        self,
        text: str | Callable[["MenuItem"], str],
        action: Callable[["Icon", "MenuItem"], Any] | None,
        *,
        enabled: bool = True,
        default: bool = False,
    ) -> None:
        self.text = text
        self.action = action
        self.enabled = bool(enabled)
        self.default = bool(default)

    def label(self) -> str:
        value = self.text(self) if callable(self.text) else self.text
        return str(value).replace("&", "&&")[:120]


class Menu:
    SEPARATOR = object()

    def __init__(self, *items: MenuItem | object, state_key: object = None) -> None:
        self.items = tuple(items)
        # Immutable semantic mode, e.g. WORK/BREAK_ACTIVE/BREAK_READY/STOP.
        # Callers may recreate callbacks without changing this key.
        self.state_key = state_key

    def structure_key(self) -> tuple:
        return (self.state_key, tuple(
            ("item", None if callable(item.text) else str(item.text),
             item.enabled, item.default, item.action is not None)
            if isinstance(item, MenuItem) else ("separator",)
            for item in self.items if isinstance(item, MenuItem) or item is self.SEPARATOR
        ))


if not sys.platform.startswith("win"):

    class Icon:
        def __init__(self, name: str, image: Image.Image, title: str, menu: Menu,
                     *, on_system_event: Callable[[str], None] | None = None) -> None:
            self.name = name
            self.image = image
            self.title = title
            self.menu = menu
            self.visible = False
            self.ready_event = threading.Event()

        def run(self) -> None:
            self.ready_event.set()
            raise RuntimeError("Natywny zasobnik Przerywnika jest dostępny wyłącznie w Windows.")

        def stop(self) -> None:
            return

        def update_menu(self) -> None:
            return

else:
    from ctypes import wintypes

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(
        LRESULT,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HANDLE),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HANDLE),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HANDLE),
        ]

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HANDLE),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uTimeoutOrVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", GUID),
            ("hBalloonIcon", wintypes.HANDLE),
        ]

    class ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", wintypes.BOOL),
            ("xHotspot", wintypes.DWORD),
            ("yHotspot", wintypes.DWORD),
            ("hbmMask", wintypes.HBITMAP),
            ("hbmColor", wintypes.HBITMAP),
        ]

    class MENUITEMINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT), ("fMask", wintypes.UINT),
            ("fType", wintypes.UINT), ("fState", wintypes.UINT),
            ("wID", wintypes.UINT), ("hSubMenu", wintypes.HMENU),
            ("hbmpChecked", wintypes.HBITMAP), ("hbmpUnchecked", wintypes.HBITMAP),
            ("dwItemData", ctypes.c_size_t), ("dwTypeData", wintypes.LPWSTR),
            ("cch", wintypes.UINT), ("hbmpItem", wintypes.HBITMAP),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", ctypes.c_long),
            ("biHeight", ctypes.c_long),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.c_long),
            ("biYPelsPerMeter", ctypes.c_long),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
    wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
    wtsapi32.WTSRegisterSessionNotification.restype = wintypes.BOOL
    wtsapi32.WTSUnRegisterSessionNotification.argtypes = [wintypes.HWND]
    wtsapi32.WTSUnRegisterSessionNotification.restype = wintypes.BOOL

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = LRESULT
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
    user32.CreateIconIndirect.restype = wintypes.HANDLE
    user32.DestroyIcon.argtypes = [wintypes.HANDLE]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.BOOL]
    user32.SetMenuDefaultItem.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        ctypes.POINTER(wintypes.RECT),
    ]
    user32.TrackPopupMenu.restype = wintypes.UINT
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.SetMenuItemInfoW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.BOOL,
                                       ctypes.POINTER(MENUITEMINFOW)]
    user32.SetMenuItemInfoW.restype = wintypes.BOOL
    user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
    user32.SetTimer.restype = ctypes.c_size_t
    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL
    user32.EndMenu.argtypes = []
    user32.EndMenu.restype = wintypes.BOOL
    user32.RedrawWindow.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT),
                                    wintypes.HANDLE, wintypes.UINT]
    user32.RedrawWindow.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    gdi32.CreateBitmap.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.UINT,
        wintypes.LPVOID,
    ]
    gdi32.CreateBitmap.restype = wintypes.HBITMAP
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFOHEADER),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.DeleteObject.restype = wintypes.BOOL

    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_NULL = 0x0000
    WM_APP = 0x8000
    WM_TRAY = WM_APP + 41
    WM_UPDATE_TITLE = WM_APP + 42
    WM_UPDATE_MENU = WM_APP + 43
    WM_TIMER = 0x0113
    WM_ENTERIDLE = 0x0121
    MSGF_MENU = 2
    MENU_TIMER_ID = 1
    MENU_REFRESH_MS = 1000
    MIIM_STRING = 0x00000040
    RDW_INVALIDATE = 0x0001
    RDW_UPDATENOW = 0x0100
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_CONTEXTMENU = 0x007B
    WM_POWERBROADCAST = 0x0218
    WM_WTSSESSION_CHANGE = 0x02B1
    POWER_EVENTS = {4: "suspend", 6: "resume_automatic", 7: "resume", 18: "resume_automatic"}
    SESSION_EVENTS = {1: "connect", 2: "disconnect", 3: "connect", 4: "disconnect",
                      5: "logon", 6: "disconnect", 7: "lock", 8: "unlock"}
    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002
    NIM_SETFOCUS = 0x00000003
    NIM_SETVERSION = 0x00000004
    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004
    NIF_SHOWTIP = 0x00000080
    NOTIFYICON_VERSION_4 = 4
    NIN_SELECT = 0x0400
    NIN_KEYSELECT = 0x0401
    MF_STRING = 0x00000000
    MF_GRAYED = 0x00000001
    MF_SEPARATOR = 0x00000800
    TPM_RIGHTBUTTON = 0x0002
    TPM_RETURNCMD = 0x0100
    DIB_RGB_COLORS = 0
    BI_RGB = 0

    def _pil_image_to_hicon(source: Image.Image) -> wintypes.HANDLE:
        image = source.convert("RGBA").resize((32, 32), Image.Resampling.LANCZOS)
        color_bytes = image.tobytes("raw", "BGRA")
        bitmap_header = BITMAPINFOHEADER()
        bitmap_header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bitmap_header.biWidth = image.width
        bitmap_header.biHeight = -image.height
        bitmap_header.biPlanes = 1
        bitmap_header.biBitCount = 32
        bitmap_header.biCompression = BI_RGB
        bitmap_header.biSizeImage = len(color_bytes)
        color_pointer = ctypes.c_void_p()
        color_bitmap = gdi32.CreateDIBSection(
            None,
            ctypes.byref(bitmap_header),
            DIB_RGB_COLORS,
            ctypes.byref(color_pointer),
            None,
            0,
        )
        if not color_bitmap or not color_pointer:
            raise ctypes.WinError(ctypes.get_last_error())
        ctypes.memmove(color_pointer, color_bytes, len(color_bytes))
        mask_stride = ((image.width + 15) // 16) * 2
        mask_buffer = ctypes.create_string_buffer(mask_stride * image.height)
        mask_bitmap = gdi32.CreateBitmap(image.width, image.height, 1, 1, mask_buffer)
        if not mask_bitmap:
            gdi32.DeleteObject(color_bitmap)
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            info = ICONINFO(True, 0, 0, mask_bitmap, color_bitmap)
            icon_handle = user32.CreateIconIndirect(ctypes.byref(info))
            if not icon_handle:
                raise ctypes.WinError()
            return icon_handle
        finally:
            gdi32.DeleteObject(color_bitmap)
            gdi32.DeleteObject(mask_bitmap)

    class Icon:
        def __init__(self, name: str, image: Image.Image, title: str, menu: Menu,
                     *, on_system_event: Callable[[str], None] | None = None) -> None:
            self.name = str(name)
            self.image = image.copy()
            self._title = str(title)
            self.menu = menu
            self.visible = False
            self.ready_event = threading.Event()
            self._lock = threading.RLock()
            self._hwnd: int | None = None
            self._icon_handle: int | None = None
            self._nid: NOTIFYICONDATAW | None = None
            self._wndproc_ref: Any = None
            self._stop_requested = False
            self._class_name = f"PrzerywnikTray_{id(self):x}"
            self._taskbar_created_message = 0
            self._version4 = False
            self._on_system_event = on_system_event
            self.session_notifications_registered = False
            self._active_popup: int | None = None
            self._popup_window: int | None = None
            self._menu_timer_running = False
            self._menu_labels: dict[int, tuple[MenuItem, str]] = {}
            self._active_menu_key: tuple | None = None
            self._menu_invalidated = False

        @property
        def title(self) -> str:
            return self._title

        @title.setter
        def title(self, value: str) -> None:
            with self._lock:
                self._title = str(value)
                if self._hwnd:
                    user32.PostMessageW(self._hwnd, WM_UPDATE_TITLE, 0, 0)

        def _notify_data(self, hwnd: int, icon_handle: int) -> NOTIFYICONDATAW:
            data = NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            data.hWnd = hwnd
            data.uID = 1
            data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP
            data.uCallbackMessage = WM_TRAY
            data.hIcon = icon_handle
            data.szTip = self._title[:127]
            return data

        def _add_icon(self) -> bool:
            if self._nid is None:
                return False
            added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid)))
            if not added:
                self.visible = False
                return False
            self._nid.uTimeoutOrVersion = NOTIFYICON_VERSION_4
            self._version4 = bool(shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(self._nid)))
            self.visible = True
            return True

        def _remove_icon(self) -> None:
            if self._nid is not None and self.visible:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            self.visible = False

        def _default_item(self) -> MenuItem | None:
            for item in self.menu.items:
                if isinstance(item, MenuItem) and item.default and item.enabled and item.action is not None:
                    return item
            return None

        def _invoke(self, item: MenuItem | None) -> None:
            if item is None or not item.enabled or item.action is None:
                return
            try:
                item.action(self, item)
            except Exception:
                return

        def _show_menu(self, anchor: tuple[int, int] | None = None) -> None:
            if self._active_popup or self._stop_requested:
                return
            popup = user32.CreatePopupMenu()
            if not popup:
                return
            command_map: dict[int, MenuItem] = {}
            selected = 0
            menu = self.menu
            menu_key = menu.structure_key()
            self._menu_invalidated = False
            try:
                command_id = 1001
                default_id = 0
                for item in menu.items:
                    if item is Menu.SEPARATOR:
                        user32.AppendMenuW(popup, MF_SEPARATOR, 0, None)
                        continue
                    if not isinstance(item, MenuItem):
                        continue
                    flags = MF_STRING | (0 if item.enabled else MF_GRAYED)
                    label = item.label()
                    user32.AppendMenuW(popup, flags, command_id, label)
                    if callable(item.text):
                        self._menu_labels[command_id] = (item, label)
                    command_map[command_id] = item
                    if item.default:
                        default_id = command_id
                    command_id += 1
                if default_id:
                    user32.SetMenuDefaultItem(popup, default_id, False)
                if anchor is None:
                    point = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(point))
                    anchor = (point.x, point.y)
                user32.SetForegroundWindow(self._hwnd)
                self._active_popup = popup
                self._active_menu_key = menu_key
                # TrackPopupMenu owns a nested message loop on this thread.
                # A window timer continues there without a polling worker.
                if self._menu_labels:
                    self._menu_timer_running = bool(user32.SetTimer(
                        self._hwnd, MENU_TIMER_ID, MENU_REFRESH_MS, None))
                    if not self._menu_timer_running:
                        logging.getLogger(__name__).warning(
                            "Nie udało się uruchomić odświeżania menu (WinError %s).",
                            ctypes.get_last_error())
                selected = user32.TrackPopupMenu(
                    popup,
                    TPM_RIGHTBUTTON | TPM_RETURNCMD,
                    anchor[0],
                    anchor[1],
                    0,
                    self._hwnd,
                    None,
                )
                user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
                if self._nid is not None:
                    shell32.Shell_NotifyIconW(NIM_SETFOCUS, ctypes.byref(self._nid))
            finally:
                self._stop_menu_timer()
                self._active_popup = None
                self._active_menu_key = None
                self._popup_window = None
                self._menu_labels.clear()
                user32.DestroyMenu(popup)
                if self._stop_requested and self._hwnd:
                    user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            if (not self._stop_requested and not self._menu_invalidated
                    and menu_key == self.menu.structure_key()):
                self._invoke(command_map.get(int(selected)))

        def _stop_menu_timer(self) -> None:
            if self._menu_timer_running:
                user32.KillTimer(self._hwnd, MENU_TIMER_ID)
                self._menu_timer_running = False

        def _refresh_menu_labels(self) -> None:
            """Run on the tray thread; label callbacks must never access Tk."""
            if not self._active_popup or self._stop_requested:
                return
            if self._active_menu_key != self.menu.structure_key():
                # A work/break/STOP transition must not leave obsolete actions
                # selectable. The owner thread closes this menu; the next open
                # builds the current structure. Countdown-only updates stay put.
                self._menu_invalidated = True
                self._stop_menu_timer()
                user32.EndMenu()
                return
            changed = False
            for command_id, (item, previous) in tuple(self._menu_labels.items()):
                try:
                    label = item.label()
                    if label == previous:
                        continue
                    info = MENUITEMINFOW()
                    info.cbSize = ctypes.sizeof(info)
                    info.fMask = MIIM_STRING  # Preserve enabled/default/highlight state.
                    info.dwTypeData = label
                    if not user32.SetMenuItemInfoW(
                            self._active_popup, command_id, False, ctypes.byref(info)):
                        raise ctypes.WinError(ctypes.get_last_error())
                    self._menu_labels[command_id] = (item, label)
                    changed = True
                except Exception:
                    logging.getLogger(__name__).exception("Nie udało się odświeżyć pozycji menu.")
            if changed and self._popup_window:
                # WM_ENTERIDLE supplies this popup's HWND. Repaint without
                # background erasure, closing/reopening or changing selection.
                user32.RedrawWindow(self._popup_window, None, None,
                                    RDW_INVALIDATE | RDW_UPDATENOW)

        def _window_proc(self, hwnd, message, wparam, lparam):  # noqa: ANN001
            try:
                if message == WM_ENTERIDLE and int(wparam) == MSGF_MENU:
                    if self._active_popup:
                        self._popup_window = int(lparam) or None
                    return 0
                if message == WM_TIMER and int(wparam) == MENU_TIMER_ID:
                    if self._menu_timer_running:
                        self._refresh_menu_labels()
                    return 0
                if message == WM_UPDATE_MENU:
                    self._refresh_menu_labels()
                    return 0
                if message in {WM_POWERBROADCAST, WM_WTSSESSION_CHANGE}:
                    events = POWER_EVENTS if message == WM_POWERBROADCAST else SESSION_EVENTS
                    event = events.get(int(wparam))
                    if event and self._on_system_event is not None:
                        self._on_system_event(event)
                    return 1 if message == WM_POWERBROADCAST else 0
                if message == WM_TRAY:
                    event = int(lparam) & 0xFFFF
                    activation_events = (NIN_SELECT, NIN_KEYSELECT) if self._version4 else (WM_LBUTTONUP,)
                    context_events = (WM_CONTEXTMENU,) if self._version4 else (WM_RBUTTONUP,)
                    if event in activation_events:
                        self._invoke(self._default_item())
                    elif event in context_events:
                        anchor = None
                        if self._version4:
                            anchor = (signed_word(int(wparam)), signed_word(int(wparam) >> 16))
                        self._show_menu(anchor)
                    return 0
                if message == WM_UPDATE_TITLE:
                    if self._nid is not None and self.visible:
                        with self._lock:
                            self._nid.szTip = self._title[:127]
                        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
                    return 0
                if self._taskbar_created_message and message == self._taskbar_created_message:
                    self._add_icon()
                    return 0
                if message == WM_CLOSE:
                    self._stop_requested = True
                    self._stop_menu_timer()
                    if self._active_popup:
                        user32.EndMenu()
                        return 0  # Destroy the owner after TrackPopupMenu unwinds.
                    self._unregister_session_notifications(hwnd)
                    user32.DestroyWindow(hwnd)
                    return 0
                if message == WM_DESTROY:
                    self._stop_menu_timer()
                    self._remove_icon()
                    user32.PostQuitMessage(0)
                    return 0
            except Exception:
                return 0
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        def run(self) -> None:
            instance = kernel32.GetModuleHandleW(None)
            self._taskbar_created_message = user32.RegisterWindowMessageW("TaskbarCreated")
            self._wndproc_ref = WNDPROC(self._window_proc)
            window_class = WNDCLASSEXW()
            window_class.cbSize = ctypes.sizeof(WNDCLASSEXW)
            window_class.lpfnWndProc = self._wndproc_ref
            window_class.hInstance = instance
            window_class.lpszClassName = self._class_name
            atom = user32.RegisterClassExW(ctypes.byref(window_class))
            if not atom:
                self.ready_event.set()
                raise ctypes.WinError()
            hwnd = user32.CreateWindowExW(
                0,
                self._class_name,
                self.name,
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                instance,
                None,
            )
            if not hwnd:
                user32.UnregisterClassW(self._class_name, instance)
                self.ready_event.set()
                raise ctypes.WinError()
            self._hwnd = hwnd
            try:
                if self._on_system_event is not None:
                    self.session_notifications_registered = bool(
                        wtsapi32.WTSRegisterSessionNotification(hwnd, 0))  # This session only.
                    if not self.session_notifications_registered:
                        logging.getLogger(__name__).warning(
                            "Nie udało się zarejestrować zdarzeń sesji Windows; "
                            "reset po samym odblokowaniu jest niedostępny (WinError %s).",
                            ctypes.get_last_error())
                self._icon_handle = _pil_image_to_hicon(self.image)
                self._nid = self._notify_data(hwnd, self._icon_handle)
                if not self._add_icon():
                    # The existing window remains the lifecycle event owner.
                    # A missing notification icon must not disable power/WTS.
                    logging.getLogger(__name__).warning(
                        "Ikona zasobnika jest niedostępna; nasłuch zdarzeń Windows pozostaje aktywny.")
                self.ready_event.set()
                if self._stop_requested:
                    user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
                message = wintypes.MSG()
                while True:
                    result = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                    if result == -1:
                        raise ctypes.WinError(ctypes.get_last_error())
                    if result == 0:
                        break
                    user32.TranslateMessage(ctypes.byref(message))
                    user32.DispatchMessageW(ctypes.byref(message))
            finally:
                self._stop_menu_timer()
                self._remove_icon()
                self.ready_event.set()
                self._unregister_session_notifications(hwnd)
                if self._hwnd and user32.IsWindow(self._hwnd):
                    user32.DestroyWindow(self._hwnd)
                if self._icon_handle:
                    user32.DestroyIcon(self._icon_handle)
                user32.UnregisterClassW(self._class_name, instance)
                self._hwnd = None

        def _unregister_session_notifications(self, hwnd: int) -> None:
            if self.session_notifications_registered:
                wtsapi32.WTSUnRegisterSessionNotification(hwnd)
                self.session_notifications_registered = False

        def stop(self) -> None:
            self._stop_requested = True
            hwnd = self._hwnd
            if hwnd:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

        def update_menu(self) -> None:
            """Request an in-place refresh; callbacks read thread-safe snapshots.

            No work or messages are scheduled while the popup is closed.
            A changed state_key/structure closes an open popup safely; otherwise
            only dynamic strings change. New structure appears on the next open.
            """
            hwnd = self._hwnd
            if hwnd and self._active_popup and not self._stop_requested:
                user32.PostMessageW(hwnd, WM_UPDATE_MENU, 0, 0)
