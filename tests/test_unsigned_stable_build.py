"""Unsigned stable stays closed; the manual 1.0.0 exception is withdrawn."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts import build_release as builder
from scripts.authenticode import AuthenticodeOptions


class StopBeforeBuild(RuntimeError):
    """Stop a valid request at an external build boundary, without compiling."""


class UnsignedStableBuildTests(unittest.TestCase):
    def options(self, **changes):
        return replace(builder.ReleaseOptions(version="1.0.0", output_dir=Path("unused-test-output"),
                                              build_exe=True), **changes)

    def test_cli_and_options_default_closed_and_main_forwards_explicit_flag(self):
        self.assertFalse(self.options().allow_unsigned_stable)
        self.assertFalse(builder.parse_args([]).allow_unsigned_stable)
        for enabled in (False, True):
            argv = ["--version", "1.0.0", "--channel", "stable", "--build-installer"]
            if enabled:
                argv.append("--allow-unsigned-stable")
            with mock.patch.object(builder, "build_release", side_effect=StopBeforeBuild) as build:
                with self.assertRaises(StopBeforeBuild):
                    builder.main(argv)
            options = build.call_args.args[0]
            self.assertEqual(options.allow_unsigned_stable, enabled)
            self.assertEqual((options.version, options.channel), ("1.0.0", "stable"))
            self.assertTrue(options.build_exe)
            self.assertTrue(options.build_installer)
            self.assertIsNone(options.authenticode)

    def test_unsigned_stable_defaults_and_other_versions_are_refused_before_preflight(self):
        cases = [self.options(), self.options(version="1.0.1"),
                 self.options(version="0.9.9", allow_unsigned_stable=True),
                 self.options(version="1.0.1", allow_unsigned_stable=True),
                 self.options(version="2.0.0", allow_unsigned_stable=True),
                 self.options(version="1.0.0-beta.12", channel="beta", allow_unsigned_stable=True),
                 self.options(version="1.0.0+build.1", allow_unsigned_stable=True)]
        for options in cases:
            with self.subTest(version=options.version, flag=options.allow_unsigned_stable):
                with mock.patch.object(builder, "preflight_build_environment") as preflight:
                    with self.assertRaises(ValueError):
                        builder.build_release(options)
                preflight.assert_not_called()

    def test_manual_exception_is_withdrawn_even_for_exact_100(self):
        with mock.patch.object(builder, "preflight_build_environment") as preflight:
            with self.assertRaisesRegex(ValueError, "wycofane"):
                builder.build_release(self.options(allow_unsigned_stable=True, build_installer=True))
        preflight.assert_not_called()
        with mock.patch.object(builder, "preflight_build_environment", side_effect=StopBeforeBuild):
            with self.assertRaises(StopBeforeBuild):
                builder.build_release(self.options(version="1.0.0-beta.12", channel="beta"))

    def test_exception_preserves_publisher_signer_and_installer_validation(self):
        for options, message in ((self.options(allow_unsigned_stable=True, approved_publishers=("eplecy.pl",)), "podpisanego"),
                                 (self.options(allow_unsigned_stable=True, build_exe=False, build_installer=True), "build_exe"),
                                 (self.options(allow_unsigned_stable=True, authenticode=AuthenticodeOptions("AA" * 20)), "approved-publisher")):
            with self.subTest(message=message), mock.patch.object(builder, "preflight_build_environment") as preflight:
                with self.assertRaisesRegex(ValueError, message):
                    builder.build_release(options)
                preflight.assert_not_called()
        signer = AuthenticodeOptions("AA" * 20)
        for enabled in (False,):
            with mock.patch.object(builder, "normalized_options", side_effect=ValueError("signer verification sentinel")) as normalize:
                with self.assertRaisesRegex(ValueError, "signer verification sentinel"):
                    builder.build_release(self.options(allow_unsigned_stable=enabled, authenticode=signer,
                                                       approved_publishers=("eplecy.pl",)))
            normalize.assert_called_once_with(signer)

    def test_signing_cli_parameters_are_unchanged_with_exception_enabled(self):
        signing = ["--sign-thumbprint", "AB" * 20, "--signtool-path", "C:/tools/SignTool.exe",
                   "--timestamp-url", "https://timestamp.example.test", "--approved-publisher", "eplecy.pl"]
        normal = builder.authenticode_options_from_args(builder.parse_args(signing))
        exception = builder.authenticode_options_from_args(builder.parse_args([*signing, "--allow-unsigned-stable"]))
        self.assertEqual(normal, exception)
        cloud = builder.authenticode_options_from_args(builder.parse_args(
            ["--allow-unsigned-stable", "--artifact-signing-metadata", "C:/release/metadata.json"]))
        self.assertEqual(cloud.artifact_signing_metadata, Path("C:/release/metadata.json"))
        with self.assertRaisesRegex(ValueError, "jeden tryb"):
            builder.authenticode_options_from_args(builder.parse_args(
                [*signing, "--allow-unsigned-stable", "--artifact-signing-metadata", "C:/release/metadata.json"]))

    def test_compilation_inputs_embed_real_stable_version_and_publisher(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "app"
            app.mkdir()
            for directory in ("assets", "content"):
                (app / directory).mkdir()
            (app / "release_keys.json").write_text('{"schema":1,"keys":[]}', encoding="utf-8")
            for filename in ("config.yaml", "cytaty.json"):
                (app / filename).write_text("{}", encoding="utf-8")
            profile = app / "profile.yaml"
            profile.write_text("app_name: Przerywnik\napp_version: 1.0.0-beta.12\n", encoding="utf-8")
            compiled_profile = builder.write_release_profile(profile, root / "profile-output" / "release-profile.yaml", "1.0.0")

            def inspect_compiler(command, **kwargs):
                self.assertEqual(command[1:3], ["-m", "PyInstaller"])
                self.assertIn("--onedir", command)
                version_path = Path(next(value.split("=", 1)[1] for value in command if value.startswith("--version-file=")))
                metadata = version_path.read_text(encoding="utf-8")
                self.assertIn("filevers=(1, 0, 0, 0)", metadata)
                self.assertIn("StringStruct('ProductVersion', '1.0.0')", metadata)
                self.assertIn("StringStruct('CompanyName', 'eplecy.pl')", metadata)
                resources = version_path.parent
                self.assertEqual(json.loads((resources / "build_version.json").read_text(encoding="utf-8"))["version"], "1.0.0")
                self.assertIn("app_version: 1.0.0\n", (resources / "brand_profile.yaml").read_text(encoding="utf-8"))
                self.assertEqual(json.loads((resources / "release_trust.json").read_text(encoding="utf-8"))["publishers"], [])
                raise StopBeforeBuild

            with mock.patch.object(builder, "validate_pyinstaller_version"), mock.patch.object(builder.subprocess, "run", side_effect=inspect_compiler) as compiler, mock.patch.object(builder, "sign_authenticode") as sign:
                with self.assertRaises(StopBeforeBuild):
                    builder.run_pyinstaller(root / "output", app, "1.0.0", compiled_profile)
            compiler.assert_called_once()
            sign.assert_not_called()
            self.assertIn("1.0.0-beta.12", profile.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
