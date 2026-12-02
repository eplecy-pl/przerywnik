from __future__ import annotations

# ruff: noqa: E402 - isolate local app paths before importing project modules.

import os
from pathlib import Path
import sys
import unittest


APP_DIR = Path(__file__).resolve().parents[1]
os.environ.setdefault("LOCALAPPDATA", str(APP_DIR / ".runtime" / "tests-production-endpoints"))
sys.path.insert(0, str(APP_DIR))

from breakkeeper.brand_profile import BrandProfileManager
from breakkeeper.endpoints import (
    PUBLIC_ENDPOINTS,
    endpoint_candidates,
    private_endpoint_policy,
)
from breakkeeper.networking import is_allowed_url


class ProductionEndpointTests(unittest.TestCase):
    def test_public_beta_and_stable_use_production_independent_of_version(self) -> None:
        stale_config = {
            "remote_feed_url": "https://oferta.eplecy.pl/przerywnik/feed.json",
            "remote_feed_urls": [
                "https://oferta.eplecy.pl/przerywnik/feed.json",
                "https://eplecy.pl/przerywnik/feed.json",
            ],
        }
        expected = PUBLIC_ENDPOINTS["remote_feed_url"]
        for version in ("1.0.0-beta.9", "1.0.0"):
            with self.subTest(version=version):
                self.assertEqual(
                    endpoint_candidates(
                        stale_config, "remote_feed_url", ["eplecy.pl"], version
                    ),
                    expected,
                )

    def test_public_candidates_cannot_be_widened_by_old_domains_or_urls(self) -> None:
        stale_config = {
            "update_manifest_url": "https://untrusted.invalid/update.json",
            "update_manifest_urls": [
                "https://sub.eplecy.pl/przerywnik/update.json",
                "https://untrusted.invalid/update.json",
            ],
        }
        self.assertEqual(
            endpoint_candidates(
                stale_config,
                "update_manifest_url",
                ["eplecy.pl", "untrusted.invalid", "oferta.eplecy.pl"],
            ),
            PUBLIC_ENDPOINTS["update_manifest_url"],
        )

    def test_explicit_private_policy_can_use_external_test_endpoint(self) -> None:
        policy = private_endpoint_policy(
            {"remote_feed_url": ["https://qa.example.test/feed.json"]},
            ["qa.example.test"],
        )
        self.assertEqual(
            endpoint_candidates(
                {}, "remote_feed_url", ["qa.example.test"], policy=policy
            ),
            ("https://qa.example.test/feed.json",),
        )
        with self.assertRaises(ValueError):
            private_endpoint_policy(
                {"remote_feed_url": ["http://qa.example.test/feed.json"]},
                ["qa.example.test"],
            )

    def test_legacy_brand_cache_host_is_filtered_while_safe_preferences_survive(self) -> None:
        cache = APP_DIR / ".runtime" / "tests-production-endpoints" / "legacy-brand.yaml"
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            "homepage_url: https://oferta.eplecy.pl/old\n"
            "colors:\n  primary: '#112233'\n",
            encoding="utf-8",
        )
        manager = BrandProfileManager(user_file=cache)
        profile = manager.load(include_remote=True)
        self.assertEqual(profile.homepage_url, "https://eplecy.pl")
        self.assertEqual(profile.color("primary"), "#112233")
        self.assertNotIn("oferta.eplecy.pl", cache.read_text(encoding="utf-8"))

    def test_brand_cache_filter_drops_only_disallowed_url_fields(self) -> None:
        from breakkeeper.brand_profile import sanitize_remote_brand_payload

        cleaned = sanitize_remote_brand_payload(
            {
                "homepage_url": "https://oferta.eplecy.pl/old",
                "project_url": "https://eplecy.pl/przerywnik",
                "colors": {"primary": "#123456"},
                "brand_name": "untrusted identity",
            },
            ["eplecy.pl"],
            allowed_hosts=("eplecy.pl", "www.eplecy.pl"),
        )
        self.assertEqual(cleaned, {"project_url": "https://eplecy.pl/przerywnik", "colors": {"primary": "#123456"}})

    def test_production_host_matching_is_case_and_trailing_dot_insensitive(self) -> None:
        for candidate in ("https://EPLECY.PL/data", "https://eplecy.pl./data"):
            with self.subTest(candidate=candidate):
                self.assertTrue(
                    is_allowed_url(
                        candidate,
                        ["eplecy.pl"],
                        exact_host="eplecy.pl",
                    )
                )


if __name__ == "__main__":
    unittest.main()
