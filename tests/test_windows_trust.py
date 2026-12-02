from __future__ import annotations

import ctypes
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from breakkeeper import windows_trust as trust


class _FakeVersionDll:
    """ctypes fixture for PE resources; this supplies no signature evidence."""

    def __init__(self, names: tuple[str | None, ...], *, size: int = 4096, readable: bool = True) -> None:
        self.translations = ctypes.create_string_buffer(
            b"".join((0x0409 + index).to_bytes(2, "little") + (1200).to_bytes(2, "little") for index in range(len(names)))
        )
        self.names = {
            f"\\StringFileInfo\\{0x0409 + index:04X}04B0\\ProductName": ctypes.create_unicode_buffer(name)
            for index, name in enumerate(names)
            if name is not None
        }
        self.translation_bytes = len(names) * 4
        self.GetFileVersionInfoSizeW = mock.Mock(return_value=size)
        self.GetFileVersionInfoW = mock.Mock(return_value=readable)
        self.VerQueryValueW = mock.Mock(side_effect=self.query)

    def query(self, _resource, key, output, length) -> bool:  # noqa: ANN001
        if key == "\\VarFileInfo\\Translation":
            value, size = self.translations, self.translation_bytes
        elif key in self.names:
            value = self.names[key]
            size = len(value)
        else:
            return False
        ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p))[0] = ctypes.addressof(value)
        ctypes.cast(length, ctypes.POINTER(trust.wintypes.UINT))[0] = size
        return True


class _FakeTrustApis:
    def __init__(self, *, verify_status: int = 0, close_status: int = 0, publisher: str = "Eplecy Test") -> None:
        self.verify_status = verify_status
        self.close_status = close_status
        self.publisher = publisher
        self.actions: list[int] = []
        self.provider_data_calls = 0
        self._provider_cert = trust._CRYPT_PROVIDER_CERT_PREFIX(1, 0x4567)

    def win_verify_trust(self, _hwnd, _action, data_pointer) -> int:  # noqa: ANN001
        data = ctypes.cast(data_pointer, ctypes.POINTER(trust._WINTRUST_DATA)).contents
        self.actions.append(data.dwStateAction)
        if data.dwStateAction == trust.WTD_STATEACTION_VERIFY:
            self.assert_file_info(data)
            data.hWVTStateData = 0x1234
            return self.verify_status
        return self.close_status

    @staticmethod
    def assert_file_info(data: trust._WINTRUST_DATA) -> None:
        assert data.dwUIChoice == trust.WTD_UI_NONE
        assert data.fdwRevocationChecks == trust.WTD_REVOKE_WHOLECHAIN
        assert data.dwProvFlags == 0
        assert data.dwUnionChoice == trust.WTD_CHOICE_FILE
        file_info = ctypes.cast(data.pInfoStruct, ctypes.POINTER(trust._WINTRUST_FILE_INFO)).contents
        assert file_info.hFile == 0x2222

    def provider_data_from_state(self, state_handle) -> int | None:  # noqa: ANN001
        self.provider_data_calls += 1
        return 0x2345 if state_handle else None

    @staticmethod
    def provider_signer_from_chain(_provider_data, signer_index, counter, counter_index) -> int | None:  # noqa: ANN001
        if signer_index == 0 and counter is False and counter_index == 0:
            return 0x3456
        return None

    def provider_cert_from_chain(self, _signer, cert_index) -> int | None:  # noqa: ANN001
        return ctypes.addressof(self._provider_cert) if cert_index == 0 else None

    def cert_get_name_string(self, _cert, _name_type, _flags, _type_para, output, output_size) -> int:  # noqa: ANN001
        if output is None or output_size == 0:
            return len(self.publisher) + 1
        buffer = ctypes.cast(output, ctypes.POINTER(ctypes.c_wchar))
        for index, character in enumerate(self.publisher + "\0"):
            buffer[index] = character
        return len(self.publisher) + 1


class WindowsTrustTests(unittest.TestCase):
    FILE_ID = (1, 2, 3, 0, 0, 4, 5)

    def test_ctypes_boundary_uses_whole_chain_revocation_and_closes_state(self) -> None:
        apis = _FakeTrustApis()
        with mock.patch.object(trust, "_load_trust_apis", return_value=apis), mock.patch.object(
            trust, "_set_file_pointer"
        ):
            publisher = trust._verify_authenticode(Path("installer.exe"), 0x2222)

        self.assertEqual(publisher, "Eplecy Test")
        self.assertEqual(apis.actions, [trust.WTD_STATEACTION_VERIFY, trust.WTD_STATEACTION_CLOSE])
        self.assertEqual(apis.provider_data_calls, 1)

    def test_native_signature_failure_closes_state_without_reading_signer(self) -> None:
        apis = _FakeTrustApis(verify_status=-2146762496)
        with mock.patch.object(trust, "_load_trust_apis", return_value=apis), mock.patch.object(
            trust, "_set_file_pointer"
        ), self.assertRaisesRegex(trust.InstallerTrustError, "0x800B0100"):
            trust._verify_authenticode(Path("unsigned.exe"), 0x2222)

        self.assertEqual(apis.actions, [trust.WTD_STATEACTION_VERIFY, trust.WTD_STATEACTION_CLOSE])
        self.assertEqual(apis.provider_data_calls, 0)

    def test_close_failure_blocks_success(self) -> None:
        apis = _FakeTrustApis(close_status=-1)
        with mock.patch.object(trust, "_load_trust_apis", return_value=apis), mock.patch.object(
            trust, "_set_file_pointer"
        ), self.assertRaisesRegex(trust.InstallerTrustError, "close"):
            trust._verify_authenticode(Path("signed.exe"), 0x2222)

    def test_empty_policy_and_unsupported_os_fail_before_open(self) -> None:
        with mock.patch.object(trust, "_open_readonly_file") as open_file:
            with self.assertRaisesRegex(trust.InstallerTrustError, "No approved"):
                trust.verify_installer(Path("installer.exe"), ())
            with mock.patch.object(trust.sys, "platform", "linux"):
                with self.assertRaisesRegex(trust.InstallerTrustError, "only on Windows"):
                    trust.verify_installer(Path("installer.exe"), ("Eplecy Test",))
        open_file.assert_not_called()

    def test_valid_signature_with_other_publisher_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "installer.exe"
            installer.write_bytes(b"signed fixture")
            with (
                mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                mock.patch.object(trust, "_close_readonly_file") as close_file,
                mock.patch.object(trust, "_hash_file_handle", return_value=(hashlib.sha256(b"signed fixture").hexdigest(), 14)),
                mock.patch.object(trust, "_file_identity", return_value=self.FILE_ID),
                mock.patch.object(trust, "_product_version_from_path", return_value="1.0.0-beta.9"),
                mock.patch.object(trust, "_verify_authenticode", return_value="Different Publisher"),
                self.assertRaisesRegex(trust.InstallerTrustError, "not in the approved publisher policy"),
            ):
                trust.verify_installer(installer, ("Eplecy Test",))

        close_file.assert_called_once_with(0x2222)

    def test_unsigned_installer_fails_closed_and_closes_file_handle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "installer.exe"
            installer.write_bytes(b"unsigned fixture")
            with (
                mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                mock.patch.object(trust, "_close_readonly_file") as close_file,
                mock.patch.object(trust, "_hash_file_handle", return_value=(hashlib.sha256(b"unsigned fixture").hexdigest(), 16)),
                mock.patch.object(trust, "_file_identity", return_value=self.FILE_ID),
                mock.patch.object(trust, "_product_version_from_path", return_value="1.0.0-beta.9"),
                mock.patch.object(trust, "_verify_authenticode", side_effect=trust.InstallerTrustError("no signature")),
                self.assertRaisesRegex(trust.InstallerTrustError, "no signature"),
            ):
                trust.verify_installer(installer, ("Eplecy Test",))

        close_file.assert_called_once_with(0x2222)

    def test_verified_result_binds_publisher_hash_and_size_to_opened_exe(self) -> None:
        payload = b"verified installer bytes"
        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "installer.exe"
            installer.write_bytes(payload)
            with (
                mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                mock.patch.object(trust, "_close_readonly_file") as close_file,
                mock.patch.object(trust, "_hash_file_handle", return_value=(hashlib.sha256(payload).hexdigest(), len(payload))),
                mock.patch.object(trust, "_file_identity", return_value=self.FILE_ID),
                mock.patch.object(trust, "_product_version_from_path", return_value="1.0.0-beta.9"),
                mock.patch.object(trust, "_verify_authenticode", return_value="Eplecy Test"),
            ):
                result = trust.verify_installer(installer, ("eplecy test",), expected_version="1.0.0-beta.9")

        self.assertEqual(result.publisher, "Eplecy Test")
        self.assertEqual(result.sha256, hashlib.sha256(payload).hexdigest())
        self.assertEqual(result.size_bytes, len(payload))
        self.assertEqual(result.product_version, "1.0.0-beta.9")
        close_file.assert_called_once_with(0x2222)

    def test_product_version_mismatch_including_beta_suffix_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            installer = Path(tmp) / "installer.exe"
            installer.write_bytes(b"signed fixture")
            with (
                mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                mock.patch.object(trust, "_close_readonly_file") as close_file,
                mock.patch.object(trust, "_hash_file_handle", return_value=(hashlib.sha256(b"signed fixture").hexdigest(), 14)),
                mock.patch.object(trust, "_file_identity", return_value=self.FILE_ID),
                mock.patch.object(trust, "_product_version_from_path", return_value="1.0.0-beta.8"),
                mock.patch.object(trust, "_verify_authenticode") as verify_signature,
                self.assertRaisesRegex(trust.InstallerTrustError, "does not match"),
            ):
                trust.verify_installer(installer, ("Eplecy Test",), expected_version="1.0.0-beta.9")

        verify_signature.assert_not_called()
        close_file.assert_called_once_with(0x2222)

    def test_missing_malformed_or_changed_product_version_fails_closed(self) -> None:
        for actual, identity_after in (("", self.FILE_ID), ("1.0.0.0", self.FILE_ID), ("1.0.0-beta.9", (9, 8, 7, 6, 5, 4, 3))):
            with self.subTest(actual=actual, identity_after=identity_after), tempfile.TemporaryDirectory() as tmp:
                installer = Path(tmp) / "installer.exe"
                installer.write_bytes(b"signed fixture")
                with (
                    mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                    mock.patch.object(trust, "_close_readonly_file") as close_file,
                    mock.patch.object(trust, "_hash_file_handle", return_value=(hashlib.sha256(b"signed fixture").hexdigest(), 14)),
                    mock.patch.object(trust, "_file_identity", side_effect=(self.FILE_ID, identity_after)),
                    mock.patch.object(trust, "_product_version_from_path", return_value=actual),
                    mock.patch.object(trust, "_verify_authenticode") as verify_signature,
                    self.assertRaises(trust.InstallerTrustError),
                ):
                    trust.verify_installer(installer, ("Eplecy Test",), expected_version="1.0.0-beta.9")

                verify_signature.assert_not_called()
                close_file.assert_called_once_with(0x2222)

    def test_product_version_parser_preserves_semver_suffix(self) -> None:
        self.assertEqual(trust._normalize_product_version(" 1.2.3-beta.10 "), "1.2.3-beta.10")
        for invalid in ("1.2.3.4", "1.2.3-beta.09", "v1.2.3", "1.2"):
            with self.subTest(invalid=invalid), self.assertRaises(trust.InstallerTrustError):
                trust._normalize_product_version(invalid)

    def test_product_name_policy_is_exact_and_keeps_dataclass_compatible(self) -> None:
        """Mocked signature/hash boundary: no claim about a real signed PE."""
        for actual, succeeds in (("Przerywnik", True), ("Other Product", False), ("przerywnik", False), ("", False), ("Przerywnik ", False)):
            with self.subTest(actual=actual), tempfile.TemporaryDirectory() as tmp:
                installer = Path(tmp) / "installer.exe"
                installer.write_bytes(b"fixture")
                with (
                    mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                    mock.patch.object(trust, "_close_readonly_file") as close_file,
                    mock.patch.object(trust, "_hash_file_handle", return_value=(hashlib.sha256(b"fixture").hexdigest(), 7)),
                    mock.patch.object(trust, "_file_identity", return_value=self.FILE_ID) as identity,
                    mock.patch.object(trust, "_product_version_from_path", return_value="1.0.0-beta.9"),
                    mock.patch.object(trust, "_product_name_from_path") as read_name,
                    mock.patch.object(trust, "_verify_authenticode", return_value="Eplecy Test") as verify_signature,
                ):
                    def pinned_name(path: Path) -> str:
                        self.assertEqual(path, installer.resolve())
                        close_file.assert_not_called()
                        self.assertEqual(identity.call_count, 1)
                        return actual
                    read_name.side_effect = pinned_name
                    if succeeds:
                        result = trust.verify_installer(installer, ("Eplecy Test",), expected_version="1.0.0-beta.9", expected_product_name="Przerywnik")
                        self.assertEqual(result, trust.VerifiedInstaller("Eplecy Test", hashlib.sha256(b"fixture").hexdigest(), 7, "1.0.0-beta.9"))
                    else:
                        with self.assertRaisesRegex(trust.InstallerTrustError, "ProductName"):
                            trust.verify_installer(installer, ("Eplecy Test",), expected_product_name="Przerywnik")
                        verify_signature.assert_not_called()
                    self.assertEqual(identity.call_count, 2)
                    close_file.assert_called_once_with(0x2222)

    def test_product_name_resource_failure_or_changed_pin_blocks_signature(self) -> None:
        for failure in (True, False):
            with self.subTest(resource_failure=failure), tempfile.TemporaryDirectory() as tmp:
                installer = Path(tmp) / "installer.exe"
                installer.write_bytes(b"fixture")
                with (
                    mock.patch.object(trust, "_open_readonly_file", return_value=0x2222),
                    mock.patch.object(trust, "_close_readonly_file") as close_file,
                    mock.patch.object(trust, "_hash_file_handle", return_value=("a" * 64, 7)),
                    mock.patch.object(trust, "_file_identity", side_effect=(self.FILE_ID, (9, 8, 7))),
                    mock.patch.object(trust, "_product_version_from_path", return_value="1.0.0"),
                    mock.patch.object(trust, "_product_name_from_path", side_effect=trust.InstallerTrustError("ProductName resource missing") if failure else None, return_value="Przerywnik"),
                    mock.patch.object(trust, "_verify_authenticode") as verify_signature,
                    self.assertRaises(trust.InstallerTrustError),
                ):
                    trust.verify_installer(installer, ("Eplecy Test",), expected_product_name="Przerywnik")
                verify_signature.assert_not_called()
                close_file.assert_called_once_with(0x2222)

    def test_invalid_product_name_policy_fails_before_opening(self) -> None:
        for invalid in ("", " Przerywnik", "Przerywnik\0", "x" * 257, 7):
            with self.subTest(invalid=invalid), mock.patch.object(trust, "_open_readonly_file") as open_file:
                with self.assertRaisesRegex(trust.InstallerTrustError, "expected ProductName"):
                    trust.verify_installer(Path("installer.exe"), ("Eplecy Test",), expected_product_name=invalid)
                open_file.assert_not_called()

    def test_native_product_name_reads_consistent_translations(self) -> None:
        dll = _FakeVersionDll(("Przerywnik", "Przerywnik"))
        with mock.patch.object(trust.ctypes, "WinDLL", return_value=dll):
            self.assertEqual(trust._product_name_from_path(Path("fixture.exe")), "Przerywnik")
        self.assertEqual(dll.VerQueryValueW.call_count, 3)

    def test_native_product_name_missing_ambiguous_or_malformed_resource_fails(self) -> None:
        fixtures = [
            _FakeVersionDll(("Przerywnik",), size=0),
            _FakeVersionDll(("Przerywnik",), size=16 * 1024 * 1024 + 1),
            _FakeVersionDll(("Przerywnik",), readable=False),
            _FakeVersionDll(()),
            _FakeVersionDll((None,)),
            _FakeVersionDll(("",)),
            _FakeVersionDll(("Przerywnik", None)),
            _FakeVersionDll(("Przerywnik", "Other Product")),
            _FakeVersionDll(("Przerywnik\0hidden",)),
            _FakeVersionDll(("Przerywnik\t",)),
            _FakeVersionDll(("Przerywnik\n",)),
            _FakeVersionDll((" " * 64,)),
        ]
        malformed = _FakeVersionDll(("Przerywnik",))
        malformed.translation_bytes = 3
        fixtures.append(malformed)
        for index, dll in enumerate(fixtures):
            with self.subTest(fixture=index), mock.patch.object(trust.ctypes, "WinDLL", return_value=dll):
                with self.assertRaises(trust.InstallerTrustError):
                    trust._product_name_from_path(Path("fixture.exe"))

    def test_native_product_name_normalizes_only_trailing_ascii_padding(self) -> None:
        for names, expected in (
            (("Przerywnik" + " " * 50, "Przerywnik"), "Przerywnik"),
            ((" Przerywnik",), " Przerywnik"),
            (("Przerywnik\u00a0",), "Przerywnik\u00a0"),
            (("Przerywnik Other   ",), "Przerywnik Other"),
        ):
            with self.subTest(names=names), mock.patch.object(trust.ctypes, "WinDLL", return_value=_FakeVersionDll(names)):
                self.assertEqual(trust._product_name_from_path(Path("fixture.exe")), expected)


if __name__ == "__main__":
    unittest.main()
