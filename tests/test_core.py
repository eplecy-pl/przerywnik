from __future__ import annotations

# ruff: noqa: E402 - test sandbox env must be set before importing app modules.

import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
import yaml
from PIL import Image
from types import SimpleNamespace
from unittest import mock
from pathlib import Path


APP_DIR = Path(__file__).resolve().parents[1]
RUNTIME_DIR = APP_DIR / ".runtime" / "tests"
os.environ["LOCALAPPDATA"] = str(RUNTIME_DIR)
sys.path.insert(0, str(APP_DIR))

from breakkeeper import APP_VERSION
from breakkeeper.autorun import AutorunResult, build_launch_command, is_current_autorun_command, quote_windows_arg
from breakkeeper.accessibility import contrast_ratio, safe_break_background, validate_break_background
from breakkeeper.app_icon import create_app_icon
from breakkeeper.brand_profile import BrandProfile, BrandProfileManager, sanitize_remote_brand_payload
from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.content_loader import available_languages, load_ui_strings, read_content_json
from breakkeeper.content_policy import brand_material_due
from breakkeeper.endpoints import endpoint_candidates
from breakkeeper.feed_client import FeedClient, FeedResult, active_between, sanitize_tones
from breakkeeper.milestones import MILESTONES, next_unseen_milestone, welcome_message
from breakkeeper.image_cache import ResizedImageCache
from breakkeeper.logging_utils import redact_log_details
from breakkeeper.native_tray import Menu, MenuItem, signed_word
from breakkeeper.networking import AllowedRedirectHandler, is_allowed_url, system_ssl_context
from breakkeeper.quote_repository import QuoteRepository
from breakkeeper.share_card import build_share_text, export_share_card
from breakkeeper.stats_store import StatsStore, normalize_stats
from breakkeeper.stats_summary import dashboard_summary, rhythm_points
from breakkeeper.timer_engine import TimerEngine, TimerEvent, TimerState
from breakkeeper.update_checker import (
    UpdateCheckResult,
    UpdateChecker,
    is_newer_version,
    normalize_package_type,
    parse_version,
    valid_version,
)
from breakkeeper.update_installer import UpdateInstaller, safe_extract_zip, safe_filename_from_url, sha256_file
from breakkeeper.win_utils import _image_file_to_dib_bytes
from scripts.build_release import ReleaseArtifact, ReleaseOptions, build_manifest, build_release, find_iscc
from scripts.check_public_endpoints import LandingParser, validate_brand, validate_feed, validate_update
from scripts.dependency_inventory import (
    build_cyclonedx_sbom,
    read_runtime_pins,
    validate_hashed_lock,
    validate_installed_pins,
)


class BreakKeeperCoreTests(unittest.TestCase):
    @staticmethod
    def manifest_contract(version: str, channel: str = "stable") -> dict[str, object]:
        return {
            "schema_version": 1,
            "release_pack_id": f"przerywnik-{channel}-windows-x64-{version}",
            "platform": "windows-x64",
        }

    def test_brand_material_frequency_has_one_predictable_owner(self) -> None:
        self.assertFalse(brand_material_due(5, 4))
        self.assertTrue(brand_material_due(6, 4))
        self.assertFalse(brand_material_due(7, 4))
        self.assertTrue(brand_material_due(10, 4))
        self.assertFalse(brand_material_due(10, 0))
        self.assertFalse(brand_material_due("bad", 4))

    def test_resized_background_cache_reuses_size_and_invalidates_changed_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "background.png"
            Image.new("RGB", (32, 24), "red").save(path)
            cache = ResizedImageCache(max_entries=2, max_target_pixels=20_000)

            first = cache.load_resized(path, 100, 50)
            second = cache.load_resized(path, 100, 50)
            other_size = cache.load_resized(path, 80, 40)
            first_again = cache.load_resized(path, 100, 50)
            other_again = cache.load_resized(path, 80, 40)
            Image.new("RGB", (32, 24), "blue").save(path)
            os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000))
            changed = cache.load_resized(path, 100, 50)
            changed_other = cache.load_resized(path, 80, 40)

        self.assertIsNotNone(first)
        self.assertIs(first, second)
        self.assertIs(first, first_again)
        self.assertIs(other_size, other_again)
        self.assertIsNot(first, changed)
        self.assertIsNot(other_size, changed_other)
        self.assertEqual(changed.getpixel((0, 0)), (0, 0, 40))

    def test_error_log_rotates_with_bounded_backups(self) -> None:
        from breakkeeper import logging_utils

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "przerywnik.log"
            with mock.patch.object(logging_utils, "LOG_FILE", log_path), mock.patch.object(
                logging_utils, "MAX_LOG_BYTES", 180
            ), mock.patch.object(logging_utils, "LOG_BACKUP_COUNT", 2):
                for index in range(12):
                    logging_utils.log_error(f"test-{index}", "x" * 80)

            files = sorted(path.name for path in Path(tmp).glob("przerywnik.log*"))

        self.assertIn("przerywnik.log", files)
        self.assertLessEqual(len(files), 3)

    def test_error_log_redacts_local_roots_and_url_queries(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "USERPROFILE": r"C:\Users\Example",
                "LOCALAPPDATA": r"C:\Users\Example\AppData\Local",
            },
        ):
            redacted = redact_log_details(
                r'C:\Users\Example\AppData\Local\Przerywnik\config.yaml '
                "https://eplecy.pl/przerywnik/?token=secret#account"
            )

        self.assertNotIn("Example", redacted)
        self.assertNotIn("secret", redacted)
        self.assertIn("%LOCALAPPDATA%", redacted)
        self.assertIn("?[redacted]", redacted)

    def test_error_log_bounds_a_single_oversized_record(self) -> None:
        from breakkeeper import logging_utils

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "przerywnik.log"
            with mock.patch.object(logging_utils, "LOG_FILE", log_path):
                logging_utils.log_error("oversized", "x" * 2_000_000)
            contents = log_path.read_text(encoding="utf-8")

        self.assertIn("[truncated]", contents)
        self.assertLess(len(contents), 70_000)

    def test_logging_failures_never_escape_the_error_handler(self) -> None:
        from breakkeeper import logging_utils

        for target in ("Path.mkdir", "redact_log_details", "RotatingFileHandler"):
            with self.subTest(stage=target):
                patch_target = "pathlib.Path.mkdir" if target == "Path.mkdir" else f"breakkeeper.logging_utils.{target}"
                with mock.patch(patch_target, side_effect=OSError("diagnostics unavailable")):
                    logging_utils.log_error("Original failure", ValueError("Original error"))
        for stage in ("emit", "close"):
            with self.subTest(stage=stage), mock.patch("breakkeeper.logging_utils.RotatingFileHandler") as handler:
                getattr(handler.return_value, stage).side_effect = OSError("handler unavailable")
                logging_utils.log_error("Original failure", ValueError("Original error"))
                handler.return_value.close.assert_called_once()

    def test_brand_color_normalization_returns_exact_validated_value(self) -> None:
        for raw in (" #2ecc71 ", "\n#2ecc71\t", "#2ecc71"):
            with self.subTest(raw=raw):
                payload = sanitize_remote_brand_payload({"colors": {"primary": raw}}, ["eplecy.pl"])
                self.assertEqual(payload["colors"]["primary"], "#2ecc71")
                self.assertEqual(BrandProfile(payload).color("primary"), "#2ecc71")
                self.assertEqual(BrandProfile({"colors": {"primary": raw}}).color("primary"), "#2ecc71")

    def test_app_icon_is_shared_and_available_in_windows_sizes(self) -> None:
        icon = create_app_icon(64)

        self.assertEqual(icon.mode, "RGBA")
        self.assertEqual(icon.size, (64, 64))
        # The edge filter may blend one RGB step from the nearby white bars.
        self.assertLessEqual(max(abs(actual - expected) for actual, expected in
                                 zip(icon.getpixel((32, 32))[:3], (22, 155, 80))), 2)

    def test_runtime_dependencies_are_exact_and_generate_sbom(self) -> None:
        pins = read_runtime_pins(APP_DIR / "requirements.txt")
        distributions = validate_installed_pins(pins)
        sbom = build_cyclonedx_sbom(distributions)

        self.assertEqual({pin.name.casefold() for pin in pins}, {
            "colorama", "customtkinter", "darkdetect", "packaging", "pillow", "pyyaml",
            "qrcode", "screeninfo", "truststore", "cryptography", "cffi", "pycparser",
        })
        self.assertEqual(sbom["bomFormat"], "CycloneDX")
        self.assertEqual(len(sbom["components"]), len(pins))
        self.assertEqual({item["name"].casefold(): item["version"] for item in sbom["components"]},
                         {pin.name.casefold(): pin.version for pin in pins})
        self.assertTrue(all(component["purl"].startswith("pkg:pypi/") for component in sbom["components"]))
        validate_hashed_lock(APP_DIR / "requirements-lock.txt", pins)

    def test_clipboard_image_conversion_uses_dib_without_shell(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / "share.png"
            create_app_icon(32).save(image_path)
            dib = _image_file_to_dib_bytes(image_path)

        source = (APP_DIR / "breakkeeper" / "win_utils.py").read_text(encoding="utf-8").casefold()
        self.assertEqual(int.from_bytes(dib[:4], "little"), 40)
        self.assertNotEqual(dib[:2], b"BM")
        self.assertNotIn("subprocess", source)
        self.assertNotIn("powershell", source)

    def test_network_allowlist_rejects_credentials_ports_and_foreign_redirects(self) -> None:
        self.assertFalse(is_allowed_url("https://oferta.eplecy.pl/przerywnik/update.json", ["eplecy.pl"]))
        self.assertFalse(is_allowed_url("https://eplecy.pl:444/update.json", ["eplecy.pl"]))
        self.assertFalse(is_allowed_url("https://eplecy.pl@evil.example/update.json", ["eplecy.pl"]))
        handler = AllowedRedirectHandler(["eplecy.pl"])
        request = urllib.request.Request("https://eplecy.pl/przerywnik/update.json")
        with self.assertRaises(urllib.error.HTTPError):
            handler.redirect_request(request, None, 302, "Found", {}, "https://evil.example/payload.exe")

    def test_networking_uses_native_system_certificate_store(self) -> None:
        class InjectedTruststoreContext:
            pass

        InjectedTruststoreContext.__module__ = "pip._vendor.truststore._api"
        injected_context = object()
        with (
            mock.patch("breakkeeper.networking.ssl.SSLContext", InjectedTruststoreContext),
            mock.patch("breakkeeper.networking.ssl.create_default_context", return_value=injected_context) as create_default,
            mock.patch("breakkeeper.networking.truststore.SSLContext") as external_truststore,
        ):
            result = system_ssl_context()

        self.assertIs(result, injected_context)
        create_default.assert_called_once_with()
        external_truststore.assert_not_called()

    def test_update_versions_are_strict_and_cannot_become_paths_or_commands(self) -> None:
        self.assertTrue(valid_version("1.0.0"))
        self.assertTrue(valid_version("1.0.0-beta.1"))
        self.assertFalse(valid_version("1.0"))
        self.assertFalse(valid_version("1.0.0/../../payload"))
        self.assertFalse(valid_version("1.0.0 & whoami"))
        self.assertTrue(is_newer_version("1.0.0-beta.2", "1.0.0-beta.1"))
        self.assertFalse(is_newer_version("1.0.0-beta.1", "1.0.0"))

    def test_regular_ui_never_executes_downloaded_update_code(self) -> None:
        ui_source = (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8")
        installer_source = (APP_DIR / "breakkeeper" / "update_installer.py").read_text(encoding="utf-8")

        self.assertNotIn("create_apply_script", ui_source)
        self.assertNotIn("launch_installer", ui_source)
        self.assertNotIn("subprocess", installer_source)

    def test_break_background_requires_valid_accessible_dark_color(self) -> None:
        self.assertEqual(validate_break_background("#050505"), "#050505")
        self.assertGreaterEqual(contrast_ratio("#050505", "#777777"), 4.5)
        self.assertEqual(safe_break_background("not-a-color"), "#050505")
        self.assertEqual(safe_break_background("#ffffff"), "#050505")
        with self.assertRaisesRegex(ValueError, "ciemniejszy"):
            validate_break_background("#ffffff")

    def test_forced_break_overlay_has_escape_and_no_clickable_brand_links(self) -> None:
        ui_source = (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8")

        self.assertIn('"<KeyPress-Escape>":', ui_source)
        self.assertNotIn('self._open_tracked_link(self.brand.homepage_url, "break_footer_logo")', ui_source)
        self.assertNotIn('self.material_link_lbl.bind("<Button-1>"', ui_source)

    def test_feed_validation_filters_bad_records_and_adds_utm(self) -> None:
        client = FeedClient(["eplecy.pl", "www.eplecy.pl"])
        result = client.parse(
            {
                "campaigns": [
                    {
                        "id": "maj-test",
                        "type": "message",
                        "priority": "high",
                        "start_at": "2026-01-01",
                        "end_at": "2026-12-31",
                        "items": [
                            {
                                "id": "ok",
                                "title": "Koszulka Prostująca",
                                "body": "Krótki komunikat o promocji.",
                                "cta_text": "Zobacz",
                                "url": "https://eplecy.pl/promocja",
                                "requires_mdr": True,
                            },
                            {"id": "html", "body": "<script>alert(1)</script>"},
                            {"id": "foreign", "body": "Obca domena", "url": "https://example.com/x"},
                            {
                                "id": "expired",
                                "body": "Po terminie",
                                "start_at": "2020-01-01",
                                "end_at": "2020-01-02",
                            },
                        ],
                    }
                ]
            }
        )

        self.assertEqual(len(result.high_priority), 1)
        record = result.high_priority[0]
        self.assertTrue(record["requires_mdr"])
        self.assertIn("utm_source=przerywnik", record["action_link"])
        self.assertIn("utm_campaign=maj-test", record["action_link"])

    def test_feed_fetch_rejects_foreign_url_before_network(self) -> None:
        result = FeedClient(["eplecy.pl"]).fetch("https://example.com/feed.json")

        self.assertEqual(result.error, "Feed jest poza dozwoloną domeną.")

    def test_feed_dates_are_parsed_strictly(self) -> None:
        self.assertTrue(active_between({"start_at": "2026-05-01T08:00:00+02:00", "end_at": "2026-05-31"}, "2026-05-09"))
        self.assertFalse(active_between({"start_at": "not-a-date", "end_at": "2026-05-31"}, "2026-05-09"))
        self.assertFalse(active_between({"start_at": "2026-05-10", "end_at": "2026-05-31"}, "2026-05-09"))

    def test_update_manifest_parsing_is_strict(self) -> None:
        checker = UpdateChecker("1.0.0", ["eplecy.pl"])
        checksum = "a" * 64

        info = checker._parse(
            {
                **self.manifest_contract("1.1.0"),
                "version": "1.1.0",
                "download_url": "https://eplecy.pl/releases/app.zip",
                "sha256": checksum,
                "severity": "surprise",
            }
        )
        rejected = checker._parse(
            {
                **self.manifest_contract("1.1.0"),
                "version": "1.1.0",
                "download_url": "https://example.com/releases/app.zip",
                "sha256": checksum,
            }
        )
        bad_checksum = checker._parse(
            {
                **self.manifest_contract("1.1.0"),
                "version": "1.1.0",
                "download_url": "https://eplecy.pl/releases/app.zip",
                "sha256": "abc123",
            }
        )
        bad_version = checker._parse(
            {
                **self.manifest_contract("1.1.0"),
                "version": "1.1.0/../../payload",
                "download_url": "https://eplecy.pl/releases/app.zip",
                "sha256": checksum,
            }
        )

        self.assertEqual(parse_version("1.10.0"), (1, 10, 0))
        self.assertIsNotNone(info)
        self.assertEqual(info.severity, "optional")
        self.assertEqual(info.package_type, "zip")
        self.assertIsNone(rejected)
        self.assertIsNone(bad_checksum)
        self.assertIsNone(bad_version)
        self.assertEqual(normalize_package_type("exe", "https://eplecy.pl/app.exe"), "installer")

    def test_update_channel_and_minimum_supported_version_are_enforced(self) -> None:
        def result_for(payload: dict, current_version: str) -> UpdateCheckResult:
            response = mock.MagicMock()
            response.headers = {"Content-Type": "application/json"}
            response.read.return_value = json.dumps(payload).encode("utf-8")
            response_context = mock.MagicMock()
            response_context.__enter__.return_value = response
            with mock.patch("breakkeeper.update_checker.open_allowed_https", return_value=response_context):
                return UpdateChecker(current_version, ["eplecy.pl"]).check_endpoint(
                    "https://eplecy.pl/przerywnik/update.json"
                )

        base = {
            **self.manifest_contract("1.1.0-beta.1", "beta"),
            "version": "1.1.0-beta.1",
            "channel": "beta",
            "download_url": "https://eplecy.pl/Przerywnik-Setup-1.1.0-beta.1.exe",
            "sha256": "a" * 64,
            "min_supported_version": "0.0.0",
            "package_type": "installer",
        }
        stable_result = result_for(base, "1.0.0")
        beta_result = result_for(base, "1.0.0-beta.1")

        self.assertTrue(stable_result.endpoint_valid)
        self.assertIsNone(stable_result.info)
        self.assertEqual(beta_result.info.version, "1.1.0-beta.1")

        stable_release = dict(base)
        stable_release.update(
            **self.manifest_contract("2.0.0", "stable"),
            version="2.0.0",
            channel="stable",
            download_url="https://eplecy.pl/Przerywnik-Setup-2.0.0.exe",
            min_supported_version="1.5.0",
        )
        required_result = result_for(stable_release, "1.0.0")
        self.assertTrue(required_result.info.required)

        invalid_minimum = dict(stable_release, min_supported_version="3.0.0")
        self.assertFalse(result_for(invalid_minimum, "1.0.0").endpoint_valid)
        mismatched_channel = dict(base, channel="stable")
        self.assertFalse(result_for(mismatched_channel, "1.0.0").endpoint_valid)
        missing_schema = dict(base)
        missing_schema.pop("schema_version")
        self.assertFalse(result_for(missing_schema, "1.0.0-beta.1").endpoint_valid)

    def test_public_endpoint_candidates_use_production_in_stable_and_beta(self) -> None:
        config = {
            "remote_feed_urls": [
                "https://eplecy.pl/przerywnik/feed.json",
                "https://example.com/feed.json",
                "https://oferta.eplecy.pl/przerywnik/feed.json",
                "https://eplecy.pl/przerywnik/feed.json",
            ],
            "remote_feed_url": "http://eplecy.pl/unsafe.json",
        }

        self.assertEqual(
            endpoint_candidates(config, "remote_feed_url", ["eplecy.pl"], "1.0.0"),
            ("https://eplecy.pl/przerywnik/feed.json",),
        )
        self.assertEqual(
            endpoint_candidates(config, "remote_feed_url", ["eplecy.pl"], "1.0.0-beta.3"),
            ("https://eplecy.pl/przerywnik/feed.json",),
        )
        self.assertEqual(
            endpoint_candidates({}, "update_manifest_url", ["eplecy.pl"], "1.0.0-beta.3"),
            (
                "https://eplecy.pl/przerywnik/update.json",
            ),
        )

    def test_stable_runtime_wrappers_never_fall_back_to_staging(self) -> None:
        from breakkeeper import ui as ui_module

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {"content": {"allowed_domains": ["eplecy.pl"]}}
        app.brand = SimpleNamespace(app_version="1.0.0")
        app.feed_client = mock.MagicMock()
        app.feed_client.fetch.return_value = FeedResult(error="404")
        app.brand_manager = mock.MagicMock()
        app.brand_manager.fetch_remote.return_value = None
        app.update_checker = mock.MagicMock()
        app.update_checker.check_endpoint.return_value = UpdateCheckResult(False, error="404")

        app._fetch_feed_with_fallback()
        app._fetch_brand_profile_with_fallback()
        app._check_updates_with_fallback()

        self.assertEqual(
            app.feed_client.fetch.call_args_list,
            [mock.call("https://eplecy.pl/przerywnik/feed.json")],
        )
        self.assertEqual(
            app.brand_manager.fetch_remote.call_args_list,
            [mock.call("https://eplecy.pl/przerywnik/brand.json", ["eplecy.pl"], persist=False)],
        )
        self.assertEqual(
            app.update_checker.check_endpoint.call_args_list,
            [mock.call("https://eplecy.pl/przerywnik/update.json")],
        )

    def test_beta_runtime_uses_production_and_can_transition_to_stable_update(self) -> None:
        from breakkeeper import ui as ui_module

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {"content": {"allowed_domains": ["eplecy.pl"]}}
        app.brand = SimpleNamespace(app_version="1.0.0-beta.3")
        app.feed_client = mock.MagicMock()
        app.feed_client.fetch.return_value = FeedResult(error="404")
        app.brand_manager = mock.MagicMock()
        app.brand_manager.fetch_remote.return_value = None
        app.update_checker = mock.MagicMock()
        stable_info = UpdateChecker("1.0.0-beta.3", ["eplecy.pl"])._parse(
            {
                **self.manifest_contract("1.0.0"),
                "version": "1.0.0",
                "channel": "stable",
                "download_url": "https://eplecy.pl/przerywnik/Przerywnik-Setup-1.0.0.exe",
                "sha256": "a" * 64,
                "min_supported_version": "0.0.0",
                "package_type": "installer",
            }
        )
        self.assertIsNotNone(stable_info)
        app.update_checker.check_endpoint.side_effect = [
            UpdateCheckResult(True, info=stable_info),
        ]

        app._fetch_feed_with_fallback()
        app._fetch_brand_profile_with_fallback()
        update_result = app._check_updates_with_fallback()

        self.assertEqual(
            app.feed_client.fetch.call_args_list,
            [mock.call("https://eplecy.pl/przerywnik/feed.json")],
        )
        self.assertEqual(
            app.brand_manager.fetch_remote.call_args_list,
            [mock.call("https://eplecy.pl/przerywnik/brand.json", ["eplecy.pl"], persist=False)],
        )
        self.assertEqual(
            app.update_checker.check_endpoint.call_args_list,
            [
                mock.call("https://eplecy.pl/przerywnik/update.json"),
            ],
        )
        self.assertIs(update_result.info, stable_info)

    def test_public_payloads_are_safe_and_do_not_inject_remote_break_copy(self) -> None:
        # The public repository carries the production payload. Staging is private to the monorepo.
        environments = ["production"]
        if (APP_DIR / "public" / "staging").is_dir():
            environments.append("staging")
        for environment in environments:
            feed = json.loads((APP_DIR / "public" / environment / "feed.json").read_text(encoding="utf-8"))
            brand = json.loads((APP_DIR / "public" / environment / "brand.json").read_text(encoding="utf-8"))

            self.assertEqual(feed["campaigns"], [])
            self.assertEqual(validate_feed(feed, ["eplecy.pl"]), "")
            self.assertEqual(validate_brand(brand, ["eplecy.pl"]), "")

    def test_public_contract_rejects_markup_bad_tones_and_non_installer_manifest(self) -> None:
        bad_feed = {
            "campaigns": [
                {
                    "id": "bad",
                    "items": [{"body": "<b>Nie</b>", "tones": ["chaotic"]}],
                }
            ]
        }
        manifest = {
            "schema_version": 1,
            "release_pack_id": "przerywnik-stable-windows-x64-1.0.1",
            "version": "1.0.1",
            "platform": "windows-x64",
            "channel": "stable",
            "published_at": "2026-07-18T12:00:00+02:00",
            "severity": "recommended",
            "release_notes": "Test",
            "download_url": "https://eplecy.pl/przerywnik/release.zip",
            "sha256": "a" * 64,
            "min_supported_version": "1.0.0",
            "package_type": "zip",
        }

        self.assertIn("markup", validate_feed(bad_feed, ["eplecy.pl"]))
        error, _info = validate_update(manifest, ["eplecy.pl"], require_installer=True)
        self.assertIn("instalator", error)

        wrong_platform = {**manifest, "package_type": "installer", "platform": "windows-arm64"}
        error, _info = validate_update(wrong_platform, ["eplecy.pl"], require_installer=True)
        self.assertIn("windows-x64", error)

        missing_release_pack = {key: value for key, value in manifest.items() if key != "release_pack_id"}
        error, _info = validate_update(missing_release_pack, ["eplecy.pl"], require_installer=True)
        self.assertIn("wymaganych pól", error)

        wrong_schema = {**manifest, "schema_version": 2}
        error, _info = validate_update(wrong_schema, ["eplecy.pl"], require_installer=True)
        self.assertIn("wersję schematu", error)

        wrong_filename = {
            **manifest,
            "package_type": "installer",
            "download_url": "https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup.exe",
        }
        error, _info = validate_update(wrong_filename, ["eplecy.pl"], require_installer=True)
        self.assertIn("dokładnie wersji", error)

    def test_landing_contract_parser_extracts_canonical_robots_and_installer(self) -> None:
        parser = LandingParser()
        parser.feed(
            '<html><head><title>Przerywnik</title><link rel="canonical" '
            'href="https://eplecy.pl/przerywnik/"><meta name="robots" content="index,follow">'
            '</head><body><a href="/downloads/Przerywnik-Setup.exe">Pobierz</a></body></html>'
        )

        self.assertEqual(parser.title, "Przerywnik")
        self.assertEqual(parser.canonical, "https://eplecy.pl/przerywnik/")
        self.assertEqual(parser.robots, "index,follow")
        self.assertEqual(parser.links, ["/downloads/Przerywnik-Setup.exe"])

    def test_update_endpoint_distinguishes_valid_current_manifest_from_failure(self) -> None:
        payload = json.dumps(
            {
                **self.manifest_contract("1.0.0"),
                "version": "1.0.0",
                "download_url": "https://eplecy.pl/przerywnik/Przerywnik-Setup-1.0.0.exe",
                "sha256": "a" * 64,
                "package_type": "installer",
            }
        ).encode("utf-8")
        response = mock.MagicMock()
        response.headers = {"Content-Type": "application/json; charset=utf-8"}
        response.read.return_value = payload
        response_context = mock.MagicMock()
        response_context.__enter__.return_value = response

        with mock.patch("breakkeeper.update_checker.open_allowed_https", return_value=response_context):
            result = UpdateChecker("1.0.0", ["eplecy.pl"]).check_endpoint(
                "https://eplecy.pl/przerywnik/update.json"
            )

        self.assertTrue(result.endpoint_valid)
        self.assertIsNone(result.info)

    def test_update_fallback_stops_at_first_valid_manifest_even_without_new_version(self) -> None:
        from breakkeeper import ui as ui_module

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {
            "content": {"allowed_domains": ["eplecy.pl"]},
            "update_manifest_urls": [
                "https://eplecy.pl/przerywnik/update.json",
                "https://eplecy.pl/przerywnik/update-backup.json",
            ],
            "update_manifest_url": "https://eplecy.pl/przerywnik/update.json",
        }
        app.brand = SimpleNamespace(app_version="1.0.0")
        app.update_checker = mock.MagicMock()
        app.update_checker.check_endpoint.side_effect = [
            UpdateCheckResult(True),
        ]

        result = ui_module.BreakEnforcerApp._check_updates_with_fallback(app)

        self.assertTrue(result.endpoint_valid)
        self.assertIsNone(result.info)
        self.assertEqual(app.update_checker.check_endpoint.call_count, 1)

    def test_regular_ui_hides_update_hashes_and_raw_exception_details(self) -> None:
        ui_source = (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8")
        wizard_source = (APP_DIR / "breakkeeper" / "wizard.py").read_text(encoding="utf-8")

        self.assertNotIn("SHA256:", ui_source)
        self.assertNotIn("sumę SHA-256", ui_source)
        self.assertNotIn("według manifestu", ui_source)
        self.assertNotIn("aktualizacji: {exc}", ui_source)
        self.assertNotIn("karty: {exc}", ui_source)
        self.assertNotIn("autostartu: {exc}", wizard_source)

    def test_update_installer_verifies_and_stages_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "release.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("przerywnik/new_file.txt", "ok")
            checksum = sha256_file(package)
            info = UpdateChecker("1.0.0", ["eplecy.pl"])._parse(
                {
                    **self.manifest_contract("1.0.1"),
                    "version": "1.0.1",
                    "download_url": "https://eplecy.pl/przerywnik/release.zip",
                    "sha256": checksum,
                    "package_type": "zip",
                }
            )
            self.assertIsNotNone(info)
            installer = UpdateInstaller(["eplecy.pl"], updates_dir=root / "updates", app_dir=root / "app")
            prepared = installer.prepare_local_package(info, package)

            self.assertEqual(prepared.package_type, "zip")
            self.assertTrue((prepared.staging_dir / "przerywnik" / "new_file.txt").exists())
            self.assertEqual(safe_filename_from_url("https://eplecy.pl/a/b/release 1.zip", "fallback.zip"), "release1.zip")

    def test_update_zip_rejects_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "bad.zip"
            with zipfile.ZipFile(package, "w") as archive:
                archive.writestr("../evil.txt", "no")

            with self.assertRaises(ValueError):
                safe_extract_zip(package, root / "out")

    def test_update_zip_rejects_symlinks_and_windows_ads_names(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            symlink_package = root / "symlink.zip"
            link = zipfile.ZipInfo("link")
            link.create_system = 3
            link.external_attr = (0o120777 << 16)
            with zipfile.ZipFile(symlink_package, "w") as archive:
                archive.writestr(link, "target")
            with self.assertRaisesRegex(ValueError, "dowiązań"):
                safe_extract_zip(symlink_package, root / "symlink-out")

            ads_package = root / "ads.zip"
            with zipfile.ZipFile(ads_package, "w") as archive:
                archive.writestr("normal.txt:payload.exe", "no")
            with self.assertRaisesRegex(ValueError, "nazwę"):
                safe_extract_zip(ads_package, root / "ads-out")

    def test_autorun_launch_command_quotes_paths(self) -> None:
        command = build_launch_command(
            Path(r"C:\Program Files\Python\pythonw.exe"),
            Path(r"F:\eplecy ANTIGRAVITY\przerywnik.pyw"),
        )

        self.assertIn('"C:\\Program Files\\Python\\pythonw.exe"', command)
        self.assertIn('"F:\\eplecy ANTIGRAVITY\\przerywnik.pyw"', command)
        self.assertEqual(quote_windows_arg("abc"), '"abc"')
        self.assertTrue(is_current_autorun_command(command.upper(), command.lower()))

    def test_stats_store_counts_breaks_snoozes_and_share_exports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StatsStore(Path(tmp) / "stats.json")
            self.assertTrue(store.was_first_run)
            store.mark_break_started()
            store.mark_snooze()
            store.mark_snooze()
            store.mark_break_completed(120)
            store.mark_work_return()
            store.mark_share_exported()
            second_store = StatsStore(Path(tmp) / "stats.json")
            snapshot = store.snapshot()

        self.assertEqual(snapshot["total_breaks_started"], 1)
        self.assertEqual(snapshot["total_snoozes"], 2)
        self.assertEqual(snapshot["max_consecutive_snoozes"], 2)
        self.assertEqual(snapshot["current_snooze_streak"], 0)
        self.assertEqual(snapshot["total_breaks_completed"], 1)
        self.assertEqual(snapshot["scheduled_breaks_completed"], 1)
        self.assertEqual(snapshot["natural_breaks_completed"], 0)
        self.assertEqual(snapshot["total_work_returns"], 1)
        self.assertEqual(snapshot["total_break_minutes"], 2)
        self.assertEqual(snapshot["total_break_seconds"], 120)
        self.assertEqual(snapshot["exported_share_cards"], 1)
        self.assertEqual(next(iter(snapshot["daily"].values()))["breaks_completed"], 1)
        self.assertEqual(snapshot["days_with_breaks"], 1)
        self.assertEqual(snapshot["break_day_streak"], 1)
        self.assertFalse(second_store.was_first_run)

    def test_stats_store_reset_starts_clean_local_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StatsStore(Path(tmp) / "stats.json")
            store.mark_break_started()
            store.mark_break_completed(120)
            store.mark_snooze()
            store.reset()
            snapshot = store.snapshot()

        self.assertEqual(snapshot["total_breaks_completed"], 0)
        self.assertEqual(snapshot["total_snoozes"], 0)
        self.assertEqual(snapshot["days_used"], 1)
        self.assertEqual(snapshot["current_streak"], 1)
        self.assertEqual(snapshot["break_day_streak"], 0)

    def test_stats_store_clock_injection_covers_streak_edges(self) -> None:
        current = dt.datetime(2026, 5, 1, 9, 0)

        def clock() -> dt.datetime:
            return current

        with tempfile.TemporaryDirectory() as tmp:
            store = StatsStore(Path(tmp) / "stats.json", clock=clock)

            current = dt.datetime(2026, 5, 2, 9, 0)
            store.mark_break_started()
            store.mark_break_completed(120)
            self.assertEqual(store.snapshot()["current_streak"], 2)
            self.assertEqual(store.snapshot()["break_day_streak"], 1)

            current = dt.datetime(2026, 5, 4, 9, 0)
            store.mark_snooze()
            snapshot = store.snapshot()

        self.assertEqual(snapshot["current_streak"], 1)
        self.assertEqual(snapshot["best_streak"], 2)
        self.assertEqual(snapshot["break_day_streak"], 1)
        self.assertIn("2026-W18", snapshot["weekly"])
        self.assertIn("2026-05", snapshot["monthly"])

    def test_short_breaks_keep_exact_seconds_and_natural_breaks_are_separate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = StatsStore(Path(tmp) / "stats.json")
            for _ in range(3):
                store.mark_break_started()
                self.assertTrue(store.mark_break_completed(20))
            self.assertFalse(store.mark_break_completed(20))
            store.mark_natural_break_completed(20)
            snapshot = store.snapshot()

        period = next(iter(snapshot["daily"].values()))
        self.assertEqual(snapshot["total_break_seconds"], 80)
        self.assertEqual(snapshot["total_break_minutes"], 1)
        self.assertEqual(snapshot["scheduled_breaks_completed"], 3)
        self.assertEqual(snapshot["natural_breaks_completed"], 1)
        self.assertEqual(snapshot["total_breaks_completed"], 4)
        self.assertEqual(period["seconds"], 80)
        self.assertEqual(period["minutes"], 1)
        self.assertEqual(period["scheduled_breaks_completed"], 3)
        self.assertEqual(period["natural_breaks_completed"], 1)

    def test_stats_v1_migrates_minutes_to_seconds_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "stats.json"
            path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "total_breaks_started": 2,
                        "total_breaks_completed": 3,
                        "total_break_minutes": 5,
                    }
                ),
                encoding="utf-8",
            )
            first = StatsStore(path).snapshot()
            second = StatsStore(path).snapshot()

        self.assertEqual(first["version"], 2)
        self.assertEqual(first["total_break_seconds"], 300)
        self.assertEqual(first["scheduled_breaks_completed"], 2)
        self.assertEqual(second["total_break_seconds"], 300)

    def test_milestones_and_welcome_are_history_driven(self) -> None:
        stats = {
            "total_breaks_completed": 10,
            "current_streak": 3,
            "current_snooze_streak": 0,
            "days_used": 3,
            "milestone_ids_shown": ["first_break", "breaks_3", "breaks_5"],
        }

        milestone = next_unseen_milestone(stats)
        title, body = welcome_message(stats)

        self.assertEqual(milestone.id, "breaks_10")
        self.assertIn("Trzeci", title)
        self.assertTrue(body)

    def test_milestone_catalog_covers_long_term_usage(self) -> None:
        ids = [milestone.id for milestone in MILESTONES]

        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 35)
        self.assertIn("breaks_25000", ids)
        self.assertIn("minutes_30000", ids)
        self.assertIn("streak_1000", ids)
        self.assertIn("days_with_breaks_1000", ids)

    def test_high_milestone_unlocks_after_previous_seen(self) -> None:
        seen = [
            milestone.id
            for milestone in MILESTONES
            if milestone.id not in {"breaks_25000"}
        ]
        stats = {
            "total_breaks_completed": 25_000,
            "total_break_minutes": 30_000,
            "break_day_streak": 1000,
            "days_with_breaks": 1000,
            "exported_share_cards": 25,
            "max_consecutive_snoozes": 7,
            "milestone_ids_shown": seen,
        }

        milestone = next_unseen_milestone(stats)

        self.assertEqual(milestone.id, "breaks_25000")

    def test_milestone_queue_does_not_mark_as_seen(self) -> None:
        from breakkeeper import ui as ui_module

        seen: list[str] = []
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.pending_milestone = None
        app.stats = SimpleNamespace(mark_milestone_seen=lambda milestone_id: seen.append(milestone_id))
        app._set_tray_title = lambda _title: None
        app._tray_status_text = lambda: "Zacznij pracę"
        milestone = MILESTONES[0]

        app._queue_milestone(milestone)

        self.assertEqual(seen, [])
        self.assertIs(app.pending_milestone, milestone)
        self.assertIn("osiągnięcie", app._tray_title_text())

    def test_quote_repository_deduplicates_and_truncates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            quote_file = Path(tmp) / "cytaty.json"
            quote_file.write_text(
                json.dumps(
                    {
                        "quotes": [
                            {"category": "A", "text": "Ten sam tekst"},
                            {"category": "B", "text": "Ten sam tekst"},
                            {"category": "C", "text": "Bardzo długi tekst do ucięcia"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            repo = QuoteRepository(quote_file, max_length=12)
            texts = [q["text"] for q in repo.all_quotes()]

        self.assertEqual(len([t for t in texts if t.startswith("Ten sam")]), 1)
        self.assertTrue(any(t.endswith("…") for t in texts))

    def test_quote_repository_plays_quotes_sequentially_before_looping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            quote_file = root / "cytaty.json"
            state_file = root / "quote_state.json"
            expected = [f"Tekst {number}" for number in range(1, 5)]
            quote_file.write_text(
                json.dumps({"quotes": [{"category": "Test", "text": text} for text in expected]}, ensure_ascii=False),
                encoding="utf-8",
            )
            repo = QuoteRepository(quote_file, state_file=state_file)

            first_round = [repo.next_quote()["text"] for _ in range(4)]
            next_cycle_first = repo.next_quote()["text"]

        self.assertEqual(first_round, expected)
        self.assertNotEqual(next_cycle_first, first_round[-1])

    def test_quote_repository_remote_refresh_does_not_reset_used_quotes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            quote_file = root / "cytaty.json"
            state_file = root / "quote_state.json"
            quote_file.write_text(
                json.dumps(
                    {
                        "quotes": [
                            {"category": "Test", "text": "Pierwszy tekst"},
                            {"category": "Test", "text": "Drugi tekst"},
                            {"category": "Test", "text": "Trzeci tekst"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            repo = QuoteRepository(quote_file, state_file=state_file)

            first = repo.next_quote()["text"]
            repo.set_remote_quotes([])
            after_refresh = [repo.next_quote()["text"] for _ in range(2)]

        self.assertNotIn(first, after_refresh)
        self.assertEqual(len({first, *after_refresh}), 3)

    def test_quote_repository_persists_used_quotes_between_instances(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            quote_file = root / "cytaty.json"
            state_file = root / "quote_state.json"
            quote_file.write_text(
                json.dumps(
                    {
                        "quotes": [
                            {"category": "Test", "text": "Start bez powtorki"},
                            {"category": "Test", "text": "Drugi start"},
                            {"category": "Test", "text": "Trzeci start"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            first = QuoteRepository(quote_file, state_file=state_file).next_quote()["text"]
            second = QuoteRepository(quote_file, state_file=state_file).next_quote()["text"]

        self.assertNotEqual(second, first)

    def test_quote_repository_loads_i18n_content_and_quote_brand_nudge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            content_dir = Path(tmp) / "content"
            pl_dir = content_dir / "pl"
            pl_dir.mkdir(parents=True)
            (pl_dir / "break_quotes.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "language": "pl",
                        "quotes": [
                            {
                                "id": "start",
                                "category": "Test",
                                "text": "Pierwszy",
                                "brand_nudge": {
                                    "text": "Chcesz ustawić biurko raz, a dobrze?",
                                    "action_text": "Odbierz checklistę",
                                    "action_link_key": "checklist_url",
                                    "min_breaks_started": 13,
                                },
                            },
                            {"id": "next", "category": "Test", "text": "Drugi"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            (pl_dir / "brand_nudges.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "language": "pl",
                        "nudges": [
                            {
                                "id": "soft",
                                "text": "Więcej spokojnych przerw znajdziesz na eplecy.pl.",
                                "action_text": "Odwiedź eplecy.pl",
                                "action_link_key": "project_url",
                                "min_breaks_started": 6,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            repo = QuoteRepository(Path(tmp) / "legacy.json", state_file=Path(tmp) / "state.json", content_dir=content_dir)

            first = repo.next_quote(1)
            second = repo.next_quote(1)
            nudge_too_early = repo.next_brand_nudge(5)
            nudge_visible = repo.next_brand_nudge(6)

        self.assertEqual(first["text"], "Pierwszy")
        self.assertEqual(first["brand_nudge"]["min_breaks_started"], 13)
        self.assertEqual(second["text"], "Drugi")
        self.assertIsNone(nudge_too_early)
        self.assertEqual(nudge_visible["id"], "soft")

    def test_balanced_tone_preserves_all_existing_quote_ids_in_order(self) -> None:
        content_path = APP_DIR / "content" / "pl" / "break_quotes.json"
        expected = json.loads(content_path.read_text(encoding="utf-8"))["quotes"]
        with tempfile.TemporaryDirectory() as tmp:
            repo = QuoteRepository(
                content_dir=APP_DIR / "content",
                state_file=Path(tmp) / "quote_state.json",
                tone_mode="balanced",
            )
            actual_ids = [quote["id"] for quote in repo.all_quotes()]

        self.assertEqual(len(actual_ids), 61)
        self.assertEqual(actual_ids, [quote["id"] for quote in expected])

    def test_serious_and_humorous_tones_use_only_declared_existing_ids(self) -> None:
        content_path = APP_DIR / "content" / "pl" / "break_quotes.json"
        payload = json.loads(content_path.read_text(encoding="utf-8"))
        profiles = payload["tone_profiles"]
        with tempfile.TemporaryDirectory() as tmp:
            repo = QuoteRepository(
                content_dir=APP_DIR / "content",
                state_file=Path(tmp) / "quote_state.json",
            )
            repo.set_tone("serious")
            serious = [quote["id"] for quote in repo.all_quotes()]
            repo.set_tone("humorous")
            humorous = [quote["id"] for quote in repo.all_quotes()]

        self.assertEqual(serious, profiles["serious"])
        self.assertEqual(humorous, profiles["humorous"])
        self.assertGreaterEqual(len(serious), 20)
        self.assertGreaterEqual(len(humorous), 20)

    def test_tone_rotation_state_is_independent_and_legacy_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "quote_state.json"
            repo = QuoteRepository(content_dir=APP_DIR / "content", state_file=state_file)
            balanced_first = repo.next_quote()["id"]
            repo.set_tone("serious")
            serious_first = repo.next_quote()["id"]
            repo.set_tone("balanced")
            balanced_second = repo.next_quote()["id"]
            state = json.loads(state_file.read_text(encoding="utf-8"))

        self.assertNotEqual(balanced_first, balanced_second)
        self.assertTrue(serious_first)
        self.assertEqual(state["next_index"], state["tone_state"]["balanced"]["next_index"])
        self.assertIn("serious", state["tone_state"])

    def test_remote_quotes_without_tones_remain_balanced_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = QuoteRepository(
                local_file=Path(tmp) / "missing.json",
                state_file=Path(tmp) / "state.json",
                content_dir=Path(tmp) / "missing-content",
            )
            repo.set_remote_quotes([{"id": "remote-old", "text": "Stary rekord"}])
            balanced_ids = [quote["id"] for quote in repo.all_quotes("balanced")]
            humorous_ids = [quote["id"] for quote in repo.all_quotes("humorous")]

        self.assertIn("remote-old", balanced_ids)
        self.assertNotIn("remote-old", humorous_ids)

    def test_feed_tones_accept_only_allowlisted_values(self) -> None:
        self.assertEqual(sanitize_tones(None), ["balanced"])
        self.assertEqual(
            sanitize_tones(["humorous", "SERIOUS", "unknown", "humorous"]),
            ["humorous", "serious"],
        )
        record = FeedClient(["eplecy.pl"])._normalize_record(
            {"id": "tone", "text": "Test", "tones": ["serious", "unsafe"]},
            "campaign",
            "quote",
            "normal",
        )
        self.assertEqual(record["tones"], ["serious"])

        material = FeedClient(["eplecy.pl"])._normalize_record(
            {
                "id": "promo",
                "text": "Nowy materiał",
                "type": "material",
                "content_kind": "promotion",
            },
            "campaign",
            "material",
            "normal",
        )
        unknown = FeedClient(["eplecy.pl"])._normalize_record(
            {"id": "unknown", "text": "Nieopisany materiał", "type": "material"},
            "campaign",
            "material",
            "normal",
        )
        self.assertEqual(material["content_kind"], "promotion")
        self.assertEqual(unknown["content_kind"], "")

    def test_content_loader_falls_back_to_polish_language(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            content_dir = Path(tmp) / "content"
            pl_dir = content_dir / "pl"
            pl_dir.mkdir(parents=True)
            (pl_dir / "ui.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "language": "pl",
                        "language_label": "Polski",
                        "strings": {"break_context": "Polski kontekst"},
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            payload = read_content_json("ui.json", "en", content_dir)
            strings = load_ui_strings("en", content_dir)
            languages = available_languages(content_dir)

        self.assertEqual(payload["language"], "pl")
        self.assertEqual(strings["break_context"], "Polski kontekst")
        self.assertIn({"code": "pl", "label": "Polski"}, languages)

    def test_config_manager_deep_merges_user_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "config.yaml"
            user_file.write_text(
                "work_time_minutes: 45\nappearance:\n  show_timer: false\n",
                encoding="utf-8",
            )
            config = ConfigManager(user_file).load()

        self.assertEqual(config["work_time_minutes"], 45)
        self.assertFalse(config["appearance"]["show_timer"])
        self.assertIn("show_checklist", config["appearance"])
        self.assertEqual(config["appearance"]["app_theme"], "dark")

    def test_config_manager_defaults_new_installs_to_light_theme(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = ConfigManager(Path(tmp) / "config.yaml").load()

        self.assertEqual(config["appearance"]["app_theme"], "light")
        self.assertFalse(config["onboarding"]["completed"])

    def test_normalized_profile_loads_without_rewriting_config_or_brand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            for manager in (ConfigManager(Path(tmp) / "config.yaml"),
                            BrandProfileManager(Path(tmp) / "brand.yaml")):
                with self.subTest(manager=type(manager).__name__):
                    manager.load()
                    persisted = manager.user_file.read_bytes()
                    with mock.patch.object(manager, "save", wraps=manager.save) as save:
                        manager.load()
                    save.assert_not_called()
                    self.assertEqual(manager.user_file.read_bytes(), persisted)

    def test_existing_config_migrates_without_reopening_onboarding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "config.yaml"
            user_file.write_text("work_time_minutes: 45\ncustom_future_key: keep-me\n", encoding="utf-8")
            config = ConfigManager(user_file).load()

        self.assertTrue(config["onboarding"]["completed"])
        self.assertEqual(config["custom_future_key"], "keep-me")

    def test_interrupted_onboarding_state_survives_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "config.yaml"
            user_file.write_text(
                "onboarding:\n  completed: false\n  version: 3\n  current_step: 2\n  pending_preset: pomodoro\n  pending_autorun_enabled: false\n",
                encoding="utf-8",
            )
            config = ConfigManager(user_file).load()

        self.assertFalse(config["onboarding"]["completed"])
        self.assertEqual(config["onboarding"]["current_step"], 2)
        self.assertEqual(config["onboarding"]["pending_preset"], "pomodoro")
        self.assertFalse(config["onboarding"]["pending_autorun_enabled"])

    def test_corrupt_config_is_backed_up_before_defaults_are_saved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "config.yaml"
            user_file.write_text("appearance: [unterminated", encoding="utf-8")
            config = ConfigManager(user_file).load()
            backups = list(Path(tmp).glob("config.yaml.corrupt-*.bak"))

            # An unreadable profile cannot establish completed onboarding or consent.
            self.assertFalse(config["onboarding"]["completed"])
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), "appearance: [unterminated")
            self.assertFalse(user_file.with_name("config.yaml.tmp").exists())

    def test_config_validation_survives_malformed_values(self) -> None:
        config = validate_config(
            {
                "work_time_minutes": "abc",
                "notifications_seconds_before": "bad",
                "content": None,
                "appearance": {"show_timer": "nie", "background_color": 123},
                "stats": {"weekly_break_goal": "x"},
            }
        )

        self.assertEqual(config["work_time_minutes"], 30)
        self.assertEqual(config["notifications_seconds_before"], [1200, 600, 300, 120, 30])
        self.assertFalse(config["appearance"]["show_timer"])
        self.assertEqual(config["appearance"]["background_color"], "#050505")
        self.assertEqual(config["appearance"]["app_theme"], "light")
        self.assertEqual(config["content"]["language"], "pl")
        self.assertEqual(config["content"]["tone_mode"], "balanced")
        self.assertEqual(config["content"]["quote_max_length"], 240)
        self.assertTrue(config["gamification"]["points_enabled"])
        self.assertEqual(config["stats"]["weekly_break_goal"], 20)
        self.assertFalse(config["onboarding"]["completed"])

    def test_tone_and_points_config_are_validated_and_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "config.yaml"
            manager = ConfigManager(user_file)
            config = manager.load()
            config["content"]["tone_mode"] = "serious"
            config["gamification"]["points_enabled"] = False
            manager.save(config)
            reloaded = manager.load()

        self.assertEqual(reloaded["content"]["tone_mode"], "serious")
        self.assertFalse(reloaded["gamification"]["points_enabled"])
        invalid = validate_config(
            {"content": {"tone_mode": "unknown"}, "gamification": {"points_enabled": "invalid"}}
        )
        self.assertEqual(invalid["content"]["tone_mode"], "balanced")
        self.assertTrue(invalid["gamification"]["points_enabled"])

    def test_wizard_finish_completes_onboarding_and_starts_once(self) -> None:
        from breakkeeper.wizard import FirstRunWizard

        class Value:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        saved = []
        starts = []
        background_starts = []
        app = SimpleNamespace(
            config={
                "autorun": {"enabled": False, "start_timer_on_launch": True},
                "behavior": {"eye_care_enabled": True},
                "appearance": {"app_theme": "light"},
                "presets": {"active": "domyslny"},
                "content": {"tone_mode": "balanced"},
                "gamification": {"points_enabled": True},
                "work_time_minutes": 30,
                "break_time_minutes": 2,
            },
            autorun_manager=SimpleNamespace(
                disable=lambda: AutorunResult(True, "disabled"),
            ),
            config_manager=SimpleNamespace(save=lambda config: saved.append(json.loads(json.dumps(config)))),
            is_break=False,
            work_time_left=0,
            _update_time_displays=lambda: None,
            start_timer=lambda *, show_choice_dialog=True: starts.append(show_choice_dialog),
            start_background_services_if_allowed=lambda: background_starts.append(True),
        )
        wizard = SimpleNamespace(
            app=app,
            autorun_var=Value(False),
            start_timer_on_launch_var=Value(True),
            tone_mode_var=Value("serious"),
            points_enabled_var=Value(False),
            update_checks_var=Value(False),
            theme_var=Value("dark"),
            destroy=lambda: None,
        )

        with mock.patch("breakkeeper.wizard.ctk.set_appearance_mode"):
            FirstRunWizard.finish(wizard)

        self.assertTrue(app.config["onboarding"]["completed"])
        self.assertEqual(app.config["onboarding"]["version"], 5)
        self.assertEqual(app.config["content"]["tone_mode"], "serious")
        self.assertFalse(app.config["gamification"]["points_enabled"])
        self.assertFalse(app.config["network"]["update_checks_enabled"])
        self.assertTrue(app.config["behavior"]["eye_care_enabled"])
        self.assertEqual(app.config["appearance"]["app_theme"], "dark")
        self.assertEqual(saved[0]["appearance"]["app_theme"], "dark")
        self.assertEqual(len(saved), 1)
        self.assertEqual(starts, [False])
        self.assertEqual(background_starts, [True])

    def test_points_visibility_hides_only_level_container(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeFrame:
            def __init__(self) -> None:
                self.manager = "pack"

            def winfo_manager(self) -> str:
                return self.manager

            def pack_forget(self) -> None:
                self.manager = ""

            def pack(self, **_kwargs) -> None:
                self.manager = "pack"

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {"gamification": {"points_enabled": False}}
        app.gamification_frame = FakeFrame()
        app.stats_insight_lbl = object()

        app._apply_points_visibility()
        self.assertEqual(app.gamification_frame.manager, "")

        app.config["gamification"]["points_enabled"] = True
        app._apply_points_visibility()
        self.assertEqual(app.gamification_frame.manager, "pack")

    def test_tone_labels_round_trip_and_fall_back_safely(self) -> None:
        from breakkeeper import ui as ui_module

        for mode, label in ui_module.TONE_LABELS.items():
            self.assertEqual(ui_module.tone_mode_label(mode), label)
            self.assertEqual(ui_module.tone_mode_from_label(label), mode)
        self.assertEqual(ui_module.tone_mode_label("invalid"), "Lekko i po ludzku")
        self.assertEqual(ui_module.tone_mode_from_label("invalid"), "balanced")

    def test_manual_start_panel_preference_is_validated_and_round_trips(self) -> None:
        from breakkeeper import ui as ui_module

        for mode, label in ui_module.PANEL_AFTER_START_LABELS.items():
            self.assertEqual(ui_module.panel_after_start_label(mode), label)
            self.assertEqual(ui_module.panel_after_start_from_label(label), mode)
        self.assertEqual(validate_config({"appearance": {"panel_after_manual_start": "hide"}})["appearance"]["panel_after_manual_start"], "hide")
        self.assertEqual(validate_config({"appearance": {"panel_after_manual_start": "invalid"}})["appearance"]["panel_after_manual_start"], "hide")

    def test_hide_after_start_keeps_panel_when_tray_is_unavailable(self) -> None:
        from breakkeeper import ui as ui_module

        calls: list[str] = []
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.tray_icon = None
        app._notify_tray_unavailable = lambda: calls.append("notice")
        app.minimize_to_tray = lambda: calls.append("hide")

        app._hide_panel_after_start()

        self.assertEqual(calls, ["notice"])

    def test_break_and_overlay_cleanup_release_widget_image_references(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeWindow:
            def __init__(self) -> None:
                self.exists = True
                self.destroyed = False

            def winfo_exists(self) -> bool:
                return self.exists

            def grab_release(self) -> None:
                return None

            def destroy(self) -> None:
                self.exists = False
                self.destroyed = True

        break_window = FakeWindow()
        overlay = FakeWindow()
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.break_windows = [break_window]
        app.main_break_window = break_window
        app._logo_image_refs = [object()]
        app._background_refs = [object()]
        app.overlay_windows = [overlay]

        app._close_break_windows()
        app._destroy_overlay(overlay)

        self.assertTrue(break_window.destroyed)
        self.assertEqual(app.break_windows, [])
        self.assertIsNone(app.main_break_window)
        self.assertEqual(app._logo_image_refs, [])
        self.assertEqual(app._background_refs, [])
        self.assertTrue(overlay.destroyed)
        self.assertEqual(app.overlay_windows, [])

    def test_advanced_settings_keep_brand_material_frequency_visible(self) -> None:
        source = (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8")

        self.assertIn('self.brand_ad_frequency_var = ctk.StringVar', source)
        self.assertIn('"Pokazuj materiały co ile przerw"', source)
        self.assertIn('candidate["brand_ad_frequency"] = max(0, min(999', source)

    def test_brand_profile_migrates_legacy_cache_without_identity_or_legal_overrides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            user_file = Path(tmp) / "brand_profile.yaml"
            user_file.write_text(
                "app_name: Fałszywa aplikacja\n"
                "brand_name: Desk Tigers\n"
                "domain: example.com\n"
                "logo_file: fake.png\n"
                "homepage_url: https://eplecy.pl/rebrand\n"
                "app_version: 99.0.0\n"
                "copy:\n"
                "  educational_disclaimer: Fałszywy disclaimer\n"
                "  mdr_disclaimer: Brak ostrzeżenia\n",
                encoding="utf-8",
            )
            brand = BrandProfileManager(user_file).load()
            migrated = yaml.safe_load(user_file.read_text(encoding="utf-8"))

        self.assertEqual(brand.app_name, "Przerywnik")
        self.assertEqual(brand.brand_name, "eplecy.pl")
        self.assertEqual(brand.data["domain"], "eplecy.pl")
        self.assertEqual(brand.logo_file, "eplecy_logo_pion.png")
        self.assertEqual(brand.homepage_url, "https://eplecy.pl/rebrand")
        self.assertEqual(brand.app_version, APP_VERSION)
        self.assertNotEqual(brand.copy("educational_disclaimer"), "Fałszywy disclaimer")
        self.assertNotEqual(brand.copy("mdr_disclaimer"), "Brak ostrzeżenia")
        self.assertEqual(migrated["brand_name"], "eplecy.pl")

    def test_brand_profile_exposes_project_url_for_tracking(self) -> None:
        brand = BrandProfile({"project_url": "https://eplecy.pl/przerywnik"})

        self.assertEqual(brand.project_url, "https://eplecy.pl/przerywnik")

    def test_remote_brand_payload_has_strict_presentation_allowlist(self) -> None:
        safe = sanitize_remote_brand_payload(
            {
                "homepage_url": "https://eplecy.pl",
                "logo_file": "new-logo.png",
                "app_version": "99.0.0",
                "app_name": "Fałszywa aplikacja",
                "brand_name": "Inna marka",
                "domain": "example.com",
                "copy": {"educational_disclaimer": "Niepotrzebny"},
            },
            ["eplecy.pl"],
        )
        unsafe_url = sanitize_remote_brand_payload(
            {"homepage_url": "https://example.com", "logo_file": "new-logo.png"},
            ["eplecy.pl"],
        )

        self.assertEqual(safe, {"homepage_url": "https://eplecy.pl"})
        self.assertEqual(unsafe_url, {})

    def test_brand_profile_ignores_invalid_colors(self) -> None:
        brand = BrandProfile({"colors": {"primary": "not-a-color", "accent": "#123456"}})
        clean = sanitize_remote_brand_payload(
            {"homepage_url": "https://eplecy.pl", "colors": {"primary": "nope", "accent": "#123456"}, "copy": {"x": "a" * 500}},
            ["eplecy.pl"],
        )

        self.assertEqual(brand.color("primary"), "#2ecc71")
        self.assertEqual(brand.color("accent"), "#123456")
        self.assertEqual(clean["colors"], {"accent": "#123456"})
        self.assertNotIn("copy", clean)

    def test_stats_normalization_survives_corrupt_local_file_shape(self) -> None:
        stats = normalize_stats(
            {
                "days_used": "bad",
                "break_day_streak": "4",
                "total_breaks_completed": "7",
                "milestone_ids_shown": "not-list",
                "daily": ["bad"],
                "weekly": {"2026-W19": {"breaks_completed": "3", "minutes": "x"}},
            }
        )

        self.assertEqual(stats["days_used"], 0)
        self.assertEqual(stats["break_day_streak"], 4)
        self.assertEqual(stats["total_breaks_completed"], 7)
        self.assertEqual(stats["milestone_ids_shown"], [])
        self.assertEqual(stats["daily"], {})
        self.assertEqual(stats["weekly"]["2026-W19"]["breaks_completed"], 3)
        self.assertEqual(stats["weekly"]["2026-W19"]["minutes"], 0)

    def test_dashboard_summary_builds_weekly_goal_and_rhythm_level(self) -> None:
        stats = {
            "daily": {"2026-05-09": {"breaks_completed": 2, "minutes": 4, "snoozes": 0}},
            "weekly": {"2026-W19": {"breaks_completed": 8, "minutes": 16, "snoozes": 1}},
            "monthly": {"2026-05": {"breaks_completed": 20, "minutes": 40, "snoozes": 2}},
            "total_breaks_completed": 8,
            "total_breaks_started": 10,
            "total_break_minutes": 16,
            "best_streak": 3,
            "current_streak": 2,
            "break_day_streak": 2,
            "best_break_day_streak": 3,
        }

        summary = dashboard_summary(stats, weekly_goal=10, clock=dt.datetime(2026, 5, 9, 12, 0))

        self.assertEqual(summary["today"]["breaks_completed"], 2)
        self.assertEqual(summary["week_left"], 2)
        self.assertAlmostEqual(summary["week_progress"], 0.8)
        self.assertAlmostEqual(summary["completion_rate"], 0.8)
        self.assertEqual(summary["break_day_streak"], 2)
        self.assertGreater(rhythm_points(stats), 0)
        self.assertTrue(summary["level_name"])
        self.assertTrue(summary["insight"])

    def test_points_ignore_share_exports_and_use_break_day_streak(self) -> None:
        stats = {
            "total_breaks_completed": 2,
            "total_break_seconds": 120,
            "best_streak": 99,
            "best_break_day_streak": 3,
            "exported_share_cards": 0,
        }
        points_before_share = rhythm_points(stats)
        stats["exported_share_cards"] = 50

        self.assertEqual(points_before_share, 2 * 3 + 2 + 3 * 6)
        self.assertEqual(rhythm_points(stats), points_before_share)

    def test_completion_rate_never_exceeds_one_and_ignores_natural_breaks(self) -> None:
        stats = {
            "total_breaks_started": 2,
            "scheduled_breaks_completed": 3,
            "total_breaks_completed": 8,
            "natural_breaks_completed": 5,
        }

        summary = dashboard_summary(stats, clock=dt.datetime(2026, 5, 9, 12, 0))

        self.assertEqual(summary["completion_rate"], 1.0)

    def test_safe_monitor_fallback_survives_screeninfo_failure(self) -> None:
        from breakkeeper import ui as ui_module

        original_get_monitors = ui_module.get_monitors

        class DummyRoot:
            def winfo_screenwidth(self) -> int:
                return 1280

            def winfo_screenheight(self) -> int:
                return 720

        try:
            ui_module.get_monitors = lambda: []
            monitors = ui_module.get_safe_monitors(DummyRoot())
        finally:
            ui_module.get_monitors = original_get_monitors

        self.assertEqual(len(monitors), 1)
        self.assertEqual(monitors[0].width, 1280)
        self.assertTrue(ui_module.is_primary_monitor(monitors[0], 0, monitors))

    def test_break_layout_metrics_scale_for_small_and_4k_screens(self) -> None:
        from types import SimpleNamespace
        from breakkeeper import ui as ui_module

        small = ui_module.break_layout_metrics(SimpleNamespace(width=800, height=600))
        large = ui_module.break_layout_metrics(SimpleNamespace(width=3840, height=2160))

        self.assertLess(small["title_font"], large["title_font"])
        self.assertLess(small["timer_font"], large["timer_font"])
        self.assertLessEqual(small["content_width"], 752)
        self.assertGreaterEqual(small["content_height"], 500)
        self.assertGreaterEqual(large["content_width"], 1400)
        self.assertLessEqual(large["content_width"], 1500)
        self.assertGreaterEqual(large["gap_xlarge"], 50)

    def test_feed_error_preserves_last_good_remote_content(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeQuoteRepo:
            def __init__(self) -> None:
                self.calls = 0

            def set_remote_quotes(self, _quotes) -> None:
                self.calls += 1

        class FakeLabel:
            def __init__(self) -> None:
                self.text = ""

            def configure(self, **kwargs) -> None:
                self.text = kwargs.get("text", self.text)

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.quote_repo = FakeQuoteRepo()
        app.remote_materials = [{"id": "old"}]
        app.high_priority_messages = [{"id": "old-high"}]
        app.update_lbl = FakeLabel()

        app._apply_feed_result(FeedResult(error="network"))

        self.assertEqual(app.quote_repo.calls, 0)
        self.assertEqual(app.remote_materials, [{"id": "old"}])
        self.assertEqual(app.high_priority_messages, [{"id": "old-high"}])
        self.assertEqual(app.update_lbl.text, "")

    def test_forced_break_overlay_never_selects_remote_high_priority_message(self) -> None:
        source = (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8")

        self.assertIn("self.current_high_priority = None", source)
        self.assertNotIn('url, "break_high_priority"', source)
        self.assertNotIn('text=high.get("text", "")', source)

    def test_brand_nudge_unlocks_after_onboarding_and_respects_checklist_setting(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeStats:
            def __init__(self, started: int) -> None:
                self.started = started

            def snapshot(self) -> dict:
                return {"total_breaks_started": self.started}

        class FakeBrand:
            checklist_url = "https://eplecy.pl/checklista"
            product_url = "https://eplecy.pl/koszulka"
            homepage_url = "https://eplecy.pl"
            project_url = "https://eplecy.pl/przerywnik"

        class FakeQuoteRepo:
            brand_nudges = []

            def next_brand_nudge(self, _started):
                return None

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.remote_materials = []
        app.current_quote = {
            "brand_nudge": {
                "id": "checklista",
                "text": "Chcesz ustawić biurko raz, a dobrze?",
                "action_text": "Odbierz checklistę",
                "action_link_key": "checklist_url",
                "content_kind": "education",
                "min_breaks_started": 13,
            }
        }
        app.config = {"appearance": {"checklist_received": False, "show_checklist": True}}
        app.stats = FakeStats(5)
        app.brand = FakeBrand()
        app.quote_repo = FakeQuoteRepo()

        locked = app._select_brand_nudge()
        app.stats = FakeStats(14)
        unlocked = app._select_brand_nudge()
        app.config["appearance"]["checklist_received"] = True
        app.stats = FakeStats(18)
        hidden = app._select_brand_nudge()

        self.assertIsNone(locked)
        self.assertEqual(unlocked["action_link"], "https://eplecy.pl/checklista")
        self.assertIsNone(hidden)

    def test_branding_materials_and_remote_content_have_independent_controls(self) -> None:
        from breakkeeper import ui as ui_module

        self.assertEqual(ui_module.brand_material_kind({"text": "Spokojny materiał"}), "education")
        self.assertEqual(ui_module.brand_material_kind({"action_link_key": "product_url"}), "promotion")
        self.assertEqual(ui_module.brand_material_kind({"requires_mdr": True}), "promotion")
        self.assertEqual(
            ui_module.brand_material_kind({"content_kind": "education", "requires_mdr": True}),
            "promotion",
        )
        self.assertEqual(
            ui_module.brand_material_kind(
                {"content_kind": "education", "action_link_key": "product_url"}
            ),
            "promotion",
        )
        self.assertEqual(
            ui_module.brand_material_kind({"_remote_material": True, "text": "Nieopisany materiał"}),
            "promotion",
        )
        self.assertEqual(
            ui_module.brand_material_kind(
                {"_remote_material": True, "content_kind": "education", "text": "Ćwiczenie"}
            ),
            "education",
        )
        self.assertTrue(ui_module.should_fetch_remote_content(validate_config({})))
        self.assertTrue(
            ui_module.should_fetch_remote_content(
                validate_config({"content": {"remote_content_enabled": True}})
            )
        )
        self.assertFalse(ui_module.should_check_updates_automatically(validate_config({})))
        completed = validate_config({"onboarding": {"completed": True}})
        self.assertTrue(ui_module.should_check_updates_automatically(completed))
        completed["network"]["update_checks_enabled"] = False
        self.assertFalse(ui_module.should_check_updates_automatically(completed))

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {
            "content": {
                "educational_materials_enabled": True,
                "promotional_materials_enabled": False,
                "remote_content_enabled": True,
            },
            "appearance": {"checklist_received": False, "show_checklist": True},
        }
        app.brand = BrandProfile({})
        education = {"id": "edu", "text": "Materiał", "min_breaks_started": 0}
        promotion = {"id": "product", "text": "Produkt", "action_link_key": "product_url"}
        remote_unknown = app._material_to_nudge({"id": "remote", "text": "Nowa oferta"})
        remote_education = app._material_to_nudge(
            {"id": "remote-edu", "text": "Ćwiczenie", "content_kind": "education"}
        )

        self.assertIsNotNone(app._prepare_brand_nudge(education, 10))
        self.assertIsNone(app._prepare_brand_nudge(promotion, 10))
        self.assertIsNone(app._prepare_brand_nudge(remote_unknown, 10))
        self.assertIsNotNone(app._prepare_brand_nudge(remote_education, 10))
        app.config["content"]["educational_materials_enabled"] = False
        app.config["content"]["promotional_materials_enabled"] = True
        self.assertIsNone(app._prepare_brand_nudge(education, 10))
        self.assertIsNotNone(app._prepare_brand_nudge(promotion, 10))

    def test_brand_material_is_selected_at_most_once_per_break(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeRepo:
            brand_nudges = [{"id": "one"}, {"id": "two"}]

            def __init__(self) -> None:
                self.calls = 0

            def next_brand_nudge(self, _started):
                self.calls += 1
                return {
                    "id": f"nudge-{self.calls}",
                    "text": f"Materiał {self.calls}",
                    "content_kind": "education",
                }

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.stats = SimpleNamespace(snapshot=lambda: {"total_breaks_started": 6})
        app.config = {
            "brand_ad_frequency": 4,
            "content": {
                "educational_materials_enabled": True,
                "promotional_materials_enabled": False,
            },
            "appearance": {"checklist_received": False, "show_checklist": True},
        }
        app.current_quote = {}
        app.remote_materials = []
        app.quote_repo = FakeRepo()
        app.brand = BrandProfile({})

        first = app._select_brand_nudge()
        second = app._select_brand_nudge()

        self.assertIs(first, second)
        self.assertEqual(first["id"], "nudge-1")
        self.assertEqual(app.quote_repo.calls, 1)

    def test_promotional_quote_is_skipped_when_promotions_are_disabled(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeRepo:
            def __init__(self) -> None:
                self.items = [
                    {"text": "Produkt", "action_link_key": "product_url"},
                    {"text": "Zwykła przerwa"},
                ]
                self.index = 0

            def all_quotes(self):
                return self.items

            def next_quote(self, _started):
                item = self.items[self.index % len(self.items)]
                self.index += 1
                return item

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {"content": {"promotional_materials_enabled": False}}
        app.stats = SimpleNamespace(snapshot=lambda: {"total_breaks_started": 10})
        app.quote_repo = FakeRepo()

        selected = app._select_primary_quote()

        self.assertEqual(selected["text"], "Zwykła przerwa")

    def test_tray_unavailable_notice_is_non_crashing(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeLabel:
            def __init__(self) -> None:
                self.text = ""

            def configure(self, **kwargs) -> None:
                self.text = kwargs.get("text", self.text)

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.status_lbl = FakeLabel()

        app._notify_tray_unavailable()

        self.assertIn("Zasobnik systemowy", app.status_lbl.text)

    def test_break_link_open_sets_feedback_without_losing_focus_flow(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeLabel:
            def __init__(self) -> None:
                self.text = ""

            def winfo_exists(self) -> bool:
                return True

            def config(self, **kwargs) -> None:
                self.text = kwargs.get("text", self.text)

        class FakeRoot:
            def __init__(self) -> None:
                self.after_calls = []

            def after(self, ms, callback) -> None:
                self.after_calls.append((ms, callback.__name__))

        class FakeBreakWindow:
            def winfo_exists(self) -> bool:
                return True

        original_open = ui_module.webbrowser.open
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.root = FakeRoot()
        app.is_break = True
        app.break_windows = [FakeBreakWindow()]
        app.main_break_window = app.break_windows[0]
        app.link_feedback_lbl = FakeLabel()
        try:
            ui_module.webbrowser.open = lambda url: True
            app._open_link_safe("https://eplecy.pl")
        finally:
            ui_module.webbrowser.open = original_open

        self.assertIn("Link otwarty", app.link_feedback_lbl.text)
        self.assertEqual(
            [delay for delay, _callback in app.root.after_calls],
            [250, 900, 1800],
        )

    def test_link_open_outside_break_uses_panel_feedback_without_refocus(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeLabel:
            def __init__(self) -> None:
                self.text = ""

            def winfo_exists(self) -> bool:
                return True

            def configure(self, **kwargs) -> None:
                self.text = kwargs.get("text", self.text)

        original_open = ui_module.webbrowser.open
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.is_break = False
        app.status_lbl = FakeLabel()
        try:
            ui_module.webbrowser.open = lambda url: True
            app._open_link_safe("https://eplecy.pl")
        finally:
            ui_module.webbrowser.open = original_open

        self.assertIn("Otworzyłem stronę aplikacji", app.status_lbl.text)

    def test_refocus_prefers_main_break_window_over_first_overlay(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeWindow:
            def __init__(self, name: str) -> None:
                self.name = name
                self.calls = []

            def winfo_exists(self) -> bool:
                return True

            def attributes(self, *args) -> None:
                self.calls.append(("attributes", args))

            def lift(self) -> None:
                self.calls.append(("lift", ()))

            def focus_force(self) -> None:
                self.calls.append(("focus_force", ()))

            def grab_set(self) -> None:
                self.calls.append(("grab_set", ()))

        app = object.__new__(ui_module.BreakEnforcerApp)
        side_overlay = FakeWindow("side")
        main = FakeWindow("main")
        app.break_windows = [side_overlay, main]
        app.main_break_window = main

        ui_module.BreakEnforcerApp._refocus_break_window(app)

        self.assertEqual(side_overlay.calls, [])
        self.assertIn(("focus_force", ()), main.calls)
        self.assertIn(("grab_set", ()), main.calls)

    def test_tracked_url_adds_campaign_to_plain_brand_links(self) -> None:
        from breakkeeper import ui as ui_module

        app = object.__new__(ui_module.BreakEnforcerApp)
        url = app._tracked_url("https://eplecy.pl/przerywnik", "header_version")

        self.assertIn("utm_source=przerywnik", url)
        self.assertIn("utm_medium=app", url)
        self.assertIn("utm_campaign=header_version", url)

    def test_tray_status_text_reflects_work_and_break_time(self) -> None:
        from breakkeeper import ui as ui_module

        self.assertEqual(ui_module.format_clock(65), "01:05")
        self.assertEqual(ui_module.format_break_credit(20), "20 sek")
        self.assertEqual(ui_module.format_break_credit(120), "2 min")
        self.assertEqual(ui_module.tray_status_text(True, False, 125, 0), "Do przerwy: 02:05")
        self.assertEqual(ui_module.tray_status_text(True, True, 0, 9), "Przerwa trwa: 00:09")
        self.assertEqual(ui_module.tray_status_text(True, True, 0, 0, True), "Przerwa gotowa: wciśnij ENTER")
        self.assertEqual(ui_module.tray_status_text(False, False, 0, 0), "Zacznij pracę")
        self.assertEqual(ui_module.app_theme_mode("light"), "Light")
        self.assertEqual(ui_module.app_theme_from_label("Ciemny"), "dark")
        self.assertTrue(ui_module.is_allowed_background_image(r"C:\tmp\tlo.webp"))
        self.assertFalse(ui_module.is_allowed_background_image(r"C:\tmp\tlo.exe"))

    def test_native_tray_menu_preserves_dynamic_labels_without_pystray(self) -> None:
        dynamic = MenuItem(lambda _item: "Rytm & przerwy", None, enabled=False)
        menu = Menu(
            dynamic,
            Menu.SEPARATOR,
            MenuItem("Pokaż panel", lambda _icon, _item: None, default=True),
        )

        self.assertEqual(dynamic.label(), "Rytm && przerwy")
        self.assertEqual(len(menu.items), 3)
        self.assertEqual(signed_word(0xFFFF), -1)
        self.assertEqual(signed_word(0x7FFF), 32767)
        self.assertNotIn("pystray", (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8"))
        tray_source = (APP_DIR / "breakkeeper" / "native_tray.py").read_text(encoding="utf-8")
        self.assertIn('RegisterWindowMessageW("TaskbarCreated")', tray_source)
        self.assertIn("NIM_SETFOCUS", tray_source)

    def test_duplicate_break_completion_is_ignored_after_state_closes(self) -> None:
        from breakkeeper import ui as ui_module

        class FailingStats:
            def mark_break_completed(self, _seconds):
                raise AssertionError("closed break must not write stats")

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.is_break = False
        app.stats = FailingStats()

        ui_module.BreakEnforcerApp._complete_break(app)

    def test_runtime_scheduler_keeps_only_one_pending_tick(self) -> None:
        from breakkeeper import ui as ui_module

        class Root:
            def __init__(self) -> None:
                self.calls = []

            def after(self, delay, callback):
                self.calls.append((delay, callback))
                return f"after-{len(self.calls)}"

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.root = Root()
        app._closing = False
        app._tick_after_id = None

        app._schedule_tick()
        app._schedule_tick()

        self.assertEqual(len(app.root.calls), 1)

    def test_break_due_auto_completes_without_keyboard_action(self) -> None:
        from breakkeeper import ui as ui_module

        calls: list[str] = []
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.break_time_left = 10
        app.timer_engine = SimpleNamespace(remaining_seconds=lambda: 0)
        app.update_break_ui = lambda: calls.append("render")
        app._update_time_displays = lambda: calls.append("status")
        app._complete_break = lambda: calls.append("complete")

        app._handle_break_tick([TimerEvent.BREAK_DUE])

        self.assertEqual(app.break_time_left, 0)
        self.assertEqual(calls, ["render", "status", "complete"])

    def test_break_return_state_has_no_blink_loop(self) -> None:
        source = (APP_DIR / "breakkeeper" / "ui.py").read_text(encoding="utf-8")

        self.assertNotIn("def _blink_instruction", source)
        self.assertNotIn("after(650", source)

    def test_delayed_tick_shows_only_nearest_crossed_notification(self) -> None:
        from breakkeeper import ui as ui_module

        shown = []
        app = object.__new__(ui_module.BreakEnforcerApp)
        app.config = {"work_time_minutes": 30, "notifications_seconds_before": [1200, 600, 180, 30],
                      "behavior": {"protected_apps_enabled": False}}
        app.show_notification = shown.append

        app._show_crossed_notification(700, 10)

        self.assertEqual(shown, [30])

    def test_main_window_and_stats_layout_scale_without_stretched_cards(self) -> None:
        from breakkeeper import ui as ui_module

        small_width, small_height = ui_module.app_window_size(800, 600)
        large_width, large_height = ui_module.app_window_size(3840, 2160)

        self.assertLessEqual(small_width, 760)
        self.assertLessEqual(small_height, 560)
        self.assertEqual((large_width, large_height), (660, 820))
        self.assertEqual(ui_module.stats_card_columns(480), 1)
        self.assertEqual(ui_module.stats_card_columns(620), 2)
        self.assertEqual(ui_module.stats_card_columns(760), 3)
        self.assertEqual(ui_module.stats_card_columns(900), 4)
        self.assertEqual(ui_module.stats_content_width(1600), ui_module.APP_MAX_CONTENT_WIDTH)

    def test_force_break_now_uses_normal_break_flow(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeLabel:
            def __init__(self) -> None:
                self.text = ""

            def configure(self, **kwargs) -> None:
                self.text = kwargs.get("text", self.text)

        app = object.__new__(ui_module.BreakEnforcerApp)
        app.is_break = False
        app.is_running = False
        app.is_test_break = True
        app.work_time_left = 123
        app.break_time_left = 0
        app._break_ready_to_return = False
        app.tray_icon = None
        app.status_lbl = FakeLabel()
        app.triggered = False
        app._sync_status_buttons = lambda: None
        app._update_time_displays = lambda: None
        app._tray_title_text = lambda: "Przerywnik"
        app.trigger_break = lambda: setattr(app, "triggered", True)

        ui_module.BreakEnforcerApp.force_break_now(app)

        self.assertTrue(app.is_running)
        self.assertFalse(app.is_test_break)
        self.assertEqual(app.work_time_left, 0)
        self.assertTrue(app.triggered)
        self.assertEqual(app.status_lbl.text, "")

    def test_entry_undo_helper_restores_previous_value(self) -> None:
        from breakkeeper import ui as ui_module

        class FakeOwner:
            def __init__(self) -> None:
                self.value = "now"

            def delete(self, _start, _end) -> None:
                self.value = ""

            def insert(self, _index, value) -> None:
                self.value = value

        class FakeWidget:
            pass

        app = object.__new__(ui_module.BreakEnforcerApp)
        widget = FakeWidget()
        owner = FakeOwner()
        widget._breakkeeper_undo_stack = ["before"]
        widget._breakkeeper_entry_owner = owner

        handled = app._undo_entry_widget(widget)

        self.assertTrue(handled)
        self.assertEqual(owner.value, "before")
        self.assertEqual(widget._breakkeeper_last_value, "before")

    def test_share_card_exports_private_png(self) -> None:
        brand = BrandProfile(
            {
                "app_name": "Przerywnik",
                "brand_name": "eplecy.pl",
                "homepage_url": "https://eplecy.pl",
                "colors": {
                    "background": "#050505",
                    "primary": "#2ecc71",
                    "text": "#ffffff",
                    "muted": "#aaaaaa",
                },
            }
        )
        stats = {
            "weekly": {},
            "current_streak": 2,
            "total_breaks_completed": 12,
        }

        path = export_share_card(stats, brand)

        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".png")

    def test_share_text_uses_private_stats_and_clean_project_link(self) -> None:
        brand = BrandProfile(
            {
                "project_url": "https://eplecy.pl/przerywnik",
                "app_name": "Przerywnik",
                "brand_name": "eplecy.pl",
            }
        )
        stats = {
            "weekly": {},
            "current_streak": 4,
            "total_breaks_completed": 22,
        }

        text = build_share_text(stats, brand)

        self.assertTrue(text.startswith("Mam całkiem niezły sposób na oderwanie się od ekranu."))
        self.assertIn("Darmowa apka na Windows (bez konta): eplecy.pl/przerywnik", text)
        self.assertEqual(len(text.split("\n\n")), 4)
        self.assertEqual(text.split("\n\n")[-1], "Polecam")
        self.assertNotIn("22", text)

    def test_share_text_preserves_real_zero_stats(self) -> None:
        brand = BrandProfile(
            {
                "project_url": "https://eplecy.pl/przerywnik",
                "app_name": "Przerywnik",
                "brand_name": "eplecy.pl",
            }
        )

        text = build_share_text({"weekly": {}, "total_breaks_completed": 0}, brand)

        self.assertEqual(text, (
            "Mam całkiem niezły sposób na oderwanie się od ekranu.\n\n"
            "Zamiast kolejnego powiadomienia, które łatwo zignorować, mój komputer po prostu "
            "wrzuca na chwilę przerwę na ekran i czeka, aż wrócę.\n\n"
            "Darmowa apka na Windows (bez konta): eplecy.pl/przerywnik\n\nPolecam"
        ))
        self.assertIn("eplecy.pl/przerywnik", text)
        self.assertNotIn("utm_", text)

    def test_share_card_survives_long_branding_and_invalid_colors(self) -> None:
        brand = BrandProfile(
            {
                "app_name": "Przerywnik w bardzo dlugiej nazwie miedzynarodowej marki",
                "brand_name": "Bardzo dluga marka po rebrandingu z kampania globalna",
                "homepage_url": "https://eplecy.pl/bardzo-dlugi-adres-kampanii?utm_source=test",
                "colors": {
                    "background": "not-a-color",
                    "primary": "#2ecc71",
                    "text": "also-not-a-color",
                    "muted": "#aaaaaa",
                },
            }
        )
        stats = {
            "weekly": {"2026-W19": {"breaks_completed": 999, "minutes": 1234}},
            "current_streak": 123,
            "total_breaks_completed": 9876,
        }

        path = export_share_card(stats, brand)

        self.assertTrue(path.exists())
        self.assertEqual(path.suffix, ".png")

    def test_release_builder_creates_update_manifest_and_portable_zip(self) -> None:
        tracked_profile_before = (APP_DIR / "brand_profile.yaml").read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            result = build_release(
                ReleaseOptions(
                    version="9.9.9-test",
                    channel="beta",
                    output_dir=Path(tmp),
                    download_base="https://eplecy.pl/przerywnik/releases",
                    release_notes="Usprawniono działanie aplikacji.",
                ),
                app_root=APP_DIR,
            )
            manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))

            with zipfile.ZipFile(result.update_zip.path) as update_archive:
                update_names = set(update_archive.namelist())
            with zipfile.ZipFile(result.portable_zip.path) as portable_archive:
                portable_names = set(portable_archive.namelist())
                packaged_profile = portable_archive.read("Przerywnik/brand_profile.yaml")

        self.assertEqual(manifest["version"], "9.9.9-test")
        self.assertEqual(manifest["package_type"], "zip")
        self.assertEqual(manifest["sha256"], result.update_zip.sha256)
        self.assertTrue(manifest["download_url"].endswith(result.update_zip.path.name))
        self.assertEqual(len(result.update_zip.sha256), 64)
        self.assertIn("przerywnik.pyw", update_names)
        self.assertIn("breakkeeper/__init__.py", update_names)
        self.assertIn("content/pl/ui.json", update_names)
        self.assertIn("Przerywnik/przerywnik.pyw", portable_names)
        self.assertIn("Przerywnik/portable.flag", portable_names)
        self.assertIn("Przerywnik/sbom.cdx.json", portable_names)
        self.assertIn("Przerywnik/THIRD_PARTY_NOTICES.md", portable_names)
        self.assertIn("Przerywnik/requirements-lock.txt", portable_names)
        self.assertTrue(any(name.startswith("Przerywnik/third_party_licenses/") for name in portable_names))
        self.assertEqual(yaml.safe_load(packaged_profile)["app_version"], "9.9.9-test")
        self.assertEqual((APP_DIR / "brand_profile.yaml").read_bytes(), tracked_profile_before)
        self.assertFalse(any(name.startswith("../") or "/../" in name for name in update_names))
        self.assertFalse(any(".venv" in name or ".runtime" in name or "__pycache__" in name for name in update_names))

    def test_release_builder_refuses_overwrite_and_has_no_raw_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            options = ReleaseOptions(version="9.9.8-test", output_dir=Path(tmp), channel="beta")
            build_release(options, app_root=APP_DIR)
            with self.assertRaises(FileExistsError):
                build_release(options, app_root=APP_DIR)

        builder_source = (APP_DIR / "scripts" / "build_release.py").read_text(encoding="utf-8")
        self.assertNotIn("rmtree(", builder_source)
        self.assertNotIn(".unlink(", builder_source)
        self.assertIn('"--exclude-module=pip_system_certs"', builder_source)
        self.assertIn('"--exclude-module=requests"', builder_source)

    def test_installer_contract_is_per_user_versioned_and_manifested(self) -> None:
        installer_source = (APP_DIR / "installer" / "Przerywnik.iss").read_text(encoding="utf-8")
        self.assertIn("PrivilegesRequired=lowest", installer_source)
        self.assertIn("DefaultDirName={code:DefaultInstallDir}", installer_source)
        self.assertIn(r"Result := ExpandConstant('{localappdata}\Programs\Przerywnik')", installer_source)
        self.assertIn("'InstallLocation', PreviousDir", installer_source)
        self.assertIn("ArchitecturesAllowed=x64compatible", installer_source)
        self.assertIn("CloseApplicationsFilter=Przerywnik.exe", installer_source)
        self.assertIn("SignTool={#AuthenticodeSignTool}", installer_source)
        self.assertIn("SignedUninstaller=yes", installer_source)
        self.assertIn("ignoreversion signcheck", installer_source)
        self.assertNotIn("PrivilegesRequired=admin", installer_source)

        manifest = build_manifest(
            ReleaseOptions(version="1.0.0-beta.1", output_dir=Path("dist"), channel="beta"),
            ReleaseArtifact("installer", Path("Przerywnik-Setup-1.0.0-beta.1.exe"), "a" * 64, 123),
        )
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["release_pack_id"], "przerywnik-beta-windows-x64-1.0.0-beta.1")
        self.assertEqual(manifest["platform"], "windows-x64")
        self.assertEqual(manifest["package_type"], "installer")
        self.assertIn("/wp-content/uploads/przerywnik-releases/", manifest["download_url"])
        self.assertIn('#define ProjectUrl "https://eplecy.pl/przerywnik/"', installer_source)

        with self.assertRaisesRegex(ValueError, "Identyfikator paczki"):
            build_manifest(
                ReleaseOptions(
                    version="1.0.0-beta.1",
                    output_dir=Path("dist"),
                    channel="beta",
                    release_pack_id="BAD ID",
                ),
                ReleaseArtifact("installer", Path("Przerywnik-Setup-1.0.0-beta.1.exe"), "a" * 64, 123),
            )

        with tempfile.TemporaryDirectory() as tmp:
            fake_iscc = Path(tmp) / "ISCC.exe"
            fake_iscc.touch()
            self.assertEqual(find_iscc(fake_iscc), fake_iscc.resolve())

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "build_exe"):
                build_release(
                    ReleaseOptions(
                        version="1.0.0-beta.1",
                        channel="beta",
                        output_dir=Path(tmp),
                        build_installer=True,
                    ),
                    app_root=APP_DIR,
                )

        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "Authenti"):
                build_release(
                    ReleaseOptions(
                        version="1.0.0",
                        output_dir=Path(tmp),
                        channel="stable",
                        build_exe=True,
                    ),
                    app_root=APP_DIR,
                )


class BreakKeeperTimerEngineTests(unittest.TestCase):
    class Clock:
        def __init__(self) -> None:
            self.value = 0.0

        def __call__(self) -> float:
            return self.value

        def advance(self, seconds: float) -> None:
            self.value += seconds

    def test_deadline_uses_elapsed_time_not_callback_count(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(10)
        clock.advance(5.2)

        self.assertEqual(engine.remaining_seconds(), 5)
        self.assertNotIn(TimerEvent.WORK_DUE, engine.tick())
        clock.advance(5.0)
        self.assertIn(TimerEvent.WORK_DUE, engine.tick())
        self.assertEqual(engine.remaining_seconds(), 0)

    def test_afk_pause_restores_remaining_from_effective_idle_start(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(20)
        clock.advance(9)
        engine.tick()
        clock.advance(1)
        engine.pause(TimerState.AFK_PAUSED, effective_at=4)

        self.assertEqual(engine.remaining_seconds(), 16)
        self.assertEqual(engine.eye_care_elapsed_seconds, 4)
        clock.advance(100)
        self.assertEqual(engine.remaining_seconds(), 16)
        engine.resume_work()
        clock.advance(6)
        self.assertEqual(engine.remaining_seconds(), 10)

    def test_fullscreen_resume_gets_exact_thirty_seconds(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(1)
        clock.advance(2)
        self.assertIn(TimerEvent.WORK_DUE, engine.tick())
        engine.pause(TimerState.FULLSCREEN_PAUSED)
        clock.advance(50)
        engine.resume_work(delay_seconds=30)

        self.assertEqual(engine.remaining_seconds(), 30)

    def test_flow_postpone_uses_configured_step_and_total_limit(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(1)
        clock.advance(2)

        self.assertEqual(engine.postpone_work(7, 10), 7)
        clock.advance(8)
        self.assertEqual(engine.postpone_work(7, 10), 3)
        self.assertEqual(engine.postpone_work(7, 10), 0)
        self.assertEqual(engine.flow_accumulated_seconds, 10)

    def test_break_state_and_snapshot_restore_are_deterministic(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(40)
        clock.advance(12)
        snapshot = engine.snapshot()
        engine.begin_break(20)
        clock.advance(20)
        self.assertIn(TimerEvent.BREAK_DUE, engine.tick())
        engine.mark_break_ready()
        self.assertEqual(engine.state, TimerState.BREAK_READY)
        engine.restore(snapshot)

        self.assertEqual(engine.state, TimerState.WORKING)
        self.assertEqual(engine.remaining_seconds(), 28)

    def test_eye_care_counts_active_work_only(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(1800)
        clock.advance(600)
        self.assertNotIn(TimerEvent.EYE_CARE_DUE, engine.tick())
        engine.pause(TimerState.AFK_PAUSED)
        clock.advance(3600)
        self.assertNotIn(TimerEvent.EYE_CARE_DUE, engine.tick())
        engine.resume_work()
        clock.advance(600)

        self.assertIn(TimerEvent.EYE_CARE_DUE, engine.tick())

    def test_stop_and_restart_remove_old_deadline(self) -> None:
        clock = self.Clock()
        engine = TimerEngine(clock)
        engine.start_work(5)
        clock.advance(4)
        engine.stop()
        clock.advance(100)
        engine.start_work(30)

        self.assertEqual(engine.remaining_seconds(), 30)
        self.assertNotIn(TimerEvent.WORK_DUE, engine.tick())


class BreakKeeperMigrationTests(unittest.TestCase):
    def test_frozen_entrypoint_never_bootstraps_venv(self) -> None:
        loader = importlib.machinery.SourceFileLoader("przerywnik_entry_test", str(APP_DIR / "przerywnik.pyw"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)

        with mock.patch.object(module.sys, "frozen", True, create=True), mock.patch.object(
            module.subprocess, "check_call"
        ) as check_call, mock.patch.object(module.subprocess, "run") as run:
            module.ensure_venv()

        check_call.assert_not_called()
        run.assert_not_called()

    def test_entrypoint_network_smoke_test_is_https_allowlisted(self) -> None:
        loader = importlib.machinery.SourceFileLoader("przerywnik_network_test", str(APP_DIR / "przerywnik.pyw"))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        response = mock.MagicMock(status=200)
        response.__enter__.return_value = response

        with mock.patch("breakkeeper.networking.open_allowed_https", return_value=response) as open_https:
            result = module.network_smoke_test(
                ["--network-smoke-test", "https://oferta.eplecy.pl/przerywnik/"]
            )

        self.assertEqual(result, 0)
        open_https.assert_called_once()
        self.assertEqual(module.network_smoke_test(["--network-smoke-test"]), 64)

    def test_runtime_dirs_keep_bundle_and_install_separate(self) -> None:
        from breakkeeper.app_paths import resolve_runtime_dirs

        source = Path("C:/src/przerywnik")
        source_resources, source_install = resolve_runtime_dirs(frozen=False, source_dir=source)
        frozen_resources, frozen_install = resolve_runtime_dirs(
            frozen=True,
            executable="C:/Apps/Przerywnik/Przerywnik.exe",
            meipass="C:/Temp/_MEI123",
            source_dir=source,
        )

        self.assertEqual(source_resources, source.resolve())
        self.assertEqual(source_install, source.resolve())
        self.assertEqual(frozen_resources, Path("C:/Temp/_MEI123").resolve())
        self.assertEqual(frozen_install, Path("C:/Apps/Przerywnik").resolve())

    def test_portable_mode_uses_install_dir_not_bundle_dir(self) -> None:
        from breakkeeper.app_paths import is_portable_mode, user_data_dir

        with tempfile.TemporaryDirectory() as tmp:
            install_dir = Path(tmp) / "install"
            bundle_dir = Path(tmp) / "_MEI123"
            install_dir.mkdir()
            bundle_dir.mkdir()
            (bundle_dir / "portable.flag").touch()
            self.assertFalse(is_portable_mode(install_dir))
            (install_dir / "portable.flag").touch()
            self.assertTrue(is_portable_mode(install_dir))
            self.assertEqual(user_data_dir(install_dir), install_dir / "data")

    def test_single_instance_lock_uses_one_fixed_byte(self) -> None:
        from breakkeeper.app_paths import SingleInstanceLock

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "app.lock"
            first = SingleInstanceLock(lock_path)
            second = SingleInstanceLock(lock_path)
            self.assertTrue(first.acquire())
            self.assertFalse(second.acquire())
            self.assertIsNone(second._handle)
            first.release()
            self.assertTrue(second.acquire())
            second.release()

    def test_single_instance_lock_blocks_a_second_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "process.lock"
            holder_code = (
                "import sys; from pathlib import Path; "
                "from breakkeeper.app_paths import SingleInstanceLock; "
                "lock=SingleInstanceLock(Path(sys.argv[1])); "
                "print('LOCKED' if lock.acquire() else 'FAILED', flush=True); "
                "sys.stdin.read(1); lock.release()"
            )
            contender_code = (
                "import sys; from pathlib import Path; "
                "from breakkeeper.app_paths import SingleInstanceLock; "
                "lock=SingleInstanceLock(Path(sys.argv[1])); "
                "acquired=lock.acquire(); "
                "lock.release() if acquired else None; "
                "raise SystemExit(1 if acquired else 0)"
            )
            holder = subprocess.Popen(
                [sys.executable, "-S", "-c", holder_code, str(lock_path)],
                cwd=APP_DIR,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                self.assertEqual(holder.stdout.readline().strip(), "LOCKED")
                contender = subprocess.run(
                    [sys.executable, "-S", "-c", contender_code, str(lock_path)],
                    cwd=APP_DIR,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(contender.returncode, 0, contender.stderr)
            finally:
                holder.communicate(input="x", timeout=10)

    def setUp(self) -> None:
        self.orig_localappdata = os.environ.get("LOCALAPPDATA")
        self.tmp_dir = tempfile.TemporaryDirectory()
        os.environ["LOCALAPPDATA"] = self.tmp_dir.name
        
    def tearDown(self) -> None:
        if self.orig_localappdata is not None:
            os.environ["LOCALAPPDATA"] = self.orig_localappdata
        else:
            os.environ.pop("LOCALAPPDATA", None)
        self.tmp_dir.cleanup()

    def test_migration_no_legacy(self) -> None:
        from breakkeeper.app_paths import user_data_dir
        path = user_data_dir()
        self.assertTrue(path.exists())
        self.assertEqual(path.name, "Przerywnik")
        self.assertFalse((path / "migration_from_wymuszacz_przerw.json").exists())

    def test_migration_from_legacy(self) -> None:
        from breakkeeper.app_paths import user_data_dir
        legacy_dir = Path(self.tmp_dir.name) / "eplecy" / "WymuszaczPrzerw"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "config.yaml").write_text("work_time_minutes: 45", encoding="utf-8")
        (legacy_dir / "stats.json").write_text('{"total_breaks": 10}', encoding="utf-8")
        (legacy_dir / "wymuszacz-przerw.log").write_text("some logs", encoding="utf-8")
        
        path = user_data_dir()
        self.assertTrue(path.exists())
        self.assertTrue((path / "config.yaml").exists())
        self.assertEqual((path / "config.yaml").read_text(encoding="utf-8"), "work_time_minutes: 45")
        self.assertTrue((path / "stats.json").exists())
        self.assertTrue((path / "przerywnik.log").exists())
        self.assertIn("some logs", (path / "przerywnik.log").read_text(encoding="utf-8"))
        self.assertTrue((path / "migration_from_wymuszacz_przerw.json").exists())

    def test_migration_no_overwrite(self) -> None:
        from breakkeeper.app_paths import user_data_dir
        legacy_dir = Path(self.tmp_dir.name) / "eplecy" / "WymuszaczPrzerw"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "config.yaml").write_text("work_time_minutes: 45", encoding="utf-8")
        
        new_dir = Path(self.tmp_dir.name) / "eplecy" / "Przerywnik"
        new_dir.mkdir(parents=True)
        (new_dir / "config.yaml").write_text("work_time_minutes: 25", encoding="utf-8")
        
        path = user_data_dir()
        self.assertEqual((path / "config.yaml").read_text(encoding="utf-8"), "work_time_minutes: 25")

    def test_migration_portable_mode(self) -> None:
        from breakkeeper import app_paths
        tmp_app_dir = tempfile.TemporaryDirectory()
        try:
            (Path(tmp_app_dir.name) / "portable.flag").touch()
            path = app_paths.user_data_dir(Path(tmp_app_dir.name))
            self.assertEqual(path, Path(tmp_app_dir.name) / "data")
            self.assertTrue(path.exists())
        finally:
            tmp_app_dir.cleanup()


class BreakKeeperAutorunTests(unittest.TestCase):
    def test_is_stable_path(self) -> None:
        from breakkeeper.autorun import is_stable_path
        self.assertTrue(is_stable_path(Path("C:/AppData/Local/Programs/Przerywnik/Przerywnik.exe")))
        self.assertTrue(is_stable_path(Path("D:/Program Files/BreakKeeper/app.exe")))
        self.assertFalse(is_stable_path(Path("C:/Users/User/Downloads/app.exe")))
        self.assertFalse(is_stable_path(Path("C:/Users/User/Desktop/app.exe")))
        self.assertFalse(is_stable_path(Path("C:/Users/User/AppData/Local/Temp/zip_extracted/app.exe")))

    def test_expected_command_with_custom_executable(self) -> None:
        from breakkeeper.autorun import AutorunManager
        manager = AutorunManager()
        custom_exe = Path("C:/Custom/Path/app.exe")
        cmd = manager.expected_command(executable=custom_exe)
        self.assertIn('"C:\\Custom\\Path\\app.exe"', cmd)


class BreakKeeperBehaviorTests(unittest.TestCase):
    def test_behavior_config_validation(self) -> None:
        from breakkeeper.config import validate_config
        # Check defaults are validated correctly
        cfg = validate_config({})
        self.assertIn("behavior", cfg)
        self.assertTrue(cfg["behavior"]["afk_enabled"])
        self.assertTrue(cfg["behavior"]["afk_credit_enabled"])
        self.assertEqual(cfg["behavior"]["afk_threshold_minutes"], 10)
        self.assertFalse(cfg["behavior"]["eye_care_enabled"])
        
        # Survives invalid values
        malformed = {
            "behavior": {
                "afk_enabled": "not_a_bool",
                "afk_threshold_minutes": "invalid",
                "flow_max_postpone_total_seconds": "invalid",
                "eye_care_enabled": "invalid"
            }
        }
        cfg2 = validate_config(malformed)
        self.assertTrue(cfg2["behavior"]["afk_enabled"])  # Falls back to default True
        self.assertEqual(cfg2["behavior"]["afk_threshold_minutes"], 10)
        self.assertEqual(cfg2["behavior"]["flow_max_postpone_total_seconds"], 90)  # Falls back to default 90
        self.assertFalse(cfg2["behavior"]["eye_care_enabled"])  # Falls back to False

    def test_eye_care_validation_and_default(self) -> None:
        from breakkeeper.config import validate_config
        cfg = validate_config({"behavior": {"eye_care_enabled": True}})
        self.assertTrue(cfg["behavior"]["eye_care_enabled"])

    def test_presets_validation(self) -> None:
        from breakkeeper.config import validate_config
        cfg = validate_config({"presets": {"active": "pomodoro"}})
        self.assertEqual(cfg["presets"]["active"], "pomodoro")
        
        # Invalid preset fallback
        cfg2 = validate_config({"presets": {"active": "invalid_preset"}})
        self.assertEqual(cfg2["presets"]["active"], "domyslny")

    def test_win_utils_types(self) -> None:
        from breakkeeper.win_utils import get_idle_seconds, is_foreground_window_fullscreen
        # Input age is unknown on unavailable/unsupported session APIs.
        idle = get_idle_seconds()
        self.assertTrue(idle is None or isinstance(idle, float))
        fullscreen = is_foreground_window_fullscreen()
        self.assertIsInstance(fullscreen, bool)


if __name__ == "__main__":
    unittest.main()

