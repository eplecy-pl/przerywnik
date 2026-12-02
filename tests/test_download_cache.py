from __future__ import annotations

import hashlib
import io
import json
import stat
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper import download_cache as cache_module
from breakkeeper import update_installer as updater
from breakkeeper.update_checker import UpdateInfo


class Response(io.BytesIO):
    headers = {"Content-Type": "application/octet-stream"}


class DownloadCacheTests(unittest.TestCase):
    @staticmethod
    def info(data=b"fixture Setup bytes", version="1.2.3"):
        return UpdateInfo(
            version, "stable", "optional", "", "", f"https://eplecy.pl/Przerywnik-Setup-{version}.exe",
            hashlib.sha256(data).hexdigest(), "0.0.0", package_type="installer", size_bytes=len(data),
        )

    @staticmethod
    def installer(root):
        return updater.UpdateInstaller(["eplecy.pl"], updates_dir=root / "profile" / "updates", app_dir=root / "app")

    def fetch(self, installer, data=b"fixture Setup bytes", info=None, **kwargs):
        with mock.patch.object(updater, "open_allowed_https", return_value=Response(data)) as network:
            target = installer.download(info or self.info(data), **kwargs)
        return target, network

    def test_complete_is_hashed_atomic_and_reused_without_network(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            target, network = self.fetch(installer)
            self.assertEqual(target.parent, root / "profile/updates/downloads")
            self.assertEqual(target.suffix, ".exe")
            network.assert_called_once_with(
                self.info().download_url, ["eplecy.pl"], timeout=15, user_agent=updater.USER_AGENT, exact_host="eplecy.pl",
            )
            with mock.patch.object(updater, "open_allowed_https") as second:
                self.assertEqual(self.installer(root).download(self.info()), target)
                second.assert_not_called()
            receipts = list(target.parent.glob("*.json"))
            self.assertEqual(len(receipts), 1)
            record = json.loads(receipts[0].read_bytes())
            self.assertEqual((record["state"], record["size_bytes"]), ("complete", len(target.read_bytes())))
            self.assertFalse(list(target.parent.glob("*.partial")))
            self.assertFalse(list(target.parent.glob("*.tmp")))

    def test_same_worker_holds_candidate_and_recovery_next_worker_cleans_old(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            candidate, _ = self.fetch(installer, b"new", self.info(b"new", "2.0.0"))
            recovery, _ = self.fetch(installer, b"old", self.info(b"old", "1.0.0"))
            self.assertEqual(candidate.read_bytes(), b"new")
            self.assertEqual(recovery.read_bytes(), b"old")
            self.assertEqual(installer._held_downloads, {candidate, recovery})
            unknown = candidate.parent / "leave-me.txt"
            unknown.write_bytes(b"foreign content")
            transaction = root / "profile/updates/transactions"
            transaction.mkdir()
            (transaction / "active.json").write_bytes(b"do not touch")
            previous_recovery = root / "profile/updates/recovery.exe"
            previous_recovery.write_bytes(b"retained recovery")
            latest, _ = self.fetch(self.installer(root), b"latest", self.info(b"latest", "3.0.0"))
            self.assertTrue(latest.is_file())
            self.assertFalse(candidate.exists())
            self.assertFalse(recovery.exists())
            self.assertEqual(unknown.read_bytes(), b"foreign content")
            self.assertEqual((transaction / "active.json").read_bytes(), b"do not touch")
            self.assertEqual(previous_recovery.read_bytes(), b"retained recovery")

    def test_cancel_and_network_error_remove_only_current_partial_receipt(self):
        for failure in ("cancel", "network", "progress", "content_type"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                installer = self.installer(root)
                held, _ = self.fetch(installer)
                cancel = threading.Event()
                response = Response(b"candidate")
                if failure == "network":
                    response.read = mock.Mock(side_effect=[b"cand", OSError("offline")])
                if failure == "content_type":
                    response.headers = {"Content-Type": "text/html"}
                def progress(written, total):
                    if failure == "cancel":
                        cancel.set()
                    if failure == "progress":
                        raise RuntimeError("UI progress failed")
                with mock.patch.object(updater, "open_allowed_https", return_value=response):
                    with self.assertRaises((RuntimeError, ValueError, OSError)):
                        installer.download(self.info(b"candidate", "2.0.0"), cancel=cancel, progress=progress)
                self.assertEqual(held.read_bytes(), b"fixture Setup bytes")
                self.assertEqual(len(list(held.parent.iterdir())), 2)

    def test_wrong_hash_truncation_and_oversize_never_produce_complete_file(self):
        for payload, info in (
            (b"wrong", self.info(b"right")),
            (b"short", self.info(b"longer-file")),
            (b"too-long", self.info(b"short")),
        ):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as tmp:
                installer = self.installer(Path(tmp))
                with self.assertRaises(ValueError):
                    self.fetch(installer, payload, info)
                self.assertEqual(list((installer.updates_dir / "downloads").iterdir()), [])

    def test_unknown_size_is_bounded_and_receipt_records_actual_size_for_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            info = replace(self.info(b"legacy"), size_bytes=0)
            target, _ = self.fetch(installer, b"legacy", info)
            record = json.loads(next(target.parent.glob("*.json")).read_bytes())
            self.assertEqual((record["expected_size"], record["size_bytes"]), (0, 6))
            with mock.patch.object(updater, "open_allowed_https") as network:
                self.assertEqual(self.installer(root).download(info), target)
                network.assert_not_called()

    def test_corrupt_complete_cannot_be_reused_and_held_corruption_is_preserved(self):
        for corruption in (b"x" * len(b"fixture Setup bytes"), b"short"):
            with self.subTest(corruption=corruption), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                installer = self.installer(root)
                target, _ = self.fetch(installer)
                target.write_bytes(corruption)
                with mock.patch.object(updater, "open_allowed_https") as network:
                    with self.assertRaises(ValueError):
                        installer.download(self.info())
                    network.assert_not_called()
                self.assertEqual(target.read_bytes(), corruption)
                receipt = next(target.parent.glob("*.json"))
                original_receipt = receipt.read_bytes()
                with mock.patch.object(updater, "open_allowed_https") as network:
                    with self.assertRaisesRegex(ValueError, "zachowano"):
                        self.installer(root).download(self.info())
                    network.assert_not_called()
                self.assertEqual(target.read_bytes(), corruption)
                self.assertEqual(receipt.read_bytes(), original_receipt)
                other, _ = self.fetch(self.installer(root), b"different release", self.info(b"different release", "2.0.0"))
                self.assertTrue(other.exists())
                self.assertEqual(target.read_bytes(), corruption)

    def test_power_loss_partial_without_identity_and_malformed_metadata_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            cache = cache_module.DownloadCache(installer.updates_dir, updater.MAX_UPDATE_BYTES)
            info = self.info()
            entry, ready = cache.begin(info.version, info.sha256, info.size_bytes, ".exe", set())
            self.assertFalse(ready)
            entry.partial.write_bytes(b"interrupted download")
            entry.temporary_receipt.write_bytes(b"interrupted metadata")
            before = {path.name: path.read_bytes() for path in entry.root.iterdir()}
            with mock.patch.object(updater, "open_allowed_https") as network:
                with self.assertRaisesRegex(ValueError, "tożsamości"):
                    installer.download(info)
                network.assert_not_called()
            self.assertEqual(before, {path.name: path.read_bytes() for path in entry.root.iterdir()})
            target, _ = self.fetch(installer, b"different", self.info(b"different", "2.0.0"))
            self.assertEqual(target.read_bytes(), b"different")
            self.assertEqual(entry.partial.read_bytes(), b"interrupted download")
            self.assertEqual(entry.temporary_receipt.read_bytes(), b"interrupted metadata")

    def test_repeated_new_workers_leave_one_owned_complete_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for number in range(12):
                payload = f"Setup {number}".encode()
                target, _ = self.fetch(self.installer(root), payload, self.info(payload, f"1.0.{number}"))
                self.assertEqual(len(list(target.parent.iterdir())), 2)
                self.assertEqual(target.read_bytes(), payload)

    def test_cache_budget_preserves_held_candidate_when_recovery_cannot_fit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            with mock.patch.object(cache_module, "MAX_CACHE_BYTES", 6000):
                candidate, _ = self.fetch(installer, b"a" * 1000, self.info(b"a" * 1000, "2.0.0"))
                with mock.patch.object(updater, "open_allowed_https") as network:
                    with self.assertRaisesRegex(ValueError, "limit"):
                        installer.download(self.info(b"b" * 1000, "1.0.0"))
                    network.assert_not_called()
                self.assertEqual(candidate.read_bytes(), b"a" * 1000)

    def test_crash_after_atomic_payload_rename_before_receipt_is_recoverable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            cache = cache_module.DownloadCache(installer.updates_dir, updater.MAX_UPDATE_BYTES)
            info = self.info()
            entry, _ = cache.begin(info.version, info.sha256, info.size_bytes, ".exe", set())
            entry.target.write_bytes(b"fixture Setup bytes")
            target, network = self.fetch(installer)
            network.assert_not_called()
            self.assertEqual(target.read_bytes(), b"fixture Setup bytes")
            self.fetch(self.installer(root), b"next", self.info(b"next", "2.0.0"))
            self.assertFalse(entry.target.exists())
            self.assertFalse(entry.receipt.exists())

    def test_older_temporary_receipt_requires_closed_matching_content_before_any_removal(self):
        for variant in ("malformed", "foreign_state", "matching"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                target, _ = self.fetch(self.installer(root))
                receipt = next(target.parent.glob("*.json"))
                record = json.loads(receipt.read_bytes())
                temporary = receipt.with_name(receipt.name + ".tmp")
                if variant == "malformed":
                    raw = b"foreign broken metadata"
                elif variant == "foreign_state":
                    raw = json.dumps({**record, "state": "partial", "size_bytes": 0}).encode()
                else:
                    raw = receipt.read_bytes()
                temporary.write_bytes(raw)
                original_receipt = receipt.read_bytes()
                other, _ = self.fetch(self.installer(root), b"next", self.info(b"next", "2.0.0"))
                self.assertTrue(other.exists())
                if variant == "matching":
                    self.assertFalse(target.exists())
                    self.assertFalse(receipt.exists())
                    self.assertFalse(temporary.exists())
                else:
                    self.assertEqual(target.read_bytes(), b"fixture Setup bytes")
                    self.assertEqual(receipt.read_bytes(), original_receipt)
                    self.assertEqual(temporary.read_bytes(), raw)

    def test_same_run_partial_requires_exclusive_creation_identity(self):
        for variant in ("foreign_existing", "replaced"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                installer = self.installer(Path(tmp))
                cache = cache_module.DownloadCache(installer.updates_dir, updater.MAX_UPDATE_BYTES)
                info = self.info()
                entry, _ = cache.begin(info.version, info.sha256, info.size_bytes, ".exe", set())
                original_receipt = entry.receipt.read_bytes()
                if variant == "foreign_existing":
                    entry.partial.write_bytes(b"foreign file occupying partial name")
                    with self.assertRaises(FileExistsError):
                        cache.open_partial(entry)
                else:
                    with cache.open_partial(entry) as stream:
                        stream.write(b"fixture Setup bytes")
                    foreign = Path(tmp) / "replacement"
                    foreign.write_bytes(b"foreign replacement partial")
                    foreign.replace(entry.partial)
                    with self.assertRaisesRegex(ValueError, "tożsamość"):
                        cache.finish(entry)
                expected = entry.partial.read_bytes()
                cache.abort(entry)
                self.assertEqual(entry.partial.read_bytes(), expected)
                self.assertEqual(entry.receipt.read_bytes(), original_receipt)

    def test_payload_change_during_hash_is_detected_even_with_identical_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, _ = self.fetch(self.installer(root))
            replacement = root / "replacement.exe"
            replacement.write_bytes(target.read_bytes())
            receipt = next(target.parent.glob("*.json"))
            original_receipt = receipt.read_bytes()
            real_digest = cache_module._digest
            def changed_digest(path):
                digest = real_digest(path)
                if path == target:
                    replacement.replace(target)
                return digest
            with mock.patch.object(cache_module, "_digest", side_effect=changed_digest), mock.patch.object(updater, "open_allowed_https") as network:
                with self.assertRaisesRegex(ValueError, "Tożsamość"):
                    self.installer(root).download(self.info())
                network.assert_not_called()
            self.assertEqual(target.read_bytes(), b"fixture Setup bytes")
            self.assertEqual(receipt.read_bytes(), original_receipt)

    def test_same_run_receipt_failure_cleans_only_exclusive_inode(self):
        for variant in ("own", "replaced"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                installer = self.installer(Path(tmp))
                cache = cache_module.DownloadCache(installer.updates_dir, updater.MAX_UPDATE_BYTES)
                foreign = Path(tmp) / "foreign"
                foreign.write_bytes(b"foreign metadata replacement")
                discard = cache._discard_same_run
                def cleanup(path):
                    if variant == "replaced":
                        foreign.replace(path)
                    discard(path)
                with mock.patch.object(cache_module.os, "fsync", side_effect=OSError("sync interrupted")), mock.patch.object(cache, "_discard_same_run", side_effect=cleanup):
                    with self.assertRaises(OSError):
                        cache.begin(self.info().version, self.info().sha256, self.info().size_bytes, ".exe", set())
                files = list(cache.root.iterdir())
                if variant == "own":
                    self.assertEqual(files, [])
                else:
                    self.assertEqual(len(files), 1)
                    self.assertEqual(files[0].read_bytes(), b"foreign metadata replacement")

    def test_finish_receipt_failure_discards_only_verified_same_run_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            installer = self.installer(Path(tmp))
            cache = cache_module.DownloadCache(installer.updates_dir, updater.MAX_UPDATE_BYTES)
            info = self.info()
            entry, _ = cache.begin(info.version, info.sha256, info.size_bytes, ".exe", set())
            with cache.open_partial(entry) as stream:
                stream.write(b"fixture Setup bytes")
            with mock.patch.object(cache_module.os, "fsync", side_effect=OSError("receipt sync failed")):
                with self.assertRaises(OSError):
                    cache.finish(entry)
            self.assertTrue(entry.target.exists())
            cache.abort(entry)
            self.assertEqual(list(entry.root.iterdir()), [])

    def test_reparse_unknown_is_preserved_without_following_or_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            target, _ = self.fetch(installer)
            unknown = target.parent / "unknown-junction"
            unknown.mkdir()
            original_scandir = cache_module.os.scandir
            class MarkedEntry:
                def __init__(self, entry):
                    self.path = entry.path
                    self.entry = entry
                def stat(self, **kwargs):
                    if Path(self.path) == unknown:
                        return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                    return self.entry.stat(**kwargs)
            class Scan:
                def __init__(self, path):
                    self.scan = original_scandir(path)
                def __enter__(self):
                    return (MarkedEntry(entry) for entry in self.scan)
                def __exit__(self, *args):
                    self.scan.close()
            with mock.patch.object(cache_module.os, "scandir", side_effect=Scan), mock.patch.object(updater, "open_allowed_https") as network:
                with self.assertRaisesRegex(ValueError, "reparse point"):
                    self.installer(root).download(self.info(b"next", "2.0.0"))
                network.assert_not_called()
            self.assertTrue(unknown.is_dir())
            self.assertEqual(target.read_bytes(), b"fixture Setup bytes")

    def test_foreign_receipt_and_nested_unknown_bytes_are_preserved_and_budgeted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            downloads = installer.updates_dir / "downloads"
            foreign = downloads / "foreign/subdir"
            foreign.mkdir(parents=True)
            (foreign / "large.bin").write_bytes(b"x" * 12000)
            bad_receipt = downloads / ("a" * 64 + ".json")
            bad_receipt.write_text('{"schema":1,"target":"../recovery.exe"}')
            before = {path.relative_to(downloads): path.read_bytes() for path in downloads.rglob("*") if path.is_file()}
            with mock.patch.object(cache_module, "MAX_CACHE_BYTES", 10000), mock.patch.object(updater, "open_allowed_https") as network:
                with self.assertRaisesRegex(ValueError, "limit"):
                    installer.download(self.info())
                network.assert_not_called()
            after = {path.relative_to(downloads): path.read_bytes() for path in downloads.rglob("*") if path.is_file()}
            self.assertEqual(before, after)

    def test_unknown_entry_count_and_low_disk_refuse_before_network(self):
        for failure in ("count", "disk"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as tmp:
                installer = self.installer(Path(tmp))
                downloads = installer.updates_dir / "downloads"
                downloads.mkdir(parents=True)
                (downloads / "unknown").write_bytes(b"keep")
                with (
                    mock.patch.object(cache_module, "MAX_CACHE_ENTRIES", 1 if failure == "count" else 256),
                    mock.patch.object(cache_module.shutil, "disk_usage", return_value=SimpleNamespace(free=0 if failure == "disk" else 10**12)),
                    mock.patch.object(updater, "open_allowed_https") as network,
                ):
                    with self.assertRaises(ValueError):
                        installer.download(self.info())
                    network.assert_not_called()
                self.assertEqual((downloads / "unknown").read_bytes(), b"keep")

    def test_profile_reparse_attribute_is_rejected_before_directory_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profile"
            profile.mkdir()
            original_lstat = Path.lstat
            def lstat(path, *args, **kwargs):
                if path == profile:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                return original_lstat(path, *args, **kwargs)
            with mock.patch.object(Path, "lstat", new=lstat), mock.patch.object(updater, "open_allowed_https") as network:
                with self.assertRaises(OSError):
                    self.installer(root).download(self.info())
                network.assert_not_called()
            self.assertFalse((profile / "updates").exists())

    def test_pre_cancel_invalid_url_and_invalid_identity_do_not_write(self):
        invalid = (
            replace(self.info(), download_url="http://eplecy.pl/file.exe"),
            replace(self.info(), download_url="https://evil.example/file.exe"),
            replace(self.info(), sha256="not-a-hash"), replace(self.info(), size_bytes=True),
            replace(self.info(), size_bytes=updater.MAX_UPDATE_BYTES + 1),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            installer = self.installer(root)
            for info in invalid:
                with self.subTest(info=info), self.assertRaises(ValueError):
                    installer.download(info)
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(updater.UpdateCancelled):
                installer.download(self.info(), cancel=cancel)
            self.assertFalse((root / "profile").exists())


if __name__ == "__main__":
    unittest.main()
