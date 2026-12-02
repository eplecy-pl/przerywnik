import base64
import json
import os
from pathlib import Path
import tempfile
import subprocess
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from breakkeeper.release_signatures import ReleaseSignatureError, verify_release_proof, load_release_keys
from scripts import release_signing as signing
from tests.test_release_signatures import payload, public


@unittest.skipUnless(os.name == "nt", "Wymagany Windows DPAPI")
class SigningTests(unittest.TestCase):
    def test_real_dpapi_signing_rotation_and_encrypted_backup_import(self):
        with tempfile.TemporaryDirectory(prefix="przerywnik-test-signing-") as folder:
            root = Path(folder)
            path = root / "test.dpapi"
            key = Ed25519PrivateKey.generate()
            kid = signing.store_signer(path, key)
            loaded_id, loaded = signing.load_signer(path)
            self.assertEqual(loaded_id, kid)
            self.assertEqual(public(loaded), public(key))
            self.assertNotIn(key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()), path.read_bytes())
            raw = signing.sign_payload(payload(), [path])
            self.assertEqual(verify_release_proof(raw, trusted_keys={kid: public(key)}).payload, payload())
            other = root / "other.dpapi"; signing.store_signer(other, Ed25519PrivateKey.generate())
            verify_release_proof(signing.sign_payload(payload(), [path, other]), trusted_keys={kid: public(key)})
            backup = root / "test.encrypted.pem"
            password = b"test-only-password-long-1234"
            signing.export_backup(path, backup, password)
            self.assertTrue(backup.read_bytes().startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"))
            restored = root / "restored.dpapi"
            self.assertEqual(signing.import_backup(backup, restored, password), kid)
            self.assertEqual(signing.sign_payload(payload(), [restored]), raw)
            for bad_password in (b"wrong", b""):
                with self.assertRaises(ReleaseSignatureError):
                    signing.import_backup(backup, root / "bad.dpapi", bad_password)
            with self.assertRaises(ReleaseSignatureError):
                signing.export_backup(path, root / "short.pem", b"short")
            for operation in (lambda: signing.store_signer(path, key), lambda: signing.export_backup(path, backup, password), lambda: signing.import_backup(backup, restored, password), lambda: signing.sign_payload(payload(), [path, path])):
                with self.assertRaises(ReleaseSignatureError):
                    operation()

    def test_cli_public_export_and_errors_hide_private_paths(self):
        import io
        with tempfile.TemporaryDirectory(prefix="przerywnik-test-signing-") as folder:
            root = Path(folder); path = root / "private-test.dpapi"; output = root / "public.json"
            kid = signing.store_signer(path, Ed25519PrivateKey.generate())
            with patch("sys.stdout", new_callable=io.StringIO) as capture:
                self.assertEqual(signing.main(["export-public", "--key", str(path), "--output", str(output)]), 0)
                self.assertIn(kid, capture.getvalue()); self.assertNotIn(str(path), capture.getvalue())
            self.assertEqual(kid, json.loads(output.read_bytes())["keys"][0]["key_id"])
            with patch("sys.stdout", new_callable=io.StringIO) as capture:
                self.assertEqual(signing.main(["fingerprint", "--key", str(root / "missing-private.dpapi")]), 1)
                self.assertNotIn(folder, capture.getvalue())

    def test_password_echo_fallback_and_plaintext_import_refused(self):
        import warnings
        def unsafe_getpass(prompt):
            warnings.warn("Cannot hide password", signing.getpass.GetPassWarning)
            raise AssertionError("echo fallback must not run")
        with patch.object(signing.getpass, "getpass", side_effect=unsafe_getpass):
            with self.assertRaises(ReleaseSignatureError):
                signing._password("Hasło: ")
        with tempfile.TemporaryDirectory(prefix="przerywnik-test-signing-") as folder:
            root = Path(folder); raw = root / "plaintext.pem"
            raw.write_bytes(Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            with self.assertRaises(ReleaseSignatureError):
                signing.import_backup(raw, root / "target.dpapi", b"long-test-password")
            self.assertFalse((root / "target.dpapi").exists())

    def test_repository_runtime_reparse_corrupt_keys_refused(self):
        key = Ed25519PrivateKey.generate()
        for path in (signing._REPO / "forbidden.dpapi", signing._APP / ".runtime" / "forbidden.dpapi"):
            with self.assertRaises(ReleaseSignatureError):
                signing.store_signer(path, key)
        with tempfile.TemporaryDirectory(prefix="przerywnik-test-signing-") as folder:
            root = Path(folder); path = root / "bad.dpapi"
            path.write_text('{"schema":1,"key_id":"x","dpapi":"AA=="}', encoding="utf-8")
            with self.assertRaises(ReleaseSignatureError):
                signing.load_signer(path)
            real_lstat = Path.lstat
            def reparse(item):
                if item == root:
                    class Info:
                        st_mode = 0
                        st_file_attributes = 0x400
                    return Info()
                return real_lstat(item)
            with patch.object(Path, "lstat", reparse):
                with self.assertRaises(ReleaseSignatureError):
                    signing.store_signer(root / "new.dpapi", key)

    def test_real_windows_junction_refused_for_private_and_public_keys(self):
        with tempfile.TemporaryDirectory(prefix="przerywnik-test-signing-") as folder:
            root = Path(folder); target = root / "target"; target.mkdir()
            link = root / "junction"
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            self.assertEqual(result.returncode, 0, "Nie utworzono testowego junction")
            with self.assertRaises(ReleaseSignatureError):
                signing.store_signer(link / "test.dpapi", Ed25519PrivateKey.generate())
            self.assertFalse((target / "test.dpapi").exists())
            (target / "release_keys.json").write_text('{"schema":1,"keys":[]}', encoding="utf-8")
            with self.assertRaises(ReleaseSignatureError):
                load_release_keys(link)


if __name__ == "__main__":
    unittest.main()
