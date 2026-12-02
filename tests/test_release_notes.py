import json
import unittest
from pathlib import Path

from scripts.build_release import (
    DEFAULT_RELEASE_NOTES, ReleaseArtifact, ReleaseOptions, build_manifest, validate_release_notes,
)


class ReleaseNotesTests(unittest.TestCase):
    def test_base_and_changes_survive_manifest_json(self):
        for notes in (DEFAULT_RELEASE_NOTES, DEFAULT_RELEASE_NOTES + "\n\n- Pierwsza zmiana.\n- Druga zmiana."):
            with self.subTest(notes=notes):
                options = ReleaseOptions(version="2.0.0", output_dir=Path("unused"), release_notes=notes)
                artifact = ReleaseArtifact("installer", Path("Setup.exe"), "a" * 64, 10)
                manifest = build_manifest(options, artifact)
                self.assertEqual(json.loads(json.dumps(manifest, ensure_ascii=False))["release_notes"], notes)

    def test_windows_line_endings_are_normalized_in_manifest(self):
        notes = DEFAULT_RELEASE_NOTES + "\r\n\r\n- Pierwsza zmiana.\r\n- Druga zmiana."
        options = ReleaseOptions(version="2.0.0", output_dir=Path("unused"), release_notes=notes)
        artifact = ReleaseArtifact("installer", Path("Setup.exe"), "a" * 64, 10)
        self.assertEqual(build_manifest(options, artifact)["release_notes"], notes.replace("\r\n", "\n"))

    def test_invalid_notes_are_rejected(self):
        base = DEFAULT_RELEASE_NOTES
        invalid = ("", "Inny tekst", base + "\n- Zmiana", base + "\n\n", base + "\n\n- ",
                   base + "\n\n- Zmiana\n\n- Inna", base + "\n\nZmiana",
                   base + "\n\n- Zmiana\n", base + "\n\n- " + "x" * 1200, None)
        for notes in invalid:
            with self.subTest(notes=notes), self.assertRaises(ValueError):
                validate_release_notes(notes)


if __name__ == "__main__":
    unittest.main()
