from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import build_release

APP_DIR = Path(__file__).resolve().parents[1]
TEST_RUNTIME_ROOT = APP_DIR / ".runtime" / "tests" / "release-profile-boundary"


class ReleaseProfileBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        TEST_RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)

    def fixture(self, base):
        root = base / "app"
        root.mkdir()
        for name in build_release.ROOT_FILES:
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text("app_name: Przerywnik\n", encoding="utf-8")
        for name in build_release.ROOT_DIRS:
            (root / name).mkdir()
        profiles = root / "release_profiles"
        profiles.mkdir()
        profile = profiles / "pl-przerywnik.yaml"
        profile.write_text("app_name: Przerywnik\n", encoding="utf-8")
        outside = base / "outside-profile.yaml"
        outside.write_text("private_fixture_value: SECRET-SENTINEL\n", encoding="utf-8")
        return root, profile, outside

    def assert_rejected_without_output_or_profile_read(self, root, output, name, message):
        options = build_release.ReleaseOptions(
            version="1.0.0-beta.99", channel="beta", output_dir=output, profile=name,
        )
        with mock.patch.object(build_release, "write_release_profile") as writer:
            with self.assertRaisesRegex(ValueError, message):
                build_release.build_release(options, app_root=root)
        writer.assert_not_called()
        self.assertFalse(output.exists())

    def test_profile_option_is_a_name_and_rejects_paths_before_output_creation(self):
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_ROOT) as tmp:
            root, _profile, outside = self.fixture(Path(tmp))
            for index, name in enumerate((
                "../../outside-profile", "..\\..\\outside-profile",
                "../pl-przerywnik", "/outside-profile", str(outside.with_suffix("")),
                "C:outside-profile", "pl-przerywnik/extra", "pl-przerywnik\\extra",
                "", ".", "..", " pl-przerywnik", "pl-przerywnik.yaml",
            )):
                with self.subTest(profile=name):
                    self.assert_rejected_without_output_or_profile_read(
                        root, Path(tmp) / f"output-{index}", name, "nazwą profilu",
                    )

    def test_profile_resolved_outside_app_is_rejected_before_read_or_output_creation(self):
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_ROOT) as tmp:
            root, profile, outside = self.fixture(Path(tmp))
            real_resolve = Path.resolve

            def resolve(path, strict=False):
                if path == profile:
                    return real_resolve(outside, strict=strict)
                return real_resolve(path, strict=strict)

            with mock.patch.object(Path, "resolve", resolve):
                self.assert_rejected_without_output_or_profile_read(
                    root, Path(tmp) / "output", "pl-przerywnik", "poza katalogiem aplikacji",
                )

    def test_real_external_profile_symlink_is_rejected_if_supported(self):
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_ROOT) as tmp:
            root, _profile, outside = self.fixture(Path(tmp))
            link = root / "release_profiles" / "linked.yaml"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"System nie pozwala utworzyć testowego symlinku: {exc}")
            self.assert_rejected_without_output_or_profile_read(
                root, Path(tmp) / "output", "linked", "poza katalogiem aplikacji",
            )
