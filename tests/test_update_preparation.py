"""Synthetic filesystem preparation failures; native trust/processes are mocked.

These tests do not establish a signed installer or an end-to-end Windows update.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper import update_security as security
from breakkeeper import update_transaction as transaction
from breakkeeper.update_process import ProcessIdentity
from breakkeeper.windows_trust import VerifiedInstaller


PUBLISHERS = ("Fixture Publisher",)
RESUME = {"state": "working", "remaining_seconds": 40,
          "flow_accumulated_seconds": 3, "eye_care_elapsed_seconds": 2}


def descriptor(version, payload):
    return {
        "schema": 1, "version": version,
        "release_pack_id": f"przerywnik-stable-windows-x64-{version}",
        "download_url": f"https://eplecy.pl/downloads/Przerywnik-Setup-{version}.exe",
        "sha256": hashlib.sha256(payload).hexdigest(), "size_bytes": len(payload),
        "platform": "windows-x64", "channel": "stable", "inventory_schema": 1,
    }


class UpdatePreparationTests(unittest.TestCase):
    def test_copy_helpers_remove_fresh_partial_after_io_or_sync_failure(self):
        for module, function, error_type in (
            (transaction, transaction.copy_new, OSError),
            (security, security._copy_new_file, security.UpdateSecurityError),
        ):
            for failure in ("copy", "sync"):
                with self.subTest(module=module.__name__, failure=failure), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    source, target, unrelated = root / "source.exe", root / "copy.exe", root / "foreign.exe"
                    source.write_bytes(b"large synthetic source" * 65536)
                    unrelated.write_bytes(b"must remain")
                    def partial_copy(incoming, outgoing, *args, **kwargs):
                        outgoing.write(incoming.read(500000))
                        raise OSError("simulated partial I/O")
                    patcher = (
                        mock.patch.object(module.shutil, "copyfileobj", side_effect=partial_copy)
                        if failure == "copy" else mock.patch.object(module.os, "fsync", side_effect=OSError("sync failure"))
                    )
                    with patcher, self.assertRaises(error_type):
                        function(source, target)
                    self.assertFalse(target.exists())
                    self.assertEqual(unrelated.read_bytes(), b"must remain")
                    self.assertEqual(source.stat().st_size, len(b"large synthetic source") * 65536)

    def test_copy_helpers_never_remove_existing_foreign_target(self):
        for function in (transaction.copy_new, security._copy_new_file):
            with self.subTest(function=function.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, target = root / "source.exe", root / "target.exe"
                source.write_bytes(b"new source")
                target.write_bytes(b"foreign existing destination")
                original = target.stat()
                with self.assertRaises((FileExistsError, security.UpdateSecurityError)):
                    function(source, target)
                self.assertEqual(target.read_bytes(), b"foreign existing destination")
                self.assertEqual((target.stat().st_dev, target.stat().st_ino), (original.st_dev, original.st_ino))

    def test_identity_replacement_between_failed_copy_and_cleanup_is_preserved(self):
        for module, function, cleanup_name in (
            (transaction, transaction.copy_new, "_remove_owned_copy"),
            (security, security._copy_new_file, "_discard_created_file"),
        ):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                source, target, replacement = root / "source.exe", root / "target.exe", root / "replacement.exe"
                source.write_bytes(b"source" * 100000)
                replacement.write_bytes(b"foreign replacement")
                original_cleanup = getattr(module, cleanup_name)
                def replace_before_cleanup(path, identity):
                    os.replace(replacement, path)
                    original_cleanup(path, identity)
                def partial_copy(incoming, outgoing, *args, **kwargs):
                    outgoing.write(incoming.read(100000))
                    raise OSError("copy interrupted")
                with (
                    mock.patch.object(module.shutil, "copyfileobj", side_effect=partial_copy),
                    mock.patch.object(module, cleanup_name, side_effect=replace_before_cleanup),
                    self.assertRaises((OSError, security.UpdateSecurityError)),
                ):
                    function(source, target)
                self.assertEqual(target.read_bytes(), b"foreign replacement")

    @contextlib.contextmanager
    def preparation(self, base):
        target, profile = base / "app", base / "profile"
        target.mkdir()
        (profile / "updates").mkdir(parents=True)
        candidate, recovery, executable = base / "new.exe", base / "old.exe", target / "Przerywnik.exe"
        candidate.write_bytes(b"candidate" * 131072)
        recovery.write_bytes(b"recovery" * 131072)
        executable.write_bytes(b"helper" * 131072)
        old = descriptor("1.0.0", recovery.read_bytes())
        new = descriptor("1.1.0", candidate.read_bytes())
        (target / "recovery.json").write_text(json.dumps(old))
        info = SimpleNamespace(**new, package_type="installer")
        parent = ProcessIdentity(101, 1001, str(executable))
        bootloader = ProcessIdentity(100, 1000, str(executable))
        def trusted(path, publishers, **kwargs):
            data = Path(path).read_bytes()
            return VerifiedInstaller(PUBLISHERS[0], hashlib.sha256(data).hexdigest(), len(data), kwargs["expected_version"])
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(transaction, "APP_VERSION", "1.0.0"))
            stack.enter_context(mock.patch.object(transaction, "resolve_profile_paths", return_value=SimpleNamespace(portable=True)))
            stack.enter_context(mock.patch.object(transaction, "validate_target"))
            stack.enter_context(mock.patch.object(transaction, "check_setup"))
            verify = stack.enter_context(mock.patch.object(transaction, "verify_installer", side_effect=trusted))
            cache = stack.enter_context(mock.patch.object(transaction, "cache_recovery_setup", return_value=recovery))
            copies = stack.enter_context(mock.patch.object(transaction, "copy_new", wraps=transaction.copy_new))
            parent_mock = stack.enter_context(mock.patch.object(transaction, "current_identity", return_value=parent))
            boot_mock = stack.enter_context(mock.patch.object(transaction, "current_parent_identity", return_value=bootloader))
            disk = stack.enter_context(mock.patch.object(transaction.shutil, "disk_usage", return_value=SimpleNamespace(free=10**12)))
            stack.enter_context(mock.patch.object(transaction.secrets, "token_hex", return_value="a" * 32))
            stack.enter_context(mock.patch.object(transaction.sys, "frozen", True, create=True))
            def prepare(resume=None, image=None):
                return transaction.prepare_request(
                    info, candidate, recovery, target=target, profile=profile,
                    resume=RESUME.copy() if resume is None else resume, publishers=PUBLISHERS,
                    executable=executable if image is None else image,
                )
            yield SimpleNamespace(prepare=prepare, cache=cache, copies=copies, verify=verify, profile=profile,
                                  parent=parent_mock, boot=boot_mock, disk=disk, candidate=candidate,
                                  recovery=recovery, executable=executable, trusted=trusted)

    def test_resume_bootloader_and_other_preflight_guards_run_before_large_copies(self):
        for failure in ("resume", "bootloader", "parent", "disk", "pending", "cap", "executable"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                with self.preparation(Path(tmp)) as fixture:
                    resume, image = RESUME.copy(), None
                    if failure == "resume":
                        resume["state"] = "break"
                    elif failure == "bootloader":
                        fixture.boot.return_value = None
                    elif failure == "parent":
                        fixture.parent.side_effect = OSError("identity unavailable")
                    elif failure == "disk":
                        fixture.disk.return_value = SimpleNamespace(free=0)
                    elif failure == "pending":
                        (fixture.profile / "updates/pending.json").write_bytes(b"pending")
                    elif failure == "cap":
                        for index in range(129):
                            (fixture.profile / "updates" / f"foreign-{index}").write_bytes(b"unknown")
                    elif failure == "executable":
                        image = fixture.candidate
                    with self.assertRaises((transaction.UpdateTransactionError, OSError)):
                        fixture.prepare(resume=resume, image=image)
                    fixture.cache.assert_not_called()
                    fixture.copies.assert_not_called()
                    self.assertFalse((fixture.profile / "updates" / ("a" * 32)).exists())

    def test_prepare_partial_second_copy_cleans_only_fresh_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.preparation(Path(tmp)) as fixture:
                real_copy = transaction.shutil.copyfileobj
                calls = 0
                def fail_second(incoming, outgoing, *args, **kwargs):
                    nonlocal calls
                    calls += 1
                    if calls == 2:
                        outgoing.write(incoming.read(500000))
                        raise OSError("partial helper copy")
                    return real_copy(incoming, outgoing, *args, **kwargs)
                with mock.patch.object(transaction.shutil, "copyfileobj", side_effect=fail_second):
                    with self.assertRaises(OSError):
                        fixture.prepare()
                root = fixture.profile / "updates" / ("a" * 32)
                self.assertFalse((root / "candidate.exe").exists())
                self.assertFalse((root / "helper/Przerywnik.exe").exists())
                self.assertFalse((root / "request.json").exists())
                self.assertGreater(fixture.candidate.stat().st_size, 1000000)
                self.assertGreater(fixture.recovery.stat().st_size, 1000000)

    def test_helper_identity_replaced_before_rejection_survives_coordinator_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.preparation(Path(tmp)) as fixture:
                replacement = Path(tmp) / "foreign.exe"
                replacement.write_bytes(b"foreign replacement helper")
                def changed_helper(path, publishers, **kwargs):
                    if Path(path) != fixture.executable:
                        os.replace(replacement, path)
                        return VerifiedInstaller(PUBLISHERS[0], "0" * 64, 1, "1.0.0")
                    return fixture.trusted(path, publishers, **kwargs)
                fixture.verify.side_effect = changed_helper
                with self.assertRaises(transaction.UpdateTransactionError):
                    fixture.prepare()
                root = fixture.profile / "updates" / ("a" * 32)
                self.assertEqual((root / "helper/Przerywnik.exe").read_bytes(), b"foreign replacement helper")
                self.assertFalse((root / "candidate.exe").exists())
                self.assertFalse((root / "request.json").exists())

    def test_recovery_cache_trust_or_publish_failure_removes_large_own_temporary(self):
        for failure in ("trust", "publish", "concurrent_foreign"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                profile = root / "profile"
                profile.mkdir()
                source = root / "Setup.exe"
                source.write_bytes(b"synthetic unsigned source, trust mocked" * 65536)
                current = descriptor("1.0.0", source.read_bytes())
                destination = profile / "updates/recovery/1.0.0/Setup.exe"
                def publish(temporary, final):
                    if failure == "concurrent_foreign":
                        final.write_bytes(b"foreign concurrent destination")
                        raise FileExistsError(final)
                    raise OSError("atomic publication failed")
                with (
                    mock.patch.object(security, "pinned_setup", return_value=contextlib.nullcontext(source)),
                    mock.patch.object(security, "check_setup", side_effect=security.UpdateSecurityError("mock trust refusal") if failure == "trust" else [None, security.UpdateSecurityError("foreign signature")]) as trust,
                    mock.patch.object(security, "_publish_new_file", side_effect=publish) as publication,
                ):
                    with self.assertRaises((security.UpdateSecurityError, OSError)):
                        security.cache_recovery_setup(source, current, profile, PUBLISHERS)
                self.assertEqual(list(destination.parent.glob(".Setup-*.tmp.exe")), [])
                if failure == "concurrent_foreign":
                    self.assertEqual(destination.read_bytes(), b"foreign concurrent destination")
                else:
                    self.assertFalse(destination.exists())
                if failure == "trust":
                    publication.assert_not_called()
                    trust.assert_called_once()
                self.assertGreater(source.stat().st_size, 1000000)


if __name__ == "__main__":
    unittest.main()
