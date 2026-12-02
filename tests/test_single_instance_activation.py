from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from breakkeeper.app_paths import SingleInstanceLock
from test_source_startup import load_entrypoint


class ActivationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows named event")
    def test_rapid_real_process_opens_signal_owner_without_second_tk(self):
        app = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            owner = SingleInstanceLock(Path(directory) / "eplecy" / "Przerywnik" / "app.lock")
            self.assertTrue(owner.acquire())
            children = []
            try:
                script = '''
import sys
from pathlib import Path
app = Path(sys.argv[1])
sys.path[:0] = [str(app), str(app / 'tests'), str(app / '.runtime/venv-py3148/Lib/site-packages')]
from test_source_startup import load_entrypoint
from unittest import mock
entry = load_entrypoint()
entry.ensure_venv = lambda: None
with mock.patch('tkinter.Tk', side_effect=AssertionError('second GUI')):
    raise SystemExit(entry._run([]))
'''
                env = dict(os.environ, LOCALAPPDATA=directory)
                for _ in range(8):
                    children.append(subprocess.Popen([sys.executable, '-B', '-S', '-c', script, str(app)],
                        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                        creationflags=0x08000000))
                for child in children:
                    stdout, stderr = child.communicate(timeout=15)
                    self.assertEqual(child.returncode, 0, stdout + stderr)
                self.assertTrue(owner.consume_activation())
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
                owner.release()

    @unittest.skipUnless(os.name == "nt", "Windows named event")
    def test_profile_owner_receives_coalesced_opens_and_releases_event_on_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "app.lock"
            owner, second = SingleInstanceLock(path), SingleInstanceLock(path)
            other = SingleInstanceLock(Path(directory) / "portable" / "app.lock")
            self.assertTrue(owner.acquire())
            try:
                self.assertFalse(second.acquire())
                for _ in range(10):
                    self.assertTrue(second.request_activation())
                self.assertTrue(owner.consume_activation())
                self.assertFalse(owner.consume_activation())
                self.assertFalse(other.request_activation(timeout=0))
            finally:
                owner.release()
            self.assertFalse(second.request_activation(timeout=0))
            self.assertTrue(second.acquire())
            try:
                self.assertFalse(second.consume_activation())
            finally:
                second.release()

    def test_poll_preserves_modal_and_suppresses_activation_during_handoff_or_close(self):
        lock = SingleInstanceLock()
        root, modal = mock.Mock(), mock.Mock()
        root.grab_current.return_value = modal
        app = SimpleNamespace(root=root, _closing=False, _updating=False, show_window=mock.Mock())
        with mock.patch.object(lock, "consume_activation", return_value=True):
            lock.watch_activation(app)
            app.show_window.assert_called_once()
            modal.lift.assert_called_once()
            modal.focus_force.assert_called_once()
            app._updating = True
            root.after.call_args.args[1]()
            app.show_window.assert_called_once()
            app._closing = True
            root.after.reset_mock()
            lock.watch_activation(app)
            root.after.assert_not_called()

    def test_duplicate_entry_does_not_initialize_profile_or_construct_tk(self):
        entry = load_entrypoint()
        lock = mock.Mock()
        lock.acquire.return_value = False
        with mock.patch.object(entry, "ensure_venv"), mock.patch(
            "breakkeeper.app_paths.SingleInstanceLock", return_value=lock
        ), mock.patch("breakkeeper.maintenance.recover_and_initialize") as recover, mock.patch(
            "tkinter.Tk", side_effect=AssertionError("second GUI")
        ), mock.patch("breakkeeper.maintenance.assert_no_pending_update") as pending:
            self.assertEqual(entry._run([]), 0)
        lock.request_activation.assert_called_once()
        recover.assert_not_called()
        pending.assert_called_once()

    def test_transient_tk_failure_keeps_activation_poll_running(self):
        import tkinter as tk
        lock = SingleInstanceLock()
        root = mock.Mock()
        app = SimpleNamespace(root=root, _closing=False, _updating=False, show_window=mock.Mock())
        with mock.patch.object(lock, "consume_activation", side_effect=[tk.TclError("transient"), True]), mock.patch(
            "breakkeeper.logging_utils.log_error"
        ) as log:
            lock.watch_activation(app)
            root.after.call_args.args[1]()
        log.assert_called_once()
        app.show_window.assert_called_once()

    def test_active_wizard_is_revealed_without_building_the_panel(self):
        lock = SingleInstanceLock()
        root, wizard = mock.Mock(), mock.Mock()
        app = SimpleNamespace(root=root, first_run_wizard=wizard, _closing=False,
                              _updating=False, show_window=mock.Mock())
        with mock.patch.object(lock, "consume_activation", return_value=True):
            lock.watch_activation(app)
        app.show_window.assert_not_called()
        wizard.deiconify.assert_called_once()
        wizard.focus_force.assert_called_once()
