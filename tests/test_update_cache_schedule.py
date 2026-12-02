from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from breakkeeper.networking import open_allowed_https
from breakkeeper.update_checker import UpdateChecker, UpdateInfo
from breakkeeper.update_schedule import UpdateSchedule


class _Response:
    def __init__(self, payload: bytes = b"", *, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.payload = payload
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}
        self.read_limit: int | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def read(self, limit: int) -> bytes:
        self.read_limit = limit
        return self.payload[:limit]


class UpdateCacheScheduleTests(unittest.TestCase):
    ENDPOINT = "https://eplecy.pl/przerywnik/update.json"
    OTHER_ENDPOINT = "https://eplecy.pl/przerywnik/update-backup.json"

    def portable_manifest(self) -> dict:
        payload = self.manifest()
        payload["portable"] = {key: payload[key] for key in ("release_pack_id", "version", "platform", "channel")}
        payload["portable"].update(
            download_url=f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-portable-{payload['version']}.zip",
            sha256="b" * 64, size_bytes=321, inventory_sha256="c" * 64,
        )
        return payload

    def test_same_version_exposes_validated_portable_without_offering_downgrade_or_update(self) -> None:
        checker = UpdateChecker("1.1.0", ["eplecy.pl"])
        info = checker._parse(self.portable_manifest())
        result = checker._select_applicable(info)
        self.assertIsNone(result.info)
        self.assertEqual(result.available_release.portable.version, "1.1.0")
        with self.assertRaises((AttributeError, TypeError)):
            result.available_release.portable.download_url = "https://example.com/file.zip"
        self.assertIsNone(UpdateChecker("1.2.0", ["eplecy.pl"])._select_applicable(info).available_release)

    def test_invalid_optional_portable_never_hides_a_valid_setup_offer(self) -> None:
        checker = UpdateChecker("1.0.0", ["eplecy.pl"])
        for key, value in (("version", "2.0.0"), ("platform", "macos"), ("size_bytes", True),
                           ("sha256", "wrong"), ("inventory_sha256", "wrong"),
                           ("download_url", "https://oferta.eplecy.pl/file.zip"),
                           ("download_url", "https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-portable-1.1.0.zip?extra=1")):
            with self.subTest(key=key, value=value):
                payload = self.portable_manifest()
                payload["portable"][key] = value
                info = checker._parse(payload)
                self.assertIsNotNone(info)
                self.assertIsNone(info.portable)
                self.assertEqual(checker._select_applicable(info).info.version, "1.1.0")

    def test_portable_button_fetches_metadata_first_and_opens_only_validated_zip(self) -> None:
        from breakkeeper.ui import BreakEnforcerApp
        app = object.__new__(BreakEnforcerApp)
        app.portable_download_btn = mock.Mock()
        app.portable_status_lbl = mock.Mock()
        app.check_updates_now = mock.Mock()
        app._open_link_safe = mock.Mock()
        app.open_portable_download()
        app.check_updates_now.assert_called_once()
        app._open_link_safe.assert_not_called()
        release = UpdateChecker("1.0.0", ["eplecy.pl"])._parse(self.portable_manifest())
        app._remember_available_release(release)
        app.open_portable_download()
        app._open_link_safe.assert_called_once_with(release.portable.download_url)
        app._remember_available_release(None)
        app.open_portable_download()
        self.assertEqual(app._open_link_safe.call_count, 1)

    def test_existing_public_beta_policy_is_informational_and_does_not_enable_installation(self) -> None:
        checker = UpdateChecker("1.0.0-beta.9", ["eplecy.pl"])
        payload = self.manifest("1.0.0-beta.10")
        payload["min_supported_version"] = "0.0.0"
        payload["public_beta_policy"] = {"approved": True, "unsigned": True}
        payload.pop("size_bytes")  # Historic manifests remain informational only.
        info = checker._parse(payload)
        self.assertIsNotNone(info)
        self.assertEqual(info.size_bytes, 0)
        from breakkeeper.update_security import UpdateSecurityError, descriptor_from_offer
        with self.assertRaises(UpdateSecurityError):
            descriptor_from_offer(info, checker.current_version, checker.current_channel)

    @staticmethod
    def manifest(version: str = "1.1.0") -> dict:
        channel = "beta" if "-" in version else "stable"
        return {
            "schema_version": 1,
            "release_pack_id": f"przerywnik-{channel}-windows-x64-{version}",
            "version": version,
            "platform": "windows-x64",
            "channel": channel,
            "published_at": "2026-10-20T10:00:00+02:00",
            "severity": "recommended",
            "release_notes": "Zmiany",
            "download_url": f"https://eplecy.pl/przerywnik/Przerywnik-Setup-{version}.exe",
            "sha256": "a" * 64,
            "min_supported_version": "1.0.0",
            "package_type": "installer",
            "size_bytes": 123456,
        }

    def test_valid_200_manifest_is_cached_and_304_revalidates_same_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "update-cache.json"
            payload = json.dumps(self.manifest()).encode()
            first_response = _Response(payload, headers={"Content-Type": "application/json", "ETag": '"release-a"'})
            checker = UpdateChecker("1.0.0", ["eplecy.pl"], cache_path=cache_path)
            with mock.patch("breakkeeper.update_checker.open_allowed_https", return_value=first_response) as open_https:
                result = checker.check_endpoint(self.ENDPOINT)

            self.assertTrue(result.endpoint_valid)
            self.assertEqual(result.info.release_pack_id, self.manifest()["release_pack_id"])
            self.assertEqual(result.info.platform, "windows-x64")
            self.assertEqual(result.info.size_bytes, 123456)
            self.assertEqual(first_response.read_limit, 128_001)
            self.assertIsInstance(result.info, UpdateInfo)
            with self.assertRaises((AttributeError, TypeError)):
                result.info.version = "1.2.0"
            self.assertEqual(open_https.call_args.kwargs["if_none_match"], None)
            self.assertTrue(cache_path.exists())

            second_response = _Response(status=304, headers={"ETag": '"release-a"'})
            restarted = UpdateChecker("1.0.0", ["eplecy.pl"], cache_path=cache_path)
            with mock.patch("breakkeeper.update_checker.open_allowed_https", return_value=second_response) as open_https:
                cached = restarted.check_endpoint(self.ENDPOINT)

            self.assertTrue(cached.endpoint_valid)
            self.assertEqual(cached.info.version, "1.1.0")
            self.assertEqual(open_https.call_args.kwargs["if_none_match"], '"release-a"')

    def test_corrupt_or_missing_cache_never_trusts_304(self) -> None:
        for contents in (b"{broken", b"{}", b"x" * (128 * 1024 + 1)):
            with self.subTest(length=len(contents)), tempfile.TemporaryDirectory() as tmp:
                cache_path = Path(tmp) / "cache.json"
                cache_path.write_bytes(contents)
                response = _Response(status=304)
                checker = UpdateChecker("1.0.0", ["eplecy.pl"], cache_path=cache_path)
                with mock.patch("breakkeeper.update_checker.open_allowed_https", return_value=response) as open_https:
                    result = checker.check_endpoint(self.ENDPOINT)

                self.assertFalse(result.endpoint_valid)
                self.assertIsNone(result.info)
                self.assertIsNone(open_https.call_args.kwargs["if_none_match"])

    def test_new_endpoint_never_receives_another_endpoint_etag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "cache.json"
            cache_path.write_text(json.dumps({
                "schema_version": 1,
                "entries": {self.ENDPOINT: {"manifest": self.manifest(), "etag": '"main"'}},
            }), encoding="utf-8")
            response = _Response(json.dumps(self.manifest("1.2.0")).encode(), headers={"Content-Type": "application/json"})
            checker = UpdateChecker("1.0.0", ["eplecy.pl"], cache_path=cache_path)
            with mock.patch("breakkeeper.update_checker.open_allowed_https", return_value=response) as open_https:
                result = checker.check_endpoint(self.OTHER_ENDPOINT)

            self.assertTrue(result.endpoint_valid)
            self.assertEqual(open_https.call_args.kwargs["if_none_match"], None)
            stored = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertIn(self.ENDPOINT, stored["entries"])
            self.assertIn(self.OTHER_ENDPOINT, stored["entries"])

    def test_old_manifest_has_zero_size_but_strict_fields_and_production_host(self) -> None:
        checker = UpdateChecker("1.0.0", ["eplecy.pl"])
        old = self.manifest()
        del old["size_bytes"]
        info = checker._parse(old)
        self.assertEqual(info.size_bytes, 0)
        self.assertEqual(info.release_pack_id, old["release_pack_id"])
        self.assertFalse(hasattr(info, "__dict__") and info.__dict__.get("required") is None)

        for changed in (
            {**old, "size_bytes": True},
            {**old, "unexpected": "field"},
            {**old, "platform": "windows-arm64"},
            {**old, "download_url": "https://downloads.eplecy.pl/app.exe"},
        ):
            with self.subTest(changed=changed):
                self.assertIsNone(checker._parse(changed))

        with mock.patch("breakkeeper.update_checker.open_allowed_https") as open_https:
            result = checker.check_endpoint("https://oferta.eplecy.pl/przerywnik/update.json")
        self.assertFalse(result.endpoint_valid)
        open_https.assert_not_called()

    def test_legacy_constructor_shape_and_size_zero_are_compatible_for_notice(self) -> None:
        info = UpdateInfo("1.0.1", "stable", "optional", "", "", "https://eplecy.pl/a.exe", "a" * 64, "1.0.0")
        self.assertEqual(info.size_bytes, 0)
        self.assertEqual(info.release_pack_id, "")

    def test_schedule_persists_jitter_and_survives_restart_and_clock_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now = [1_000_000.0]
            path = Path(tmp) / "schedule.json"
            schedule = UpdateSchedule(path, clock=lambda: now[0], jitter_source=lambda: 3599)
            self.assertTrue(schedule.due())
            schedule.mark_checked(True)
            self.assertFalse(schedule.due())
            self.assertEqual(schedule.remaining_seconds(), 24 * 3600 + 3599)

            now[0] -= 100_000
            restarted = UpdateSchedule(path, clock=lambda: now[0], jitter_source=lambda: 0)
            self.assertFalse(restarted.due())
            self.assertEqual(restarted.remaining_seconds(), 24 * 3600 + 3599 + 100_000)

    def test_failed_schedule_retries_after_one_hour_and_corrupt_state_is_due(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now = [123.0]
            path = Path(tmp) / "schedule.json"
            schedule = UpdateSchedule(path, clock=lambda: now[0], jitter_source=lambda: 0)
            schedule.mark_checked(False)
            self.assertEqual(schedule.remaining_seconds(), 3600)
            now[0] += 3599
            self.assertFalse(schedule.due())
            now[0] += 1
            self.assertTrue(schedule.due())

            path.write_text("corrupt", encoding="utf-8")
            self.assertTrue(schedule.due())
            self.assertEqual(schedule.remaining_seconds(), 0)

    def test_networking_accepts_only_safe_if_none_match_header(self) -> None:
        response = _Response()
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch("breakkeeper.networking.system_ssl_context"), mock.patch(
            "breakkeeper.networking.urllib.request.build_opener", return_value=opener
        ):
            with self.assertRaises(ValueError):
                open_allowed_https(
                    self.ENDPOINT, ["eplecy.pl"], timeout=1, user_agent="test", if_none_match='"ok"\r\nAuthorization: x'
                )
        opener.open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
