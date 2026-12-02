from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
TEST_RUNTIME_ROOT = APP_DIR / ".runtime" / "tests"
os.environ["LOCALAPPDATA"] = str(TEST_RUNTIME_ROOT)

from scripts import build_release, check_public_endpoints  # noqa: E402


class _Response:
    status = 200

    def __init__(self, url: str) -> None:
        self.url = url
        self.headers = {"Content-Type": "text/html; charset=utf-8"}

    def geturl(self) -> str:
        return self.url


class _AliasResponse:
    def __init__(self, status: int, headers: dict[str, str]) -> None:
        self.status = status
        self.headers = headers
        self.closed = False

    def close(self) -> None:
        self.closed = True


class ReleaseContractHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        TEST_RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)

    def _landing_result(self, hrefs: list[str]):
        anchors = "".join(f'<a href="{href}">Pobierz</a>' for href in hrefs)
        body = (
            '<html><head><title>Przerywnik</title>'
            '<link rel="canonical" href="https://eplecy.pl/przerywnik/">'
            '<meta name="robots" content="index,follow"></head>'
            f'<body>{anchors}</body></html>'
        ).encode("utf-8")
        response = _Response("https://eplecy.pl/przerywnik/")
        with mock.patch.object(check_public_endpoints, "_read_surface", return_value=(body, response, 1)):
            return check_public_endpoints.check_landing(
                "eplecy.pl",
                expected_download_url=(
                    "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
                    "Przerywnik-Setup-1.0.0-beta.5.exe"
                ),
            )

    def test_landing_installer_cta_must_match_the_valid_manifest_url(self) -> None:
        expected = (
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
            "Przerywnik-Setup-1.0.0-beta.5.exe"
        )
        valid = self._landing_result([expected])
        self.assertTrue(valid.ok, valid.detail)

        for href in (
            "https://evil.example/Przerywnik-Setup-1.0.0-beta.5.exe",
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-1.0.0-beta.4.exe",
        ):
            with self.subTest(href=href):
                result = self._landing_result([href])
                self.assertFalse(result.ok)
                self.assertIn("manifest", result.detail.casefold())

    def test_landing_rejects_mixed_installer_links_in_either_order(self) -> None:
        expected = (
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
            "Przerywnik-Setup-1.0.0-beta.5.exe"
        )
        invalid = (
            "https://evil.example/Przerywnik-Setup-1.0.0-beta.5.exe",
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-1.0.0-beta.4.exe",
        )
        for bad_url in invalid:
            for hrefs in ([expected, bad_url], [bad_url, expected]):
                with self.subTest(bad_url=bad_url, hrefs=hrefs):
                    result = self._landing_result(list(hrefs))
                    self.assertFalse(result.ok)
                    self.assertIn("manifest", result.detail.casefold())

    def test_landing_accepts_alias_only_after_exact_uncached_manifest_redirect(self) -> None:
        expected = (
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
            "Przerywnik-Setup-1.0.0-beta.5.exe"
        )
        response = _AliasResponse(302, {"Location": expected, "Cache-Control": "private, no-store"})
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(
            check_public_endpoints.urllib.request, "build_opener", return_value=opener
        ) as build_opener:
            result = self._landing_result(["/przerywnik/pobierz/"])
        self.assertTrue(result.ok, result.detail)
        self.assertTrue(response.closed)
        opener.open.assert_called_once()
        redirect_handler = build_opener.call_args.args[1]
        self.assertIsInstance(redirect_handler, check_public_endpoints._NoRedirectHandler)

    def test_download_alias_rejects_unapproved_manifest_host_before_request(self) -> None:
        with mock.patch.object(check_public_endpoints.urllib.request, "build_opener") as build_opener:
            result = check_public_endpoints._check_download_alias(
                "eplecy.pl", "https://evil.example/Przerywnik-Setup-1.0.0.exe"
            )
        self.assertFalse(result[0])
        build_opener.assert_not_called()

    def test_landing_alias_rejects_wrong_status_location_domain_or_cache_policy(self) -> None:
        expected = (
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
            "Przerywnik-Setup-1.0.0-beta.5.exe"
        )
        invalid_responses = (
            _AliasResponse(301, {"Location": expected, "Cache-Control": "no-store"}),
            _AliasResponse(302, {"Location": "https://evil.example/setup.exe", "Cache-Control": "no-store"}),
            _AliasResponse(302, {"Location": expected}),
        )
        for response in invalid_responses:
            with self.subTest(status=response.status, headers=response.headers):
                opener = mock.Mock()
                opener.open.return_value = response
                with mock.patch.object(check_public_endpoints.urllib.request, "build_opener", return_value=opener):
                    result = self._landing_result(["/przerywnik/pobierz/"])
                self.assertFalse(result.ok)
                self.assertTrue(response.closed)

    def test_landing_alias_rejects_query_or_external_host_and_keeps_direct_links(self) -> None:
        expected = (
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
            "Przerywnik-Setup-1.0.0-beta.5.exe"
        )
        for alias in ("/przerywnik/pobierz/?next=https://evil.example", "https://evil.example/przerywnik/pobierz/"):
            with self.subTest(alias=alias):
                result = self._landing_result([alias])
                self.assertFalse(result.ok)
        # Existing direct canonical installer links remain valid without an alias request.
        result = self._landing_result([expected])
        self.assertTrue(result.ok, result.detail)

    def test_landing_setup_alias_allows_distinct_portable_alias_but_portable_alone_is_not_setup(self) -> None:
        expected = (
            "https://eplecy.pl/wp-content/uploads/przerywnik-releases/"
            "Przerywnik-Setup-1.0.0-beta.5.exe"
        )
        response = _AliasResponse(302, {"Location": expected, "Cache-Control": "no-store"})
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(check_public_endpoints.urllib.request, "build_opener", return_value=opener):
            result = self._landing_result([
                "/przerywnik/pobierz/",
                "/przerywnik/pobierz/?pakiet=portable",
            ])
        self.assertTrue(result.ok, result.detail)
        opener.open.assert_called_once()

        with mock.patch.object(check_public_endpoints.urllib.request, "build_opener") as build_opener:
            portable_only = self._landing_result([
                "/przerywnik/pobierz/?pakiet=portable",
            ])
        self.assertFalse(portable_only.ok)
        build_opener.assert_not_called()

    def test_source_zip_accepts_internal_files_and_rejects_external_symlinks(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_ROOT) as tmp:
            root = Path(tmp) / "app"
            outside = Path(tmp) / "outside.txt"
            root.mkdir()
            source = root / "module.py"
            source.write_text("safe\n", encoding="utf-8")
            outside.write_text("private\n", encoding="utf-8")

            build_release.validate_source_entries([(source, Path("breakkeeper/module.py"))], root)
            # Explicit dependency licenses and generated artifacts can be outside app_root.
            build_release.validate_source_entries([(outside, Path("third_party_licenses/example.txt"))], root)

            link = root / "linked.py"
            try:
                link.symlink_to(outside)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"System nie pozwala utworzyć testowego symlinku: {exc}")

            with self.assertRaisesRegex(ValueError, "poza katalogiem aplikacji"):
                build_release.validate_source_entries([(link, Path("breakkeeper/linked.py"))], root)

    def test_source_zip_rejects_a_resolved_target_outside_app_root(self) -> None:
        with tempfile.TemporaryDirectory(dir=TEST_RUNTIME_ROOT) as tmp:
            root = Path(tmp) / "app"
            root.mkdir()
            source = root / "linked.py"
            outside = Path(tmp) / "outside.py"
            source.write_text("link placeholder\n", encoding="utf-8")
            outside.write_text("outside\n", encoding="utf-8")
            original_resolve = Path.resolve

            def resolve(path: Path, strict: bool = False) -> Path:
                if path == source:
                    return outside
                return original_resolve(path, strict=strict)

            with mock.patch.object(Path, "resolve", resolve):
                with self.assertRaisesRegex(ValueError, "poza katalogiem aplikacji"):
                    build_release.validate_source_entries([(source, Path("breakkeeper/linked.py"))], root)


if __name__ == "__main__":
    unittest.main()
