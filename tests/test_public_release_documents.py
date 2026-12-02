from __future__ import annotations

import tempfile
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

from scripts.build_release import APP_ROOT, compiled_release_sources, write_windows_version_file


class PublicReleaseDocumentTests(unittest.TestCase):
    def test_compiled_version_is_taken_from_closed_bundled_resource(self) -> None:
        from breakkeeper import _package_version
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(sys, "_MEIPASS", tmp, create=True):
            path = Path(tmp) / "build_version.json"
            path.write_text(json.dumps({"schema": 1, "version": "1.0.0-beta.10"}))
            self.assertEqual(_package_version(), "1.0.0-beta.10")
            for value in ({"schema": True, "version": "1.0.0"}, [], {"schema": 1, "version": "wrong"},
                          {"schema": 1, "version": "1.0.0", "extra": True}):
                path.write_text(json.dumps(value))
                with self.assertRaises(ValueError):
                    _package_version()
    def test_compiled_release_contains_public_documents_and_required_notices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "Przerywnik.exe"
            sbom = root / "sbom-1.0.1-beta.1.cdx.json"
            license = root / "colorama-LICENSE.txt"
            for path in (exe, sbom, license):
                path.write_bytes(b"fixture")

            entries = compiled_release_sources(
                exe,
                sbom,
                [(license, Path("third_party_licenses/colorama/LICENSE.txt"))],
                app_root=APP_ROOT,
            )

        included = {relative.as_posix() for _, relative in entries}
        self.assertEqual(
            included,
            {
                "Przerywnik.exe",
                "LICENSE.txt",
                "TERMS.txt",
                "THIRD_PARTY_NOTICES.md",
                "docs/INSTRUKCJA-UZYTKOWNIKA.md",
                "docs/ZMIANY-UZYTKOWNIKA.md",
                "sbom.cdx.json",
                "third_party_licenses/colorama/LICENSE.txt",
            },
        )
        self.assertFalse(included & {"README.md", "CHANGELOG.md", "requirements-lock.txt", "docs/RELEASE TRUST PACK.md"})

    def test_packaged_user_copy_has_no_internal_build_or_staging_identity(self) -> None:
        docs = [
            APP_ROOT / "docs" / "INSTRUKCJA-UZYTKOWNIKA.md",
            APP_ROOT / "docs" / "ZMIANY-UZYTKOWNIKA.md",
            APP_ROOT / "TERMS.txt",
        ]
        content = "\n".join(path.read_text(encoding="utf-8") for path in docs).casefold()

        for forbidden in ("codex", "gpt-6", "oferta.eplecy.pl", "oferta.epl.pl", "zamknięte wersje testowe"):
            self.assertNotIn(forbidden, content)
        self.assertNotIn("—", content)
        self.assertNotIn("–", content)

    def test_windows_version_metadata_uses_product_and_publisher_identity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output = write_windows_version_file(Path(tmp) / "version_info.txt", "1.0.1-beta.1")
            metadata = output.read_text(encoding="utf-8")

        self.assertIn("StringStruct('CompanyName', 'eplecy.pl')", metadata)
        self.assertIn("StringStruct('ProductName', 'Przerywnik')", metadata)
        self.assertIn("StringStruct('LegalCopyright', 'Copyright eplecy.pl. Licensed under GNU GPLv3.')", metadata)
        self.assertNotIn("CodexSandboxUsers", metadata)


if __name__ == "__main__":
    unittest.main()
