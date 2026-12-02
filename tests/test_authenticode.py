from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts.authenticode import (
    ARTIFACT_SIGNING_TIMESTAMP_URL,
    AuthenticodeOptions,
    build_sign_command,
    build_verify_command,
    build_verify_path_command,
    find_artifact_signing_dlib,
    find_signtool,
    inno_sign_tool_argument,
    normalize_thumbprint,
    normalized_options,
    sign_authenticode,
    signing_mode,
    validate_timestamp_url,
    validate_artifact_signing_metadata,
    verify_authenticode,
)


class AuthenticodeTests(unittest.TestCase):
    def test_thumbprint_and_timestamp_are_strict(self) -> None:
        self.assertEqual(normalize_thumbprint("aa " * 19 + "aa"), "AA" * 20)
        self.assertEqual(validate_timestamp_url("https://timestamp.digicert.com"), "https://timestamp.digicert.com")

        for bad_thumbprint in ("", "a" * 39, "g" * 40, "a" * 41, "$(whoami)"):
            with self.subTest(bad_thumbprint=bad_thumbprint), self.assertRaises(ValueError):
                normalize_thumbprint(bad_thumbprint)
        for bad_url in (
            "http://timestamp.example.com",
            "https://user:pass@timestamp.example.com",
            "https://timestamp.example.com:444/",
            "https://timestamp.example.com/?x=1",
            "https://timestamp.example.com/$f",
        ):
            with self.subTest(bad_url=bad_url), self.assertRaises(ValueError):
                validate_timestamp_url(bad_url)

    def test_explicit_signtool_must_be_real_named_executable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = root / "SignTool.exe"
            tool.touch()

            self.assertEqual(find_signtool(tool), tool.resolve())
            with self.assertRaises(FileNotFoundError):
                find_signtool(root / "missing.exe")

    def test_sign_and_verify_commands_use_store_thumbprint_and_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = root / "SignTool.exe"
            target = root / "Przerywnik.exe"
            tool.touch()
            target.touch()
            options = normalized_options(AuthenticodeOptions("ab" * 20, tool))

            sign_command = build_sign_command(options, target)
            verify_command = build_verify_command(options, target)

        self.assertEqual(sign_command[1:6], ["sign", "/s", "My", "/sha1", "AB" * 20])
        self.assertLess(sign_command.index("/tr"), sign_command.index("/td"))
        self.assertIn("/fd", sign_command)
        self.assertNotIn("/f", sign_command)
        self.assertNotIn("/p", sign_command)
        self.assertEqual(verify_command[1:6], ["verify", "/pa", "/all", "/tw", "/v"])
        self.assertEqual(build_verify_path_command(Path(verify_command[0]), target), verify_command)

    def test_signing_and_verification_fail_closed_without_shell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = root / "SignTool.exe"
            target = root / "Przerywnik.exe"
            tool.touch()
            target.touch()
            options = normalized_options(AuthenticodeOptions("cd" * 20, tool))
            failure = mock.MagicMock(returncode=1, stdout="failed", stderr="bad cert")

            with mock.patch("scripts.authenticode.subprocess.run", return_value=failure) as run:
                with self.assertRaises(RuntimeError):
                    sign_authenticode(options, target)
                with self.assertRaises(RuntimeError):
                    verify_authenticode(options, target)

        self.assertEqual(run.call_count, 2)
        self.assertTrue(all(call.kwargs["shell"] is False for call in run.call_args_list))

    def test_inno_definition_uses_placeholders_without_private_key_parameters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "SignTool.exe"
            tool.touch()
            options = normalized_options(AuthenticodeOptions("ef" * 20, tool))

            argument = inno_sign_tool_argument(options)

        self.assertTrue(argument.startswith("/SBreakKeeperAuthenticode=$q"))
        self.assertIn("$f", argument)
        self.assertIn("/sha1 " + "EF" * 20, argument)
        self.assertNotIn(" /f ", argument)
        self.assertNotIn(" /p ", argument)

    def test_artifact_signing_command_uses_dlib_metadata_and_microsoft_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tool = root / "SignTool.exe"
            dlib = root / "Azure.CodeSigning.Dlib.dll"
            metadata = root / "metadata.json"
            target = root / "Przerywnik.exe"
            for path in (tool, dlib, target):
                path.touch()
            metadata.write_text(
                json.dumps(
                    {
                        "Endpoint": "https://plc.codesigning.azure.net",
                        "CodeSigningAccountName": "EplecySigning",
                        "CertificateProfileName": "PrzerywnikStable",
                    }
                ),
                encoding="utf-8",
            )
            options = normalized_options(
                AuthenticodeOptions(
                    signtool_path=tool,
                    artifact_signing_dlib=dlib,
                    artifact_signing_metadata=metadata,
                )
            )

            command = build_sign_command(options, target)
            inno_argument = inno_sign_tool_argument(options)

        self.assertEqual(signing_mode(options), "azure-artifact-signing")
        self.assertEqual(options.timestamp_url, ARTIFACT_SIGNING_TIMESTAMP_URL)
        self.assertIn("/dlib", command)
        self.assertIn(str(dlib.resolve()), command)
        self.assertIn("/dmdf", command)
        self.assertIn(str(metadata.resolve()), command)
        self.assertNotIn("/sha1", command)
        self.assertNotIn("/s", command)
        self.assertIn(f"/tr {ARTIFACT_SIGNING_TIMESTAMP_URL}", inno_argument)
        self.assertIn("Azure.CodeSigning.Dlib.dll$q", inno_argument)
        self.assertIn("metadata.json$q", inno_argument)
        self.assertIn("$f", inno_argument)

    def test_artifact_metadata_rejects_placeholders_unknown_fields_and_incomplete_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            metadata = root / "metadata.json"
            metadata.write_text(
                json.dumps(
                    {
                        "Endpoint": "https://plc.codesigning.azure.net",
                        "CodeSigningAccountName": "REPLACEWITHACCOUNT",
                        "CertificateProfileName": "REPLACE-WITH-PROFILE",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "placeholder"):
                validate_artifact_signing_metadata(metadata)

            metadata.write_text(
                json.dumps(
                    {
                        "Endpoint": "https://plc.codesigning.azure.net",
                        "CodeSigningAccountName": "EplecySigning",
                        "CertificateProfileName": "PrzerywnikStable",
                        "ClientSecret": "do-not-store-secrets-here",
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "nieobsługiwane"):
                validate_artifact_signing_metadata(metadata)
            with self.assertRaisesRegex(ValueError, "metadata"):
                signing_mode(AuthenticodeOptions(artifact_signing_dlib=root / "Azure.CodeSigning.Dlib.dll"))

    def test_portable_artifact_signing_toolchain_is_discoverable_from_local_app_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_app_data = Path(tmp)
            signing_root = local_app_data / "eplecy" / "ArtifactSigningTools" / "packages"
            tool = signing_root / "Microsoft.Windows.SDK.BuildTools" / "bin" / "10.0.28000.0" / "x64" / "signtool.exe"
            dlib = signing_root / "Microsoft.ArtifactSigning.Client" / "bin" / "x64" / "Azure.CodeSigning.Dlib.dll"
            tool.parent.mkdir(parents=True)
            dlib.parent.mkdir(parents=True)
            tool.touch()
            dlib.touch()

            with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local_app_data)}, clear=False):
                self.assertEqual(find_signtool(), tool.resolve())
                self.assertEqual(find_artifact_signing_dlib(), dlib.resolve())


if __name__ == "__main__":
    unittest.main()
