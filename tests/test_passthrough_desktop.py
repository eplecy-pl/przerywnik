"""Exercise native input on a disposable Windows runner's active desktop."""

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from PIL import ImageGrab

from test_status_panel import status_app


TARGET = r"""
import json, pathlib, sys, tkinter as tk
folder = pathlib.Path(sys.argv[1])
root = tk.Tk()
root.title('Przerywnik input target')
root.geometry('240x120+64+64')
entry = tk.Entry(root, bg='#FF00FF', font=('Segoe UI', 22))
entry.pack(expand=True, fill='both')
entry.bind('<ButtonPress-1>', lambda event: (folder / 'click').touch())
entry.bind('<KeyPress>', lambda event: (folder / 'key').write_text(event.char, encoding='utf-8'))
root.update()
entry.focus_force()
root.update()
coords = [entry.winfo_rootx() + 30, entry.winfo_rooty() + 30]
(folder / 'target.tmp').write_text(json.dumps([int(root.wm_frame(), 0), *coords]))
(folder / 'target.tmp').replace(folder / 'target')
root.mainloop()
"""


@unittest.skipUnless(
    sys.platform == "win32"
    and os.environ.get("GITHUB_ACTIONS") == "true"
    and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    and os.environ.get("GITHUB_REPOSITORY") == "eplecy-pl/przerywnik"
    and os.environ.get("PRZERYWNIK_NATIVE_DESKTOP_TEST") == "1",
    "Native desktop input is reserved for the disposable GitHub runner",
)
class PassthroughDesktopTests(unittest.TestCase):
    def wait_for(self, root, condition, message):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            root.update()
            if condition():
                return
            time.sleep(0.02)
        self.fail(message)

    def test_full_overlay_hides_target_but_preserves_foreground_and_input(self):
        native = ctypes.WinDLL("user32", use_last_error=True)
        native.GetForegroundWindow.restype = wintypes.HWND
        native.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
        native.mouse_event.argtypes = [wintypes.DWORD] * 4 + [ctypes.c_size_t]
        native.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
        behavior = {"full_pass_through_break": True}
        with status_app(prepare_settings=False, initial_config={"behavior": behavior}) as app, \
                tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            target = subprocess.Popen([sys.executable, "-c", TARGET, directory])
            try:
                self.wait_for(app.root, (folder / "target").exists, "Target did not open")
                hwnd, x, y = json.loads((folder / "target").read_text())
                self.wait_for(app.root, lambda: native.GetForegroundWindow() == hwnd, "Target did not get foreground")
                bounds = (x, y, x + 1, y + 1)

                def target_visible():
                    return ImageGrab.grab(bbox=bounds, include_layered_windows=True).getpixel((0, 0)) == (255, 0, 255)

                self.wait_for(app.root, target_visible, "Target pixels were not visible before the break")
                app.trigger_break()
                self.assertTrue(app.break_windows, "The full cover could not start")
                self.wait_for(app.root, lambda: not target_visible(), "Full overlay did not cover the target pixels")
                self.assertEqual(native.GetForegroundWindow(), hwnd)

                self.assertTrue(native.SetCursorPos(x, y))
                native.mouse_event(0x0002, 0, 0, 0, 0)
                native.mouse_event(0x0004, 0, 0, 0, 0)
                self.wait_for(app.root, (folder / "click").exists, "Target did not receive the click through the overlay")
                native.keybd_event(ord("Z"), 0, 0, 0)
                native.keybd_event(ord("Z"), 0, 0x0002, 0)
                key = folder / "key"
                self.wait_for(app.root, lambda: key.exists() and key.read_text().lower() == "z",
                              "Target did not receive the key through the overlay")
                self.assertEqual(native.GetForegroundWindow(), hwnd)
                shortcut = (0x11, 0x12, 0x10, 0x7A)  # Ctrl+Alt+Shift+F11
                for virtual_key in shortcut:
                    native.keybd_event(virtual_key, 0, 0, 0)
                for virtual_key in reversed(shortcut):
                    native.keybd_event(virtual_key, 0, 0x0002, 0)
                self.wait_for(app.root, lambda: not app.is_break, "The global shortcut did not postpone the break")
                self.wait_for(app.root, target_visible, "The target did not reappear after closing the break")
                self.assertEqual(native.GetForegroundWindow(), hwnd)
            finally:
                target.terminate()
                target.wait(timeout=10)
