from __future__ import annotations

import sys
import contextlib
import json
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from breakkeeper import update_process as process_api


class UpdateProcessTests(unittest.TestCase):
    @contextlib.contextmanager
    def mocked_process(self):
        identity = process_api.ProcessIdentity(77, 123456, r"C:\Windows\System32\cmd.exe")
        kernel = mock.Mock()
        kernel.OpenProcess.return_value = 55
        kernel.WaitForSingleObject.return_value = process_api.WAIT_TIMEOUT
        kernel.CloseHandle.return_value = True
        with (
            mock.patch.object(process_api.sys, "platform", "win32"),
            mock.patch.object(process_api, "_kernel32", return_value=kernel),
            mock.patch.object(process_api, "_set_prototypes"),
            mock.patch.object(process_api, "_creation_filetime", return_value=identity.created_filetime) as creation,
            mock.patch.object(process_api, "_process_image", return_value=identity.image_absolute) as image,
            mock.patch.object(process_api.ctypes, "get_last_error", return_value=5, create=True) as error,
        ):
            yield identity, kernel, creation, image, error

    def test_inspection_distinguishes_live_reused_missing_and_ambiguous_pid(self):
        with self.mocked_process() as (identity, kernel, creation, image, error):
            self.assertEqual(process_api.inspect_identity(identity), "running")
            creation.return_value += 1
            self.assertEqual(process_api.inspect_identity(identity), "exited")
            creation.return_value = identity.created_filetime
            image.return_value = r"C:\other.exe"
            self.assertEqual(process_api.inspect_identity(identity), "unknown")
            kernel.OpenProcess.return_value = 0
            for code, expected in ((87, "exited"), (5, "unknown"), (0, "unknown"), (6, "unknown")):
                error.return_value = code
                self.assertEqual(process_api.inspect_identity(identity), expected)
            self.assertEqual(kernel.CloseHandle.call_count, 3)

    def test_inspection_api_query_and_wait_errors_remain_unknown(self):
        with self.mocked_process() as (identity, kernel, creation, image, error):
            creation.side_effect = process_api.UpdateProcessError("denied creation query")
            self.assertEqual(process_api.inspect_identity(identity), "unknown")
            creation.side_effect = None
            kernel.WaitForSingleObject.return_value = 0xFFFFFFFF
            self.assertEqual(process_api.inspect_identity(identity), "unknown")
            image.side_effect = process_api.UpdateProcessError("image unavailable")
            kernel.WaitForSingleObject.return_value = process_api.WAIT_TIMEOUT
            self.assertEqual(process_api.inspect_identity(identity), "unknown")
            kernel.WaitForSingleObject.return_value = process_api.WAIT_OBJECT_0
            self.assertEqual(process_api.inspect_identity(identity), "exited")
            self.assertEqual(kernel.CloseHandle.call_count, 4)

    def test_pin_validates_identity_then_waits_only_on_retained_handle(self):
        with self.mocked_process() as (identity, kernel, creation, image, error):
            pinned = process_api.pin_process(identity)
            kernel.OpenProcess.assert_called_once_with(
                process_api.SYNCHRONIZE | process_api.PROCESS_QUERY_LIMITED_INFORMATION, False, identity.pid,
            )
            self.assertFalse(pinned.exited())
            kernel.WaitForSingleObject.return_value = process_api.WAIT_OBJECT_0
            self.assertTrue(pinned.exited())
            self.assertTrue(pinned.exited())
            kernel.OpenProcess.assert_called_once()
            creation.assert_called_once_with(kernel, 55)
            image.assert_called_once_with(kernel, 55)
            pinned.close()
            pinned.close()
            kernel.CloseHandle.assert_called_once_with(55)
            with self.assertRaises(process_api.UpdateProcessError):
                pinned.exited()

    def test_pin_rejects_wrong_creation_image_ambiguous_wait_and_open_failure(self):
        for failure in ("creation", "image", "wait", "open"):
            with self.subTest(failure=failure), self.mocked_process() as (identity, kernel, creation, image, error):
                if failure == "creation":
                    creation.return_value += 1
                elif failure == "image":
                    image.return_value = r"C:\foreign.exe"
                elif failure == "wait":
                    kernel.WaitForSingleObject.return_value = 0xFFFFFFFF
                else:
                    kernel.OpenProcess.return_value = 0
                with self.assertRaises(process_api.UpdateProcessError):
                    process_api.pin_process(identity)
                if failure == "open":
                    kernel.CloseHandle.assert_not_called()
                else:
                    kernel.CloseHandle.assert_called_once_with(55)

    def test_pinned_wait_unknown_raises_and_failed_close_can_be_retried(self):
        with self.mocked_process() as (identity, kernel, creation, image, error):
            pinned = process_api.pin_process(identity)
            kernel.WaitForSingleObject.return_value = 0xFFFFFFFF
            with self.assertRaises(process_api.UpdateProcessError):
                pinned.exited()
            kernel.CloseHandle.return_value = False
            with self.assertRaises(process_api.UpdateProcessError):
                pinned.close()
            kernel.CloseHandle.return_value = True
            pinned.close()
            self.assertEqual(kernel.CloseHandle.call_count, 2)

    def test_identity_requires_pid_creation_time_and_absolute_image(self) -> None:
        identity = process_api.ProcessIdentity.from_value(
            {"pid": 77, "created_filetime": 123456, "image_absolute": r"C:\Windows\System32\cmd.exe"}
        )
        self.assertEqual(identity.pid, 77)
        self.assertEqual(identity.to_dict()["created_filetime"], 123456)
        for invalid in (
            {"pid": True, "created_filetime": 1, "image_absolute": r"C:\a.exe"},
            {"pid": 1, "created_filetime": False, "image_absolute": r"C:\a.exe"},
            {"pid": 1, "created_filetime": 2, "image_absolute": "relative.exe"},
            process_api.ProcessIdentity(0, 123, r"C:\valid.exe"),
            process_api.ProcessIdentity(2**32, 123, r"C:\valid.exe"),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                process_api.ProcessIdentity.from_value(invalid)

    def test_launch_validation_requires_absolute_argv_and_cwd_and_nonce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            executable = Path(sys.executable).resolve()
            normalized, executable_path, cwd_path = process_api._validate_launch(
                [str(executable), "-c", "pass"], cwd, "a" * 32
            )
            self.assertEqual(normalized[0], executable_path)
            self.assertEqual(cwd_path, str(cwd.resolve()))
            for argv, path, nonce in (
                ([], cwd, "a" * 32),
                (["python", "-c", "pass"], cwd, "a" * 32),
                ([str(executable), "\0"], cwd, "a" * 32),
                ([str(executable)], cwd, "bad"),
                ([str(executable)], Path("relative"), "a" * 32),
            ):
                with self.subTest(argv=argv, path=path, nonce=nonce), self.assertRaises(ValueError):
                    process_api._validate_launch(argv, path, nonce)

    def test_unsupported_platform_fails_closed_and_identity_is_unknown(self) -> None:
        identity = {"pid": 1, "created_filetime": 2, "image_absolute": r"C:\Windows\cmd.exe"}
        with mock.patch.object(process_api.sys, "platform", "linux"):
            with self.assertRaises(process_api.UpdateProcessError):
                process_api.OwnedProcess.launch([sys.executable, "-c", "pass"], Path.cwd(), "b" * 32)
            self.assertEqual(process_api.inspect_identity(identity), "unknown")
            self.assertFalse(process_api.is_current_process_in_job("b" * 32))
            self.assertIsNone(process_api.current_parent_identity())
        self.assertFalse(process_api.is_current_process_in_job("invalid"))
        self.assertEqual("unknown", process_api.inspect_job("invalid"))

    @unittest.skipUnless(sys.platform == "win32", "native Job Object QA requires Windows")
    def test_native_child_process_is_assigned_before_execution_and_waits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            owned = process_api.OwnedProcess.launch(
                [sys.executable, "-c", "import time; time.sleep(0.3)"], Path(tmp), uuid.uuid4().hex
            )
            try:
                self.assertEqual(owned.identity.pid, owned.pid)
                self.assertEqual(owned.identity.image_absolute.casefold(), str(Path(sys.executable).resolve()).casefold())
                self.assertEqual(process_api.inspect_identity(owned.identity), "running")
                self.assertEqual(owned.wait(15), 0)
                self.assertFalse(owned.running())
                self.assertEqual(process_api.inspect_identity(owned.identity), "exited")
            finally:
                owned.close()
            self.assertEqual(process_api.inspect_identity(owned.identity), "exited", "exit must remain observable after all owned handles close")

    @unittest.skipUnless(sys.platform == "win32", "native pinned parent wait requires Windows")
    def test_native_observer_waits_for_its_parent_through_one_pinned_handle(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            marker = Path(tmp) / "parent-exit.json"
            ready = Path(tmp) / "pinned.ready"
            module_root = Path(process_api.__file__).resolve().parent.parent
            # The Windows venv redirector is a bootloader that waits for its
            # interpreter child. Use the actual interpreter to test this parent.
            native_python = process_api.current_identity().image_absolute
            observer = """
import json,pathlib,sys,time
sys.path.insert(0,sys.argv[1])
from breakkeeper.update_process import current_parent_identity,pin_process
parent=current_parent_identity()
with pin_process(parent) as pinned:
    pathlib.Path(sys.argv[2]).write_text('ready')
    deadline=time.monotonic()+10
    while not pinned.exited() and time.monotonic()<deadline:
        time.sleep(0.01)
    pathlib.Path(sys.argv[3]).write_text(json.dumps({'exited':pinned.exited(),'parent':parent.to_dict()}))
"""
            controller = """
import pathlib,subprocess,sys,time
child=subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2],sys.argv[3],sys.argv[4]])
deadline=time.monotonic()+10
while not pathlib.Path(sys.argv[3]).exists() and child.poll() is None and time.monotonic()<deadline:
    time.sleep(0.01)
if not pathlib.Path(sys.argv[3]).exists():
    raise RuntimeError('observer did not pin its parent')
"""
            owned = process_api.OwnedProcess.launch(
                [native_python, "-c", controller, observer, str(module_root), str(ready), str(marker)],
                Path(tmp), uuid.uuid4().hex,
            )
            try:
                self.assertEqual(owned.wait(20), 0)
                self.assertTrue(owned.wait_tree(15), "observer did not finish after its parent exited")
                result = json.loads(marker.read_text())
                self.assertTrue(result["exited"])
                self.assertEqual(result["parent"], owned.identity.to_dict())
            finally:
                owned.close()
            self.assertEqual(process_api.inspect_identity(owned.identity), "exited")

    @unittest.skipUnless(sys.platform == "win32", "native Job Object QA requires Windows")
    def test_terminate_and_wait_covers_setup_descendant_tree(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            child_pid_path = Path(tmp) / "child.pid"
            child_code = "import time; time.sleep(120)"
            parent_code = (
                "import pathlib,subprocess,sys,time; "
                "child=subprocess.Popen([sys.executable,'-c',sys.argv[2]]); "
                "pathlib.Path(sys.argv[1]).write_text(str(child.pid)); time.sleep(120)"
            )
            owned = process_api.OwnedProcess.launch(
                [sys.executable, "-c", parent_code, str(child_pid_path), child_code],
                Path(tmp),
                uuid.uuid4().hex,
            )
            try:
                deadline = time.monotonic() + 10
                while not child_pid_path.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(child_pid_path.exists(), "the controlled child did not start")
                self.assertTrue(owned.terminate_and_wait(10))
                self.assertEqual(process_api._job_active_processes(process_api._kernel32(), owned._job_handle), 0)
            finally:
                owned.close()

    @unittest.skipUnless(sys.platform == "win32", "native Job Object QA requires Windows")
    def test_wait_tree_does_not_kill_child_after_parent_exits_successfully(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            child_marker = Path(tmp) / "child-finished.txt"
            child_code = (
                "import pathlib,sys,time; time.sleep(0.6); "
                "pathlib.Path(sys.argv[1]).write_text('finished')"
            )
            parent_code = (
                "import subprocess,sys; "
                "subprocess.Popen([sys.executable,'-c',sys.argv[2],sys.argv[1]])"
            )
            owned = process_api.OwnedProcess.launch(
                [sys.executable, "-c", parent_code, str(child_marker), child_code],
                Path(tmp),
                uuid.uuid4().hex,
            )
            try:
                self.assertEqual(owned.wait(15), 0)
                self.assertFalse(child_marker.exists())
                self.assertFalse(owned.wait_tree(0.05))
                self.assertFalse(child_marker.exists())
                self.assertTrue(owned.wait_tree(10))
                self.assertEqual(child_marker.read_text(encoding="utf-8"), "finished")
            finally:
                owned.close()

    @unittest.skipUnless(sys.platform == "win32", "native named Job Object QA requires Windows")
    def test_current_process_job_membership_is_nonce_bound(self) -> None:
        nonce = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            marker = Path(tmp) / "job-membership.txt"
            module_root = Path(process_api.__file__).resolve().parent.parent
            child_code = (
                "import pathlib,sys; sys.path.insert(0,sys.argv[1]); "
                "from breakkeeper.update_process import is_current_process_in_job; "
                "pathlib.Path(sys.argv[2]).write_text(str(is_current_process_in_job(sys.argv[3])))"
            )
            owned = process_api.OwnedProcess.launch(
                [sys.executable, "-c", child_code, str(module_root), str(marker), nonce],
                Path(tmp), nonce,
            )
            try:
                # The creating parent opened the named job but was never assigned to it.
                self.assertFalse(process_api.is_current_process_in_job(nonce))
                self.assertFalse(process_api.is_current_process_in_job(uuid.uuid4().hex))
                self.assertEqual(0, owned.wait(15))
                self.assertTrue(marker.exists(), "the child did not report its job membership")
                self.assertEqual("True", marker.read_text(encoding="utf-8"))
            finally:
                owned.close()

    @unittest.skipUnless(sys.platform == "win32", "native process identity/job QA requires Windows")
    def test_owned_process_recognizes_live_onefile_child_and_real_parent(self) -> None:
        nonce = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            marker = Path(tmp) / "identities.json"
            module_root = Path(process_api.__file__).resolve().parent.parent
            child_code = (
                "import json,os,pathlib,sys,time; sys.path.insert(0,sys.argv[1]); "
                "from breakkeeper.update_process import current_identity,current_parent_identity,inspect_identity; "
                "parent=current_parent_identity(); "
                "pathlib.Path(sys.argv[2]).write_text(json.dumps({'identity':current_identity().to_dict(),"
                "'parent':parent.to_dict() if parent else None,'parent_status':inspect_identity(parent) if parent else None,"
                "'ppid':os.getppid()})); time.sleep(2)"
            )
            controller_code = (
                "import json,pathlib,sys,time; sys.path.insert(0,sys.argv[1]); "
                "from pathlib import Path; from breakkeeper.update_process import OwnedProcess,current_identity,is_current_process_in_job; "
                "root=Path(sys.argv[1]); nonce=sys.argv[2]; out=Path(sys.argv[3]); "
                "marker=out.with_suffix('.child.json'); parent=current_identity(); "
                "child='" + child_code.replace("'", "\\'") + "'; "
                "owned=OwnedProcess.launch([sys.executable,'-c',child,str(root),str(marker)],Path.cwd(),nonce); "
                "deadline=time.monotonic()+10; "
                "exec('while not marker.exists() and time.monotonic()<deadline: time.sleep(0.01)'); "
                "report=json.loads(marker.read_text()); "
                "identity=report['identity']; mismatch=dict(identity,created_filetime=identity['created_filetime']+1); "
                "out.write_text(json.dumps({'parent':parent.to_dict(),'report':report,"
                "'inside':owned.owns_identity(identity),'outside':owned.owns_identity(parent),"
                "'mismatch':owned.owns_identity(mismatch),'current_member':is_current_process_in_job(nonce)})); "
                "code=owned.wait(15); owned.close(); sys.exit(code if code is not None else 99)"
            )
            completed = subprocess.run(
                [sys.executable, "-c", controller_code, str(module_root), nonce, str(marker)],
                cwd=tmp,
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(0, completed.returncode, completed.stderr)
            result = json.loads(marker.read_text(encoding="utf-8"))
            report = result["report"]
            actual_parent = process_api.ProcessIdentity.from_value(report["parent"])
            self.assertEqual(report["ppid"], actual_parent.pid)
            self.assertEqual("running", report["parent_status"])
            self.assertTrue(result["inside"])
            self.assertFalse(result["outside"])
            self.assertFalse(result["mismatch"])
            self.assertFalse(result["current_member"])

    @unittest.skipUnless(sys.platform == "win32", "native named Job Object QA requires Windows")
    def test_inspect_job_distinguishes_running_empty_and_missing(self) -> None:
        nonce = uuid.uuid4().hex
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            owned = process_api.OwnedProcess.launch(
                [sys.executable, "-c", "import time; time.sleep(30)"], Path(tmp), nonce
            )
            try:
                self.assertEqual("running", process_api.inspect_job(nonce))
                self.assertTrue(owned.terminate_and_wait(10))
                self.assertEqual("exited", process_api.inspect_job(nonce), "an open job with zero active processes is exited")
            finally:
                owned.close()
            self.assertEqual("exited", process_api.inspect_job(nonce), "a missing named job is exited")
            self.assertEqual("unknown", process_api.inspect_job("not-a-nonce"))


if __name__ == "__main__":
    unittest.main()
