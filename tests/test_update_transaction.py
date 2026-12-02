"""Focused coordinator tests with fake trust/process boundaries and real locks."""
from __future__ import annotations

import contextlib
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from breakkeeper.app_paths import SingleInstanceLock
from breakkeeper.update_process import ProcessIdentity
from breakkeeper.windows_trust import VerifiedInstaller
from breakkeeper import update_transaction as transaction_module
from breakkeeper.update_transaction import UpdateTransaction, UpdateTransactionError, record_bytes, write_record


OLD = "1.0.0"
NEW = "1.1.0"
HASH = "a" * 64
HELPER_HASH = "b" * 64
PARENT = {"pid": 101, "created_filetime": 1001, "image_absolute": r"C:\\old\\Przerywnik.exe"}
HELPER = {"pid": 202, "created_filetime": 2002, "image_absolute": r"C:\\updates\\helper.exe"}
GUI = {"pid": 303, "created_filetime": 3003, "image_absolute": r"C:\\install\\Przerywnik.exe"}
NEW_HELPER = {"pid": 404, "created_filetime": 4004, "image_absolute": r"C:\\updates\\new-helper.exe"}


def descriptor(version: str, digest: str) -> dict:
    return {
        "schema": 1,
        "version": version,
        "release_pack_id": "release-20261020-a1b2c3d4",
        "download_url": f"https://eplecy.pl/downloads/Przerywnik-Setup-{version}.exe",
        "sha256": digest,
        "size_bytes": 123456,
        "platform": "windows-x64",
        "channel": "stable",
        "inventory_schema": 1,
    }


class FakeProcess:
    def __init__(self, identity: dict, *, code: int = 0, tree: bool = True,
                 stop: bool = True, detach_error: bool = False, owned_identities=()):
        self.identity = ProcessIdentity.from_value(identity)
        self.owned_identities = {json.dumps(self.identity.to_dict(), sort_keys=True)}
        self.owned_identities.update(json.dumps(ProcessIdentity.from_value(value).to_dict(), sort_keys=True)
                                     for value in owned_identities)
        self.code, self.tree, self.stop = code, tree, stop
        self.detach_error = detach_error
        self.closed = False
        self.detached = False
        self.terminated = 0

    def wait(self, timeout_seconds):
        return self.code

    def wait_tree(self, timeout_seconds):
        return self.tree

    def terminate_and_wait(self, timeout_seconds):
        self.terminated += 1
        return self.stop

    def detach_after_commit(self):
        if self.detach_error:
            raise RuntimeError("detach failed")
        self.detached = True

    def owns_identity(self, value):
        return json.dumps(ProcessIdentity.from_value(value).to_dict(), sort_keys=True) in self.owned_identities

    def close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 10.0
        return self.now

    def sleep(self, _seconds):
        self.now += 10.0


class TransactionFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.profile = self.base / "profile"
        self.target = self.base / "install"
        self.root = self.profile / "updates" / ("a" * 32)
        self.profile.mkdir()
        self.target.mkdir()
        self.root.mkdir(parents=True)
        (self.target / "Przerywnik.exe").write_bytes(b"app")
        (self.root / "candidate.exe").write_bytes(b"setup")
        recovery = self.profile / "updates" / "recovery" / OLD
        recovery.mkdir(parents=True)
        (recovery / "Setup.exe").write_bytes(b"old-setup")
        self.old = descriptor(OLD, HELPER_HASH)
        self.new = descriptor(NEW, HASH)
        created_at = int(time.time())
        self.request = {
            "schema": 1, "nonce": self.root.name, "target": str(self.target),
            "profile": str(self.profile), "mode": "portable", "current": self.old,
            "next": self.new,
            "resume": {"state": "stopped", "remaining_seconds": 0,
                       "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0},
            "helper_sha256": HELPER_HASH, "helper_size_bytes": 3, "parent": PARENT, "parent_bootloader": None,
            "created_at": created_at, "expires_at": created_at + 900,
        }
        write_record(self.root / "request.json", self.request)
        self.clock = Clock()
        self.launches = []
        self.processes = []
        self.inspect_map = {json.dumps(PARENT, sort_keys=True): "exited"}
        self.health_when_gui_launched = True
        self.gui_stop = True
        self.gui_detach_error = False
        self.gui_owns_actual = True
        self.setup_code = 0
        self.setup_tree = True
        self.gui_identity = {"pid": 303, "created_filetime": 3003,
                             "image_absolute": str(self.target / "Przerywnik.exe")}
        self.gui_actual_identity = {"pid": 304, "created_filetime": 3004,
                                    "image_absolute": str(self.target / "Przerywnik.exe")}
        self.current_helper = HELPER
        self.parent_pins = []

        def inspect(identity):
            key = json.dumps(identity.to_dict() if isinstance(identity, ProcessIdentity) else identity, sort_keys=True)
            return self.inspect_map.get(key, "unknown")

        def launcher(argv, cwd, nonce):
            argv = list(argv)
            self.launches.append((argv, Path(cwd), nonce))
            if argv[0].endswith(".exe") and "/SILENT" in argv:
                is_recovery = "recovery" in str(argv[0]).lower()
                process = FakeProcess(HELPER, code=self.setup_code if not is_recovery else 0,
                                      tree=self.setup_tree, stop=self.setup_tree)
            else:
                process = FakeProcess(self.gui_identity, stop=self.gui_stop,
                                      detach_error=self.gui_detach_error,
                                      owned_identities=(self.gui_actual_identity,) if self.gui_owns_actual else ())
                if self.health_when_gui_launched:
                    self.inspect_map[json.dumps(self.gui_identity, sort_keys=True)] = "running"
                    self.inspect_map[json.dumps(self.gui_actual_identity, sort_keys=True)] = "running"
                    state = json.loads((self.root / "state.json").read_text())
                    recovering = state.get("phase") == "starting_recovery"
                    receipt = {"schema": 1, "nonce": self.root.name, "version": NEW,
                               "image_sha256": HASH, "process": self.gui_actual_identity,
                               "launcher": self.gui_identity,
                               "event_loop": True}
                    if recovering:
                        receipt["version"] = OLD
                        receipt["image_sha256"] = HELPER_HASH
                    write_record(self.root / "health.json", receipt)
            self.processes.append(process)
            return process

        self.inspect = inspect
        def pin(identity):
            if inspect(identity) == "unknown":
                raise UpdateTransactionError("Nie można przypiąć procesu rodzica.")
            handle = mock.Mock()
            handle.exited.side_effect = lambda: inspect(identity) == "exited"
            self.parent_pins.append(handle)
            return handle
        self.launcher = launcher
        self.patches = [
            mock.patch.object(transaction_module, "validate_target", return_value=None),
            mock.patch.object(transaction_module, "check_setup", side_effect=self.verified),
            mock.patch.object(transaction_module, "verify_installer", side_effect=self.verified),
            mock.patch.object(transaction_module, "verify_installed_inventory", return_value=None),
            mock.patch.object(transaction_module, "pinned_setup", side_effect=lambda path, *_a: contextlib.nullcontext(path)),
            mock.patch.object(transaction_module, "cache_recovery_setup", side_effect=self.cache_setup),
            mock.patch.object(transaction_module, "current_identity", side_effect=lambda: ProcessIdentity.from_value(self.current_helper)),
            mock.patch.object(transaction_module, "pin_process", side_effect=pin),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        self.temp.cleanup()

    def verified(self, path, *_args, **_kwargs):
        is_old = _kwargs.get("expected_version") == OLD or "recovery" in str(path).lower()
        return VerifiedInstaller("Test Publisher", HELPER_HASH if is_old else HASH,
                                 123456, OLD if is_old else NEW)

    def cache_setup(self, source, desc, profile, publishers):
        path = Path(profile) / "updates" / "recovery" / desc["version"] / "Setup.exe"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_bytes(b"cached")
        return path

    def make_transaction(self, **kwargs):
        return UpdateTransaction(self.root, publishers=("Test Publisher",), launcher=self.launcher,
                                 inspect=self.inspect, clock=self.clock, sleep=self.clock.sleep, **kwargs)


class UpdateTransactionTests(TransactionFixture):
    def test_staging_cleanup_runs_with_both_locks_and_keeps_recovery_pair(self):
        def cleanup(profile, *, keep_versions, active_nonce):
            self.assertEqual(profile, self.profile)
            self.assertEqual(keep_versions, {OLD, NEW})
            self.assertEqual(active_nonce, self.root.name)
            for path in (self.profile / "app.lock", self.profile / "updates/update.lock"):
                probe = SingleInstanceLock(path)
                acquired = probe.acquire()
                if acquired:
                    probe.release()
                self.assertFalse(acquired, f"cleanup must not race with {path.name}")
            return {}
        with mock.patch("breakkeeper.update_cache.cleanup_completed", side_effect=cleanup) as pruner:
            self.assertEqual(0, self.make_transaction().run())
        pruner.assert_called_once()

    def test_expired_or_backwards_clock_request_cannot_start_mutation(self):
        for now in (self.request["expires_at"] + 1, self.request["created_at"] - 301):
            with self.subTest(now=now):
                tx = self.make_transaction()
                with mock.patch.object(transaction_module.time, "time", return_value=now):
                    with self.assertRaisesRegex(UpdateTransactionError, "wygasła"):
                        tx.run()
                self.assertFalse(tx.pending.exists())
                self.assertFalse((self.root / "state.json").exists())
                self.assertEqual([], self.launches)

    def test_request_cannot_bypass_version_or_channel_policy(self):
        for invalid in (self.old, descriptor("0.9.0", HASH),
                        dict(descriptor("2.0.0-beta.1", HASH), channel="beta")):
            with self.subTest(version=invalid["version"]):
                write_record(self.root / "request.json", dict(self.request, next=invalid))
                with self.assertRaisesRegex(UpdateTransactionError, "nowszego"):
                    self.make_transaction()

    def test_request_rejects_unknown_fields_and_duplicate_nonce_run(self):
        bad = dict(self.request, unexpected="not allowed")
        write_record(self.root / "request.json", bad)
        with self.assertRaises(UpdateTransactionError):
            self.make_transaction()
        write_record(self.root / "request.json", self.request)
        tx = self.make_transaction()
        write_record(self.root / "state.json", {"schema": 1})
        with self.assertRaisesRegex(UpdateTransactionError, "już uruchomiona"):
            tx.run()
        self.assertEqual([], self.launches)

    def test_successful_gui_health_commits_and_detaches(self):
        tx = self.make_transaction()
        self.assertEqual(0, tx.run())
        state = tx.read_state()
        self.assertEqual("committed", state["phase"])
        self.assertEqual({"schema": 1, "nonce": self.root.name},
                         json.loads((self.root / "completed-pointer.json").read_text()))
        self.assertEqual(2, len(self.launches))
        self.assertTrue(self.processes[-1].detached)
        self.assertNotEqual(self.gui_identity["pid"], self.gui_actual_identity["pid"])
        self.assertEqual(self.gui_actual_identity, state["gui_actual"])

    def test_onedir_same_process_launcher_and_gui_health_commits(self):
        self.gui_actual_identity = dict(self.gui_identity)
        tx = self.make_transaction()
        self.assertEqual(0, tx.run())
        state = tx.read_state()
        self.assertEqual("committed", state["phase"])
        self.assertEqual(state["gui"], state["gui_actual"])
        self.assertTrue(self.processes[-1].detached)

    def test_helper_inventory_digest_is_optional_only_for_legacy_requests(self):
        for value in (None, 123, "bad", "A" * 64):
            with self.subTest(value=value):
                write_record(self.root / "request.json", dict(self.request, helper_inventory_sha256=value))
                with self.assertRaises(UpdateTransactionError):
                    self.make_transaction()
        write_record(self.root / "request.json", dict(self.request, helper_inventory_sha256="a" * 64))
        self.assertEqual("a" * 64, self.make_transaction().request["helper_inventory_sha256"])

    def test_new_preparation_request_is_bound_to_the_original_directory_identity(self):
        identity = self.root.stat()
        request = dict(self.request, preparation_identity={"device": identity.st_dev, "inode": identity.st_ino})
        write_record(self.root / "request.json", request)
        self.assertEqual(request, self.make_transaction().request)
        request["preparation_identity"]["inode"] += 1
        write_record(self.root / "request.json", request)
        with self.assertRaisesRegex(UpdateTransactionError, "zastąpiony"):
            self.make_transaction()

    def test_gui_child_requires_launcher_job_ownership(self):
        self.gui_owns_actual = False
        tx = self.make_transaction()
        self.assertEqual(10, tx.run())
        self.assertEqual("manual_repair", tx.read_state()["phase"])
        self.assertEqual(4, len(self.launches), "an unowned child receipt must not commit; failed recovery remains explicit")

    def test_live_unknown_gui_after_health_timeout_is_not_rolled_back(self):
        self.health_when_gui_launched = False
        self.gui_stop = False
        self.inspect_map[json.dumps(self.gui_actual_identity, sort_keys=True)] = "unknown"
        tx = self.make_transaction()
        self.assertEqual(10, tx.run())
        self.assertEqual("manual_repair", tx.read_state()["phase"])
        self.assertEqual("live_process", tx.read_state()["error"])
        self.assertEqual(2, len(self.launches), "must not launch recovery Setup over an uncertain live GUI")
        self.assertEqual(1, self.processes[-1].terminated)

    def test_setup_exit_zero_with_live_job_tree_is_not_success(self):
        self.setup_tree = False
        self.inspect_map[json.dumps(HELPER, sort_keys=True)] = "unknown"
        tx = self.make_transaction()
        self.assertEqual(10, tx.run())
        self.assertEqual("manual_repair", tx.read_state()["phase"])
        self.assertEqual(1, len(self.launches), "a live descendant blocks GUI start and rollback")
        self.assertEqual(1, self.processes[0].terminated)

    def test_setup_failure_runs_one_recovery_setup_and_one_recovery_gui(self):
        self.setup_code = 1
        tx = self.make_transaction()
        self.assertEqual(3, tx.run())
        setup_launches = [row for row in self.launches if "/SILENT" in row[0]]
        self.assertEqual(2, len(setup_launches))
        self.assertEqual("recovered", tx.read_state()["phase"])
        self.assertEqual(3, len(self.launches))

    def test_post_commit_detach_error_never_rolls_back(self):
        self.gui_detach_error = True
        tx = self.make_transaction()
        self.assertEqual(10, tx.run())
        self.assertEqual("committed", tx.read_state()["phase"])
        self.assertEqual(2, len(self.launches))
        self.assertTrue((self.profile / "updates" / "pending.json").exists())
        self.assertFalse((self.root / "completed-pointer.json").exists())

    def test_invalid_nonce_is_rejected(self):
        bad_root = self.profile / "updates" / "../bad"
        with self.assertRaises((UpdateTransactionError, OSError)):
            UpdateTransaction(bad_root, publishers=("Test Publisher",))

    def test_unknown_parent_cancels_without_setup(self):
        self.inspect_map[json.dumps(PARENT, sort_keys=True)] = "unknown"
        tx = self.make_transaction()
        with self.assertRaisesRegex(UpdateTransactionError, "przypiąć"):
            tx.run()
        self.assertFalse((self.profile / "updates" / "pending.json").exists())
        self.assertFalse((self.root / "ready.json").exists(), "the old GUI must not receive ACK after a pin failure")
        self.assertEqual([], self.launches)

    def test_second_parent_pin_failure_closes_first_before_any_ack(self):
        self.request["parent_bootloader"] = dict(PARENT, pid=PARENT["pid"] + 1)
        write_record(self.root / "request.json", self.request)
        tx = self.make_transaction()
        with self.assertRaisesRegex(UpdateTransactionError, "przypiąć"):
            tx.run()
        self.assertEqual(1, len(self.parent_pins))
        self.parent_pins[0].close.assert_called_once()
        self.assertFalse(tx.pending.exists())
        self.assertFalse((self.root / "ready.json").exists())
        self.assertEqual([], self.launches)

    def test_live_parent_bootloader_cancels_before_setup(self):
        bootloader = {"pid": 102, "created_filetime": 1002, "image_absolute": PARENT["image_absolute"]}
        self.request["parent_bootloader"] = bootloader
        write_record(self.root / "request.json", self.request)
        self.inspect_map[json.dumps(bootloader, sort_keys=True)] = "running"
        tx = self.make_transaction()
        self.assertEqual(2, tx.run())
        self.assertEqual("cancelled", tx.read_state()["phase"])
        self.assertEqual([], self.launches, "Setup must not run while the old bootloader is alive")

    def test_committed_recovery_clears_pointer_without_reinstalling_next(self):
        state = {"schema": 1, "nonce": self.root.name, "phase": "committed",
                 "request_sha256": hashlib.sha256(record_bytes(self.request)).hexdigest(),
                 "expected_version": NEW, "expected_image_sha256": HASH,
                 "gui": self.gui_identity, "gui_actual": self.gui_actual_identity}
        write_record(self.root / "state.json", state)
        write_record(self.profile / "updates" / "pending.json", {"schema": 1, "nonce": self.root.name})
        self.inspect_map[json.dumps(self.gui_identity, sort_keys=True)] = "exited"
        self.inspect_map[json.dumps(self.gui_actual_identity, sort_keys=True)] = "exited"
        tx = self.make_transaction()
        with mock.patch.object(transaction_module.subprocess, "Popen") as relaunch:
            self.assertEqual(0, tx.run(recover=True))
        self.assertEqual("committed", tx.read_state()["phase"])
        self.assertEqual([], self.launches, "final COMMIT recovery must never launch Setup for version N")
        relaunch.assert_called_once_with([str(self.target / "Przerywnik.exe")], cwd=str(self.target), creationflags=0x08000000)
        self.assertFalse(tx.pending.exists())

    def _write_committed_recovery_state(self):
        state = {"schema": 1, "nonce": self.root.name, "phase": "committed",
                 "request_sha256": hashlib.sha256(record_bytes(self.request)).hexdigest(),
                 "expected_version": NEW, "expected_image_sha256": HASH,
                 "gui": self.gui_identity, "gui_actual": self.gui_actual_identity}
        write_record(self.root / "state.json", state)
        write_record(self.profile / "updates" / "pending.json", {"schema": 1, "nonce": self.root.name})

    def test_committed_recovery_waits_for_onefile_launcher_after_child_exit(self):
        self._write_committed_recovery_state()
        launcher_key = json.dumps(self.gui_identity, sort_keys=True)
        child_key = json.dumps(self.gui_actual_identity, sort_keys=True)
        self.inspect_map[launcher_key] = "running"
        self.inspect_map[child_key] = "exited"
        tx = self.make_transaction()
        now = [0.0]

        def sleep(_seconds):
            now[0] += 10.0
            if now[0] >= 20.0:
                self.inspect_map[launcher_key] = "exited"

        tx.clock = lambda: now[0]
        tx.sleep = sleep
        with mock.patch.object(transaction_module.subprocess, "Popen") as relaunch:
            self.assertEqual(0, tx.run(recover=True))
        self.assertEqual([], self.launches, "COMMIT recovery must not run Setup N")
        self.assertFalse(tx.pending.exists())
        relaunch.assert_called_once_with([str(self.target / "Przerywnik.exe")], cwd=str(self.target), creationflags=0x08000000)

    def test_committed_recovery_leaves_pending_if_onefile_launcher_stays_running(self):
        self._write_committed_recovery_state()
        self.inspect_map[json.dumps(self.gui_identity, sort_keys=True)] = "running"
        self.inspect_map[json.dumps(self.gui_actual_identity, sort_keys=True)] = "exited"
        tx = self.make_transaction()
        now = [0.0]
        tx.clock = lambda: now[0]
        tx.sleep = lambda _seconds: now.__setitem__(0, now[0] + 1.0)
        with mock.patch.object(transaction_module.subprocess, "Popen") as relaunch:
            with self.assertRaisesRegex(UpdateTransactionError, "Proces rozruchowy"):
                tx.run(recover=True)
        self.assertTrue(tx.pending.exists(), "uncertain cleanup must preserve the recovery pointer")
        self.assertEqual([], self.launches, "COMMIT recovery must not run Setup N")
        relaunch.assert_not_called()

    def test_committed_recovery_preserves_pending_when_launcher_state_is_unknown(self):
        self._write_committed_recovery_state()
        self.inspect_map[json.dumps(self.gui_identity, sort_keys=True)] = "unknown"
        self.inspect_map[json.dumps(self.gui_actual_identity, sort_keys=True)] = "exited"
        tx = self.make_transaction()
        with mock.patch.object(transaction_module.subprocess, "Popen") as relaunch:
            with self.assertRaisesRegex(UpdateTransactionError, "stanu zatwierdzonej aplikacji"):
                tx.run(recover=True)
        self.assertTrue(tx.pending.exists())
        self.assertEqual([], self.launches, "COMMIT recovery must not run Setup N")
        relaunch.assert_not_called()

    def test_recovery_refuses_running_or_unknown_job_without_setup(self):
        state = {"schema": 1, "nonce": self.root.name, "phase": "manual_repair",
                 "request_sha256": hashlib.sha256(record_bytes(self.request)).hexdigest(),
                 "helper": HELPER, "setup": None, "gui": None,
                 "setup_job_nonce": "1" * 32, "gui_job_nonce": "2" * 32}
        write_record(self.root / "state.json", state)
        write_record(self.profile / "updates" / "pending.json", {"schema": 1, "nonce": self.root.name})
        self.inspect_map[json.dumps(HELPER, sort_keys=True)] = "exited"
        for job_status in ("running", "unknown"):
            with self.subTest(job_status=job_status), mock.patch(
                    "breakkeeper.update_process.inspect_job", return_value=job_status):
                tx = self.make_transaction()
                with self.assertRaisesRegex(UpdateTransactionError, "Proces poprzedniej aktualizacji"):
                    tx.run(recover=True)
                self.assertEqual([], self.launches, "Setup must not run while a prior job may still be live")

    def test_busy_real_app_lock_refuses_to_install(self):
        holder = SingleInstanceLock(self.profile / "app.lock")
        self.assertTrue(holder.acquire())
        try:
            tx = self.make_transaction()
            with self.assertRaisesRegex(UpdateTransactionError, "Profil nadal jest zajęty"):
                tx.run()
            self.assertEqual([], self.launches)
            self.assertTrue((self.profile / "updates" / "pending.json").exists())
        finally:
            holder.release()

    def test_late_health_after_abort_is_not_committed(self):
        self.health_when_gui_launched = False
        self.gui_stop = False
        tx = self.make_transaction()
        original_sleep = self.clock.sleep

        def late_receipt(_seconds):
            original_sleep(_seconds)
            write_record(self.root / "health.json", {"schema": 1, "nonce": self.root.name,
                "version": NEW, "image_sha256": HASH, "process": GUI, "event_loop": True})

        tx.sleep = late_receipt
        # The unowned/unknown identity keeps this attempt in manual repair even though a receipt appears later.
        self.inspect_map[json.dumps(GUI, sort_keys=True)] = "unknown"
        self.assertEqual(10, tx.run())
        self.assertEqual("manual_repair", tx.read_state()["phase"])
        self.assertNotIn(tx.read_state()["phase"], {"committed", "recovered"})

    def test_recovery_replaces_helper_identity_only_after_old_processes_exited(self):
        self.current_helper = NEW_HELPER
        self.inspect_map[json.dumps(HELPER, sort_keys=True)] = "exited"
        state = {"schema": 1, "nonce": self.root.name, "phase": "manual_repair",
                 "request_sha256": hashlib.sha256(record_bytes(self.request)).hexdigest(),
                 "helper": HELPER, "setup": None, "gui": None}
        write_record(self.root / "state.json", state)
        write_record(self.profile / "updates" / "pending.json", {"schema": 1, "nonce": self.root.name})
        tx = self.make_transaction()
        self.assertEqual(3, tx.run(recover=True))
        self.assertEqual(NEW_HELPER, tx.read_state()["helper"])
        self.assertEqual("recovered", tx.read_state()["phase"])


if __name__ == "__main__":
    unittest.main()
