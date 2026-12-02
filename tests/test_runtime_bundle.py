"""Synthetic runtimes only; no installed profile or signed release is altered."""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper import runtime_bundle as bundle
from breakkeeper.autorun import copy_executable_for_autorun
from breakkeeper import update_cache
from tests import test_update_cache as cache_tests, test_update_preparation as preparation_tests
from tests.test_update_cache import record_bytes, write_record
from breakkeeper import update_transaction as transaction


def make_inventory(root: Path, *, version="1.0.0", portable=False):
    internal = root / "_internal" / "lib"
    internal.mkdir(parents=True)
    (internal / "python.dll").write_bytes(b"synthetic Python runtime")
    executable = root / "Przerywnik.exe"
    if not executable.exists():
        executable.write_bytes(b"synthetic app")
    files = [executable, internal / "python.dll"]
    if portable:
        marker = root / "portable.flag"
        marker.write_bytes(b"")
        files.append(marker)
        (root / "data").mkdir()
        (root / "data" / "stats.json").write_bytes(b"PRIVATE PROFILE")
    payload = {"schema": 1, "version": version, "files": sorted([
        {"path": path.relative_to(root).as_posix(), "size_bytes": path.stat().st_size,
         "sha256": hashlib.sha256(path.read_bytes()).hexdigest()} for path in files
    ], key=lambda item: item["path"].casefold())}
    (root / "inventory.json").write_bytes(record_bytes(payload))
    return payload


class RuntimeBundleTests(unittest.TestCase):
    def test_autorun_copies_runtime_without_portable_mode_or_profile(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, target = root / "portable", root / "installed"
            source.mkdir()
            make_inventory(source, portable=True)
            copy_executable_for_autorun(source / "Przerywnik.exe", target / "Przerywnik.exe")
            self.assertEqual((target / "_internal/lib/python.dll").read_bytes(), b"synthetic Python runtime")
            self.assertFalse((target / "portable.flag").exists())
            self.assertFalse((target / "data").exists())
            self.assertNotIn("portable.flag", [item["path"] for item in json.loads((target / "inventory.json").read_bytes())["files"]])

    def test_incomplete_or_changed_runtime_never_publishes_executable(self):
        for failure in ("missing_inventory", "missing_dll", "changed_dll", "extra_dll"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source = root / "source"
                source.mkdir()
                make_inventory(source)
                if failure == "missing_inventory":
                    (source / "inventory.json").unlink()
                elif failure == "missing_dll":
                    (source / "_internal/lib/python.dll").unlink()
                elif failure == "changed_dll":
                    (source / "_internal/lib/python.dll").write_bytes(b"changed")
                else:
                    (source / "_internal/lib/unknown.dll").write_bytes(b"unexpected")
                with self.assertRaises((ValueError, OSError)):
                    bundle.copy_runtime_bundle(source / "Przerywnik.exe", root / "dest/Przerywnik.exe")
                self.assertFalse((root / "dest/Przerywnik.exe").exists())

    def test_existing_foreign_file_and_interrupted_copy_are_preserved(self):
        for failure in ("existing", "interrupted"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, target = root / "source", root / "target"
                source.mkdir()
                make_inventory(source)
                target.mkdir()
                foreign = target / "inventory.json"
                foreign.write_bytes(b"foreign")
                if failure == "existing":
                    with self.assertRaises(FileExistsError):
                        bundle.copy_runtime_bundle(source / "Przerywnik.exe", target / "Przerywnik.exe")
                else:
                    def fail(source_path, destination):
                        raise OSError("interrupted")
                    with self.assertRaises(OSError):
                        bundle.copy_runtime_bundle(source / "Przerywnik.exe", target / "Przerywnik.exe", copier=fail)
                self.assertEqual(foreign.read_bytes(), b"foreign")
                self.assertFalse((target / "Przerywnik.exe").exists())
                self.assertFalse((target / "_internal/lib/python.dll").exists())

    def test_helper_digest_and_exact_tree_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            make_inventory(root)
            executable = root / "Przerywnik.exe"
            digest = bundle.inventory_digest(root)
            image_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
            bundle.verify_runtime_bundle(executable, "1.0.0", image_hash, digest)
            for expected in (None, "0" * 64):
                with self.assertRaises(ValueError):
                    bundle.verify_runtime_bundle(executable, "1.0.0", image_hash, expected)
            (root / "foreign.dll").write_bytes(b"foreign")
            with self.assertRaises(ValueError):
                bundle.verify_runtime_bundle(executable, "1.0.0", image_hash, digest)

    def test_preparation_pins_complete_onedir_and_allows_single_process(self):
        with tempfile.TemporaryDirectory() as directory:
            with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                make_inventory(fixture.executable.parent)
                fixture.boot.return_value = None
                with (mock.patch("breakkeeper.update_security.load_publishers", return_value=("Fixture publisher",)),
                      mock.patch("breakkeeper.windows_trust.verify_installer", side_effect=fixture.trusted)):
                    root = fixture.prepare()
                request = transaction.read_record(root / "request.json")
                self.assertIsNone(request["parent_bootloader"])
                self.assertEqual(request["helper_inventory_sha256"], bundle.inventory_digest(root / "helper"))
                self.assertEqual((root / "helper/_internal/lib/python.dll").read_bytes(), b"synthetic Python runtime")

    def test_helper_entry_requires_signed_image_and_unchanged_complete_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / ("a" * 32) / "helper"
            root.mkdir(parents=True)
            make_inventory(root, version=transaction.APP_VERSION)
            image = root / "Przerywnik.exe"
            image_hash = hashlib.sha256(image.read_bytes()).hexdigest()
            request = {"helper_sha256": image_hash, "helper_size_bytes": image.stat().st_size,
                       "helper_inventory_sha256": bundle.inventory_digest(root)}
            operation = SimpleNamespace(current={"version": transaction.APP_VERSION}, request=request,
                                        publishers=("Test fixture publisher",), run=mock.Mock(return_value=0))
            with (mock.patch.object(transaction.sys, "executable", str(image)),
                  mock.patch.object(transaction.sys, "frozen", True, create=True),
                  mock.patch.object(transaction, "UpdateTransaction", return_value=operation),
                  mock.patch.object(transaction, "verify_installer", return_value=SimpleNamespace(
                      sha256=image_hash, size_bytes=image.stat().st_size))):
                self.assertEqual(transaction.helper_entry(root.parent.name), 0)
                operation.run.reset_mock()
                (root / "_internal/lib/python.dll").write_bytes(b"replaced runtime")
                with self.assertRaises(ValueError):
                    transaction.helper_entry(root.parent.name, recover=True)
                operation.run.assert_not_called()

    def test_signed_portable_recovery_descriptor_is_verified_and_bound_to_copy(self):
        for failure in ("valid", "version", "signature"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                source, target = root / "source", root / "target"
                source.mkdir()
                make_inventory(source, portable=True)
                descriptor = cache_tests.descriptor("1.0.0" if failure != "version" else "0.9.0", b"trusted Setup")
                write_record(source / "recovery.json", descriptor)
                image_hash = hashlib.sha256((source / "Przerywnik.exe").read_bytes()).hexdigest()
                with (mock.patch("breakkeeper.update_security.load_publishers", return_value=("Fixture publisher",)),
                      mock.patch("breakkeeper.windows_trust.verify_installer",
                                 side_effect=ValueError("signature refused") if failure == "signature" else None,
                                 return_value=SimpleNamespace(sha256=image_hash)) as trust):
                    if failure == "valid":
                        bundle.copy_runtime_bundle(source / "Przerywnik.exe", target / "Przerywnik.exe")
                        self.assertEqual(json.loads((target / "recovery.json").read_bytes()), descriptor)
                        self.assertIn("recovery.json", [item["path"] for item in json.loads((target / "inventory.json").read_bytes())["files"]])
                        trust.assert_called_once()
                    else:
                        with self.assertRaises(ValueError):
                            bundle.copy_runtime_bundle(source / "Przerywnik.exe", target / "Przerywnik.exe")
                        self.assertFalse((target / "Przerywnik.exe").exists())


class RuntimeCleanupTests(unittest.TestCase):
    def case(self):
        fixture = cache_tests.UpdateCacheTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        fixture.setUpVersions()
        folder = fixture.operation("d" * 32, fixture.descriptors["1.0.0"], fixture.descriptors["1.1.0"])
        make_inventory(folder / "helper")
        request = json.loads((folder / "request.json").read_bytes())
        request["helper_inventory_sha256"] = bundle.inventory_digest(folder / "helper")
        write_record(folder / "request.json", request)
        state = json.loads((folder / "state.json").read_bytes())
        state["request_sha256"] = hashlib.sha256(record_bytes(request)).hexdigest()
        write_record(folder / "state.json", state)
        write_record(folder / "ready.json", {"nonce": folder.name, "request_sha256": state["request_sha256"]})
        return fixture, folder

    def test_complete_runtime_cleanup_and_legacy_requests(self):
        fixture, folder = self.case()
        result = update_cache.cleanup_completed(fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=None)
        self.assertEqual(result["removed_operations"], 1)
        self.assertFalse(folder.exists())

    def test_altered_or_unknown_runtime_is_retained(self):
        for failure in ("altered", "unknown"):
            with self.subTest(failure=failure):
                fixture, folder = self.case()
                target = folder / "helper/_internal/lib/python.dll" if failure == "altered" else folder / "helper/_internal/lib/foreign.dll"
                target.write_bytes(b"foreign")
                result = update_cache.cleanup_completed(fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=None)
                self.assertEqual(result["removed_operations"], 0)
                self.assertEqual(target.read_bytes(), b"foreign")

    def test_locked_runtime_cleanup_resumes_from_journal(self):
        fixture, folder = self.case()
        original = update_cache._unlink_exact
        def locked(path):
            if path.name == "python.dll":
                raise PermissionError("runtime in use")
            return original(path)
        with mock.patch.object(update_cache, "_unlink_exact", side_effect=locked):
            result = update_cache.cleanup_completed(fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=None)
        self.assertEqual(result["removed_operations"], 0)
        self.assertTrue((folder / "request.json").exists())
        result = update_cache.cleanup_completed(fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=None)
        self.assertEqual(result["removed_operations"], 1)
        self.assertFalse(folder.exists())

    def test_large_runtime_cleanup_keeps_bounded_restart_proof(self):
        fixture, folder = self.case()
        root = folder / "helper"
        manifest = json.loads((root / "inventory.json").read_bytes())
        for index in range(240):
            name = f"_internal/lib/runtime-component-{index:04d}.dll"
            payload = f"synthetic component {index}".encode("ascii")
            (root / name).write_bytes(payload)
            manifest["files"].append({"path": name, "size_bytes": len(payload),
                                      "sha256": hashlib.sha256(payload).hexdigest()})
        manifest["files"].sort(key=lambda item: item["path"].casefold())
        write_record(root / "inventory.json", manifest)
        request = json.loads((folder / "request.json").read_bytes())
        request["helper_inventory_sha256"] = bundle.inventory_digest(root)
        write_record(folder / "request.json", request)
        state = json.loads((folder / "state.json").read_bytes())
        state["request_sha256"] = hashlib.sha256(record_bytes(request)).hexdigest()
        write_record(folder / "state.json", state)
        write_record(folder / "ready.json", {"nonce": folder.name, "request_sha256": state["request_sha256"]})
        original = update_cache._unlink_exact
        def locked(path):
            if path.name == "runtime-component-0239.dll":
                raise PermissionError("runtime in use")
            return original(path)
        with mock.patch.object(update_cache, "_unlink_exact", side_effect=locked):
            update_cache.cleanup_completed(fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=None)
        self.assertGreater((folder / "state.json").stat().st_size, 32768)
        result = update_cache.cleanup_completed(fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=None)
        self.assertEqual(result["removed_operations"], 1)
        self.assertFalse(folder.exists())


class PreparationRecoveryTests(unittest.TestCase):
    class HardCrash(BaseException):
        pass

    def hard_crash(self, fixture):
        def crash(source, destination):
            with destination.open("xb") as stream:
                stream.write(b"partial")
                stream.flush()
            raise self.HardCrash()
        with mock.patch.object(transaction, "copy_new", side_effect=crash):
            with self.assertRaises(self.HardCrash):
                fixture.prepare()
        return fixture.profile / "updates" / ("a" * 32)

    def test_129_controlled_copy_failures_do_not_accumulate_nonce_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                def interrupt(incoming, outgoing, *args, **kwargs):
                    outgoing.write(incoming.read(8))
                    raise OSError("fault during preparation copy")
                with mock.patch.object(transaction.shutil, "copyfileobj", side_effect=interrupt):
                    for index in range(129):
                        with self.subTest(attempt=index), self.assertRaises(OSError):
                            fixture.prepare()
                        self.assertFalse((fixture.profile / "updates" / ("a" * 32)).exists())
                self.assertEqual([path.name for path in (fixture.profile / "updates").iterdir()], ["update.lock"])

    def test_onedir_late_trust_failure_removes_owned_files_and_empty_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                make_inventory(fixture.executable.parent)
                def reject_helper(path, publishers, **kwargs):
                    value = fixture.trusted(path, publishers, **kwargs)
                    return value if Path(path) == fixture.executable else SimpleNamespace(sha256="0" * 64, size_bytes=1)
                fixture.verify.side_effect = reject_helper
                with (mock.patch("breakkeeper.update_security.load_publishers", return_value=("Fixture publisher",)),
                      mock.patch("breakkeeper.windows_trust.verify_installer", side_effect=fixture.trusted)):
                    with self.assertRaises(transaction.UpdateTransactionError):
                        fixture.prepare()
                self.assertFalse((fixture.profile / "updates" / ("a" * 32)).exists())

    def test_runtime_manifest_or_request_sync_fault_removes_owned_directories(self):
        for failure in ("runtime_inventory", "request_sync"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                    make_inventory(fixture.executable.parent)
                    fault = (mock.patch.object(bundle, "runtime_inventory", side_effect=ValueError("changed inventory"))
                             if failure == "runtime_inventory"
                             else mock.patch.object(transaction.os, "fsync", side_effect=OSError("request sync failed")))
                    with (mock.patch("breakkeeper.update_security.load_publishers", return_value=("Fixture publisher",)),
                          mock.patch("breakkeeper.windows_trust.verify_installer", side_effect=fixture.trusted),
                          fault):
                        with self.assertRaises((ValueError, OSError)):
                            fixture.prepare()
                    self.assertFalse((fixture.profile / "updates" / ("a" * 32)).exists())

    def test_hard_crash_partial_is_preserved_and_next_preparation_can_finish(self):
        for onedir in (False, True):
            with self.subTest(onedir=onedir), tempfile.TemporaryDirectory() as directory:
                with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                    if onedir:
                        make_inventory(fixture.executable.parent)
                    with (mock.patch("breakkeeper.update_security.load_publishers", return_value=("Fixture publisher",)),
                          mock.patch("breakkeeper.windows_trust.verify_installer", side_effect=fixture.trusted)):
                        abandoned = self.hard_crash(fixture)
                        self.assertEqual((abandoned / "candidate.exe").read_bytes(), b"partial")
                        with (mock.patch.object(update_cache, "inspect_identity", return_value="exited"),
                              mock.patch.object(transaction.secrets, "token_hex", return_value="b" * 32)):
                            prepared = fixture.prepare()
                    preserved = fixture.profile / "updates/preparation-recovery" / ("a" * 32)
                    self.assertEqual((preserved / "candidate.exe").read_bytes(), b"partial")
                    self.assertFalse(abandoned.exists())
                    self.assertTrue((prepared / "request.json").is_file())
                    self.assertEqual((prepared / "candidate.exe").read_bytes(), fixture.candidate.read_bytes())
                    self.assertEqual(update_cache.cleanup_completed(
                        fixture.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce=prepared.name)["blocked"], "")

    def test_foreign_changed_identity_or_live_unknown_owner_is_never_quarantined(self):
        for failure in ("foreign", "identity", "running", "unknown", "pending"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                    abandoned = self.hard_crash(fixture)
                    if failure == "foreign":
                        (abandoned / "user.txt").write_bytes(b"foreign content")
                    elif failure == "identity":
                        request = json.loads((abandoned / "request.json").read_bytes())
                        request["preparation_identity"]["inode"] += 1
                        write_record(abandoned / "request.json", request)
                    elif failure == "pending":
                        write_record(fixture.profile / "updates/pending.json", {"schema": 1, "nonce": abandoned.name})
                    owner = failure if failure in {"running", "unknown"} else "exited"
                    with mock.patch.object(update_cache, "inspect_identity", return_value=owner):
                        result = update_cache.quarantine_preparations(fixture.profile)
                    self.assertEqual(result["quarantined"], 0)
                    self.assertTrue(abandoned.exists())
                    self.assertEqual((abandoned / "candidate.exe").read_bytes(), b"partial")

    def test_preparation_archive_limit_preserves_all_bytes_and_reports_block(self):
        with tempfile.TemporaryDirectory() as directory:
            with preparation_tests.UpdatePreparationTests().preparation(Path(directory)) as fixture:
                abandoned = self.hard_crash(fixture)
                archive = fixture.profile / "updates/preparation-recovery"
                archive.mkdir()
                for index in range(128):
                    (archive / f"{index:032x}").mkdir()
                with mock.patch.object(update_cache, "inspect_identity", return_value="exited"):
                    result = update_cache.quarantine_preparations(fixture.profile)
                self.assertEqual(result["blocked"], "preparation_archive_limit")
                self.assertEqual((abandoned / "candidate.exe").read_bytes(), b"partial")
                self.assertEqual(len(list(archive.iterdir())), 128)

    @unittest.skipUnless(os.name == "nt", "Native process identity and no-clobber directory rename require Windows")
    def test_real_process_hard_exit_leaves_recoverable_partial_preparation(self):
        script = """
import os
import sys
from pathlib import Path
from tests.test_update_preparation import UpdatePreparationTests
from breakkeeper import update_transaction as transaction
from breakkeeper.update_process import current_identity
with UpdatePreparationTests().preparation(Path(sys.argv[1])) as fixture:
    fixture.parent.return_value = current_identity()
    fixture.boot.return_value = None
    sys.frozen = False
    def hard_exit(source, destination):
        with destination.open("xb") as stream:
            stream.write(b"hard-exit partial")
            stream.flush()
            os.fsync(stream.fileno())
        os._exit(86)
    transaction.copy_new = hard_exit
    fixture.prepare()
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            process = subprocess.run([sys.executable, "-B", "-c", script, str(root)],
                                     cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=30)
            self.assertEqual(process.returncode, 86, process.stderr.decode(errors="replace"))
            abandoned = root / "profile/updates" / ("a" * 32)
            self.assertEqual((abandoned / "candidate.exe").read_bytes(), b"hard-exit partial")
            result = update_cache.quarantine_preparations(root / "profile")
            self.assertEqual(result["quarantined"], 1)
            archived = root / "profile/updates/preparation-recovery" / ("a" * 32)
            self.assertEqual((archived / "candidate.exe").read_bytes(), b"hard-exit partial")
            self.assertFalse(abandoned.exists())


if __name__ == "__main__":
    unittest.main()
