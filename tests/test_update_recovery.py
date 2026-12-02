"""Recovery of an interrupted portable update after the target image vanished."""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from breakkeeper import APP_VERSION
from breakkeeper import update_bootstrap, update_transaction as tx
from breakkeeper.release_inventory import write_inventory
from breakkeeper.update_process import ProcessIdentity
from breakkeeper.update_transaction import UpdateTransaction, UpdateTransactionError, record_bytes, write_record
from breakkeeper.windows_trust import VerifiedInstaller
from scripts.build_release import APP_ROOT


NONCE = "e" * 32
JOB = "f" * 32
PUBLISHER = "Recovery Test Publisher"
APP_BYTES = b"restored old portable executable"
HELPER_BYTES = b"copied helper bytes"
DOC_BYTES = b"Portable release instructions"


def descriptor(version: str, content: bytes, channel: str) -> dict:
    digest = hashlib.sha256(content).hexdigest()
    return {
        "schema": 1,
        "version": version,
        "release_pack_id": f"przerywnik-{channel}-windows-x64-{version}".lower(),
        "download_url": f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-{version}.exe",
        "sha256": digest,
        "size_bytes": len(content),
        "platform": "windows-x64",
        "channel": channel,
        "inventory_schema": 1,
    }


class FakeProcess:
    def __init__(self, identity, owned=()):
        self.identity = ProcessIdentity.from_value(identity)
        self.owned = {json.dumps(self.identity.to_dict(), sort_keys=True)}
        self.owned.update(json.dumps(ProcessIdentity.from_value(i).to_dict(), sort_keys=True) for i in owned)

    def wait(self, _timeout):
        return 0

    def wait_tree(self, _timeout):
        return True

    def terminate_and_wait(self, _timeout):
        return True

    def owns_identity(self, value):
        return json.dumps(ProcessIdentity.from_value(value).to_dict(), sort_keys=True) in self.owned

    def detach_after_commit(self):
        pass

    def close(self):
        pass


class UpdateRecoveryTests(unittest.TestCase):
    def tempdir(self):
        return tempfile.TemporaryDirectory(dir=APP_ROOT / ".runtime" / "tests")

    def make_case(self, *, state_phase="installing", setup_receipt=True):
        temp = self.tempdir()
        base = Path(temp.name)
        target = base / "portable-app"
        target.mkdir()
        (target / "portable.flag").write_text("portable\n", encoding="utf-8")
        profile = target / "data"
        profile.mkdir()
        root = profile / "updates" / NONCE
        root.mkdir(parents=True)
        helper = root / "helper" / "Przerywnik.exe"
        helper.parent.mkdir()
        helper.write_bytes(HELPER_BYTES)
        recovery_setup = profile / "updates" / "recovery" / APP_VERSION / "Setup.exe"
        recovery_setup.parent.mkdir(parents=True)
        recovery_setup.write_bytes(b"signed recovery setup")
        old_channel = "beta" if "-" in APP_VERSION else "stable"
        current = descriptor(APP_VERSION, APP_BYTES, old_channel)
        next_release = descriptor("99.0.0", b"candidate", "stable")
        created = int(time.time())
        parent = {"pid": 701, "created_filetime": 7001, "image_absolute": str(target / "Przerywnik.exe")}
        request = {
            "schema": 1, "nonce": NONCE, "target": str(target), "profile": str(profile), "mode": "portable",
            "current": current, "next": next_release,
            "resume": {"state": "stopped", "remaining_seconds": 0,
                       "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0},
            "helper_sha256": hashlib.sha256(HELPER_BYTES).hexdigest(),
            "helper_size_bytes": len(HELPER_BYTES), "parent": parent, "parent_bootloader": None,
            "created_at": created, "expires_at": created + tx.REQUEST_TTL_SECONDS,
        }
        write_record(root / "request.json", request)
        write_record(profile / "updates" / "pending.json", {"schema": 1, "nonce": NONCE})
        prior_helper = {"pid": 702, "created_filetime": 7002, "image_absolute": str(helper)}
        prior_setup = {"pid": 703, "created_filetime": 7003, "image_absolute": str(recovery_setup)} if setup_receipt else None
        state = {
            "schema": 1, "nonce": NONCE, "phase": state_phase,
            "request_sha256": hashlib.sha256(record_bytes(request)).hexdigest(),
            "helper": prior_helper, "setup": prior_setup, "setup_job_nonce": JOB,
        }
        write_record(root / "state.json", state)
        return temp, target, profile, root, helper, recovery_setup, request, state

    def test_portable_target_allows_missing_image_only_for_valid_pending_recovery(self):
        with self.tempdir() as temp:
            target = Path(temp) / "portable"
            target.mkdir()
            (target / "portable.flag").write_text("", encoding="utf-8")
            (target / "data").mkdir()
            tx.validate_target(target, target / "data", "portable", require_executable=False)
            with self.assertRaises(UpdateTransactionError):
                tx.validate_target(target, target / "data", "portable")

        case = self.make_case()
        try:
            temp, target, profile, root, *_ = case
            with self.assertRaises(UpdateTransactionError):
                UpdateTransaction(root, publishers=(PUBLISHER,))
            self.assertEqual(UpdateTransaction(root, publishers=(PUBLISHER,), allow_missing_executable=True).target, target)

            write_record(profile / "updates" / "pending.json", {"schema": 1, "nonce": "a" * 32})
            with self.assertRaises(UpdateTransactionError):
                UpdateTransaction(root, publishers=(PUBLISHER,), allow_missing_executable=True)

            write_record(profile / "updates" / "pending.json", {"schema": 1, "nonce": root.name})
            request = tx.read_record(root / "request.json")
            request["profile"] = str(profile.parent / "other-profile")
            write_record(root / "request.json", request)
            with self.assertRaises(UpdateTransactionError):
                UpdateTransaction(root, publishers=(PUBLISHER,), allow_missing_executable=True)
        finally:
            case[0].cleanup()

    def test_normal_prepare_and_final_journal_cannot_bypass_missing_image_guard(self):
        case = self.make_case(state_phase="recovered")
        try:
            _, target, profile, root, *_ = case
            with self.assertRaises(UpdateTransactionError):
                UpdateTransaction(root, publishers=(PUBLISHER,), allow_missing_executable=True)
            with self.assertRaises(UpdateTransactionError):
                tx.prepare_request(None, root / "candidate.exe", profile / "updates" / "recovery" / APP_VERSION / "Setup.exe",
                                  target=target, profile=profile,
                                  resume={"state": "stopped", "remaining_seconds": 0,
                                          "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0},
                                  publishers=(PUBLISHER,), executable=target / "Przerywnik.exe")
        finally:
            case[0].cleanup()

    def test_reparse_target_image_is_rejected(self):
        with self.tempdir() as temp:
            target = Path(temp) / "portable"
            target.mkdir()
            (target / "portable.flag").touch()
            (target / "data").mkdir()
            external = Path(temp) / "outside.exe"
            external.write_bytes(b"outside")
            try:
                (target / "Przerywnik.exe").symlink_to(external)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation is unavailable in this test environment")
            with self.assertRaises((UpdateTransactionError, OSError)):
                tx.validate_target(target, target / "data", "portable", require_executable=False)

    def _run_recovery(self, *, setup_receipt: bool, job_status: str = "exited"):
        case = self.make_case(setup_receipt=setup_receipt)
        temp, target, profile, root, helper, setup_path, request, _ = case
        helper_id = {"pid": 704, "created_filetime": 7004, "image_absolute": str(helper)}
        setup_id = {"pid": 705, "created_filetime": 7005, "image_absolute": str(setup_path)}
        gui_id = {"pid": 706, "created_filetime": 7006, "image_absolute": str(target / "Przerywnik.exe")}
        gui_child = {"pid": 707, "created_filetime": 7007, "image_absolute": str(target / "Przerywnik.exe")}
        launches = []
        setup_authorizations = []

        def inspect(identity):
            identity = ProcessIdentity.from_value(identity).to_dict()
            if identity in (helper_id, gui_id, gui_child):
                return "running"
            return "exited"

        def verified(path, publishers, *, expected_version, expected_product_name):
            data = Path(path).read_bytes()
            return VerifiedInstaller(PUBLISHER, hashlib.sha256(data).hexdigest(), len(data), expected_version)

        def launcher(argv, cwd, job_nonce):
            argv = list(argv)
            launches.append(argv)
            if "/SILENT" in argv:
                write_record(root / "state.json", dict(tx.read_record(root / "state.json"), setup=setup_id))
                result = update_bootstrap.authorize_setup(NONCE, target, setup_path)
                setup_authorizations.append(result)
                (target / "Przerywnik.exe").write_bytes(APP_BYTES)
                docs = target / "docs"
                docs.mkdir()
                doc = docs / "INSTRUKCJA-UZYTKOWNIKA.md"
                doc.write_bytes(DOC_BYTES)
                write_inventory(target / "inventory.json", [
                    (target / "Przerywnik.exe", "Przerywnik.exe"),
                    (doc, "docs/INSTRUKCJA-UZYTKOWNIKA.md"),
                ], APP_VERSION)
                return FakeProcess(setup_id)
            process = FakeProcess(gui_id, owned=(gui_child,))
            image_hash = hashlib.sha256((target / "Przerywnik.exe").read_bytes()).hexdigest()
            write_record(root / "health.json", {
                "schema": 1, "nonce": NONCE, "version": APP_VERSION, "image_sha256": image_hash,
                "process": gui_child, "launcher": gui_id, "event_loop": True,
            })
            return process

        real_transaction = tx.UpdateTransaction
        clock_value = [0.0]

        def clock():
            clock_value[0] += 0.1
            return clock_value[0]

        def transaction_factory(path, **kwargs):
            return real_transaction(path, publishers=(PUBLISHER,), launcher=launcher, inspect=inspect,
                                    clock=clock, sleep=lambda _seconds: None, **kwargs)

        def inspect_job(_nonce):
            return job_status

        patches = (
            mock.patch.object(tx, "UpdateTransaction", side_effect=transaction_factory),
            mock.patch.object(update_bootstrap, "UpdateTransaction", side_effect=transaction_factory),
            mock.patch.object(tx, "verify_installer", side_effect=verified),
            mock.patch.object(update_bootstrap, "verify_installer", side_effect=verified),
            mock.patch.object(tx, "check_setup"), mock.patch.object(update_bootstrap, "check_setup"),
            mock.patch.object(tx, "pinned_setup"), mock.patch.object(tx, "cache_recovery_setup"),
            mock.patch.object(tx, "current_identity", return_value=ProcessIdentity.from_value(helper_id)),
            mock.patch.object(tx, "inspect_identity", side_effect=inspect),
            mock.patch.object(update_bootstrap, "inspect_identity", side_effect=inspect),
            mock.patch.object(tx, "is_current_process_in_job", return_value=True),
            mock.patch.object(update_bootstrap, "is_current_process_in_job", return_value=True),
            mock.patch("breakkeeper.update_process.inspect_job", side_effect=inspect_job),
            mock.patch.object(tx, "load_publishers", return_value=(PUBLISHER,)),
        )
        with mock.patch.object(__import__("sys"), "frozen", True, create=True), \
             mock.patch.object(__import__("sys"), "executable", str(helper)), \
             _patches(patches):
            result = update_bootstrap.private_entry(["--update-recover", NONCE])
        return case, result, launches, setup_authorizations

    def test_recovery_replays_setup_after_crash_with_or_without_setup_pid_receipt(self):
        for setup_receipt in (True, False):
            with self.subTest(setup_receipt=setup_receipt):
                case, result, launches, authorizations = self._run_recovery(setup_receipt=setup_receipt)
                try:
                    _, target, profile, root, *_ = case
                    self.assertEqual(result, 3)
                    self.assertEqual(authorizations, [2])
                    self.assertEqual(len(launches), 2)
                    self.assertTrue((target / "Przerywnik.exe").is_file())
                    self.assertEqual(tx.read_record(root / "state.json")["phase"], "recovered")
                    self.assertEqual(tx.read_record(root / "completed-pointer.json"), {"schema": 1, "nonce": NONCE})
                    self.assertTrue((target / "recovery.json").is_file())
                finally:
                    case[0].cleanup()

    def test_live_or_unknown_previous_job_blocks_without_launching_setup(self):
        for status in ("running", "unknown"):
            with self.subTest(status=status):
                case, result, launches, _ = self._run_recovery(setup_receipt=False, job_status=status)
                try:
                    _, target, _, root, *_ = case
                    self.assertEqual(result, 10)
                    self.assertEqual(launches, [])
                    self.assertFalse((target / "Przerywnik.exe").exists())
                    self.assertEqual(tx.read_record(root / "state.json")["phase"], "installing")
                finally:
                    case[0].cleanup()


class _patches:
    def __init__(self, patchers):
        self.patchers = patchers

    def __enter__(self):
        for patcher in self.patchers:
            patcher.start()
        return self

    def __exit__(self, *_exc):
        for patcher in reversed(self.patchers):
            patcher.stop()


if __name__ == "__main__":
    unittest.main()
