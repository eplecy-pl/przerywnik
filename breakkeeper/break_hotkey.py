"""A temporary, system-registered way to leave a click-through break."""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
from ctypes import wintypes

HOTKEY_LABEL = "Ctrl + Alt + Shift + F11"
HOTKEY_VK = 0x7A


class BreakHotkey:
    """Register a shortcut only while the full cover is active."""

    def __init__(self) -> None:
        self.ready = threading.Event()
        self.stopping = threading.Event()
        self.pressed = queue.SimpleQueue()
        self.registered = False
        self.thread_id = 0
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        self.thread.start()
        if not self.ready.wait(2):
            self.stop()
            return False
        return self.registered and self.thread.is_alive() and not self.stopping.is_set()

    def _run(self) -> None:
        user = ctypes.WinDLL("user32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentThreadId.restype = wintypes.DWORD
        user.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user.RegisterHotKey.restype = wintypes.BOOL
        user.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user.GetMessageW.restype = ctypes.c_int
        self.thread_id = kernel.GetCurrentThreadId()
        try:
            if self.stopping.is_set():
                return
            self.registered = bool(user.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x0004 | 0x4000, HOTKEY_VK))
            self.ready.set()
            if not self.registered or self.stopping.is_set():
                return
            msg = wintypes.MSG()
            while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312 and msg.wParam == 1:
                    self.pressed.put(True)
        finally:
            if self.registered:
                user.UnregisterHotKey(None, 1)
            self.ready.set()

    def consume(self) -> bool:
        try:
            self.pressed.get_nowait()
            return True
        except queue.Empty:
            return False

    def stop(self) -> None:
        self.stopping.set()
        if self.thread_id and self.thread.is_alive():
            user = ctypes.WinDLL("user32", use_last_error=True)
            user.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)
            self.thread.join(timeout=2)
