from __future__ import annotations

import ctypes
import sys
import threading
from contextlib import contextmanager
from ctypes import wintypes


_dll_directory_lock = threading.RLock()


def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetDllDirectoryW.argtypes = [wintypes.DWORD, wintypes.LPWSTR]
    kernel.GetDllDirectoryW.restype = wintypes.DWORD
    kernel.SetDllDirectoryW.argtypes = [wintypes.LPCWSTR]
    kernel.SetDllDirectoryW.restype = wintypes.BOOL
    return kernel


def _get_directory(kernel):
    # Retry if the required buffer size changes between the two API calls.
    for _ in range(3):
        ctypes.set_last_error(0)
        required = kernel.GetDllDirectoryW(0, None)
        if not required:
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)
            # Both NULL and an empty configured directory read as empty. Leave
            # this state untouched instead of guessing which one to restore.
            return None
        buffer = ctypes.create_unicode_buffer(required)
        ctypes.set_last_error(0)
        copied = kernel.GetDllDirectoryW(required, buffer)
        if copied and copied < required:
            return buffer.value
        if not copied:
            error = ctypes.get_last_error()
            if error:
                raise ctypes.WinError(error)
            return None
    raise OSError("DLL directory changed repeatedly while reading it")


@contextmanager
def external_launch_environment():
    """Temporarily restore Windows' default DLL search for a child launch.

    This setting is process-wide; the lock serializes users of this context.
    Other threads outside this context can still load DLLs while it is active.
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        yield
        return
    with _dll_directory_lock:
        kernel = _kernel32()
        previous = _get_directory(kernel)
        if previous is None:
            yield
            return
        if not kernel.SetDllDirectoryW(None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            if not kernel.SetDllDirectoryW(previous):
                raise ctypes.WinError(ctypes.get_last_error())
