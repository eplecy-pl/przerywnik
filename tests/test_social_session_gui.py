"""Opt-in: run on a private desktop; clipboard and dialogs are mocked."""
import datetime as dt
import hashlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import customtkinter as ctk
from breakkeeper.brand_profile import BrandProfile
from breakkeeper.ui import BreakEnforcerApp


@unittest.skipUnless(os.environ.get("PRZERYWNIK_PRIVATE_GUI_QA") == "1", "requires isolated private desktop")
class ShareSessionGuiTests(unittest.TestCase):
    def test_async_session_snapshot_clipboard_and_failures(self):
        root = ctk.CTk()
        root.withdraw()
        app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.root = root
        app.brand = BrandProfile({})
        app._closing = False
        app._read_only_profile = False
        week = dt.date.today().isocalendar()
        key = f"{week.year}-W{week.week:02d}"
        stats = {"weekly": {key: {"breaks_completed": 3, "minutes": 6}},
                 "break_day_streak": 1, "total_breaks_completed": 4}
        app.stats = mock.Mock()
        app.stats.save_error = ""
        app.stats.snapshot.return_value = stats
        app.stats_overview = ctk.CTkFrame(root)
        app.share_status_lbl = ctk.CTkLabel(app.stats_overview, text="")
        app.share_textbox = ctk.CTkTextbox(app.stats_overview)
        app.share_preview_lbl = ctk.CTkLabel(app.stats_overview, text="")

        def wait_ready():
            deadline = time.monotonic() + 10
            while getattr(app, "_share_pending_snapshot", None) is not None and time.monotonic() < deadline:
                root.update()
                time.sleep(0.01)
            root.update()
            self.assertIsNone(app._share_pending_snapshot)

        try:
            with tempfile.TemporaryDirectory() as folder, \
                 mock.patch("breakkeeper.share_view.SHARE_DIR", Path(folder)), \
                 mock.patch("breakkeeper.share_view.log_error"):
                app._start_share_prepare()
                wait_ready()
                app.stats.mark_share_exported.assert_not_called()
                original = app.share_textbox.get("1.0", "end-1c")
                stats["weekly"][key]["breaks_completed"] = 999
                app._randomize_share_text()
                current = app.share_textbox.get("1.0", "end-1c")
                self.assertNotEqual(original, current)
                self.assertIn("3", current)
                self.assertNotIn("999", current)
                # Restore the data so the queued action uses the frozen preview.
                stats["weekly"][key]["breaks_completed"] = 3
                with mock.patch.object(root, "clipboard_clear"), mock.patch.object(root, "clipboard_append") as copy:
                    self.assertTrue(app._copy_share_text())
                    copy.assert_called_once_with(current)
                with mock.patch("breakkeeper.share_view.copy_image_to_clipboard", return_value=True) as image_copy:
                    app._queue_share_action(app._copy_share_image)
                    wait_ready()
                    path = app._share_image_path
                    digest = hashlib.sha256(path.read_bytes()).digest()
                    image_copy.assert_called_once_with(path, owner_hwnd=root.winfo_id())
                    self.assertEqual(app.stats.mark_share_exported.call_count, 1)
                    self.assertEqual(current, app.share_textbox.get("1.0", "end-1c"))
                with mock.patch("breakkeeper.share_view.copy_image_to_clipboard", return_value=False):
                    app._queue_share_action(app._copy_share_image)
                    self.assertIn("Nie udało się", app.share_status_lbl.cget("text"))
                with mock.patch("breakkeeper.share_view.filedialog.asksaveasfilename", return_value=str(Path(folder) / "out.png")), \
                     mock.patch("breakkeeper.share_view.shutil.copyfile", side_effect=OSError("test")):
                    app._queue_share_action(app._save_share_image)
                    self.assertIn("Nie udało się", app.share_status_lbl.cget("text"))
                self.assertEqual(digest, hashlib.sha256(path.read_bytes()).digest())
                app.stats.mark_share_exported.side_effect = OSError("counter")
                stats["total_breaks_completed"] = 5
                with mock.patch("breakkeeper.share_view.copy_image_to_clipboard", return_value=True) as image_copy:
                    app._queue_share_action(app._copy_share_image)
                    wait_ready()
                    image_copy.assert_called_once()
                    self.assertIn("licznik", app.share_status_lbl.cget("text"))
                    self.assertTrue(app._share_image_path.is_file())
        finally:
            for job in root.tk.call("after", "info"):
                root.tk.call("after", "cancel", job)
            root.destroy()
