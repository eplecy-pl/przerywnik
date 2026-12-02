import base64
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from breakkeeper import release_signatures as rs


def payload():
    version = "1.2.3"
    return {"schema": 1, "context": rs.CONTEXT, "product": "Przerywnik", "version": version,
            "channel": "stable", "platform": "windows-x64", "release_pack_id": "przerywnik-stable-windows-x64-1.2.3",
            "download_base": rs.DOWNLOAD_BASE,
            "artifacts": {kind: {"filename": name, "size_bytes": 123, "sha256": "a" * 64} for kind, name in (
                ("setup", f"Przerywnik-Setup-{version}.exe"), ("portable", f"Przerywnik-portable-{version}.zip"), ("update", f"Przerywnik-update-{version}.zip"))},
            "runtime": {"filename": "Przerywnik.exe", "sha256": "b" * 64, "inventory_sha256": "c" * 64}}


def public(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def proof(value, keys, *, raw=None):
    raw = rs._canonical(value) if raw is None else raw
    return rs._canonical({"schema": 1, "payload": base64.b64encode(raw).decode(), "signatures": [
        {"key_id": rs.public_key_id(public(key)), "signature": base64.b64encode(key.sign(rs.MESSAGE_PREFIX + raw)).decode()} for key in keys]}) + b"\n"


class ReleaseSignaturesTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.keys = {rs.public_key_id(public(self.key)): public(self.key)}

    def verify(self, raw, **kwargs):
        return rs.verify_release_proof(raw, trusted_keys=self.keys, **kwargs)

    def test_roundtrip_and_rotation(self):
        second = Ed25519PrivateKey.generate()
        raw = proof(payload(), [self.key, second])
        self.assertEqual(self.verify(raw).payload, payload())
        self.assertEqual(self.verify(raw).key_ids, tuple(self.keys))
        both = dict(self.keys, **{rs.public_key_id(public(second)): public(second)})
        self.assertEqual(len(rs.verify_release_proof(raw, trusted_keys=both).key_ids), 2)
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(proof(payload(), [second]))

    def test_payload_mutations_even_authentically_signed_rejected(self):
        changes = [("schema", True), ("schema", 2), ("context", "other"), ("product", "Other"),
                   ("channel", "beta"), ("platform", "linux"), ("version", "01.2.3"), ("version", "1.2.3+build"),
                   ("version", "1.2.3\n"), ("download_base", rs.DOWNLOAD_BASE + "/../evil"),
                   ("download_base", "https://evil.invalid"), ("release_pack_id", "../escape")]
        for field, value in changes:
            with self.subTest(field=field, value=value):
                data = payload(); data[field] = value
                with self.assertRaises(rs.ReleaseSignatureError):
                    self.verify(proof(data, [self.key]))
        for kind in ("setup", "portable", "update"):
            for field, value in (("size_bytes", True), ("size_bytes", 0), ("size_bytes", 257 * 1024 * 1024), ("sha256", "A" * 64), ("filename", "../Przerywnik.exe"), ("unknown", 1)):
                with self.subTest(kind=kind, field=field):
                    data = payload(); data["artifacts"][kind][field] = value
                    with self.assertRaises(rs.ReleaseSignatureError):
                        self.verify(proof(data, [self.key]))
        for field, value in (("filename", "else.exe"), ("sha256", "x" * 64), ("inventory_sha256", "x" * 64)):
            data = payload(); data["runtime"][field] = value
            with self.assertRaises(rs.ReleaseSignatureError):
                self.verify(proof(data, [self.key]))

    def test_signed_json_schema_duplicates_and_limits(self):
        raw = rs._canonical(payload())
        variants = [b'{"schema":1,' + raw[1:], raw + b" ", b"{" + b"x" * 16384, b"[1]", b'{"x":NaN}']
        for value in variants:
            with self.subTest(rawlen=len(value)), self.assertRaises(rs.ReleaseSignatureError):
                self.verify(proof(None, [self.key], raw=value))
        data = payload(); data["unknown"] = "x"
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(proof(data, [self.key]))
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(b" " * 65537)

    def test_tampering_unknown_fields_duplicates_and_base64(self):
        original = json.loads(proof(payload(), [self.key]))
        for field, value in (("schema", True), ("schema", 2), ("unknown", 1), ("payload", "@@"), ("payload", original["payload"] + "\n"), ("signatures", [])):
            data = copy.deepcopy(original); data[field] = value
            with self.subTest(field=field), self.assertRaises(rs.ReleaseSignatureError):
                self.verify(rs._canonical(data) + b"\n")
        for field, value in (("signature", base64.b64encode(bytes(64)).decode()), ("signature", "AA=="), ("signature", "A" * 85 + "B=="), ("key_id", "0" * 64), ("unknown", "x")):
            data = copy.deepcopy(original); data["signatures"][0][field] = value
            with self.subTest(field=field), self.assertRaises(rs.ReleaseSignatureError):
                self.verify(rs._canonical(data) + b"\n")
        data = copy.deepcopy(original); data["signatures"] *= 2
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(rs._canonical(data) + b"\n")
        raw = proof(payload(), [self.key])
        for variant in (raw[:-1], raw + b"\n", b'{"schema":1,' + raw[1:]):
            with self.assertRaises(rs.ReleaseSignatureError):
                self.verify(variant)
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(raw, expected_version="1.2.4")

    def test_crypto_mutation_limits_noncanonical_base64_and_strict_types(self):
        original = json.loads(proof(payload(), [self.key]))
        data = copy.deepcopy(original)
        # A valid payload value is changed while keeping the original signature.
        changed = payload(); changed["artifacts"]["setup"]["size_bytes"] += 1
        data["payload"] = base64.b64encode(rs._canonical(changed)).decode()
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(rs._canonical(data) + b"\n")
        data = copy.deepcopy(original)
        signature = data["signatures"][0]["signature"]
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        # Change only unused pad bits: decoding returns same bytes, but wire is invalid.
        index = alphabet.index(signature[-3])
        data["signatures"][0]["signature"] = signature[:-3] + alphabet[index + 1] + "=="
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(rs._canonical(data) + b"\n")
        data = copy.deepcopy(original); data["signatures"] *= 5
        with self.assertRaises(rs.ReleaseSignatureError):
            self.verify(rs._canonical(data) + b"\n")
        for invalid in (None, [], "payload", True):
            with self.assertRaises(rs.ReleaseSignatureError):
                rs.canonical_payload(invalid)
        for kind, maximum in (("setup", 256), ("portable", 250), ("update", 250)):
            data = payload(); data["artifacts"][kind]["size_bytes"] = maximum * 1024 * 1024
            self.verify(proof(data, [self.key]))
            data["artifacts"][kind]["size_bytes"] += 1
            with self.assertRaises(rs.ReleaseSignatureError):
                self.verify(proof(data, [self.key]))

    def test_every_known_signature_must_validate_and_no_payload_parsing_before_auth(self):
        second = Ed25519PrivateKey.generate()
        keys = dict(self.keys, **{rs.public_key_id(public(second)): public(second)})
        data = json.loads(proof(payload(), [self.key, second]))
        data["signatures"][1]["signature"] = base64.b64encode(bytes(64)).decode()
        with self.assertRaises(rs.ReleaseSignatureError):
            rs.verify_release_proof(rs._canonical(data) + b"\n", trusted_keys=keys)
        data = json.loads(proof(payload(), [self.key]))
        data["payload"] = base64.b64encode(b"not JSON").decode()
        with patch.object(rs, "canonical_payload", side_effect=AssertionError("must authenticate first")):
            with self.assertRaises(rs.ReleaseSignatureError):
                self.verify(rs._canonical(data) + b"\n")

    def test_keys_missing_malformed_and_fingerprint_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaises(rs.ReleaseSignatureError):
                rs.load_release_keys(root)
            resource = {"schema": 1, "keys": [{"key_id": next(iter(self.keys)), "public_key": base64.b64encode(public(self.key)).decode()}]}
            (root / "release_keys.json").write_bytes(rs._canonical(resource))
            self.assertEqual(rs.load_release_keys(root), self.keys)
            for mutate in (lambda d: d.update(schema=True), lambda d: d.update(extra=1), lambda d: d["keys"].append(d["keys"][0]), lambda d: d["keys"][0].update(key_id="0" * 64), lambda d: d.update(keys=d["keys"] * 9)):
                data = copy.deepcopy(resource); mutate(data)
                (root / "release_keys.json").write_bytes(rs._canonical(data))
                with self.assertRaises(rs.ReleaseSignatureError):
                    rs.load_release_keys(root)
            with patch("breakkeeper.app_paths.RESOURCE_DIR", root):
                with self.assertRaises(rs.ReleaseSignatureError):
                    rs.verify_release_proof(proof(payload(), [self.key]))
        with self.assertRaises(rs.ReleaseSignatureError):
            rs.verify_release_proof(proof(payload(), [self.key]), trusted_keys={"0" * 64: public(self.key)})
        self.assertEqual(rs.proof_url("1.2.3"), rs.DOWNLOAD_BASE + "/Przerywnik-release-1.2.3.sig")


if __name__ == "__main__":
    unittest.main()
