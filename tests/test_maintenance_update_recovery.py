"""Signed old helper trust with native Windows pins; no EXE/Setup execution."""
import base64
import hashlib
import json
import os
import time
from unittest import mock
import winreg

from breakkeeper.app_paths import resolve_profile_paths
from breakkeeper import maintenance_update_recovery as recovery
from breakkeeper import windows_trust
from breakkeeper.update_transaction import record_bytes, write_record
from test_release_trust import EphemeralReleaseCase, descriptor, installed, release_value


class PendingRecoveryTests(EphemeralReleaseCase):
    def setUp(self):
        super().setUp()
        self.local = self.root / "local"
        self.target = self.root / "installed"
        self.environment = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local)})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.paths = resolve_profile_paths(self.root / "extracted-setup-runtime")
        self.paths.install_dir.mkdir()
        self.transaction = self.paths.data_dir / "updates" / ("a" * 32)
        self.transaction.mkdir(parents=True)
        self.helper = installed(self.transaction / "helper", "1.2.3")
        self.target_image = installed(self.target, "1.2.3")
        old = release_value("1.2.3", runtime=self.helper.read_bytes(),
                            inventory=(self.helper.parent / "inventory.json").read_bytes())
        new = release_value("1.2.4")
        now = int(time.time())
        self.request = {
            "schema": 1, "nonce": self.transaction.name, "target": str(self.target),
            "profile": str(self.paths.data_dir), "mode": "installed", "current": descriptor(old),
            "next": descriptor(new), "resume": {"state": "stopped", "remaining_seconds": 0,
                "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0},
            "helper_sha256": old["runtime"]["sha256"], "helper_size_bytes": self.helper.stat().st_size,
            "helper_inventory_sha256": old["runtime"]["inventory_sha256"],
            "parent": {"pid": 123, "created_filetime": 123456, "image_absolute": str(self.target_image)},
            "parent_bootloader": None, "created_at": now, "expires_at": now + 900,
            "release_proofs": {"current": base64.b64encode(self.signed(old)).decode(),
                               "next": base64.b64encode(self.signed(new)).decode()},
        }
        self.write_request()
        self.pending = self.paths.data_dir / "updates" / "pending.json"
        write_record(self.pending, {"schema": 1, "nonce": self.transaction.name})
        self.state = {"schema": 1, "nonce": self.transaction.name, "phase": "waiting_app",
                      "request_sha256": hashlib.sha256(record_bytes(self.request)).hexdigest()}
        self.write_state()
        recovery._attempts.clear()
        self.addCleanup(recovery._attempts.clear)
        self.process = mock.Mock()
        self.process.wait.return_value = 3
        self.process.terminate_and_wait.return_value = True
        self.process.wait_tree.return_value = True
        self.launch = self.patch(recovery.OwnedProcess, "launch_recovery", side_effect=self.launch_complete)
        self.patch(recovery, "inspect_identity", return_value="exited")
        self.patch(recovery, "inspect_job", return_value="exited")
        # Only unavailable synthetic PE metadata and Windows registration are
        # stubbed. Signatures, complete inventory, hashes and native pins are real.
        self.patch(windows_trust, "_product_version_from_path", return_value="1.2.3")
        self.patch(windows_trust, "_product_name_from_path", return_value="Przerywnik")
        self.patch(winreg, "OpenKey", return_value=mock.MagicMock())
        self.patch(winreg, "QueryValueEx", return_value=(str(self.target), winreg.REG_SZ))

    def patch(self, target, name, **kwargs):
        patcher = mock.patch.object(target, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def write_request(self):
        write_record(self.transaction / "request.json", self.request)

    def write_state(self):
        write_record(self.transaction / "state.json", self.state)

    def launch_complete(self, argv, cwd, nonce, *, pinned_handles):
        self.assertEqual(argv, [str(self.helper), "--update-recover", self.transaction.name])
        self.assertEqual(cwd, self.helper.parent)
        self.assertRegex(nonce, "^[a-f0-9]{32}$")
        self.assertEqual(nonce, recovery._recovery_job_nonce(self.transaction.name))
        self.assertEqual(len(pinned_handles), 6)  # request, inventory, 4 files.
        self.assertEqual(len(set(pinned_handles)), len(pinned_handles))
        # Native adapter tests independently prove actual child inheritance.
        # At this mocked process boundary the verifier must own every pin up
        # to successful CreateProcess, then release its original copies.
        self.assert_pinned()
        def finish(_timeout):
            self.state.update(phase="recovered", expected_image_sha256=self.request["helper_sha256"])
            self.write_state()
            os.replace(self.pending, self.transaction / "completed-pointer.json")
            return 3
        self.process.wait.side_effect = finish
        return self.process

    def assert_pinned(self):
        for path in (self.helper, self.helper.parent / "inventory.json", self.helper.parent / "_internal/helper.dll"):
            with self.assertRaises(OSError):
                with path.open("r+b"):
                    pass
            with self.assertRaises(OSError):
                path.rename(path.with_suffix(".moved"))

    def test_signed_old_runtime_survives_new_setup_version_and_passes_exact_pins(self):
        from breakkeeper import APP_VERSION
        self.assertNotEqual(APP_VERSION, self.request["current"]["version"])
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual((result.attempted, result.completed, result.code, result.exit_code), (True, True, "completed", 3))
        self.process.detach_after_commit.assert_not_called()
        self.process.terminate_and_wait.assert_not_called()
        self.process.close.assert_called_once()
        self.assertFalse(self.pending.exists())
        self.helper.write_bytes(self.helper.read_bytes())  # Pins released.

    def test_tampered_payload_inventory_proof_pointer_fail_before_launch(self):
        # Each subcase restores exactly its own bytes; no fixture trust bypass.
        cases = [self.helper, self.helper.parent / "_internal/helper.dll",
                 self.helper.parent / "inventory.json", self.transaction / "request.json", self.pending]
        for path in cases:
            original = path.read_bytes()
            try:
                with self.subTest(path=path.name):
                    recovery._attempts.clear()
                    if path.name == "request.json":
                        changed = json.loads(original)
                        raw = bytearray(base64.b64decode(changed["release_proofs"]["current"]))
                        raw[len(raw) // 2] ^= 1
                        changed["release_proofs"]["current"] = base64.b64encode(raw).decode()
                        path.write_bytes(record_bytes(changed))
                    elif path == self.pending:
                        path.write_bytes(record_bytes({"schema": 1, "nonce": "../wrong"}))
                    else:
                        path.write_bytes(original + b"tampered")
                    result = recovery.recover_pending_update(self.paths)
                    self.assertFalse(result.completed)
                    self.assertEqual(result.code, "blocked")
                    self.launch.assert_not_called()
                    self.assertTrue(self.pending.exists())
            finally:
                path.write_bytes(original)

    def test_unsigned_helper_cannot_be_trusted_by_request_hash(self):
        self.request.pop("release_proofs")
        self.write_request()
        self.state["request_sha256"] = hashlib.sha256(record_bytes(self.request)).hexdigest()
        self.write_state()
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual(result.code, "blocked")
        self.assertIn("podpisanego", result.message)
        self.launch.assert_not_called()

    def test_active_or_unknown_process_preserves_pending_and_never_launches(self):
        for status in ("running", "unknown"):
            with self.subTest(status=status), mock.patch.object(recovery, "inspect_identity", return_value=status):
                recovery._attempts.clear()
                result = recovery.recover_pending_update(self.paths)
                self.assertEqual(result.code, "blocked")
                self.assertTrue(self.pending.exists())
                self.launch.assert_not_called()

    def test_active_or_unknown_job_preserves_pending(self):
        self.state["setup_job_nonce"] = "b" * 32
        self.write_state()
        for status in ("running", "unknown"):
            with self.subTest(status=status), mock.patch.object(recovery, "inspect_job", return_value=status):
                recovery._attempts.clear()
                result = recovery.recover_pending_update(self.paths)
                self.assertEqual(result.code, "blocked")
                self.assertTrue(self.pending.exists())
                self.launch.assert_not_called()

    def test_request_size_must_match_actual_signed_helper(self):
        self.request["helper_size_bytes"] += 1
        self.write_request()
        self.state["request_sha256"] = hashlib.sha256(record_bytes(self.request)).hexdigest()
        self.write_state()
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual(result.code, "blocked")
        self.launch.assert_not_called()

    def test_failed_exit_after_verified_commit_preserves_committed_gui(self):
        complete = self.launch_complete
        def launch(argv, cwd, nonce, **kwargs):
            process = complete(argv, cwd, nonce, **kwargs)
            finish = process.wait.side_effect
            def fail_after_commit(timeout):
                finish(timeout)
                return 10
            process.wait.side_effect = fail_after_commit
            return process
        self.launch.side_effect = launch
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual((result.code, result.completed), ("incomplete", False))
        self.process.detach_after_commit.assert_not_called()
        self.process.terminate_and_wait.assert_not_called()

    def test_timeout_is_bounded_and_same_attempt_does_not_relaunch(self):
        self.launch.side_effect = None
        self.launch.return_value = self.process
        self.process.wait.return_value = None
        result = recovery.recover_pending_update(self.paths, timeout_seconds=0.2)
        self.assertEqual((result.code, result.attempted, result.completed), ("recovery_in_progress", True, False))
        self.process.wait.assert_called_once_with(0.2)
        self.process.terminate_and_wait.assert_not_called()
        self.process.close.assert_called_once()
        again = recovery.recover_pending_update(self.paths)
        self.assertEqual(again.code, "already_attempted")
        self.assertEqual(self.launch.call_count, 1)
        self.assertTrue(self.pending.exists())

    def test_exit_code_without_final_journal_and_cleared_pointer_is_not_success(self):
        self.launch.side_effect = None
        self.launch.return_value = self.process
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual((result.code, result.completed), ("incomplete", False))
        self.process.detach_after_commit.assert_not_called()
        self.assertTrue(self.pending.exists())

    def test_registry_target_profile_and_state_binding_fail_closed(self):
        with mock.patch.object(winreg, "QueryValueEx", return_value=(str(self.root / "other"), winreg.REG_SZ)):
            result = recovery.recover_pending_update(self.paths)
            self.assertEqual(result.code, "blocked")
        recovery._attempts.clear()
        self.state["request_sha256"] = "0" * 64
        self.write_state()
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual(result.code, "blocked")
        self.launch.assert_not_called()

    def test_invalid_timeout_never_launches(self):
        for timeout in (0, -1, float("inf"), float("nan"), 1201, True):
            with self.subTest(timeout=timeout):
                result = recovery.recover_pending_update(self.paths, timeout_seconds=timeout)
                self.assertEqual(result.code, "blocked")
                self.launch.assert_not_called()

    def test_default_wait_matches_whole_recovery_budget_and_returns_immediately_on_exit(self):
        result = recovery.recover_pending_update(self.paths)
        self.assertTrue(result.completed)
        self.process.wait.assert_called_once_with(1200.0)

    def test_controller_wait_exception_never_kills_or_claims_completed(self):
        self.launch.side_effect = None
        self.launch.return_value = self.process
        self.process.wait.side_effect = RuntimeError("observation failed")
        result = recovery.recover_pending_update(self.paths)
        self.assertEqual((result.attempted, result.completed, result.code), (True, False, "blocked"))
        self.process.terminate_and_wait.assert_not_called()
        self.process.detach_after_commit.assert_not_called()
        self.process.close.assert_called_once()

    def test_timeout_near_commit_does_not_kill_or_treat_journal_as_exit(self):
        def launch(*args, **kwargs):
            process = self.launch_complete(*args, **kwargs)
            finish = process.wait.side_effect
            def finish_but_not_exited(timeout):
                finish(timeout)
                return None
            process.wait.side_effect = finish_but_not_exited
            return process
        self.launch.side_effect = launch
        result = recovery.recover_pending_update(self.paths, timeout_seconds=0.1)
        self.assertFalse(result.completed)
        self.assertEqual(result.code, "recovery_in_progress")
        self.process.terminate_and_wait.assert_not_called()
        self.process.detach_after_commit.assert_not_called()

    def test_stable_recovery_job_nonce_cannot_reuse_recorded_setup_or_gui_job(self):
        for key in ("setup_job_nonce", "gui_job_nonce"):
            with self.subTest(key=key):
                recovery._attempts.clear()
                self.state[key] = recovery._recovery_job_nonce(self.transaction.name)
                self.write_state()
                result = recovery.recover_pending_update(self.paths)
                self.assertEqual(result.code, "blocked")
                self.launch.assert_not_called()
                self.state.pop(key)
