from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper import update_security as security
from breakkeeper.update_process import current_identity
from breakkeeper.windows_trust import VerifiedInstaller


# Signature results are explicitly mocked in these unit tests; no test here
# claims or implies that a real release certificate or signed Setup exists.
class UpdateSecurityTests(unittest.TestCase):
    @staticmethod
    def descriptor(version: str = "1.2.3-beta.9", **changes) -> dict:
        channel = "beta" if "-" in version else "stable"
        payload = {
            "schema": 1,
            "version": version,
            "release_pack_id": f"przerywnik-{channel}-windows-x64-{version}",
            "download_url": f"https://eplecy.pl/przerywnik/Przerywnik-Setup-{version}.exe",
            "sha256": "A" * 64,
            "size_bytes": 123456,
            "platform": "windows-x64",
            "channel": channel,
            "inventory_schema": 1,
        }
        payload.update(changes)
        return payload

    @staticmethod
    def verified(descriptor: dict | None = None) -> VerifiedInstaller:
        descriptor = descriptor or UpdateSecurityTests.descriptor()
        return VerifiedInstaller(
            publisher="Eplecy Publisher",
            sha256=descriptor["sha256"].lower(),
            size_bytes=descriptor["size_bytes"],
            product_version=descriptor["version"],
        )

    def test_descriptor_validates_strict_fields_versioned_production_url_and_limits(self) -> None:
        result = security.validate_descriptor(self.descriptor())
        self.assertEqual(result["sha256"], "a" * 64)
        self.assertEqual(result["release_pack_id"], self.descriptor()["release_pack_id"])

        invalid = (
            self.descriptor(unexpected="field"),
            self.descriptor(size_bytes=True),
            self.descriptor(size_bytes=security.MAX_SETUP_BYTES + 1),
            self.descriptor(size_bytes=0),
            self.descriptor(schema=True),
            self.descriptor(inventory_schema=1.0),
            self.descriptor(platform="windows-arm64"),
            self.descriptor(channel="stable"),
            self.descriptor(download_url="http://eplecy.pl/Przerywnik-Setup-1.2.3-beta.9.exe"),
            self.descriptor(download_url="https://eplecy.pl:443/Przerywnik-Setup-1.2.3-beta.9.exe"),
            self.descriptor(download_url="https://user@eplecy.pl/Przerywnik-Setup-1.2.3-beta.9.exe"),
            self.descriptor(download_url="https://oferta.eplecy.pl/Przerywnik-Setup-1.2.3-beta.9.exe"),
            self.descriptor(download_url="https://eplecy.pl/Przerywnik-Setup-1.2.3-beta.9.exe?download=1"),
            self.descriptor(download_url="https://eplecy.pl/Przerywnik-Setup-1.2.3-beta.9.exe?"),
            self.descriptor(download_url="https://eplecy.pl/Przerywnik-Setup-1.2.3-beta.9.exe#"),
            self.descriptor(download_url="https://eplecy.pl/releases/Przerywnik-Setup-1.2.3-beta.8.exe"),
            self.descriptor(download_url="https://eplecy.pl/releases/%2e%2e/Przerywnik-Setup-1.2.3-beta.9.exe"),
        )
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(security.UpdateSecurityError):
                security.validate_descriptor(payload)

    def test_descriptor_from_offer_rejects_same_downgrade_wrong_channel_zip_and_zero_size(self) -> None:
        base = SimpleNamespace(**self.descriptor(), package_type="installer")
        accepted = security.descriptor_from_offer(base, "1.2.3-beta.8", "beta")
        self.assertEqual(accepted["version"], "1.2.3-beta.9")

        stable_offer = SimpleNamespace(**self.descriptor("1.3.0"), package_type="installer")
        self.assertEqual(security.descriptor_from_offer(stable_offer, "1.2.3-beta.9", "beta")["channel"], "stable")
        invalid_offers = (
            (base, "1.2.3-beta.9", "beta"),
            (base, "1.2.4-beta.9", "beta"),
            (SimpleNamespace(**self.descriptor(), package_type="zip"), "1.2.3-beta.8", "beta"),
            (SimpleNamespace(**self.descriptor(size_bytes=0), package_type="installer"), "1.2.3-beta.8", "beta"),
            (base, "1.2.3", "stable"),
        )
        for info, current_version, channel in invalid_offers:
            with self.subTest(info=info, current_version=current_version, channel=channel), self.assertRaises(
                security.UpdateSecurityError
            ):
                security.descriptor_from_offer(info, current_version, channel)

    def test_publishers_load_only_from_valid_bundled_resource_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trust_path = root / "release_trust.json"
            trust_path.write_text(json.dumps({"schema": 1, "publishers": [" Eplecy Publisher "]}), encoding="utf-8")
            self.assertEqual(security.load_publishers(root), ("Eplecy Publisher",))

            trust_path.write_text(json.dumps({"schema": 1, "publishers": []}), encoding="utf-8")
            self.assertEqual(security.load_publishers(root), ())
            trust_path.write_text(json.dumps({"schema": True, "publishers": ["x"]}), encoding="utf-8")
            self.assertEqual(security.load_publishers(root), ())
            trust_path.unlink()
            self.assertEqual(security.load_publishers(root), ())

    def test_check_setup_passes_expected_version_and_requires_digest_size_match(self) -> None:
        descriptor = self.descriptor()
        setup = VerifiedInstaller("Eplecy Publisher", "a" * 64, descriptor["size_bytes"], descriptor["version"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Setup.exe"
            path.write_bytes(b"signed bytes are mocked in this test")
            with mock.patch.object(security.windows_trust, "verify_installer", return_value=setup) as verify:
                result = security.check_setup(path, descriptor, ("Eplecy Publisher",))
            self.assertEqual(result, setup)
            verify.assert_called_once_with(
                path.resolve(), ("Eplecy Publisher",), expected_version=descriptor["version"],
                expected_product_name="Przerywnik",
            )

            wrong_hash = VerifiedInstaller("Eplecy Publisher", "b" * 64, descriptor["size_bytes"], descriptor["version"])
            with mock.patch.object(security.windows_trust, "verify_installer", return_value=wrong_hash):
                with self.assertRaises(security.UpdateSecurityError):
                    security.check_setup(path, descriptor, ("Eplecy Publisher",))
            with mock.patch.object(security.windows_trust, "verify_installer") as verify:
                with self.assertRaises(security.UpdateSecurityError):
                    security.check_setup(path, descriptor, ())
                verify.assert_not_called()

    def test_pinned_setup_keeps_readonly_handle_open_for_whole_context(self) -> None:
        descriptor = self.descriptor()
        verified = self.verified(descriptor)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Setup.exe"
            path.write_bytes(b"payload")
            with (
                mock.patch.object(security.windows_trust, "_open_readonly_file", return_value=44) as opened,
                mock.patch.object(security.windows_trust, "_file_identity", return_value=(1, 2, 3)),
                mock.patch.object(security.windows_trust, "_close_readonly_file") as closed,
                mock.patch.object(security, "check_setup", return_value=verified),
            ):
                with security.pinned_setup(path, descriptor, ("Eplecy Publisher",)) as pinned:
                    self.assertEqual(pinned, path.resolve())
                    opened.assert_called_once_with(path.resolve())
                    closed.assert_not_called()
                closed.assert_called_once_with(44)

    def test_recovery_cache_is_exclusive_and_existing_bytes_are_only_verified(self) -> None:
        descriptor = self.descriptor()
        verified = self.verified(descriptor)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profile"
            profile.mkdir()
            source = root / "source.exe"
            source.write_bytes(b"mock signed bytes")
            with (
                mock.patch.object(security, "pinned_setup", return_value=contextlib.nullcontext(source)),
                mock.patch.object(security, "check_setup", return_value=verified) as check,
            ):
                destination = security.cache_recovery_setup(source, descriptor, profile, ("Eplecy Publisher",))
            self.assertEqual(destination, profile / "updates" / "recovery" / descriptor["version"] / "Setup.exe")
            self.assertEqual(destination.read_bytes(), source.read_bytes())
            self.assertEqual(check.call_count, 2)

            check.reset_mock()
            with mock.patch.object(security, "pinned_setup") as pinned, mock.patch.object(
                security, "check_setup", return_value=verified
            ) as check:
                again = security.cache_recovery_setup(source, descriptor, profile, ("Eplecy Publisher",))
            self.assertEqual(again, destination)
            check.assert_called_once_with(destination, security.validate_descriptor(descriptor), ("Eplecy Publisher",))
            pinned.assert_not_called()

    def test_recovery_cache_never_replaces_mismatched_existing_file_or_follows_symlink(self) -> None:
        descriptor = self.descriptor()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "profile"
            target = profile / "updates" / "recovery" / descriptor["version"] / "Setup.exe"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"foreign existing bytes")
            source = root / "source.exe"
            source.write_bytes(b"new bytes")
            with mock.patch.object(security, "check_setup", side_effect=security.UpdateSecurityError("bad signature")):
                with self.assertRaises(security.UpdateSecurityError):
                    security.cache_recovery_setup(source, descriptor, profile, ("Eplecy Publisher",))
            self.assertEqual(target.read_bytes(), b"foreign existing bytes")

            if hasattr(os, "symlink"):
                link_profile = root / "link-profile"
                try:
                    link_profile.symlink_to(profile, target_is_directory=True)
                except OSError:
                    self.skipTest("symlink creation is not permitted in this Windows environment")
                else:
                    with self.assertRaises(security.UpdateSecurityError):
                        security.cache_recovery_setup(source, descriptor, link_profile, ("Eplecy Publisher",))

    @unittest.skipUnless(sys.platform == "win32", "current process identity uses native Windows APIs")
    def test_current_identity_describes_this_process_from_its_handle(self) -> None:
        identity = current_identity()
        self.assertEqual(identity.pid, os.getpid())
        self.assertGreater(identity.created_filetime, 0)
        self.assertTrue(Path(identity.image_absolute).is_absolute())


if __name__ == "__main__":
    unittest.main()
