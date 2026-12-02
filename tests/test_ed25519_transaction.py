"""Real Ed25519/files/Windows pins; synthetic PE metadata, no installer launch."""
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from breakkeeper import app_paths, runtime_bundle, update_cache, update_security, update_transaction as tx
from breakkeeper import release_state, release_trust, windows_trust
from breakkeeper.release_signatures import ReleaseSignatureError, public_key_id
from breakkeeper.update_process import ProcessIdentity
from tests.test_release_signatures import payload, proof, public


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@unittest.skipUnless(os.name == "nt", "Windows file pinning")
class Ed25519TransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="przerywnik-ed-transaction-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.target = self.base / "app"; self.target.mkdir()
        (self.target / "portable.flag").write_bytes(b"")
        self.profile = self.target / "data"; self.profile.mkdir()
        self.keys = self.base / "keys"; self.keys.mkdir()
        self.key = Ed25519PrivateKey.generate()
        (self.keys / "release_keys.json").write_text(json.dumps({"schema": 1, "keys": [{"key_id": public_key_id(public(self.key)), "public_key": base64.b64encode(public(self.key)).decode()}]}), encoding="utf-8")
        self.old_setup = self.base / "old.exe"; self.old_setup.write_bytes(b"old setup")
        self.new_setup = self.base / "new.exe"; self.new_setup.write_bytes(b"new setup")
        self.exe = self.target / "Przerywnik.exe"; self.exe.write_bytes(b"old runtime")
        internal = self.target / "_internal"; internal.mkdir()
        (internal / "lib.dll").write_bytes(b"signed library")
        files = [{"path": name, "size_bytes": (self.target / name).stat().st_size,
                  "sha256": digest((self.target / name).read_bytes())} for name in ("_internal/lib.dll", "Przerywnik.exe")]
        self.inventory = {"schema": 1, "version": "1.0.0", "files": files}
        self.inventory_raw = (json.dumps(self.inventory, indent=2) + "\n").encode()
        (self.target / "inventory.json").write_bytes(self.inventory_raw)
        self.proofs = {"current": self.make_proof("1.0.0", self.old_setup.read_bytes()),
                       "next": self.make_proof("1.1.0", self.new_setup.read_bytes())}
        self.stack = contextlib.ExitStack(); self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(app_paths, "RESOURCE_DIR", self.keys))
        self.stack.enter_context(patch.object(tx, "APP_VERSION", "1.0.0"))
        self.stack.enter_context(patch.object(windows_trust, "_product_version_from_path", side_effect=lambda p: "1.1.0" if Path(p).read_bytes().startswith(b"new") else "1.0.0"))
        self.stack.enter_context(patch.object(windows_trust, "_product_name_from_path", return_value="Przerywnik"))
        self.stack.enter_context(patch.object(windows_trust, "verify_installer", side_effect=AssertionError("Ed25519 must not claim Authenticode")))
        self.stack.enter_context(patch.object(tx, "verify_installer", side_effect=AssertionError("Ed25519 must not claim Authenticode")))
        self.stack.enter_context(patch.object(tx, "current_identity", return_value=ProcessIdentity(101, 1001, str(self.exe))))
        self.stack.enter_context(patch.object(tx, "current_parent_identity", return_value=None))

    def make_proof(self, version, setup):
        value = payload(); value["version"] = version
        value["release_pack_id"] = f"przerywnik-stable-windows-x64-{version}"
        for kind, template in (("setup", "Przerywnik-Setup-{}.exe"), ("portable", "Przerywnik-portable-{}.zip"), ("update", "Przerywnik-update-{}.zip")):
            value["artifacts"][kind]["filename"] = template.format(version)
        value["artifacts"]["setup"].update(sha256=digest(setup), size_bytes=len(setup))
        value["runtime"].update(sha256=digest(b"old runtime"), inventory_sha256=digest(self.inventory_raw))
        return proof(value, [self.key])

    def prepare(self):
        descriptor = release_trust.descriptor_for_proof(self.proofs["next"])
        return tx.prepare_request(SimpleNamespace(**descriptor, package_type="installer"), self.new_setup, self.old_setup,
            target=self.target, profile=self.profile, resume={"state": "stopped", "remaining_seconds": 0,
            "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0}, publishers=(), executable=self.exe,
            release_proofs=self.proofs)

    def test_prepare_and_independent_helper_verification_preserve_signed_raw_inventory(self):
        root = self.prepare()
        request = tx.read_record(root / "request.json")
        self.assertEqual(request["helper_inventory_sha256"], digest(self.inventory_raw))
        self.assertEqual((root / "helper/inventory.json").read_bytes(), self.inventory_raw)
        self.assertFalse((root / "helper/recovery.json").exists())
        self.assertFalse((root / "helper/portable.flag").exists())
        transaction = tx.UpdateTransaction(root, publishers=())
        self.assertEqual(transaction.verify_image(root / "helper/Przerywnik.exe", True).trust_mode, "ed25519")
        update_cache._validate_request(request, self.profile, root.name)
        # Local current proof is durable after its real cache was verified.
        self.assertEqual((self.profile / "updates/recovery/1.0.0/Setup.exe").read_bytes(), b"old setup")

    def test_request_rawproof_mutations_and_duplicate_json_rejected(self):
        root = self.prepare(); request = tx.read_record(root / "request.json")
        for mutation in (lambda v: v["release_proofs"].update(extra=""),
                         lambda v: v["release_proofs"].update(current=v["release_proofs"]["current"] + "\n"),
                         lambda v: v.update(release_proofs=None),
                         lambda v: v.update(helper_inventory_sha256="0" * 64),
                         lambda v: v["current"].update(sha256="0" * 64)):
            changed = json.loads(json.dumps(request)); mutation(changed)
            tx.write_record(root / "request.json", changed)
            with self.assertRaises((tx.UpdateTransactionError, ReleaseSignatureError)):
                tx.UpdateTransaction(root, publishers=())
            with self.assertRaises((tx.UpdateTransactionError, ReleaseSignatureError, update_cache._ChangedFile)):
                update_cache._validate_request(changed, self.profile, root.name)
        (root / "request.json").write_bytes(b'{"schema":1,' + tx.record_bytes(request)[1:])
        with self.assertRaises(tx.UpdateTransactionError):
            tx.read_record(root / "request.json")

    def test_modified_candidate_or_setup_cache_is_rejected_and_pins_block_replacement(self):
        descriptor = release_trust.descriptor_for_proof(self.proofs["next"])
        with update_security.pinned_setup(self.new_setup, descriptor, (), release_proof=self.proofs["next"]):
            with self.assertRaises(OSError):
                self.new_setup.write_bytes(b"tampered")
        self.new_setup.write_bytes(b"tampered")
        with self.assertRaises(ReleaseSignatureError):
            self.prepare()
        self.assertFalse((self.profile / "updates/pending.json").exists())

    def test_runtime_copy_detects_toctou_and_preserves_foreign_destination(self):
        def corrupt_copy(source, target):
            identity = tx.copy_new(source, target)
            if target.name == "lib.dll":
                target.write_bytes(b"mutated library")
            return identity
        target = self.base / "helper/Przerywnik.exe"
        with self.assertRaises((ValueError, ReleaseSignatureError)):
            runtime_bundle.copy_runtime_bundle(self.exe, target, copier=corrupt_copy, release_proof=self.proofs["current"])
        self.assertFalse(target.exists())
        target.parent.mkdir(exist_ok=True); target.write_bytes(b"foreign")
        with self.assertRaises((OSError, ValueError)):
            runtime_bundle.copy_runtime_bundle(self.exe, target, release_proof=self.proofs["current"])
        self.assertEqual(target.read_bytes(), b"foreign")

    def test_offline_default_copy_retains_original_inventory_without_recovery_extra(self):
        descriptor = release_trust.descriptor_for_proof(self.proofs["current"])
        (self.target / "recovery.json").write_text(json.dumps(descriptor))
        destination = self.base / "autorun/Przerywnik.exe"
        runtime_bundle.copy_runtime_bundle(self.exe, destination)
        self.assertEqual((destination.parent / "inventory.json").read_bytes(), self.inventory_raw)
        self.assertFalse((destination.parent / "recovery.json").exists())
        release_trust.verify_runtime(destination, self.proofs["current"])
        release_state.store_verified_proof(self.profile, self.proofs["current"])
        second = self.base / "autorun2/Przerywnik.exe"
        runtime_bundle.copy_runtime_bundle(self.exe, second)
        self.assertEqual((second.parent / "inventory.json").read_bytes(), self.inventory_raw)

    def test_abandoned_preparation_quarantines_with_raw_signed_inventory(self):
        root = self.prepare()
        with patch.object(update_cache, "inspect_identity", return_value="exited"):
            result = update_cache.quarantine_preparations(self.profile)
        self.assertEqual(result["quarantined"], 1, result)
        self.assertFalse(root.exists())

    def test_cleanup_progress_retains_crypto_and_raw_inventory_without_canonicalizing(self):
        root = self.prepare(); request = tx.read_record(root / "request.json")
        state = {"schema": 1, "nonce": root.name, "phase": "cancelled", "request_sha256": digest(tx.record_bytes(request))}
        tx.write_record(root / "state.json", state)
        tx.write_record(root / "completed-pointer.json", {"schema": 1, "nonce": root.name})
        plan = update_cache._load_operation(self.profile, root, root.name)
        self.assertEqual(plan["binaries"]["helper/inventory.json"]["sha256"], digest(self.inventory_raw))
        progress = update_cache._make_progress(plan)
        self.assertTrue(update_cache._progress_valid(progress, state, self.profile, root.name))
        progress["helper_inventory_raw"] = base64.b64encode(tx.record_bytes(self.inventory)).decode()
        self.assertFalse(update_cache._progress_valid(progress, state, self.profile, root.name))

    def test_recovery_pins_exact_current_release_offline_despite_higher_highwater(self):
        root = self.prepare()
        release_state.store_verified_proof(self.profile, self.make_proof("2.0.0", b"new setup"))
        calls = []
        def launch(argv, target, nonce):
            calls.append(argv)
            return SimpleNamespace(identity=ProcessIdentity(111, 1111, argv[0]),
                wait=lambda timeout: 0, wait_tree=lambda timeout: True, close=lambda: None)
        transaction = tx.UpdateTransaction(root, publishers=(), launcher=launch)
        transaction._setup(True)
        self.assertEqual(Path(calls[0][0]), self.profile / "updates/recovery/1.0.0/Setup.exe")
        self.assertEqual(transaction.state["phase"], "recovering")
        # The same old next offer is now below a real, verified high-water proof.
        with self.assertRaises(ReleaseSignatureError):
            transaction.run()
        self.assertEqual(len(calls), 1)
        (self.profile / "updates/recovery/1.0.0/Setup.exe").write_bytes(b"changed old setup")
        with self.assertRaises(ReleaseSignatureError):
            transaction._setup(True)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
