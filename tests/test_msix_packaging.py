from __future__ import annotations

import sys
from pathlib import Path
import tempfile
import unittest


APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from scripts.package_msix import (  # noqa: E402
    DESKTOP_NS,
    MANIFEST_NS,
    RESCAP_NS,
    LOGO_DIMENSIONS,
    VISUAL_ASSETS,
    PackagingError,
    _png_dimensions,
    _write_logo_assets,
    create_manifest,
    parse_version,
    validate_identity_name,
)


class MsixManifestTests(unittest.TestCase):
    def test_manifest_uses_supplied_store_identity_and_full_trust_x64(self) -> None:
        tree = create_manifest(
            identity_name="Partner.Identity",
            publisher="CN=Eplecy sp. z o.o.",
            publisher_display_name="eplecy.pl",
            version="1.2.3.0",
        )
        root = tree.getroot()
        identity = root.find(f"{{{MANIFEST_NS}}}Identity")
        app = root.find(f".//{{{MANIFEST_NS}}}Application")
        capability = root.find(f".//{{{RESCAP_NS}}}Capability")
        self.assertIsNotNone(identity)
        self.assertEqual(identity.attrib["Name"], "Partner.Identity")
        self.assertEqual(identity.attrib["Publisher"], "CN=Eplecy sp. z o.o.")
        self.assertEqual(identity.attrib["Version"], "1.2.3.0")
        self.assertEqual(identity.attrib["ProcessorArchitecture"], "x64")
        self.assertEqual(app.attrib["EntryPoint"], "Windows.FullTrustApplication")
        self.assertEqual(capability.attrib["Name"], "runFullTrust")
        startup = app.find(f".//{{{DESKTOP_NS}}}StartupTask")
        self.assertEqual(startup.attrib["Enabled"], "false")
        self.assertEqual(startup.attrib["TaskId"], "PrzerywnikStartup")

    def test_version_requires_four_bounded_numeric_parts(self) -> None:
        self.assertEqual(parse_version("01.2.3.0"), "1.2.3.0")
        for value in ("1.2.3", "1.2.3.4.5", "1.65536.3.0", "one.2.3.0"):
            with self.subTest(value=value), self.assertRaises(PackagingError):
                parse_version(value)

    def test_identity_name_rejects_unsafe_characters(self) -> None:
        self.assertEqual(validate_identity_name("Przerywnik.Store"), "Przerywnik.Store")
        with self.assertRaises(PackagingError):
            validate_identity_name("Bad Identity")

    def test_logos_are_resized_to_the_manifest_s100_dimensions(self) -> None:
        icon = APP_ROOT / "assets" / "Przerywnik.png"
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            (payload / "MSIXAssets").mkdir()
            _write_logo_assets(icon, payload)
            for name, relative_path in VISUAL_ASSETS.items():
                with self.subTest(asset=name):
                    self.assertEqual(
                        _png_dimensions(payload / Path(relative_path)),
                        LOGO_DIMENSIONS[name],
                    )


if __name__ == "__main__":
    unittest.main()
