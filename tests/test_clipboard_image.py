from __future__ import annotations

import ctypes
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image
from breakkeeper import win_utils


class Function:
    def __init__(self, callback):
        self.callback = callback
        self.argtypes = self.restype = None

    def __call__(self, *args):
        return self.callback(*args)


class ClipboardAPI:
    def __init__(self):
        self.buffers = {}
        self.freed = []
        self.submitted = []
        self.opened = []
        self.destroyed = []
        self.closed = 0
        self.fail_format = None
        self.open_failures = 0
        self.valid = {123}
        self.user = SimpleNamespace(**{name: Function(getattr(self, name)) for name in (
            "IsWindow", "CreateWindowExW", "DestroyWindow", "OpenClipboard", "EmptyClipboard",
            "CloseClipboard", "RegisterClipboardFormatW", "SetClipboardData")})
        self.kernel = SimpleNamespace(**{name: Function(getattr(self, name)) for name in (
            "GlobalAlloc", "GlobalLock", "GlobalUnlock", "GlobalFree")})

    def IsWindow(self, hwnd): return hwnd in self.valid
    def CreateWindowExW(self, *args): return 456
    def DestroyWindow(self, hwnd): self.destroyed.append(hwnd); return 1
    def OpenClipboard(self, hwnd):
        self.opened.append(hwnd)
        if self.open_failures:
            self.open_failures -= 1
            return 0
        return 1
    def EmptyClipboard(self): return 1
    def CloseClipboard(self): self.closed += 1; return 1
    def RegisterClipboardFormatW(self, name): return 0xC100 if name == "PNG" else 0
    def SetClipboardData(self, fmt, handle):
        if fmt == self.fail_format: return 0
        self.submitted.append((fmt, handle, bytes(self.buffers[handle])))
        return handle
    def GlobalAlloc(self, flags, size):
        self.assert_moveable = flags
        buf = ctypes.create_string_buffer(size)
        handle = ctypes.addressof(buf)
        self.buffers[handle] = buf
        return handle
    def GlobalLock(self, handle): return handle
    def GlobalUnlock(self, handle): return 1
    def GlobalFree(self, handle): self.freed.append(handle); return 0


@unittest.skipUnless(win_utils.IS_WINDOWS, "Windows implementation")
class ClipboardImageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "image.png"
        Image.new("RGBA", (8, 5), (8, 77, 33, 129)).save(self.path)
        self.api = ClipboardAPI()
        patch = mock.patch.object(win_utils.ctypes, "windll", SimpleNamespace(user32=self.api.user, kernel32=self.api.kernel))
        patch.start()
        self.addCleanup(patch.stop)
        sleep = mock.patch.object(win_utils.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_png_exact_and_dib_with_temporary_owner(self):
        self.api.open_failures = 2
        self.assertTrue(win_utils.copy_image_to_clipboard(self.path))
        self.assertEqual(self.api.opened, [456, 456, 456])
        self.assertEqual([item[0] for item in self.api.submitted], [0xC100, 8])
        self.assertEqual(self.api.submitted[0][2], self.path.read_bytes())
        self.assertEqual(self.api.submitted[1][2], win_utils._image_file_to_dib_bytes(self.path))
        self.assertEqual(self.api.assert_moveable, 2)
        self.assertEqual(self.api.closed, 1)
        self.assertEqual(self.api.destroyed, [456])
        self.assertEqual(self.api.freed, [])
        self.assertEqual(self.api.user.OpenClipboard.argtypes, [win_utils.wintypes.HWND])
        self.assertIs(self.api.kernel.GlobalAlloc.restype, ctypes.c_void_p)

    def test_valid_owner_is_reused_and_invalid_gets_temporary(self):
        self.assertTrue(win_utils.copy_image_to_clipboard(self.path, owner_hwnd=123))
        self.assertEqual(self.api.opened, [123])
        self.assertEqual(self.api.destroyed, [])
        self.assertTrue(win_utils.copy_image_to_clipboard(self.path, owner_hwnd=999))
        self.assertEqual(self.api.opened[-1], 456)
        self.assertEqual(self.api.destroyed, [456])

    def test_failed_second_format_only_frees_untransferred_memory(self):
        self.api.fail_format = 8
        self.assertFalse(win_utils.copy_image_to_clipboard(self.path))
        self.assertEqual(len(self.api.submitted), 1)
        self.assertEqual(len(self.api.freed), 1)
        self.assertNotEqual(self.api.freed[0], self.api.submitted[0][1])
        self.assertEqual(self.api.closed, 1)
        self.assertEqual(self.api.destroyed, [456])

    def test_busy_clipboard_frees_both_without_emptying(self):
        self.api.open_failures = 5
        self.assertFalse(win_utils.copy_image_to_clipboard(self.path))
        self.assertEqual(len(self.api.opened), 5)
        self.assertEqual(len(self.api.freed), 2)
        self.assertEqual(self.api.closed, 0)
        self.assertEqual(self.api.destroyed, [456])
        self.assertEqual(self.api.submitted, [])


if __name__ == "__main__":
    unittest.main()
