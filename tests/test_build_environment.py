from __future__ import annotations

# ruff: noqa: E402 - isolate local app data before importing app modules.

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from scripts.build_release import (
    BuildPreflight,
    ReleaseOptions,
    build_release,
    preflight_build_environment,
    record_build_environment,
    validate_inno_setup_7,
)


class BuildEnvironmentTests(unittest.TestCase):
    def setUp(self) -> None:
        version = patch("scripts.build_release.platform.python_version", return_value="3.14.8")
        version.start()
        self.addCleanup(version.stop)

    def test_executable_build_rejects_old_or_unverified_python_before_output(self) -> None:
        for version in ("3.10.6", "3.14.7", "3.15.0"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "release"
                with patch("scripts.build_release.sys.platform", "win32"), patch(
                    "scripts.build_release.platform.machine", return_value="AMD64"
                ), patch("scripts.build_release.platform.python_version", return_value=version):
                    with self.assertRaisesRegex(RuntimeError, "CPython 3.14.8"):
                        build_release(ReleaseOptions(version="1.0.0-beta.7", channel="beta", output_dir=output, build_exe=True))
                self.assertFalse(output.exists())

    def test_source_only_release_does_not_require_windows_build_host(self) -> None:
        with patch("scripts.build_release.sys.platform", "linux"):
            result = preflight_build_environment(build_exe=False, build_installer=False)

        self.assertIsNone(result.runtime)
        self.assertIsNone(result.installer_compiler)

    def test_executable_build_requires_windows_x64_runtime(self) -> None:
        with patch("scripts.build_release.sys.platform", "linux"), patch(
            "scripts.build_release.platform.machine", return_value="AMD64"
        ):
            with self.assertRaisesRegex(RuntimeError, "Windows x64"):
                preflight_build_environment(build_exe=True, build_installer=False)

    def test_executable_build_rejects_non_x64_machine(self) -> None:
        with patch("scripts.build_release.sys.platform", "win32"), patch(
            "scripts.build_release.platform.machine", return_value="ARM64"
        ):
            with self.assertRaisesRegex(RuntimeError, "Windows x64"):
                preflight_build_environment(build_exe=True, build_installer=False)

    def test_executable_build_rejects_32_bit_python_on_x64_windows(self) -> None:
        real_calcsize = __import__("struct").calcsize

        def calcsize(format_string: str) -> int:
            return 4 if format_string == "P" else real_calcsize(format_string)

        with patch("scripts.build_release.sys.platform", "win32"), patch(
            "scripts.build_release.platform.machine", return_value="AMD64"
        ), patch("scripts.build_release.struct.calcsize", side_effect=calcsize), patch(
            "scripts.build_release.importlib.metadata.version", return_value="6.22.3"
        ):
            with self.assertRaisesRegex(RuntimeError, "64-bitowego interpretera Python"):
                preflight_build_environment(build_exe=True, build_installer=False)

    def test_approved_windows_x64_runtime_records_actual_runtime_identity(self) -> None:
        with patch("scripts.build_release.sys.platform", "win32"), patch(
            "scripts.build_release.platform.machine", return_value="AMD64"
        ), patch("scripts.build_release.importlib.metadata.version", return_value="6.22.3"):
            result = preflight_build_environment(build_exe=True, build_installer=False)

        self.assertEqual(result.runtime["platform"], "win32")
        self.assertEqual(result.runtime["machine"], "AMD64")
        self.assertEqual(result.runtime["python_bits"], 64)
        self.assertEqual(result.pyinstaller_version, "6.22.3")

    def test_iscc_requires_inno_setup_7_command_line_banner(self) -> None:
        for help_exit_code in (0, 1):
            with self.subTest(help_exit_code=help_exit_code):
                completed = subprocess.CompletedProcess(
                    args=["ISCC.exe", "/?"],
                    returncode=help_exit_code,
                    stdout="Inno Setup 7 Command-Line Compiler\n",
                    stderr="",
                )
                with patch("scripts.build_release.subprocess.run", return_value=completed) as run:
                    version = validate_inno_setup_7(Path("ISCC.exe"))

                self.assertEqual(version, "Inno Setup 7")
                run.assert_called_once()

    def test_iscc_rejects_failed_process_even_with_expected_banner(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["ISCC.exe", "/?"],
            returncode=2,
            stdout="Inno Setup 7 Command-Line Compiler\n",
            stderr="Compiler failure",
        )
        with patch("scripts.build_release.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(RuntimeError, "Inno Setup 7"):
                validate_inno_setup_7(Path("ISCC.exe"))

    def test_iscc_rejects_older_or_unrecognized_compiler_banner(self) -> None:
        completed = subprocess.CompletedProcess(
            args=["ISCC.exe", "/?"],
            returncode=0,
            stdout="Inno Setup 6 Command-Line Compiler\n",
            stderr="",
        )
        with patch("scripts.build_release.subprocess.run", return_value=completed):
            with self.assertRaisesRegex(RuntimeError, "Inno Setup 7"):
                validate_inno_setup_7(Path("ISCC.exe"))

    def test_iscc_preflight_failure_precedes_output_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "release"
            with patch("scripts.build_release.sys.platform", "win32"), patch(
                "scripts.build_release.platform.machine", return_value="AMD64"
            ), patch("scripts.build_release.importlib.metadata.version", return_value="6.22.3"), patch(
                "scripts.build_release.find_iscc", return_value=Path("ISCC.exe")
            ), patch(
                "scripts.build_release.validate_inno_setup_7",
                side_effect=RuntimeError("Build instalatora wymaga Inno Setup 7"),
            ):
                with self.assertRaisesRegex(RuntimeError, "Inno Setup 7"):
                    build_release(
                        ReleaseOptions(
                            version="1.0.0-beta.5",
                            channel="beta",
                            output_dir=output_dir,
                            build_exe=True,
                            build_installer=True,
                            iscc_path=Path("ISCC.exe"),
                        ),
                        app_root=Path(tmp) / "missing-source",
                    )

            self.assertFalse(output_dir.exists())

    def test_compiled_sbom_records_runtime_and_toolchain_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sbom_path = Path(tmp) / "sbom.cdx.json"
            sbom_path.write_text(
                '{"bomFormat":"CycloneDX","specVersion":"1.5","version":1,'
                '"metadata":{"component":{"type":"application","name":"Przerywnik"}},'
                '"components":[]}\n',
                encoding="utf-8",
            )
            preflight = BuildPreflight(
                runtime={
                    "python_implementation": "CPython",
                    "python_version": "3.14.8",
                    "openssl_version": "OpenSSL 3.5.9 29 Sep 2026",
                    "python_bits": 64,
                    "platform": "win32",
                    "machine": "AMD64",
                },
                pyinstaller_version="6.22.3",
                installer_compiler=Path("ISCC.exe"),
                inno_setup_version="Inno Setup 7",
            )

            record_build_environment(sbom_path, preflight)
            properties = json.loads(sbom_path.read_text(encoding="utf-8"))["metadata"]["properties"]

        recorded = {item["name"]: item["value"] for item in properties}
        self.assertEqual(recorded["build:python:version"], "3.14.8")
        self.assertEqual(recorded["build:openssl:version"], "OpenSSL 3.5.9 29 Sep 2026")
        self.assertEqual(recorded["build:python:bits"], "64")
        self.assertEqual(recorded["build:pyinstaller:version"], "6.22.3")
        self.assertEqual(recorded["build:inno-setup:version"], "Inno Setup 7")

    def test_build_host_failure_precedes_output_creation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp) / "release"
            options = ReleaseOptions(
                version="1.0.0-beta.5",
                channel="beta",
                output_dir=output_dir,
                build_exe=True,
            )
            with patch("scripts.build_release.sys.platform", "linux"):
                with self.assertRaisesRegex(RuntimeError, "Windows x64"):
                    build_release(options, app_root=Path(tmp) / "missing-source")

            self.assertFalse(output_dir.exists())


if __name__ == "__main__":
    unittest.main()
