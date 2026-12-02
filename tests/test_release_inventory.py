from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from breakkeeper.release_inventory import (
    inventory_payload,
    recovery_payload,
    validate_inventory,
    validate_inventory_path,
    verify_installed_inventory,
    write_inno_include,
    write_inventory,
)
from scripts.build_release import (
    APP_ROOT,
    BuildPreflight,
    ReleaseArtifact,
    ReleaseOptions,
    build_manifest,
    build_release,
    normalized_approved_publishers,
    parse_args,
    run_pyinstaller,
)


class ReleaseInventoryTests(unittest.TestCase):
    @staticmethod
    def installed_fixture(root: Path) -> tuple[dict, str]:
        files = {
            "Przerywnik.exe": b"fixture image, not a signed PE",
            "docs/INSTRUKCJA-UZYTKOWNIKA.md": "Instrukcja użytkownika".encode(),
            "docs/ZMIANY-UZYTKOWNIKA.md": b"Changes",
            "assets/theme.json": b'{"color":"blue"}',
        }
        for name, data in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        payload = write_inventory(
            root / "inventory.json", [(root / name, name) for name in files], "1.2.3"
        )
        return payload, hashlib.sha256(files["Przerywnik.exe"]).hexdigest()

    def test_installed_inventory_verifies_complete_real_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload, digest = self.installed_fixture(root)
            self.assertEqual(verify_installed_inventory(root, "1.2.3", digest), payload)

    def test_installed_inventory_rejects_missing_declared_public_documents(self) -> None:
        for name in ("INSTRUKCJA-UZYTKOWNIKA.md", "ZMIANY-UZYTKOWNIKA.md"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _, digest = self.installed_fixture(root)
                (root / "docs" / name).unlink()
                with self.assertRaises(FileNotFoundError):
                    verify_installed_inventory(root, "1.2.3", digest)

    def test_installed_inventory_rejects_same_size_hash_drift_and_truncation(self) -> None:
        for data, message in ((b'{"color":"pink"}', "Niezgodny"), (b"short", "Niepełny")):
            with self.subTest(data=data), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                _, digest = self.installed_fixture(root)
                (root / "assets/theme.json").write_bytes(data)
                with self.assertRaisesRegex(ValueError, message):
                    verify_installed_inventory(root, "1.2.3", digest)

    def test_installed_inventory_rejects_wrong_version_and_image_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, digest = self.installed_fixture(root)
            with self.assertRaisesRegex(ValueError, "inną wersję"):
                verify_installed_inventory(root, "1.2.4", digest)
            with self.assertRaisesRegex(ValueError, "zweryfikowanemu programowi"):
                verify_installed_inventory(root, "1.2.3", "0" * 64)
            image = root / "Przerywnik.exe"
            image.write_bytes(b"x" * image.stat().st_size)
            with self.assertRaisesRegex(ValueError, "Niezgodny.*Przerywnik.exe"):
                verify_installed_inventory(root, "1.2.3", digest)

    def test_installed_inventory_rejects_oversized_json_and_declared_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload, digest = self.installed_fixture(root)
            payload["files"][0]["size_bytes"] = 500 * 1024 * 1024 + 1
            (root / "inventory.json").write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Pakiet przekracza"):
                verify_installed_inventory(root, "1.2.3", digest)
            (root / "inventory.json").write_bytes(b" " * (2 * 1024 * 1024 + 1))
            with self.assertRaisesRegex(ValueError, "Inventory przekracza"):
                verify_installed_inventory(root, "1.2.3", digest)

    def test_installed_inventory_rejects_reparse_file_and_parent(self) -> None:
        # Inject the native reparse detection result; no symlink privileges required.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, digest = self.installed_fixture(root)
            for relative in ("inventory.json", "Przerywnik.exe", "docs", "."):
                with self.subTest(relative=relative), patch(
                    "breakkeeper.release_inventory._is_reparse",
                    side_effect=lambda path: path == root / relative,
                ):
                    with self.assertRaisesRegex(ValueError, "reparse point"):
                        verify_installed_inventory(root, "1.2.3", digest)

    def test_inventory_is_sorted_hashes_files_and_excludes_itself(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            zed = root / "z.txt"
            alpha = root / "a.txt"
            zed.write_bytes(b"z")
            alpha.write_bytes(b"alpha")
            payload = inventory_payload(
                [(zed, Path("content/z.txt")), (alpha, Path("content/a.txt"))], "1.2.3"
            )
            manifest = write_inventory(root / "inventory.json", [(zed, Path("content/z.txt")), (alpha, Path("content/a.txt"))], "1.2.3")
            entries = payload["files"]

        self.assertEqual(manifest, payload)
        self.assertEqual([entry["path"] for entry in entries], ["content/a.txt", "content/z.txt"])
        self.assertEqual(entries[0]["size_bytes"], 5)
        self.assertEqual(entries[0]["sha256"], hashlib.sha256(b"alpha").hexdigest())
        self.assertNotIn("inventory.json", {entry["path"] for entry in entries})

    def test_inventory_rejects_traversal_duplicates_internal_docs_and_reparse_sources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            source.write_text("fixture", encoding="utf-8")
            for name in ("../escape", "/absolute", "C:/drive", "content/CON.txt", "content/file."):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    validate_inventory_path(name)
            with self.assertRaisesRegex(ValueError, "Powtórzona"):
                inventory_payload([(source, "content/a.txt"), (source, "content/A.txt")], "1.0.0")
            with self.assertRaisesRegex(ValueError, "allowlist"):
                inventory_payload([(source, "docs/DEVELOPER.md")], "1.0.0")
            link = root / "link"
            try:
                link.symlink_to(source)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks are unavailable for this Windows account.")
            with self.assertRaisesRegex(ValueError, "reparse point"):
                inventory_payload([(link, "content/a.txt")], "1.0.0")

    def test_inventory_schema_validation_is_strict(self) -> None:
        good = {
            "schema": 1,
            "version": "1.0.0",
            "files": [{"path": "content/a.json", "size_bytes": 0, "sha256": "a" * 64}],
        }
        self.assertEqual(validate_inventory(good), good)
        for broken in (
            {**good, "schema": True},
            {**good, "unexpected": 1},
            {**good, "files": [{**good["files"][0], "size_bytes": True}]},
            {**good, "files": [{**good["files"][0], "sha256": "xyz"}]},
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                validate_inventory(broken)

    def test_inno_include_uses_only_inventory_files_and_flags_signed_exe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "Przerywnik.exe"
            notice = root / "THIRD_PARTY_NOTICES.md"
            document = root / "docs" / "INSTRUKCJA-UZYTKOWNIKA.md"
            document.parent.mkdir()
            document.write_text("instruction", encoding="utf-8")
            exe.write_bytes(b"exe")
            notice.write_text("notice", encoding="utf-8")
            payload = inventory_payload([(exe, "Przerywnik.exe"), (notice, "THIRD_PARTY_NOTICES.md"),
                                         (document, "docs/INSTRUKCJA-UZYTKOWNIKA.md")], "1.0.0")
            (root / "inventory.json").write_text(json.dumps(payload), encoding="utf-8")
            include = write_inno_include(root / "bundle-files.iss", payload, root)
            text = include.read_text(encoding="utf-8")

        self.assertIn('DestDir: "{app}"; Flags: ignoreversion signcheck', text)
        self.assertIn('DestDir: "{app}"; Flags: ignoreversion', text)
        self.assertIn('DestDir: "{app}\\docs"; Flags: ignoreversion', text)
        self.assertIn("inventory.json", text)
        self.assertNotIn("bundle-files.iss", text)

    def test_recovery_descriptor_contains_installer_identity_without_zip_hash(self) -> None:
        payload = recovery_payload(
            version="1.0.0",
            release_pack_id="przerywnik-stable-windows-x64-1.0.0",
            download_url="https://eplecy.pl/releases/Przerywnik-Setup-1.0.0.exe",
            size_bytes=123,
            sha256="b" * 64,
            platform="windows-x64",
            channel="stable",
        )
        self.assertEqual(payload["inventory_schema"], 1)
        self.assertEqual(payload["download_url"], "https://eplecy.pl/releases/Przerywnik-Setup-1.0.0.exe")
        self.assertNotIn("zip_sha256", payload)
        with self.assertRaises(ValueError):
            recovery_payload(
                version="1.0.0", release_pack_id="x", download_url="https://example.com", size_bytes=0,
                sha256="b" * 64, platform="windows-x64", channel="stable",
            )

    def test_signed_release_policy_requires_real_publisher_and_manifest_has_size(self) -> None:
        self.assertEqual(normalized_approved_publishers((" Real Publisher ",)), ("Real Publisher",))
        with self.assertRaises(ValueError):
            normalized_approved_publishers(("",))
        with self.assertRaises(ValueError):
            normalized_approved_publishers(("Issuer", "issuer"))
        args = parse_args(["--approved-publisher", "Issuer One", "--approved-publisher", "Issuer Two"])
        self.assertEqual(args.approved_publisher, ["Issuer One", "Issuer Two"])
        manifest = build_manifest(
            ReleaseOptions(version="1.0.0", output_dir=Path("dist")),
            ReleaseArtifact("installer", Path("setup.exe"), "c" * 64, 456),
        )
        self.assertEqual(manifest["size_bytes"], 456)

    def test_source_update_and_portable_share_identical_inventory_without_internal_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = build_release(
                ReleaseOptions(version="91.2.3-beta.1", channel="beta", output_dir=Path(tmp)),
                app_root=APP_ROOT,
            )
            with zipfile.ZipFile(result.update_zip.path) as update_archive:
                update_names = set(update_archive.namelist())
                update_inventory = update_archive.read("inventory.json")
            with zipfile.ZipFile(result.portable_zip.path) as portable_archive:
                portable_names = set(portable_archive.namelist())
                portable_inventory = portable_archive.read("Przerywnik/inventory.json")

        self.assertEqual(update_inventory, portable_inventory)
        payload = json.loads(update_inventory)
        self.assertEqual(payload["schema"], 1)
        self.assertNotIn("README.md", update_names)
        self.assertNotIn("CHANGELOG.md", update_names)
        self.assertIn("docs/INSTRUKCJA-UZYTKOWNIKA.md", update_names)
        self.assertIn("docs/ZMIANY-UZYTKOWNIKA.md", update_names)
        self.assertIn("Przerywnik/portable.flag", portable_names)
        self.assertNotIn("Przerywnik/recovery.json", portable_names)

    def test_installer_uses_identical_source_path_for_maintenance_and_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            executable = root / "versioned-input.exe"
            executable.write_bytes(b"synthetic executable")
            image = ReleaseArtifact("exe", executable, hashlib.sha256(executable.read_bytes()).hexdigest(), executable.stat().st_size)
            def installer(output, app_root, version, source, project, compiler, signing, publishers, include):
                self.assertNotEqual(source, executable)
                self.assertEqual(source.name, "Przerywnik.exe")
                self.assertEqual(source.read_bytes(), executable.read_bytes())
                # Inno deduplicates source paths. A second copy from the original
                # versioned path doubles compressed one-file bytes in Setup.
                include_text = include.read_text(encoding="utf-8")
                self.assertIn(f'Source: "{source.resolve()}";', include_text)
                destination = output / f"Przerywnik-Setup-{version}.exe"
                destination.write_bytes(b"synthetic installer")
                return ReleaseArtifact("installer", destination, hashlib.sha256(destination.read_bytes()).hexdigest(), destination.stat().st_size)
            with (
                patch("scripts.build_release.preflight_build_environment", return_value=BuildPreflight(None, None, Path("ISCC.exe"), None)),
                patch("scripts.build_release.run_pyinstaller", return_value=image),
                patch("scripts.build_release.run_inno_installer", side_effect=installer) as compiler,
            ):
                build_release(ReleaseOptions(version="91.2.3-beta.2", channel="beta", output_dir=root / "release",
                                            build_exe=True, build_installer=True), app_root=APP_ROOT)
            compiler.assert_called_once()

    def test_pyinstaller_embeds_closed_release_trust_and_version_resources(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile = root / "brand_profile.yaml"
            profile.write_text("app_version: 0.0.0\n", encoding="utf-8")
            observed: dict[str, object] = {}

            def fake_pyinstaller(command: list[str], **_kwargs: object):
                observed["command"] = command
                resources: dict[str, object] = {}
                for argument in command:
                    if argument.startswith("--add-data="):
                        source, _destination = argument.removeprefix("--add-data=").rsplit(";", 1)
                        resource = Path(source)
                        if resource.name in {"release_trust.json", "build_version.json"}:
                            resources[resource.name] = json.loads(resource.read_text(encoding="utf-8"))
                observed["resources"] = resources
                dist = Path(next(arg.split("=", 1)[1] for arg in command if arg.startswith("--distpath=")))
                (dist / "Przerywnik" / "_internal").mkdir(parents=True)
                (dist / "Przerywnik" / "Przerywnik.exe").write_bytes(b"fake-exe")
                (dist / "Przerywnik" / "_internal" / "python.dll").write_bytes(b"fake runtime")
                return type("Completed", (), {"returncode": 0, "stdout": "", "stderr": ""})()

            with patch("scripts.build_release.subprocess.run", side_effect=fake_pyinstaller):
                artifact = run_pyinstaller(root / "output", APP_ROOT, "2.3.4-beta.1", profile, None, ("Real Publisher",))
            artifact_bytes = artifact.path.read_bytes()

        self.assertEqual(artifact_bytes, b"fake-exe")
        self.assertIn("--onedir", observed["command"])
        self.assertNotIn("--onefile", observed["command"])
        self.assertEqual(artifact.kind, "onedir-exe")
        self.assertEqual(artifact.path.parent.name, "Przerywnik-2.3.4-beta.1")
        self.assertEqual(
            observed["resources"],
            {
                "release_trust.json": {"schema": 1, "publishers": ["Real Publisher"]},
                "build_version.json": {"schema": 1, "version": "2.3.4-beta.1"},
            },
        )


if __name__ == "__main__":
    unittest.main()
