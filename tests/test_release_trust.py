"""Independent Ed25519 trust binding with real Windows protected read handles."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from breakkeeper import app_paths
from breakkeeper import release_signatures as signatures
from breakkeeper import release_trust as trust
from breakkeeper import windows_trust
from breakkeeper.release_inventory import write_inventory
from breakkeeper.update_security import UpdateSecurityError
from test_release_signatures import payload, proof, public


def release_value(version="1.2.3", setup=b"MZ synthetic Setup", runtime=None, inventory=None):
    value = payload()
    channel = "beta" if "-" in version else "stable"
    value.update(version=version, channel=channel, release_pack_id=f"przerywnik-{channel}-windows-x64-{version}")
    for kind, stem, suffix in (("setup", "Setup", "exe"), ("portable", "portable", "zip"), ("update", "update", "zip")):
        value["artifacts"][kind]["filename"] = f"Przerywnik-{stem}-{version}.{suffix}"
    value["artifacts"]["setup"].update(size_bytes=len(setup), sha256=hashlib.sha256(setup).hexdigest())
    if runtime is not None:
        value["runtime"]["sha256"] = hashlib.sha256(runtime).hexdigest()
    if inventory is not None:
        value["runtime"]["inventory_sha256"] = hashlib.sha256(inventory).hexdigest()
    return value


def descriptor(value):
    setup = value["artifacts"]["setup"]
    return {"schema": 1, "version": value["version"], "release_pack_id": value["release_pack_id"],
            "download_url": value["download_base"] + "/" + setup["filename"], "sha256": setup["sha256"],
            "size_bytes": setup["size_bytes"], "platform": "windows-x64", "channel": value["channel"], "inventory_schema": 1}


def offer(value, *, portable=True):
    info = SimpleNamespace(**{k: v for k, v in descriptor(value).items() if k not in ("schema", "inventory_schema")}, package_type="installer")
    item = value["artifacts"]["portable"]
    info.portable = SimpleNamespace(**{key: value[key] for key in ("version", "channel", "release_pack_id", "platform")},
                                    download_url=value["download_base"] + "/" + item["filename"],
                                    sha256=item["sha256"], size_bytes=item["size_bytes"],
                                    inventory_sha256=value["runtime"]["inventory_sha256"]) if portable else None
    return info


def installed(root, version="1.2.3"):
    files = {"Przerywnik.exe": b"MZ synthetic unsigned runtime", "_internal/helper.dll": b"synthetic dependency",
             "docs/INSTRUKCJA-UZYTKOWNIKA.md": b"Instructions", "docs/ZMIANY-UZYTKOWNIKA.md": b"Changes"}
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    write_inventory(root / "inventory.json", [(root / name, name) for name in files], version)
    return root / "Przerywnik.exe"


class EphemeralReleaseCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.key = Ed25519PrivateKey.generate()
        resources = self.root / "keys"
        resources.mkdir()
        self.resources = resources
        key_id = signatures.public_key_id(public(self.key))
        import base64
        (resources / "release_keys.json").write_text(json.dumps({"schema": 1, "keys": [{"key_id": key_id,
            "public_key": base64.b64encode(public(self.key)).decode("ascii")}]}), encoding="utf-8")
        resource = mock.patch.object(app_paths, "RESOURCE_DIR", resources)
        resource.start()
        self.addCleanup(resource.stop)

    def signed(self, value):
        return proof(value, [self.key])


class ReleaseTrustTests(EphemeralReleaseCase):
    def test_descriptor_and_offer_bind_each_execution_and_portable_identity(self):
        value = release_value()
        raw = self.signed(value)
        self.assertEqual(trust.descriptor_for_proof(raw), descriptor(value))
        self.assertEqual(trust.proof_for_descriptor(raw, descriptor(value)).payload, value)
        self.assertEqual(trust.proof_for_offer(raw, offer(value)).payload, value)
        self.assertEqual(trust.proof_for_offer(raw, offer(value, portable=False)).payload, value)
        for key, replacement in (("version", "1.2.4"), ("channel", "beta"), ("release_pack_id", "different-pack"),
                                 ("platform", "linux"), ("download_url", "https://evil.invalid/Setup.exe"),
                                 ("sha256", "f" * 64), ("size_bytes", 999), ("schema", True), ("extra", "untrusted")):
            changed = {**descriptor(value), key: replacement}
            with self.subTest(descriptor_field=key), self.assertRaises((signatures.ReleaseSignatureError, UpdateSecurityError)):
                trust.proof_for_descriptor(raw, changed)
        for key in ("version", "channel", "release_pack_id", "platform", "download_url", "sha256", "size_bytes", "package_type"):
            changed = offer(value)
            setattr(changed, key, 999 if key == "size_bytes" else "untrusted")
            with self.subTest(offer_field=key), self.assertRaises(signatures.ReleaseSignatureError):
                trust.proof_for_offer(raw, changed)
        for key in vars(offer(value).portable):
            changed = offer(value)
            setattr(changed.portable, key, 999 if key == "size_bytes" else "untrusted")
            with self.subTest(portable_field=key), self.assertRaises(signatures.ReleaseSignatureError):
                trust.proof_for_offer(raw, changed)

    def test_unrelated_key_and_tampered_proof_never_establish_descriptor_trust(self):
        raw = proof(release_value(), [Ed25519PrivateKey.generate()])
        with self.assertRaises(signatures.ReleaseSignatureError):
            trust.descriptor_for_proof(raw)
        envelope = json.loads(self.signed(release_value()))
        envelope["signatures"][0]["signature"] = "A" * 86 + "=="
        raw = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        with self.assertRaises(signatures.ReleaseSignatureError):
            trust.descriptor_for_proof(raw)

    @unittest.skipUnless(os.name == "nt", "Requires real Windows file sharing semantics")
    def test_setup_uses_real_no_write_no_delete_handle_and_closes_it(self):
        image = self.root / "Setup.exe"
        data = b"MZ synthetic Setup"
        image.write_bytes(data)
        value = release_value(setup=data)
        attempts = []

        def pe_version(path):
            self.assertEqual(path, image.resolve())
            for operation in (lambda: image.open("r+b"), lambda: image.rename(self.root / "moved.exe")):
                with self.assertRaises(OSError):
                    operation()
                attempts.append(True)
            return value["version"]

        with mock.patch.object(windows_trust, "_product_version_from_path", side_effect=pe_version), \
             mock.patch.object(windows_trust, "_product_name_from_path", return_value="Przerywnik"):
            verified = trust.verify_setup(image, descriptor(value), self.signed(value))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(verified.sha256, hashlib.sha256(data).hexdigest())
        self.assertEqual(verified.size_bytes, len(data))
        self.assertEqual((verified.publisher, verified.trust_mode), ("", "ed25519"))
        image.write_bytes(data + b"after handle closed")

    @unittest.skipUnless(os.name == "nt", "Requires native Windows read handles")
    def test_setup_hash_size_and_pe_fields_fail_closed_and_release_handles(self):
        for failure in ("hash", "size", "pe_version", "pe_name"):
            with self.subTest(failure=failure):
                image = self.root / f"Setup-{failure}.exe"
                image.write_bytes(b"MZ synthetic Setup")
                value = release_value()
                if failure == "hash":
                    value["artifacts"]["setup"]["sha256"] = "a" * 64
                if failure == "size":
                    value["artifacts"]["setup"]["size_bytes"] += 1
                with mock.patch.object(windows_trust, "_product_version_from_path", return_value="1.2.4" if failure == "pe_version" else "1.2.3"), \
                     mock.patch.object(windows_trust, "_product_name_from_path", return_value="Other" if failure == "pe_name" else "Przerywnik"):
                    with self.assertRaises(signatures.ReleaseSignatureError):
                        trust.verify_setup(image, descriptor(value), self.signed(value))
                image.write_bytes(b"write after rejected verification")

    @unittest.skipUnless(os.name == "nt", "Requires native Windows read handles")
    def test_inno_fixed_width_product_padding_keeps_exact_product_identity(self):
        image = self.root / "Setup-padding.exe"
        image.write_bytes(b"MZ synthetic Setup")
        value = release_value()
        raw = self.signed(value)
        for name in ("Przerywnik", "Przerywnik" + " " * 50):
            with self.subTest(accepted=name), mock.patch.object(windows_trust, "_product_version_from_path", return_value=value["version"]), \
                 mock.patch.object(windows_trust, "_product_name_from_path", return_value=name):
                self.assertEqual(trust.verify_setup(image, descriptor(value), raw).trust_mode, "ed25519")
        for name in (" Przerywnik", "Przerywnik\t", "Przerywnik\u00a0", "Przerywnik Other " + " " * 40):
            with self.subTest(rejected=name), mock.patch.object(windows_trust, "_product_version_from_path", return_value=value["version"]), \
                 mock.patch.object(windows_trust, "_product_name_from_path", return_value=name):
                with self.assertRaises(signatures.ReleaseSignatureError):
                    trust.verify_setup(image, descriptor(value), raw)

    @unittest.skipUnless(os.name == "nt", "Requires native Windows read handles")
    def test_signed_inventory_remains_write_and_rename_locked_during_full_validation(self):
        image = installed(self.root / "inventory-lock")
        inventory_path = image.parent / "inventory.json"
        original_bytes = inventory_path.read_bytes()
        value = release_value(runtime=image.read_bytes(), inventory=original_bytes)
        original_validator = trust.verify_installed_inventory
        attempts = []

        def check_native_lock(root, version, digest):
            for operation in (lambda: inventory_path.open("r+b"),
                              lambda: inventory_path.rename(self.root / "renamed-inventory.json")):
                with self.assertRaises(OSError):
                    operation()
                attempts.append(True)
            return original_validator(root, version, digest)

        with mock.patch.object(windows_trust, "_product_version_from_path", return_value="1.2.3"), \
             mock.patch.object(windows_trust, "_product_name_from_path", return_value="Przerywnik"), \
             mock.patch.object(trust, "verify_installed_inventory", side_effect=check_native_lock):
            self.assertEqual(trust.verify_runtime(image, self.signed(value)).trust_mode, "ed25519")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(inventory_path.read_bytes(), original_bytes)
        inventory_path.write_bytes(original_bytes + b"\n")

    @unittest.skipUnless(os.name == "nt", "Requires native Windows read handles")
    def test_runtime_inventory_swap_between_signed_hash_and_full_validation_is_refused(self):
        image = installed(self.root / "installed-race")
        inventory_path = image.parent / "inventory.json"
        value = release_value(runtime=image.read_bytes(), inventory=inventory_path.read_bytes())
        original_validator = trust.verify_installed_inventory
        reached = []

        def concurrent_replacement(root, version, image_hash):
            # Inject scheduling at the real validator boundary, never fake a
            # crypto/hash/Windows result. Both attacker writes are real files.
            reached.append(True)
            dependency = root / "_internal/helper.dll"
            dependency.write_bytes(b"synthetic dependencY")
            changed = json.loads(inventory_path.read_bytes())
            for row in changed["files"]:
                if row["path"] == "_internal/helper.dll":
                    row["sha256"] = hashlib.sha256(dependency.read_bytes()).hexdigest()
                    row["size_bytes"] = dependency.stat().st_size
            inventory_path.write_text(json.dumps(changed), encoding="utf-8")
            return original_validator(root, version, image_hash)

        with mock.patch.object(windows_trust, "_product_version_from_path", return_value="1.2.3"), \
             mock.patch.object(windows_trust, "_product_name_from_path", return_value="Przerywnik"), \
             mock.patch.object(trust, "verify_installed_inventory", side_effect=concurrent_replacement):
            with self.assertRaises((ValueError, OSError)):
                trust.verify_runtime(image, self.signed(value), expected_version="1.2.3")
        self.assertTrue(reached)
        image.write_bytes(b"native handle closed after rejected race")

    @unittest.skipUnless(os.name == "nt", "Requires native Windows read handles")
    def test_runtime_signed_inventory_and_every_runtime_file_are_checked(self):
        for failure in (None, "inventory", "dependency", "extra_runtime", "wrong_version"):
            with self.subTest(failure=failure):
                root = self.root / str(failure)
                image = installed(root)
                value = release_value(runtime=image.read_bytes(), inventory=(root / "inventory.json").read_bytes())
                raw = self.signed(value)
                if failure == "inventory":
                    (root / "inventory.json").write_bytes((root / "inventory.json").read_bytes() + b" ")
                if failure == "dependency":
                    (root / "_internal/helper.dll").write_bytes(b"synthetic dependencY")
                if failure == "extra_runtime":
                    (root / "_internal/foreign.dll").write_bytes(b"foreign")
                with mock.patch.object(windows_trust, "_product_version_from_path", return_value="1.2.3"), \
                     mock.patch.object(windows_trust, "_product_name_from_path", return_value="Przerywnik"):
                    if failure is None:
                        self.assertEqual(trust.verify_runtime(image, raw, expected_version="1.2.3").trust_mode, "ed25519")
                    else:
                        with self.assertRaises((ValueError, OSError)):
                            trust.verify_runtime(image, raw, expected_version="1.2.4" if failure == "wrong_version" else "1.2.3")
                image.write_bytes(b"closed native handle")


if __name__ == "__main__":
    unittest.main()
