"""Native source-only proof of exact pin inheritance and non-killing recovery."""
import ctypes
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import uuid

from breakkeeper import update_process as process_api
from breakkeeper import windows_trust


GUI = """
import pathlib,sys,time
release=pathlib.Path(sys.argv[1])
deadline=time.monotonic()+20
while not release.exists() and time.monotonic()<deadline:
    time.sleep(.01)
"""

HELPER = """
import json,pathlib,sys,time,uuid
sys.path.insert(0,sys.argv[1])
from breakkeeper.update_process import OwnedProcess,current_identity
root=pathlib.Path(sys.argv[2])
gui=OwnedProcess.launch([sys.executable,'-B','-S','-c',sys.argv[3],str(root/'gui.release')],root,uuid.uuid4().hex)
identity=gui.identity.to_dict()
gui.detach_after_commit()
gui.close()
(root/'ready.json').write_text(json.dumps({'helper':current_identity().to_dict(),'gui':identity}))
deadline=time.monotonic()+15
while not (root/'helper.release').exists() and time.monotonic()<deadline:
    time.sleep(.01)
"""

CONTROLLER = """
import ctypes,pathlib,sys,time,uuid
from ctypes import wintypes
sys.path.insert(0,sys.argv[1])
from breakkeeper.update_process import OwnedProcess
from breakkeeper.windows_trust import _open_readonly_file,_close_readonly_file
root=pathlib.Path(sys.argv[2])
pin=_open_readonly_file(root/'pinned.dat')
extra=_open_readonly_file(root/'unrelated.dat')
kernel=ctypes.WinDLL('kernel32',use_last_error=True)
kernel.SetHandleInformation.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.DWORD]
kernel.SetHandleInformation.restype=wintypes.BOOL
if not kernel.SetHandleInformation(extra,1,1):
    raise RuntimeError('could not make unrelated test handle inheritable')
owned=None
try:
    owned=OwnedProcess.launch_recovery([sys.executable,'-B','-S','-c',sys.argv[3],sys.argv[1],str(root),sys.argv[4]],root,sys.argv[5],pinned_handles=[pin])
    deadline=time.monotonic()+10
    while not (root/'ready.json').exists() and time.monotonic()<deadline:
        time.sleep(.01)
    if not (root/'ready.json').exists():
        raise RuntimeError('helper failed to report readiness')
    if owned.wait(.01) is not None:
        raise RuntimeError('helper exited before controller timeout')
finally:
    if owned is not None:
        owned.close()
    _close_readonly_file(extra)
    _close_readonly_file(pin)
"""


@unittest.skipUnless(sys.platform == "win32", "requires native Windows handle inheritance")
class NativeRecoveryProcessTests(unittest.TestCase):
    def wait_exited(self, identity, seconds=5):
        deadline = time.monotonic() + seconds
        while process_api.inspect_identity(identity) != "exited" and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(process_api.inspect_identity(identity), "exited")

    def test_controller_exit_preserves_helper_pins_and_committed_gui_without_pin_leak(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            pinned = root / "pinned.dat"
            unrelated = root / "unrelated.dat"
            pinned.write_bytes(b"trusted runtime bytes")
            unrelated.write_bytes(b"unrelated handle must not inherit")
            identities = None
            try:
                # Use the interpreter itself, avoiding the venv redirector.
                python = process_api.current_identity().image_absolute
                module_root = Path(process_api.__file__).resolve().parents[1]
                nonce = uuid.uuid4().hex
                # Waiting on the controller itself must not wait for inherited
                # console/stdio pipe EOF from deliberately surviving children.
                log = root / "controller.log"
                with log.open("w", encoding="utf-8") as output:
                    result = subprocess.run([python, "-B", "-S", "-c", CONTROLLER,
                                             str(module_root), str(root), HELPER, GUI, nonce],
                                            stdout=output, stderr=output, timeout=15)
                self.assertEqual(result.returncode, 0, log.read_text(encoding="utf-8"))
                identities = json.loads((root / "ready.json").read_text())
                self.assertEqual(process_api.inspect_identity(identities["helper"]), "running")
                self.assertEqual(process_api.inspect_identity(identities["gui"]), "running")
                # No creator handle remains. The assigned child must keep the
                # named Job alive, atomically blocking another controller even
                # before an old helper has written its journal identity.
                self.assertEqual(process_api.inspect_job(nonce), "running")
                temporary_pin = windows_trust._open_readonly_file(pinned)
                try:
                    with self.assertRaisesRegex(process_api.UpdateProcessError, "already exists"):
                        process_api.OwnedProcess.launch_recovery(
                            [python, "-B", "-S", "-c", "raise RuntimeError('second helper must not execute')"],
                            root, nonce, pinned_handles=[temporary_pin])
                finally:
                    windows_trust._close_readonly_file(temporary_pin)
                # Parent has exited and closed every original/duplicate/job.
                # Only the child's inherited same-file-object pin can deny it.
                with self.assertRaises(OSError):
                    with pinned.open("r+b"):
                        pass
                with self.assertRaises(OSError):
                    pinned.rename(root / "substituted.dat")
                with unrelated.open("r+b") as stream:
                    stream.write(b"not inherited")
                (root / "helper.release").write_text("exit")
                self.wait_exited(identities["helper"])
                self.assertEqual(process_api.inspect_job(nonce), "exited", "helper exit must release the last named Job handle")
                self.assertEqual(process_api.inspect_identity(identities["gui"]), "running")
                # The old helper's default R8 GUI launch inherited no pin:
                # helper exit releases it even while committed GUI stays alive.
                with pinned.open("r+b") as stream:
                    stream.write(b"replacement now allowed")
                moved = pinned.rename(root / "released.dat")
                moved.rename(pinned)
            finally:
                (root / "helper.release").write_text("exit")
                (root / "gui.release").write_text("exit")
                if identities is not None:
                    self.wait_exited(identities["helper"])
                    self.wait_exited(identities["gui"])

    def test_createprocess_failure_closes_only_duplicate_pins_and_never_executes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file = root / "pinned.dat"
            file.write_bytes(b"pin")
            original = windows_trust._open_readonly_file(file)
            duplicates = []
            kernel = process_api._kernel32()
            process_api._set_prototypes(kernel)
            real_duplicate = kernel.DuplicateHandle
            def duplicate(*args):
                result = real_duplicate(*args)
                if result:
                    duplicates.append(args[3]._obj.value)
                return result
            try:
                with mock.patch.object(process_api, "_kernel32", return_value=kernel), \
                     mock.patch.object(kernel, "DuplicateHandle", side_effect=duplicate), \
                     mock.patch.object(kernel, "CreateProcessW", return_value=False) as create:
                    with self.assertRaises(process_api.UpdateProcessError):
                        process_api.OwnedProcess.launch_recovery(
                            [sys.executable, "-B", "-S", "-c", "raise RuntimeError('must not run')"],
                            root, uuid.uuid4().hex, pinned_handles=[original])
                    create.assert_called_once()
                self.assertEqual(len(duplicates), 2, "only one file pin and one own Job duplicate")
                kernel.GetHandleInformation.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
                kernel.GetHandleInformation.restype = wintypes.BOOL
                flags = wintypes.DWORD()
                for duplicate_handle in duplicates:
                    self.assertFalse(kernel.GetHandleInformation(duplicate_handle, ctypes.byref(flags)))
                self.assertTrue(kernel.GetHandleInformation(original, ctypes.byref(flags)))
                self.assertEqual(flags.value & 1, 0, "original pin must remain non-inheritable")
                self.assertEqual(windows_trust._hash_file_handle(original)[1], 3)
            finally:
                windows_trust._close_readonly_file(original)

    def test_concurrent_controllers_before_state_identity_have_exactly_one_launch_winner(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file = root / "runtime.dat"
            file.write_bytes(b"runtime")
            nonce = uuid.uuid4().hex
            barrier = threading.Barrier(2)
            python = process_api.current_identity().image_absolute
            child = """
import pathlib,sys,time
root=pathlib.Path(sys.argv[1])
(root/('executed-'+sys.argv[2])).write_text('executed')
deadline=time.monotonic()+10
while not (root/'release').exists() and time.monotonic()<deadline:
    time.sleep(.01)
"""
            def controller(index):
                pin = windows_trust._open_readonly_file(file)
                try:
                    barrier.wait(timeout=5)
                    try:
                        return process_api.OwnedProcess.launch_recovery(
                            [python, "-B", "-S", "-c", child, str(root), str(index)],
                            root, nonce, pinned_handles=[pin])
                    except process_api.UpdateProcessError as exc:
                        return str(exc)
                finally:
                    windows_trust._close_readonly_file(pin)
            winners = []
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(pool.map(controller, (1, 2)))
                winners = [result for result in results if isinstance(result, process_api.OwnedProcess)]
                self.assertEqual(len(winners), 1, results)
                losers = [result for result in results if isinstance(result, str)]
                self.assertEqual(len(losers), 1, results)
                self.assertIn("already exists", losers[0])
                winners[0].close()  # Same controller-close boundary as timeout.
                deadline = time.monotonic() + 5
                while not list(root.glob("executed-*")) and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertEqual(len(list(root.glob("executed-*"))), 1)
                self.assertFalse((root / "state.json").exists())
                self.assertEqual(process_api.inspect_job(nonce), "running")
            finally:
                (root / "release").write_text("exit")
                for winner in winners:
                    winner.close()
                    self.wait_exited(winner.identity)

    def test_post_creation_identity_exception_preserves_child_and_its_inherited_pin(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            file = root / "pinned.dat"
            file.write_bytes(b"pin")
            original = windows_trust._open_readonly_file(file)
            child = """
import json,pathlib,sys,time
sys.path.insert(0,sys.argv[1])
from breakkeeper.update_process import current_identity
root=pathlib.Path(sys.argv[2])
(root/'ready.json').write_text(json.dumps(current_identity().to_dict()))
deadline=time.monotonic()+15
while not (root/'release').exists() and time.monotonic()<deadline:
    time.sleep(.01)
"""
            identity = None
            try:
                python = process_api.current_identity().image_absolute
                module_root = Path(process_api.__file__).resolve().parents[1]
                with mock.patch.object(process_api, "_process_image", side_effect=process_api.UpdateProcessError("injected post-create observation failure")):
                    with self.assertRaises(process_api.UpdateProcessError):
                        process_api.OwnedProcess.launch_recovery(
                            [python, "-B", "-S", "-c", child, str(module_root), str(root)],
                            root, uuid.uuid4().hex, pinned_handles=[original])
                windows_trust._close_readonly_file(original)
                original = None
                deadline = time.monotonic() + 5
                while not (root / "ready.json").exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue((root / "ready.json").exists(), "API exception killed the created recovery child")
                identity = json.loads((root / "ready.json").read_text())
                self.assertEqual(process_api.inspect_identity(identity), "running")
                with self.assertRaises(OSError):
                    with file.open("r+b"):
                        pass
            finally:
                if original is not None:
                    windows_trust._close_readonly_file(original)
                (root / "release").write_text("exit")
                if identity is not None:
                    self.wait_exited(identity)
            file.write_bytes(b"released after child exit")

    def test_invalid_and_non_file_pin_lists_fail_before_execution(self):
        kernel = process_api._kernel32()
        process_api._set_prototypes(kernel)
        for handles in ([], [0], [True], [-1], [1, 1], [int(kernel.GetCurrentProcess())]):
            with self.subTest(handles=handles), self.assertRaises((ValueError, process_api.UpdateProcessError)):
                process_api.OwnedProcess.launch_recovery([sys.executable, "-c", "pass"], Path.cwd(),
                                                         uuid.uuid4().hex, pinned_handles=handles)
