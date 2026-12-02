from __future__ import annotations

import datetime as dt
import json
import hashlib
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from pathlib import Path

from breakkeeper.telemetry import DAY, MAX_BODY, TelemetryClient, Response
from breakkeeper.config import ConfigManager


class FakeServer:
    def __init__(self):
        self.calls = []
        self.fail = False
        self.profiles = {}
        self.reports = {}
        self.revoked = set()

    def __call__(self, endpoint, body, credential):
        self.calls.append((endpoint, body, credential))
        if self.fail:
            raise OSError("offline")
        data = json.loads(body)
        if endpoint == "bootstrap":
            if data["operation"] in self.revoked:
                return Response(410)
            identity = self.profiles.setdefault(data["operation"], {
                "profile": "p" + str(len(self.profiles)).zfill(20),
                "credential": "c" + str(len(self.profiles)).zfill(40)})
            return Response(200, identity)
        if endpoint == "delete":
            if "bootstrap" in data:
                self.revoked.add(data["bootstrap"])
                self.profiles.pop(data["bootstrap"], None)
                return Response(200, {"operation": hashlib.sha256(data["bootstrap"].encode("ascii")).hexdigest(), "deleted": True})
            deleted = False
            for operation, identity in list(self.profiles.items()):
                if identity["profile"] == data["profile"]:
                    self.revoked.add(operation)
                    del self.profiles[operation]
                    deleted = True
            if not deleted:
                return Response(401)
            return Response(200, {"profile": data["profile"], "deleted": True})
        key = data["profile"], data["week"], data["revision"]
        if key in self.reports and self.reports[key] != body:
            return Response(409)
        self.reports[key] = body
        return Response(200, {key: data[key] for key in ("profile", "week", "revision")} | {"status": "accepted"})


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        configured_temp_root = os.environ.get("PRZERYWNIK_TEST_TEMP_ROOT")
        self._test_temp_root = None
        if configured_temp_root:
            expected_temp_root = (Path(__file__).resolve().parents[1] / ".runtime" / "tests" /
                                  "telemetry-client-temp").resolve(strict=True)
            self._test_temp_root = Path(configured_temp_root).resolve(strict=True)
            if self._test_temp_root != expected_temp_root:
                raise RuntimeError("Telemetry test temp root is outside its fixed private APP test directory")
        self.directory = tempfile.TemporaryDirectory(
            dir=str(self._test_temp_root) if self._test_temp_root is not None else None
        )
        self.path = Path(self.directory.name) / "telemetry.json"
        self.now = dt.datetime(2026, 10, 20, 12, tzinfo=dt.timezone.utc).timestamp()
        self.server = FakeServer()
        self.client = self.make_client()

    def tearDown(self):
        self.wait()
        temp_path = Path(self.directory.name).resolve(strict=True)
        if self._test_temp_root is not None and temp_path.parent != self._test_temp_root:
            raise AssertionError("Telemetry test temp escaped its fixed private APP test root")
        # TEST_TEMP_OK: remove only this test's fresh TemporaryDirectory child;
        # the runner creates the exact private APP/.runtime/tests/telemetry-client-temp parent.
        self.directory.cleanup()

    def make_client(self, **kwargs):
        return TelemetryClient(self.path, transport=kwargs.get("transport", self.server),
                               clock=lambda: self.now, build=kwargs.get("build", "1.0.0"),
                               read_only=kwargs.get("read_only", False),
                               new_profile=kwargs.get("new_profile", False))

    def make_temp_directory(self):
        return tempfile.TemporaryDirectory(
            dir=str(self._test_temp_root) if self._test_temp_root is not None else None
        )

    def wait(self):
        worker = self.client._worker
        if worker:
            worker.join(3)
            self.assertFalse(worker.is_alive())

    def enable(self):
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        self.client.poll()
        self.wait()

    def send_first(self):
        self.client.record("break_completed")
        self.client.poll()
        self.wait()

    def test_off_means_no_identity_file_collection_or_requests(self):
        self.assertFalse(self.client.set_enabled(True))
        self.assertFalse(self.client.record("gui_opened"))
        self.client.tick(True)
        self.client.on_quit()
        self.assertFalse(self.path.exists())
        self.assertEqual([], self.server.calls)
        self.assertEqual("", self.client._state["bootstrap"])

    def test_clean_new_profile_initializes_default_without_opt_in_api_or_network(self):
        self.client = self.make_client(new_profile=True)
        self.assertTrue(self.client.enabled)
        self.assertEqual("ready", self.client.status)
        self.assertTrue(self.path.is_file())
        self.assertEqual(self.client._state["consent_token"], self.client.marker.read_text(encoding="ascii"))
        self.assertTrue(self.client._state["bootstrap"])
        self.assertEqual([], self.server.calls)

        self.client = self.make_client(new_profile=True)
        self.assertTrue(self.client.enabled)
        self.assertEqual([], self.server.calls)

    def test_new_profile_initialization_preserves_explicit_off_and_missing_marker(self):
        self.assertTrue(self.client.revoke())
        off_state = self.path.read_bytes()
        off_marker = self.client.marker.read_bytes()
        self.client = self.make_client(new_profile=True)
        self.assertFalse(self.client.enabled)
        self.assertEqual(off_state, self.path.read_bytes())
        self.assertEqual(off_marker, self.client.marker.read_bytes())

        self.client = self.make_client()
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        self.client.marker.unlink()
        state = self.path.read_bytes()
        self.client = self.make_client(new_profile=True)
        self.assertFalse(self.client.enabled)
        self.assertEqual(state, self.path.read_bytes())
        self.assertFalse(self.client.marker.exists())

    def test_new_profile_initialization_fails_closed_on_corrupt_or_read_only_state(self):
        corrupt = b"{truncated"
        self.path.write_bytes(corrupt)
        self.client = self.make_client(new_profile=True)
        self.assertFalse(self.client.enabled)
        self.assertEqual(corrupt, self.path.read_bytes())
        self.assertFalse(self.client.marker.exists())

        self.path.unlink()
        self.client = self.make_client(new_profile=True, read_only=True)
        self.assertFalse(self.client.enabled)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.client.marker.exists())
        self.assertEqual([], self.server.calls)

        unreadable_path = Path(self.directory.name) / "telemetry-directory"
        unreadable_path.mkdir()
        unreadable = TelemetryClient(unreadable_path, transport=self.server, new_profile=True)
        self.assertFalse(unreadable.enabled)
        self.assertFalse(unreadable.marker.exists())
        self.assertEqual([], self.server.calls)

    def test_new_profile_initialization_requires_positive_clean_profile_signal(self):
        with self.make_temp_directory() as tmp:
            root = Path(tmp)
            config = root / "config.yaml"
            manager = ConfigManager(config)
            self.assertTrue(manager.new_profile)
            manager.load()
            self.assertTrue(manager.new_profile, "the pre-save snapshot remains available to the app startup caller")

        with self.make_temp_directory() as tmp:
            root = Path(tmp)
            config = root / "config.yaml"
            (root / "stats.json").write_text("{}", encoding="utf-8")
            self.assertFalse(ConfigManager(config).new_profile)

        with self.make_temp_directory() as tmp:
            root = Path(tmp)
            config = root / "config.yaml"
            (root / "app.lock").write_text("123", encoding="ascii")
            self.assertTrue(ConfigManager(config).new_profile)

        with self.make_temp_directory() as tmp:
            root = Path(tmp)
            config = root / "config.yaml"
            (root / "app.lock").write_text("123", encoding="ascii")
            (root / "migration_from_wymuszacz_przerw.json").write_text("{}", encoding="utf-8")
            self.assertFalse(ConfigManager(config).new_profile)

        with self.make_temp_directory() as tmp:
            root = Path(tmp)
            config = root / "config.yaml"
            real_iterdir = Path.iterdir

            def unreadable_directory(path):
                if path == root:
                    raise PermissionError("profile listing denied")
                return real_iterdir(path)

            with patch.object(Path, "iterdir", unreadable_directory):
                self.assertFalse(ConfigManager(config).new_profile)

        with self.make_temp_directory() as tmp:
            root = Path(tmp)
            config = root / "config.yaml"
            self.assertFalse(ConfigManager(config, read_only=True).new_profile)

    def test_orphaned_consent_marker_does_not_initialize_a_new_profile(self):
        self.client.marker.write_text("revoked", encoding="ascii")
        self.client = self.make_client(new_profile=True)
        self.assertFalse(self.client.enabled)
        self.assertFalse(self.path.exists())
        self.assertEqual("revoked", self.client.marker.read_text(encoding="ascii"))

    def test_new_profile_hint_preserves_pending_deletion_authority(self):
        self.enable()
        self.server.fail = True
        self.client.delete()
        self.wait()
        self.assertTrue(self.client.deletion_pending)
        authority = {key: self.client._state[key] for key in
                     ("profile", "credential", "bootstrap", "retired", "delete_retry")}
        calls = len(self.server.calls)
        self.client = self.make_client(new_profile=True)
        self.assertFalse(self.client.enabled)
        self.assertTrue(self.client.deletion_pending)
        self.assertEqual(authority, {key: self.client._state[key] for key in authority})
        self.assertEqual(calls, len(self.server.calls))

    def test_bootstrap_then_first_session_and_weekly_schedule_survive_restart(self):
        self.enable()
        self.client.record("gui_opened", stage="gui")
        self.send_first()
        self.assertEqual(["bootstrap", "report"], [call[0] for call in self.server.calls])
        due = self.client._state["next_due"]
        self.client = self.make_client()
        self.assertTrue(self.client.enabled)
        self.assertEqual(due, self.client._state["next_due"])
        self.client.record("break_completed")
        self.assertFalse(self.client.poll())
        self.now = due + 1
        self.client.poll()
        self.wait()
        self.assertEqual(3, len(self.server.calls))

    def test_failed_report_retries_identical_bytes_after_restart(self):
        self.enable()
        self.server.fail = True
        self.send_first()
        original = self.server.calls[-1][1]
        self.client.record("snooze")
        self.assertFalse(self.client.poll())
        self.client = self.make_client()
        self.now = self.client._state["retry_at"] + 1
        self.server.fail = False
        self.client.poll()
        self.wait()
        self.assertEqual(original, self.server.calls[-1][1])
        self.assertIsNone(self.client._state["pending"])
        self.assertEqual(1, next(iter(self.client._state["days"].values()))["c"]["snooze"])

    def test_midnight_existing_loop_records_one_timer_day(self):
        self.enable()
        self.client.tick(True)
        self.client.tick(True)
        self.now += DAY
        self.client.tick(True)
        self.assertEqual([1, 1], [row["c"]["timer_day"] for row in self.client._state["days"].values()])

    def test_unknown_events_and_dimensions_are_rejected(self):
        self.enable()
        for kwargs in ({"event": "window_title"}, {"event": "stop", "error": "C:/secret"},
                       {"event": "stop", "feedback": "free text"}):
            with self.assertRaises(ValueError):
                self.client.record(**kwargs)

    def test_revoke_clears_queue_preserves_delete_credentials_and_tombstone(self):
        self.enable()
        original = self.path.read_bytes()
        self.client.record("gui_opened")
        self.client.revoke()
        self.assertEqual({}, self.client._state["days"])
        self.assertTrue(self.client._state["credential"])
        calls = len(self.server.calls)
        self.client.poll()
        self.assertEqual(calls, len(self.server.calls))
        self.path.write_bytes(original)  # Old backup cannot restore revoked consent.
        self.client = self.make_client()
        self.assertFalse(self.client.enabled)
        self.assertFalse(self.client.set_enabled(True))

    def test_explicit_delete_is_pending_offline_and_acknowledged_online(self):
        self.enable()
        self.server.fail = True
        self.client.delete()
        self.wait()
        self.assertTrue(self.client.deletion_pending)
        self.assertFalse(self.client.enabled)
        self.now = self.client._state["retry_at"] + 1
        self.server.fail = False
        self.client.poll()
        self.wait()
        self.assertFalse(self.client.deletion_pending)
        self.assertEqual("deleted", self.client.status)
        self.assertEqual("", self.client._state["credential"])

    def test_delete_503_keeps_bootstrap_proof_across_restart(self):
        self.enable()
        operation = self.client._state["bootstrap"]
        self.server.profiles.pop(operation)  # Credential DELETE returns 401 after profile retention.
        self.client.delete()
        self.wait()
        retry = self.client._state["delete_retry"]
        self.assertEqual({"identity": self.client._identity_token(self.client._state), "mode": "bootstrap"}, retry)
        self.assertTrue(self.client.deletion_pending)

        failed_requests = []
        def unavailable_delete(endpoint, body, credential):
            failed_requests.append((endpoint, body, credential))
            return Response(503, retry_after=3 * DAY)

        self.client.transport = unavailable_delete
        self.assertTrue(self.client.poll())
        self.wait()
        self.assertEqual(1, len(failed_requests))
        self.assertEqual("delete", failed_requests[0][0])
        self.assertEqual(operation, json.loads(failed_requests[0][1])["bootstrap"])
        self.assertEqual("", failed_requests[0][2])
        self.assertEqual(retry, self.client._state["delete_retry"])
        self.assertEqual(operation, self.client._state["bootstrap"])
        self.assertTrue(self.client.deletion_pending)
        self.assertGreaterEqual(self.client._state["retry_at"], self.now + DAY)

        self.now = self.client._state["retry_at"] + 1
        self.client = self.make_client()
        self.assertTrue(self.client.deletion_pending)
        self.assertTrue(self.client.poll())
        self.wait()
        self.assertIn(operation, self.server.revoked)
        self.assertEqual({}, self.server.profiles)
        self.assertFalse(self.client.deletion_pending)
        self.assertEqual("deleted", self.client.status)
        self.assertEqual("", self.client._state["credential"])

    def test_late_bootstrap_after_revoke_does_not_restore_consent(self):
        started, release = threading.Event(), threading.Event()
        def transport(*args):
            started.set()
            release.wait(2)
            return self.server(*args)
        self.client = self.make_client(transport=transport)
        self.client.set_enabled(True, explicit=True)
        self.client.poll()
        self.assertTrue(started.wait(2))
        self.client.revoke()
        release.set()
        self.wait()
        self.assertFalse(self.client.enabled)
        self.assertTrue(self.client._state["credential"])
        self.assertEqual(1, len(self.server.calls))

    def test_28_day_limit_and_week_rows_and_state_budget(self):
        self.enable()
        for _ in range(40):
            for event in ("gui_opened", "timer_started", "break_started", "break_completed", "work_return"):
                self.client.record(event)
            self.now += DAY
        self.assertEqual(28, len(self.client._state["days"]))
        self.assertEqual(12, self.client._state["lost_days"])
        self.assertLessEqual(self.path.stat().st_size, 65536)
        self.client.poll()
        self.wait()
        body = self.server.calls[-1][1]
        self.assertLessEqual(len(json.loads(body)["days"]), 7)
        self.assertLessEqual(len(body), 2048)
        self.assertLess(len(body), MAX_BODY)

    def test_wrong_ack_keeps_exact_pending_operation(self):
        self.enable()
        self.client.transport = lambda *args: Response(200, {"profile": "wrong", "status": "accepted"})
        self.send_first()
        self.assertIsNotNone(self.client._state["pending"])
        self.assertEqual("offline_pending", self.client.status)

    def test_schema_error_is_not_retried_forever(self):
        self.enable()
        self.client.transport = lambda *args: Response(422)
        self.send_first()
        self.assertEqual("rejected", self.client.status)
        self.now += 365 * DAY
        self.assertFalse(self.client.poll())

    def test_clock_rollback_does_not_move_counters(self):
        self.enable()
        self.client.record("gui_opened")
        self.now -= DAY
        self.assertFalse(self.client.record("gui_opened"))
        self.assertEqual("clock_error", self.client.status)

    def test_build_change_is_mixed_and_forged_recovered_rows_do_not_upload(self):
        self.enable()
        self.client.record("gui_opened")
        self.client = self.make_client(build="1.1.0")
        self.client.record("stop")
        self.assertEqual("mixed", next(iter(self.client._state["days"].values()))["b"])
        raw = json.loads(self.path.read_bytes())
        next(iter(raw["days"].values()))["secret"] = "forbidden"
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        self.client = self.make_client()
        self.assertFalse(self.client.enabled)

    def test_new_consent_uses_new_profile_preserving_old_delete_authority(self):
        self.enable()
        old = self.client._state["profile"]
        self.send_first()
        self.client.revoke()
        self.enable()
        self.assertNotEqual(old, self.client._state["profile"])
        self.assertEqual(old, self.client._state["retired"][0]["profile"])
        self.client.delete()
        self.wait()
        self.client.poll()
        self.wait()
        self.assertEqual("deleted", self.client.status)
        self.assertEqual(2, len([call for call in self.server.calls if call[0] == "delete"]))

    def test_partial_ack_does_not_rewrite_or_remove_current_daily_counters(self):
        self.enable()
        def partial(endpoint, body, credential):
            data = json.loads(body)
            return Response(200, {key: data[key] for key in ("profile", "week", "revision")} |
                            {"status": "partial", "expired_days": [data["days"][0]["d"]],
                             "window_start": "2026-10-21"})
        self.client.transport = partial
        self.send_first()
        self.assertIsNone(self.client._state["pending"])
        self.assertEqual(1, next(iter(self.client._state["days"].values()))["c"]["break_completed"])
        self.assertEqual({}, self.client._state["acked_days"])

    def test_no_post_if_exact_request_cannot_be_persisted(self):
        self.client.set_enabled(True, explicit=True)
        with patch.object(self.client, "_save", return_value=False):
            self.assertFalse(self.client.poll())
        self.assertEqual([], self.server.calls)

    def test_http_429_backs_off_at_least_one_day(self):
        self.enable()
        self.client.transport = lambda *args: Response(429, retry_after=2 * DAY)
        self.send_first()
        self.assertGreaterEqual(self.client._state["retry_at"], self.now + 2 * DAY)
        self.assertLessEqual(self.client._state["retry_at"], self.now + 7 * DAY + 3600)

    def test_acknowledged_expired_rows_do_not_count_as_lost_backlog(self):
        self.enable()
        self.send_first()
        self.now += 28 * DAY
        self.client.record("gui_opened")
        self.assertEqual(0, self.client._state["lost_days"])

    def test_bootstrap_secret_has_consent_epoch_and_expires_without_new_identity(self):
        self.client.set_enabled(True, explicit=True)
        secret = self.client._state["bootstrap"]
        self.assertEqual(64, len(secret))
        self.assertEqual(int(self.now), int(secret[:12], 16))
        self.now += 28 * DAY + 1
        self.assertFalse(self.client.poll())
        self.assertEqual([], self.server.calls)
        self.assertEqual("registration_expired", self.client.status)
        self.assertEqual(secret, self.client._state["bootstrap"])

    def test_uncertain_bootstrap_can_be_deleted_after_28_days_without_recreating(self):
        self.client.set_enabled(True, explicit=True)
        self.server.fail = True
        self.client.poll()
        self.wait()
        self.assertEqual("", self.client._state["credential"])
        self.now += 40 * DAY
        self.server.fail = False
        self.client.delete()
        self.wait()
        self.assertEqual("deleted", self.client.status)
        self.assertEqual(["bootstrap", "delete"], [call[0] for call in self.server.calls])
        self.assertIn("bootstrap", json.loads(self.server.calls[-1][1]))

    def test_timer_day_uses_actual_feature_mask_and_preset(self):
        self.enable()
        self.client.record("gui_opened", features=511, preset="25_5")
        self.client.tick(True, features=511, preset="25_5")
        row = next(iter(self.client._state["days"].values()))
        self.assertEqual(511, row["f"])
        self.assertEqual("25_5", row["p"])

    def test_delete_during_inflight_bootstrap_ignores_late_consent_and_finishes_deletion(self):
        started, release = threading.Event(), threading.Event()
        def transport(*args):
            if args[0] == "bootstrap":
                started.set()
                release.wait(2)
            return self.server(*args)
        self.client = self.make_client(transport=transport)
        self.client.set_enabled(True, explicit=True)
        self.client.poll()
        self.assertTrue(started.wait(2))
        self.client.delete()
        self.assertTrue(self.client.deletion_pending)
        release.set()
        self.wait()
        self.assertFalse(self.client.enabled)
        self.client.poll()
        self.wait()
        self.assertEqual("deleted", self.client.status)
        self.assertEqual({}, self.server.profiles)
        self.assertEqual(["bootstrap", "delete"], [call[0] for call in self.server.calls])

    def test_ack_lost_new_bootstrap_survives_old_delete_ack_and_restart(self):
        self.enable()
        first_operation = json.loads(self.server.calls[0][1])["operation"]
        first_profile = self.client._state["profile"]
        self.client.revoke()
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        second_operation = self.client._state["bootstrap"]

        def lose_second_bootstrap_ack(endpoint, body, credential):
            response = self.server(endpoint, body, credential)
            request = json.loads(body)
            if endpoint == "bootstrap" and request.get("operation") == second_operation:
                raise OSError("server accepted bootstrap but ACK was lost")
            return response

        self.client.transport = lose_second_bootstrap_ack
        self.assertTrue(self.client.poll())
        self.wait()
        self.assertIn(second_operation, self.server.profiles, "server accepted B before the simulated lost ACK")
        self.assertEqual(first_profile, self.client._state["retired"][0]["profile"])

        self.client.delete()  # First deletion ACK is for retired identity A.
        self.wait()
        self.assertNotEqual("deleted", self.client.status,
                            "ACK for A must not discard unconfirmed bootstrap identity B")
        self.assertEqual(first_operation, next(iter(self.server.revoked)))
        self.client = self.make_client(transport=lose_second_bootstrap_ack)
        for _ in range(4):
            if not self.client.deletion_pending:
                break
            self.client.poll()
            self.wait()
            self.client = self.make_client(transport=lose_second_bootstrap_ack)

        self.assertIn(first_operation, self.server.revoked)
        self.assertIn(second_operation, self.server.revoked)
        self.assertEqual({}, self.server.profiles)
        self.assertFalse(self.client.deletion_pending)
        self.assertEqual("deleted", self.client.status)

    def test_current_bootstrap_secret_falls_back_after_retention_401_and_restart(self):
        self.enable()
        operation = json.loads(self.server.calls[0][1])["operation"]
        self.server.profiles.pop(operation)  # Server retention removed the profile, bootstrap tombstone remains usable.

        self.client.delete()
        self.wait()  # Credential delete receives 401.
        self.client = self.make_client()
        self.assertTrue(self.client.deletion_pending)
        for _ in range(4):
            if not self.client.deletion_pending:
                break
            self.client.poll()
            self.wait()
            self.client = self.make_client()

        bootstrap_deletes = [json.loads(body)["bootstrap"] for endpoint, body, _ in self.server.calls
                             if endpoint == "delete" and "bootstrap" in json.loads(body)]
        self.assertIn(operation, bootstrap_deletes,
                      "an expired credential must fall back to the retained bootstrap deletion authority")
        self.assertIn(operation, self.server.revoked)
        self.assertFalse(self.client.deletion_pending)
        self.assertEqual("deleted", self.client.status)
        self.assertNotEqual(253402214400, self.client._state["retry_at"])
        self.assertTrue(self.client.set_enabled(True, explicit=True), "resolved deletion must not block later opt-in")

    def test_legacy_unverifiable_identity_does_not_block_deleting_uncertain_current_profile(self):
        self.enable()
        old_operation = self.client._state["bootstrap"]
        self.client.revoke()
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        self.client._state["retired"][0].pop("bootstrap")  # Actual older retired schema.
        operation = self.client._state["bootstrap"]

        def lost_ack(endpoint, body, credential):
            result = self.server(endpoint, body, credential)
            if endpoint == "bootstrap":
                raise OSError("accepted current registration; ACK lost")
            return result

        self.client.transport = lost_ack
        self.client.poll()
        self.wait()
        self.server.profiles.pop(old_operation)  # Retention makes the old credential unprovable.
        self.assertIn(operation, self.server.profiles)
        self.client.delete()
        self.wait()
        self.assertNotIn(operation, self.server.profiles,
                         "an old unverifiable credential must not strand another deletable profile")
        self.assertTrue(self.client.deletion_pending, "the legacy identity still needs an honest unresolved result")
        self.client = self.make_client()
        self.client.poll()
        self.wait()
        self.assertEqual("delete_unverified", self.client.status)
        self.assertTrue(self.client._state["retired"][0]["credential"])

    def test_retired_bootstrap_delete_authority_survives_restart(self):
        self.enable()
        retired_operation = json.loads(self.server.calls[0][1])["operation"]
        retired_profile = self.client._state["profile"]
        self.client.revoke()
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        self.assertTrue(self.client.poll())
        self.wait()  # The new current identity B is registered.
        self.assertTrue(any(item.get("profile") == retired_profile and item.get("bootstrap") == retired_operation
                            for item in self.client._state["retired"]),
                        "retired credential identity must retain its independent bootstrap deletion proof")
        self.server.profiles.pop(retired_operation)  # Simulate retention of A while B remains live.
        self.client = self.make_client()
        self.assertTrue(self.client.enabled, "the persisted current and retired identities must validate after restart")

        self.client.delete()  # Delete current B first.
        self.wait()
        self.client = self.make_client()
        for _ in range(5):
            if not self.client.deletion_pending:
                break
            self.client.poll()
            self.wait()
            self.client = self.make_client()

        bootstrap_deletes = [json.loads(body)["bootstrap"] for endpoint, body, _ in self.server.calls
                             if endpoint == "delete" and "bootstrap" in json.loads(body)]
        self.assertIn(retired_operation, bootstrap_deletes)
        self.assertEqual({}, self.server.profiles)
        self.assertFalse(self.client.deletion_pending)
        self.assertEqual("deleted", self.client.status)

    def test_legacy_retired_identity_without_bootstrap_proof_is_never_reported_deleted(self):
        self.enable()
        retired_operation = json.loads(self.server.calls[0][1])["operation"]
        retired_identity = {"profile": self.client._state["profile"],
                            "credential": self.client._state["credential"]}
        self.client.revoke()
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        # Emulate an old persisted retired record that never stored bootstrap proof.
        self.client._state["retired"] = [retired_identity]
        self.assertTrue(self.client._save())
        self.server.profiles.pop(retired_operation)  # Server retention makes the old credential return 401.
        self.client = self.make_client()
        self.assertTrue(self.client.enabled)

        self.client.delete()
        self.wait()
        self.client = self.make_client()
        for _ in range(3):
            if self.client.status == "delete_unverified" or not self.client.deletion_pending:
                break
            self.client.poll()
            self.wait()
            self.client = self.make_client()

        self.assertNotEqual("deleted", self.client.status,
                            "a legacy credential-only retired record cannot prove server-side deletion after 401")
        self.assertEqual("delete_unverified", self.client.status)
        self.assertEqual([retired_identity], self.client._state["retired"])
        self.assertNotEqual(253402214400, self.client._state["retry_at"])

    def test_late_bootstrap_ack_enriches_only_matching_retired_identity(self):
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        stale_generation = self.client._generation
        old_operation = self.client._state["bootstrap"]
        old_body = self.client._bootstrap_body()
        old_ack = self.server("bootstrap", old_body, "")
        self.assertEqual(200, old_ack.status)

        self.client.revoke()
        self.assertTrue(self.client.set_enabled(True, explicit=True))
        new_operation = self.client._state["bootstrap"]
        self.assertNotEqual(old_operation, new_operation)
        self.assertTrue(self.client.poll())
        self.wait()  # New current identity B is registered before A's delayed ACK arrives.
        current_before = {key: self.client._state[key] for key in ("bootstrap", "profile", "credential")}

        self.client.transport = lambda *_: old_ack
        self.client._worker = object()  # Exercise the real stale-generation callback without a timing race.
        self.client._send(stale_generation, "bootstrap", old_body, "")
        matching_retired = next(identity for identity in self.client._state["retired"]
                                if identity.get("bootstrap") == old_operation)
        self.assertTrue(matching_retired.get("profile"))
        self.assertTrue(matching_retired.get("credential"))
        self.assertEqual(current_before,
                         {key: self.client._state[key] for key in ("bootstrap", "profile", "credential")},
                         "a delayed A response must never overwrite B's current identity")

        self.client = self.make_client()
        self.assertTrue(self.client.enabled)
        self.client.delete()
        self.wait()
        self.client = self.make_client()
        for _ in range(4):
            if not self.client.deletion_pending:
                break
            self.client.poll()
            self.wait()
            self.client = self.make_client()
        self.assertIn(old_operation, self.server.revoked)
        self.assertIn(new_operation, self.server.revoked)
        self.assertEqual({}, self.server.profiles)
        self.assertEqual("deleted", self.client.status)

        confirmed = json.loads(self.path.read_bytes())
        self.client.transport = lambda *_: old_ack
        self.client._worker = object()
        self.client._send(stale_generation, "bootstrap", old_body, "")
        self.assertEqual(confirmed, json.loads(self.path.read_bytes()),
                         "an ACK for a resolved operation must not recreate its identity")

    def test_exact_legacy_401_retry_sentinel_migrates_with_or_without_bootstrap_proof(self):
        for has_bootstrap in (True, False):
            with self.subTest(has_bootstrap=has_bootstrap):
                self.path = Path(self.directory.name) / (
                    "legacy-with-bootstrap.json" if has_bootstrap else "legacy-without-bootstrap.json")
                self.client = self.make_client()
                self.enable()
                operation = self.client._state["bootstrap"]
                self.server.profiles.pop(operation)  # Simulate server-side profile retention.
                self.client.revoke()
                self.client._state.update(delete_pending=True, retry_at=253402214400)
                if not has_bootstrap:
                    self.client._state["bootstrap"] = ""
                old_schema = dict(self.client._state)
                del old_schema["delete_retry"]
                self.path.write_text(json.dumps(old_schema), encoding="utf-8")

                self.client = self.make_client()
                self.assertTrue(self.client.deletion_pending)
                if has_bootstrap:
                    identity = self.client._state
                    self.assertEqual({"identity": self.client._identity_token(identity), "mode": "bootstrap"},
                                     self.client._state["delete_retry"])
                    self.assertEqual(0, self.client._state["retry_at"])
                    self.assertTrue(self.client.poll())
                    self.wait()
                    self.client = self.make_client()
                    self.assertFalse(self.client.deletion_pending)
                    self.assertEqual("deleted", self.client.status)
                    self.assertIn(operation, self.server.revoked)
                    self.assertTrue(any(endpoint == "delete" and "bootstrap" in json.loads(body)
                                        and json.loads(body)["bootstrap"] == operation
                                        for endpoint, body, _ in self.server.calls))
                else:
                    self.assertEqual("delete_unverified", self.client.status)
                    self.assertGreater(self.client._state["retry_at"], self.now)
                    self.assertLess(self.client._state["retry_at"], 253402214400)
                    self.assertTrue(self.client._state["credential"])
                    self.assertTrue(self.client._state["delete_pending"])

    def test_read_only_legacy_delete_migration_has_no_disk_or_network_effect_until_commit(self):
        self.enable()
        operation = self.client._state["bootstrap"]
        self.server.profiles.pop(operation)  # Retention expired the profile; bootstrap tombstone remains available.
        self.client.revoke()
        self.client._state.update(delete_pending=True, retry_at=253402214400)
        self.assertTrue(self.client._save())
        legacy = json.loads(self.path.read_bytes())
        del legacy["delete_retry"]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")

        self.client = self.make_client(read_only=True)
        before_state = json.loads(json.dumps(self.client._state))
        before_file = self.path.read_bytes()
        before_file_mtime = self.path.stat().st_mtime_ns
        before_marker = self.client.marker.read_bytes()
        before_marker_mtime = self.client.marker.stat().st_mtime_ns
        before_children = sorted(path.name for path in self.path.parent.iterdir())
        before_calls = len(self.server.calls)

        self.assertEqual({"identity": self.client._identity_token(self.client._state), "mode": "bootstrap"},
                         self.client._state["delete_retry"], "readonly migration should exist in memory only")
        self.assertFalse(self.client.record("gui_opened"))
        self.client.tick(True)
        self.client.on_quit()
        self.assertFalse(self.client.poll())
        self.assertFalse(self.client.set_enabled(True, explicit=True))
        self.assertFalse(self.client.set_enabled(False))
        self.assertFalse(self.client.revoke())
        self.assertFalse(self.client.delete())
        self.assertFalse(self.client._save())
        self.client.summary()
        self.client.preview()

        self.assertEqual(before_state, self.client._state)
        self.assertEqual(before_file, self.path.read_bytes())
        self.assertEqual(before_file_mtime, self.path.stat().st_mtime_ns)
        self.assertEqual(before_marker, self.client.marker.read_bytes())
        self.assertEqual(before_marker_mtime, self.client.marker.stat().st_mtime_ns)
        self.assertEqual(before_children, sorted(path.name for path in self.path.parent.iterdir()))
        self.assertEqual(before_calls, len(self.server.calls))
        self.assertIsNone(self.client._worker)

        self.client.read_only = False  # UI may permit persistence only after updater COMMIT.
        self.assertTrue(self.client.poll())
        self.wait()
        self.assertEqual("delete", self.server.calls[-1][0])
        delete_body = json.loads(self.server.calls[-1][1])
        self.assertEqual(operation, delete_body.get("bootstrap"))
        self.client = self.make_client()
        self.assertFalse(self.client.deletion_pending)
        self.assertEqual("deleted", self.client.status)
        self.assertIn(operation, self.server.revoked)

    def test_read_only_enabled_legacy_state_never_collects_or_starts_network(self):
        self.path = Path(self.directory.name) / "legacy-enabled.json"
        self.client = self.make_client()
        self.enable()
        legacy = json.loads(self.path.read_bytes())
        del legacy["delete_retry"]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        before_file = self.path.read_bytes()
        before_file_mtime = self.path.stat().st_mtime_ns
        before_marker = self.client.marker.read_bytes()
        before_marker_mtime = self.client.marker.stat().st_mtime_ns
        before_calls = len(self.server.calls)

        self.client = self.make_client(read_only=True)
        before_state = json.loads(json.dumps(self.client._state))
        self.assertTrue(self.client.enabled)
        self.assertFalse(self.client.record("gui_opened"))
        self.client.tick(True)
        self.client.on_quit()
        self.assertFalse(self.client.poll())
        self.assertFalse(self.client.set_enabled(True, explicit=True))
        self.assertFalse(self.client._save())
        self.client.summary()
        self.client.preview()

        self.assertEqual(before_state, self.client._state)
        self.assertEqual(before_file, self.path.read_bytes())
        self.assertEqual(before_file_mtime, self.path.stat().st_mtime_ns)
        self.assertEqual(before_marker, self.client.marker.read_bytes())
        self.assertEqual(before_marker_mtime, self.client.marker.stat().st_mtime_ns)
        self.assertEqual(before_calls, len(self.server.calls))
        self.assertIsNone(self.client._worker)


if __name__ == "__main__":
    unittest.main()
