from __future__ import annotations

# ruff: noqa: E402 - isolate app data before app imports.
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

from breakkeeper.brand_profile import BrandProfileManager
from breakkeeper.endpoints import endpoint_candidates, PUBLIC_ENDPOINTS
from breakkeeper.networking import is_allowed_url


class InvalidUrlTests(unittest.TestCase):
    def test_malformed_urls_are_rejected_without_parser_exceptions(self):
        for url in ("https://[", "https://]", "https://eplecy.pl:invalid/", "https://eplecy.pl\uff0f.evil.test/"):
            with self.subTest(url=url):
                self.assertFalse(is_allowed_url(url, ["eplecy.pl"]))

    def test_invalid_cached_url_cannot_block_profile_loading(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "brand.yaml"
            cache.write_text("homepage_url: 'https://['\n", encoding="utf-8")
            with mock.patch("breakkeeper.brand_profile.DEFAULT_BRAND_FILE", Path(tmp) / "missing.yaml"):
                profile = BrandProfileManager(cache).load(include_remote=True)
            self.assertEqual(profile.homepage_url, "https://eplecy.pl")

    def test_invalid_configured_endpoint_is_skipped_before_channel_selection(self):
        for key in ("remote_feed_url", "brand_profile_url", "update_manifest_url"):
            with self.subTest(key=key):
                valid = PUBLIC_ENDPOINTS[key][0]
                config = {f"{key}s": ["https://[", valid], key: "https://]"}
                self.assertEqual(endpoint_candidates(config, key, ["eplecy.pl"]), (valid,))

    def test_trailing_hostname_dot_does_not_bypass_channel_isolation(self):
        key = "remote_feed_url"
        staging = "https://oferta.eplecy.pl./przerywnik/feed.json"
        config = {f"{key}s": [staging], key: ""}
        self.assertEqual(endpoint_candidates(config, key, ["eplecy.pl"], "1.0.0"), PUBLIC_ENDPOINTS[key])
        self.assertEqual(endpoint_candidates(config, key, ["eplecy.pl"], "1.0.0-beta.9"), PUBLIC_ENDPOINTS[key])


if __name__ == "__main__":
    unittest.main()
