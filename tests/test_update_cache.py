"""Synthetic-only updater-cache retention tests.

TEST_TEMP_OK: TemporaryDirectory confines every generated artifact to a fresh
test fixture; this suite never calls cleanup on an installed user profile.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from breakkeeper import update_cache


def descriptor(version: str, payload: bytes) -> dict:
    return {
        "schema": 1,
        "version": version,
        "release_pack_id": f"przerywnik-stable-{version}",
        "download_url": f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-{version}.exe",
        "sha256": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
        "platform": "windows-x64",
        "channel": "stable",
        "inventory_schema": 1,
    }


def record_bytes(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def write_record(path: Path, value: dict) -> None:
    path.write_bytes(record_bytes(value))


class UpdateCacheTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.base = Path(self.directory.name)
        self.profile = self.base / "profile"
        self.target = self.base / "install"
        self.updates = self.profile / "updates"
        self.profile.mkdir()
        self.target.mkdir()
        self.updates.mkdir()

    def tearDown(self):
        self.directory.cleanup()

    def operation(self, nonce: str, current: dict, next_release: dict, *, extras=()) -> Path:
        folder = self.updates / nonce
        helper_dir = folder / "helper"
        helper_dir.mkdir(parents=True)
        helper_bytes = b"synthetic-app-image-" + nonce.encode("ascii")
        candidate_bytes = b"synthetic-setup-" + next_release["version"].encode("ascii")
        if len(candidate_bytes) != next_release["size_bytes"] or hashlib.sha256(candidate_bytes).hexdigest() != next_release["sha256"]:
            candidate_bytes = self.setup_bytes[next_release["version"]]
        (folder / "candidate.exe").write_bytes(candidate_bytes)
        (helper_dir / "Przerywnik.exe").write_bytes(helper_bytes)
        request = {
            "schema": 1,
            "nonce": nonce,
            "target": str(self.target),
            "profile": str(self.profile),
            "mode": "portable",
            "current": current,
            "next": next_release,
            "resume": {"state": "stopped", "remaining_seconds": 0,
                       "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0},
            "helper_sha256": hashlib.sha256(helper_bytes).hexdigest(),
            "helper_size_bytes": len(helper_bytes),
            "parent": {"pid": 1, "created_filetime": 1, "image_absolute": str(self.target / "Przerywnik.exe")},
            "parent_bootloader": None,
            "created_at": 1_800_000_000,
            "expires_at": 1_800_000_900,
        }
        request_hash = hashlib.sha256(record_bytes(request)).hexdigest()
        write_record(folder / "request.json", request)
        gui = {"pid": 3, "created_filetime": 3, "image_absolute": str(self.target / "Przerywnik.exe")}
        gui_actual = {"pid": 4, "created_filetime": 4, "image_absolute": str(self.target / "Przerywnik.exe")}
        state = {"schema": 1, "nonce": nonce, "phase": "committed", "request_sha256": request_hash,
                 "expected_version": next_release["version"], "expected_image_sha256": "c" * 64,
                 "gui": gui, "gui_actual": gui_actual}
        write_record(folder / "state.json", state)
        write_record(folder / "ready.json", {"nonce": nonce, "request_sha256": request_hash})
        write_record(folder / "completed-pointer.json", {"schema": 1, "nonce": nonce})
        for name, value in extras:
            (folder / name).write_bytes(value)
        return folder

    def recovery(self, item: dict) -> Path:
        folder = self.updates / "recovery" / item["version"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "Setup.exe").write_bytes(self.setup_bytes[item["version"]])
        return folder

    def setUpVersions(self):
        self.setup_bytes = {
            version: f"installer-bytes-{version}".encode("ascii")
            for version in ("0.8.0", "0.9.0", "1.0.0", "1.1.0")
        }
        self.descriptors = {version: descriptor(version, payload)
                            for version, payload in self.setup_bytes.items()}

    def test_removes_only_verified_old_staging_and_recovery_versions(self):
        self.setUpVersions()
        self.operation("1" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        self.operation("2" * 32, self.descriptors["0.9.0"], self.descriptors["1.0.0"])
        self.operation("3" * 32, self.descriptors["1.0.0"], self.descriptors["1.1.0"])
        recovery_dirs = {version: self.recovery(item) for version, item in self.descriptors.items()}
        result = update_cache.cleanup_completed(
            self.profile, keep_versions={"1.0.0", "1.1.0"}, active_nonce="3" * 32)

        self.assertEqual(2, result["removed_operations"])
        self.assertTrue((self.updates / ("3" * 32) / "request.json").exists(), "active transaction remains")
        self.assertFalse((self.updates / ("1" * 32)).exists())
        self.assertFalse((self.updates / ("2" * 32)).exists())
        self.assertFalse(recovery_dirs["0.8.0"].exists())
        self.assertFalse(recovery_dirs["0.9.0"].exists())
        self.assertTrue((recovery_dirs["1.0.0"] / "Setup.exe").exists())
        self.assertTrue((recovery_dirs["1.1.0"] / "Setup.exe").exists())

    def test_pending_and_active_operations_are_never_removed(self):
        self.setUpVersions()
        active = self.operation("a" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        pending = self.operation("b" * 32, self.descriptors["0.9.0"], self.descriptors["1.0.0"])
        other = self.operation("c" * 32, self.descriptors["1.0.0"], self.descriptors["1.1.0"])
        write_record(self.updates / "pending.json", {"schema": 1, "nonce": "b" * 32})
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce="a" * 32)
        self.assertTrue((active / "candidate.exe").exists())
        self.assertTrue((pending / "candidate.exe").exists())
        self.assertFalse(other.exists())
        self.assertEqual(1, result["skipped_active"])
        self.assertEqual(1, result["skipped_pending"])

    def test_active_request_automatically_retains_its_current_and_next_setups(self):
        self.setUpVersions()
        nonce = "5" * 32
        self.operation(nonce, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        current_cache = self.recovery(self.descriptors["0.8.0"])
        next_cache = self.recovery(self.descriptors["0.9.0"])
        update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=nonce)
        self.assertTrue((current_cache / "Setup.exe").exists())
        self.assertTrue((next_cache / "Setup.exe").exists())

    def test_unknown_transaction_element_preserves_that_transaction(self):
        self.setUpVersions()
        folder = self.operation("d" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"],
                                extras=(("valuable.bin", b"keep me"),))
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertTrue((folder / "candidate.exe").exists())
        self.assertTrue((folder / "valuable.bin").exists())
        self.assertEqual(1, result["skipped_changed"])

    def test_changed_staged_binary_preserves_transaction_and_its_cache(self):
        self.setUpVersions()
        folder = self.operation("e" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        recovery = self.recovery(self.descriptors["0.8.0"])
        (folder / "candidate.exe").write_bytes(b"different bytes")
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertTrue((folder / "candidate.exe").exists())
        self.assertTrue((folder / "request.json").exists())
        self.assertTrue((recovery / "Setup.exe").exists())
        self.assertEqual(1, result["skipped_changed"])

    def test_changed_recovery_cache_preserves_cache_and_its_source_transaction(self):
        self.setUpVersions()
        folder = self.operation("f" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        recovery = self.recovery(self.descriptors["0.8.0"])
        (recovery / "Setup.exe").write_bytes(b"changed")
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertTrue((folder / "candidate.exe").exists())
        self.assertTrue((recovery / "Setup.exe").exists())
        self.assertEqual(1, result["skipped_changed"])

    def test_unknown_recovery_child_preserves_cache_and_source_transaction(self):
        self.setUpVersions()
        folder = self.operation("0" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        recovery = self.recovery(self.descriptors["0.8.0"])
        (recovery / "notes.txt").write_text("unknown", encoding="utf-8")
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertTrue((folder / "candidate.exe").exists())
        self.assertTrue((recovery / "Setup.exe").exists())
        self.assertTrue((recovery / "notes.txt").exists())
        self.assertEqual(1, result["skipped_changed"])

    def test_locked_binary_and_metadata_can_be_retried_without_losing_receipts(self):
        self.setUpVersions()
        nonce = "9" * 32
        health = {"schema": 1, "nonce": nonce, "version": "0.9.0", "image_sha256": "c" * 64,
                  "process": {"pid": 4, "created_filetime": 4,
                              "image_absolute": str(self.target / "Przerywnik.exe")},
                  "launcher": {"pid": 3, "created_filetime": 3,
                               "image_absolute": str(self.target / "Przerywnik.exe")},
                  "event_loop": True}
        folder = self.operation(nonce, self.descriptors["0.8.0"], self.descriptors["0.9.0"],
                                extras=(("health.json", record_bytes(health)),))
        original_unlink = update_cache._unlink_exact

        def locked_helper(path: Path):
            if path.name == "Przerywnik.exe":
                raise PermissionError("synthetic file lock")
            original_unlink(path)

        with mock.patch.object(update_cache, "_unlink_exact", side_effect=locked_helper):
            first = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual(1, first["skipped_locked"])
        self.assertFalse((folder / "candidate.exe").exists())
        self.assertTrue((folder / "request.json").exists())
        self.assertTrue((folder / "helper" / "Przerywnik.exe").exists())

        def locked_health(path: Path):
            if path.name == "health.json":
                raise PermissionError("synthetic metadata lock")
            original_unlink(path)

        with mock.patch.object(update_cache, "_unlink_exact", side_effect=locked_health):
            second = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual(1, second["skipped_locked"])
        self.assertTrue((folder / "request.json").exists())
        third = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual(1, third["removed_operations"])
        self.assertFalse(folder.exists())

    def test_locked_state_journal_after_binary_removal_is_retryable(self):
        self.setUpVersions()
        folder = self.operation("2" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        with mock.patch.object(update_cache, "_write_state_in_place", side_effect=PermissionError("synthetic journal lock")):
            first = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual(1, first["skipped_locked"])
        self.assertTrue((folder / "request.json").exists())
        self.assertTrue((folder / "completed-pointer.json").exists())
        self.assertFalse((folder / "candidate.exe").exists())
        self.assertTrue((folder / "helper").exists())
        self.assertEqual([], list((folder / "helper").iterdir()))
        second = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual(1, second["removed_operations"])
        self.assertFalse(folder.exists())

    def test_entry_limit_and_unknown_top_level_fail_closed(self):
        self.setUpVersions()
        folder = self.operation("8" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        for index in range(129):
            (self.updates / f"unknown-{index}").write_bytes(b"preserve")
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual("entry_limit", result["blocked"])
        self.assertTrue((folder / "candidate.exe").exists())

    def test_realistic_profile_protects_downloads_and_setup_markers_while_pruning_old_final(self):
        self.setUpVersions()
        old_final = self.operation("a" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        active = self.operation("b" * 32, self.descriptors["0.9.0"], self.descriptors["1.0.0"])
        downloads = self.updates / "downloads"
        downloads.mkdir()
        download_receipt = downloads / ("d" * 64 + ".json")
        download_payload = downloads / ("d" * 64 + ".exe")
        download_receipt.write_bytes(b"download-cache-owned-receipt")
        download_payload.write_bytes(b"download-cache-owned-payload")
        completed_marker = self.updates / ("setup-complete-" + "c" * 32 + ".ini")
        pending_marker = self.updates / "setup-pending.ini"
        completed_marker.write_bytes(b"ordinary Setup completion marker")
        pending_marker.write_bytes(b"ordinary Setup pending marker")
        write_record(self.updates / "pending.json", {"schema": 1, "nonce": "b" * 32})

        result = update_cache.cleanup_completed(
            self.profile, keep_versions={"1.0.0"}, active_nonce="b" * 32)

        self.assertEqual("", result["blocked"])
        self.assertEqual(1, result["removed_operations"])
        self.assertFalse(old_final.exists(), "eligible completed staging should be pruned")
        self.assertTrue((active / "request.json").exists(), "pending active transaction must remain")
        self.assertEqual(b"download-cache-owned-receipt", download_receipt.read_bytes())
        self.assertEqual(b"download-cache-owned-payload", download_payload.read_bytes())
        self.assertEqual(b"ordinary Setup completion marker", completed_marker.read_bytes())
        self.assertEqual(b"ordinary Setup pending marker", pending_marker.read_bytes())

    def test_reparse_path_gate_preserves_all_artifacts(self):
        self.setUpVersions()
        folder = self.operation("7" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        with mock.patch.object(update_cache, "_is_reparse", return_value=True):
            result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertEqual("profile_path", result["blocked"])
        self.assertTrue((folder / "candidate.exe").exists())

    def test_missing_helper_size_and_malformed_pointer_preserve_transaction(self):
        self.setUpVersions()
        folder = self.operation("6" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        request_path = folder / "request.json"
        request = json.loads(request_path.read_text(encoding="ascii"))
        del request["helper_size_bytes"]
        write_record(request_path, request)
        state_path = folder / "state.json"
        state = json.loads(state_path.read_text(encoding="ascii"))
        state["request_sha256"] = hashlib.sha256(record_bytes(request)).hexdigest()
        write_record(state_path, state)
        write_record(folder / "completed-pointer.json", {"schema": 1, "nonce": "5" * 32})
        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)
        self.assertTrue((folder / "candidate.exe").exists())
        self.assertGreaterEqual(result["skipped_changed"], 1)

    def test_invalid_request_ttl_preserves_completed_transaction(self):
        self.setUpVersions()
        folder = self.operation("5" * 32, self.descriptors["0.8.0"], self.descriptors["0.9.0"])
        request_path = folder / "request.json"
        request = json.loads(request_path.read_text(encoding="ascii"))
        request["expires_at"] += 1
        write_record(request_path, request)
        state_path = folder / "state.json"
        state = json.loads(state_path.read_text(encoding="ascii"))
        state["request_sha256"] = hashlib.sha256(record_bytes(request)).hexdigest()
        write_record(state_path, state)
        write_record(folder / "completed-pointer.json", {"schema": 1, "nonce": "5" * 32})

        result = update_cache.cleanup_completed(self.profile, keep_versions=set(), active_nonce=None)

        self.assertTrue((folder / "candidate.exe").exists())
        self.assertGreaterEqual(result["skipped_changed"], 1)


if __name__ == "__main__":
    unittest.main()
