from __future__ import annotations

# ruff: noqa: E402 - isolate the runtime and add the app path before imports.

import os
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import urllib.error
import urllib.request
from unittest import mock


APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests-channel-redirects")
sys.path.insert(0, str(APP_DIR))

from breakkeeper.brand_profile import BrandProfileManager
from breakkeeper.endpoints import endpoint_candidates
from breakkeeper.feed_client import FeedClient
from breakkeeper.networking import AllowedRedirectHandler, is_allowed_url, open_allowed_https
from scripts.check_public_endpoints import check_artifact, check_json_surface


class ChannelRedirectTests(unittest.TestCase):
    def test_feed_and_brand_redirects_cannot_cross_channel_either_way(self) -> None:
        cases = (
            ("https://oferta.eplecy.pl/feed.json", "oferta.eplecy.pl", "https://eplecy.pl/feed.json"),
            ("https://eplecy.pl/feed.json", "eplecy.pl", "https://oferta.eplecy.pl/feed.json"),
        )
        for initial_url, exact_host, redirect_url in cases:
            with self.subTest(initial_url=initial_url):
                handler = AllowedRedirectHandler(["eplecy.pl"], exact_host=exact_host)
                request = urllib.request.Request(initial_url)
                with self.assertRaises(urllib.error.HTTPError) as raised:
                    handler.redirect_request(request, None, 302, "Found", {}, redirect_url)
                raised.exception.close()

    def test_same_host_redirect_is_allowed(self) -> None:
        handler = AllowedRedirectHandler(["oferta.eplecy.pl"], exact_host="oferta.eplecy.pl")
        request = urllib.request.Request("https://oferta.eplecy.pl/feed.json")
        redirected = handler.redirect_request(
            request, None, 302, "Found", {}, "https://oferta.eplecy.pl/current.json"
        )
        self.assertEqual(redirected.full_url, "https://oferta.eplecy.pl/current.json")

    def test_production_redirect_accepts_host_case_and_trailing_dot(self) -> None:
        handler = AllowedRedirectHandler(["eplecy.pl"], exact_host="eplecy.pl")
        request = urllib.request.Request("https://eplecy.pl/feed.json")
        for target in (
            "https://EPLECY.PL/current.json",
            "https://eplecy.pl./current.json",
        ):
            with self.subTest(target=target):
                redirected = handler.redirect_request(
                    request, None, 302, "Found", {}, target
                )
                self.assertEqual(redirected.full_url, target)

    def test_feed_and_brand_fetches_bind_requests_to_the_initial_host(self) -> None:
        feed_url = "https://oferta.eplecy.pl/przerywnik/feed.json"
        brand_url = "https://eplecy.pl/przerywnik/brand.json"
        with (
            mock.patch("breakkeeper.feed_client.open_allowed_https", side_effect=OSError) as feed_open,
            mock.patch("breakkeeper.brand_profile.open_allowed_https", side_effect=OSError) as brand_open,
        ):
            FeedClient(["oferta.eplecy.pl"]).fetch(feed_url)
            BrandProfileManager(APP_DIR / ".runtime" / "brand-test.yaml").fetch_remote(
                brand_url, ["eplecy.pl"], persist=False
            )
        self.assertEqual(feed_open.call_args.kwargs["exact_host"], "oferta.eplecy.pl")
        self.assertEqual(brand_open.call_args.kwargs["exact_host"], "eplecy.pl")

    def test_final_url_must_stay_on_exact_host_when_requested(self) -> None:
        cases = (
            ("https://oferta.eplecy.pl/feed.json", "oferta.eplecy.pl", "https://eplecy.pl/feed.json"),
            ("https://eplecy.pl/feed.json", "eplecy.pl", "https://oferta.eplecy.pl/feed.json"),
        )
        for initial_url, exact_host, final_url in cases:
            with self.subTest(initial_url=initial_url):
                response = mock.MagicMock()
                response.geturl.return_value = final_url
                opener = mock.Mock()
                opener.open.return_value = response
                with (
                    mock.patch("breakkeeper.networking.system_ssl_context", return_value=object()),
                    mock.patch("breakkeeper.networking.urllib.request.build_opener", return_value=opener),
                    self.assertRaisesRegex(ValueError, "spoza dozwolonej domeny HTTPS"),
                ):
                    open_allowed_https(
                        initial_url,
                        [exact_host],
                        timeout=1,
                        user_agent="test",
                        exact_host=exact_host,
                    )
                response.close.assert_called_once_with()

    def test_public_checker_rejects_cross_channel_final_url(self) -> None:
        cases = (("eplecy.pl", "oferta.eplecy.pl"), ("oferta.eplecy.pl", "eplecy.pl"))
        for requested_domain, redirected_domain in cases:
            for surface in ("feed", "brand", "update"):
                with self.subTest(requested_domain=requested_domain, surface=surface):
                    response = mock.MagicMock()
                    response.status = 200
                    response.headers = {"Content-Type": "application/json"}
                    response.geturl.return_value = f"https://{redirected_domain}/przerywnik/{surface}.json"
                    response.read.return_value = b"{}"
                    response.__enter__.return_value = response
                    with mock.patch(
                        "scripts.check_public_endpoints.open_allowed_https",
                        return_value=response,
                    ) as open_https:
                        result, payload = check_json_surface(
                            requested_domain, surface, require_installer=True
                        )
                    self.assertFalse(result.ok)
                    self.assertIn("żądaną domenę kanału", result.detail)
                    self.assertEqual(result.final_url, response.geturl.return_value)
                    self.assertIsNone(payload)
                    self.assertEqual(
                        open_https.call_args.kwargs["exact_host"], requested_domain
                    )

    def test_artifact_cannot_redirect_away_from_manifest_host(self) -> None:
        download_url = "https://eplecy.pl/releases/Przerywnik-Setup-1.2.3.exe"
        response = mock.MagicMock()
        response.status = 200
        response.headers = {"Content-Type": "application/octet-stream"}
        response.geturl.return_value = "https://oferta.eplecy.pl/releases/Przerywnik-Setup-1.2.3.exe"
        response.__enter__.return_value = response
        with mock.patch(
            "scripts.check_public_endpoints.open_allowed_https", return_value=response
        ) as open_https:
            result = check_artifact(
                "eplecy.pl",
                SimpleNamespace(download_url=download_url, sha256="0" * 64),
            )
        self.assertFalse(result.ok)
        self.assertIn("host manifestu", result.detail)
        self.assertEqual(result.final_url, response.geturl.return_value)
        self.assertEqual(open_https.call_args.kwargs["exact_host"], "eplecy.pl")

    def test_artifact_hash_check_remains_enforced(self) -> None:
        download_url = "https://eplecy.pl/releases/Przerywnik-Setup-1.2.3.exe"
        content = b"installer bytes"
        correct_hash = hashlib.sha256(content).hexdigest()
        info = SimpleNamespace(download_url=download_url, sha256=correct_hash)
        for expected_ok, expected_hash in ((True, correct_hash), (False, "0" * 64)):
            with self.subTest(expected_ok=expected_ok):
                response = mock.MagicMock()
                response.status = 200
                response.headers = {"Content-Type": "application/octet-stream"}
                response.geturl.return_value = download_url
                response.read.side_effect = [content, b""]
                response.__enter__.return_value = response
                info.sha256 = expected_hash
                with mock.patch(
                    "scripts.check_public_endpoints.open_allowed_https",
                    return_value=response,
                ) as open_https:
                    result = check_artifact("eplecy.pl", info)
                self.assertEqual(result.ok, expected_ok)
                self.assertEqual(open_https.call_args.kwargs["exact_host"], "eplecy.pl")

    def test_feed_cta_rejects_staging_even_under_the_same_parent_domain(self) -> None:
        record = FeedClient(["eplecy.pl"])._normalize_record(
            {"body": "Sprawdź materiał", "url": "https://oferta.eplecy.pl/material"},
            "campaign",
            "material",
            "normal",
        )
        self.assertIsNone(record)

    def test_beta_update_candidates_keep_stable_fallback(self) -> None:
        candidates = endpoint_candidates(
            {}, "update_manifest_url", ["eplecy.pl"], current_version="1.0.0-beta.1"
        )
        self.assertEqual(
            candidates,
            ("https://eplecy.pl/przerywnik/update.json",),
        )

    def test_host_case_and_trailing_dot_are_canonicalized(self) -> None:
        for url in (
            "https://EPLECY.PL/feed.json",
            "https://eplecy.pl./feed.json",
        ):
            with self.subTest(url=url):
                self.assertTrue(
                    is_allowed_url(url, ["eplecy.pl"], exact_host="eplecy.pl")
                )


if __name__ == "__main__":
    unittest.main()
