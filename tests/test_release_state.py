"""Signed cache/high-water behavior under corruption, cancellation, and real locks."""
from copy import deepcopy
from email.message import Message
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
import urllib.error

from breakkeeper import release_signatures as signatures
from breakkeeper import release_state as state
from breakkeeper import windows_trust
from breakkeeper.update_installer import UpdateCancelled
from breakkeeper.update_security import UpdateSecurityError
from test_release_trust import EphemeralReleaseCase, descriptor, installed, offer, release_value


class Response:
    def __init__(self, raw, url, content_type="application/json", after_read=None):
        self.raw, self.url, self.after_read = raw, url, after_read
        self.headers = Message()
        self.headers["Content-Type"] = content_type
        self.read_limits = []
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.closed = True

    def geturl(self):
        return self.url

    def read(self, limit):
        self.read_limits.append(limit)
        if self.after_read:
            self.after_read()
        return self.raw[:limit]


class ReleaseStateTests(EphemeralReleaseCase):
    def setUp(self):
        super().setUp()
        self.profile = self.root / "profile"
        self.cache = self.profile / "updates/verified-releases.json"

    def store(self, version, **kwargs):
        raw = self.signed(release_value(version))
        state.store_verified_proof(self.profile, raw, **kwargs)
        return raw

    def test_cache_is_atomic_nondecreasing_idempotent_and_rejects_equivocation(self):
        high = self.store("1.2.3")
        low = self.store("1.1.0")
        saved = self.cache.read_bytes()
        data = json.loads(saved)
        self.assertEqual(data["highest"], "1.2.3")
        self.assertEqual(state.proof_for(self.profile, "1.1.0"), low)
        self.assertEqual(state.proof_for(self.profile, "1.2.3"), high)
        state.store_verified_proof(self.profile, high)
        self.assertEqual(self.cache.read_bytes(), saved)
        changed = release_value("1.2.3")
        changed["artifacts"]["setup"]["sha256"] = "f" * 64
        with self.assertRaises(signatures.ReleaseSignatureError):
            state.store_verified_proof(self.profile, self.signed(changed))
        self.assertEqual(self.cache.read_bytes(), saved)

    def test_offer_replay_highwater_version_channel_and_url_policy(self):
        current = descriptor(release_value("1.0.0"))
        high_value = release_value("1.3.0")
        high = self.signed(high_value)
        state.require_newer_offer(self.profile, current, descriptor(high_value), high)
        saved = self.cache.read_bytes()
        state.require_newer_offer(self.profile, current, descriptor(high_value), high)
        self.assertEqual(saved, self.cache.read_bytes())
        for version in ("0.9.0", "1.0.0", "1.2.0", "1.4.0-beta.1"):
            value = release_value(version)
            with self.subTest(version=version), self.assertRaises(signatures.ReleaseSignatureError):
                state.require_newer_offer(self.profile, current, descriptor(value), self.signed(value))
            self.assertEqual(saved, self.cache.read_bytes())
        other = deepcopy(high_value)
        other["artifacts"]["setup"]["sha256"] = "e" * 64
        with self.assertRaises(signatures.ReleaseSignatureError):
            state.require_newer_offer(self.profile, current, descriptor(other), self.signed(other))
        bad_url = {**descriptor(high_value), "download_url": "https://evil.invalid/Setup.exe"}
        with self.assertRaises((UpdateSecurityError, signatures.ReleaseSignatureError)):
            state.require_newer_offer(self.profile, current, bad_url, high)
        self.assertEqual(saved, self.cache.read_bytes())
        beta_profile = self.root / "beta"
        stable = release_value("1.0.0")
        state.require_newer_offer(beta_profile, descriptor(release_value("1.0.0-beta.12")), descriptor(stable), self.signed(stable))
        self.assertEqual(json.loads((beta_profile / "updates/verified-releases.json").read_bytes())["highest"], "1.0.0")

    def test_malformed_cache_is_preserved_and_never_becomes_network_fallback(self):
        self.store("1.0.0")
        good = json.loads(self.cache.read_bytes())
        malformed = [b"{broken", b'{"schema":1,"schema":1,"highest":"1.0.0","proofs":{}}',
                     json.dumps({**good, "highest": "9.9.9"}).encode(),
                     json.dumps({**good, "proofs": {"1.0.0": "@@@"}}).encode(),
                     b"x" * (state._MAX_STATE_BYTES + 1)]
        for raw in malformed:
            with self.subTest(size=len(raw)):
                self.cache.write_bytes(raw)
                with mock.patch.object(state, "open_allowed_https") as network:
                    for operation in (lambda: state.proof_for(self.profile, "1.0.0"),
                                      lambda: state.fetch_release_proof(self.profile, "1.2.3"),
                                      lambda: state.store_verified_proof(self.profile, self.signed(release_value()))):
                        with self.assertRaises(signatures.ReleaseSignatureError):
                            operation()
                    network.assert_not_called()
                self.assertEqual(self.cache.read_bytes(), raw)

    def test_pruning_keeps_eight_with_current_and_highest_protected(self):
        for number in range(12):
            self.store(f"1.0.{number}", protect_versions=("1.0.0",))
        data = json.loads(self.cache.read_bytes())
        self.assertEqual(len(data["proofs"]), 8)
        self.assertEqual(data["highest"], "1.0.11")
        self.assertIn("1.0.0", data["proofs"])
        self.assertIn("1.0.11", data["proofs"])
        with self.assertRaises(signatures.ReleaseSignatureError):
            state.proof_for(self.profile, "1.0.1")
        full = self.root / "protected"
        for number in range(8):
            state.store_verified_proof(full, self.signed(release_value(f"2.0.{number}")))
        path = full / "updates/verified-releases.json"
        before = path.read_bytes()
        with self.assertRaises(signatures.ReleaseSignatureError):
            state.store_verified_proof(full, self.signed(release_value("2.0.8")), protect_versions=tuple(f"2.0.{n}" for n in range(9)))
        self.assertEqual(path.read_bytes(), before)

    def test_atomic_replace_failure_keeps_previous_cache_and_releases_lock(self):
        self.store("1.0.0")
        saved = self.cache.read_bytes()
        raw = self.signed(release_value("1.2.3"))
        with mock.patch.object(state.os, "replace", side_effect=OSError("synthetic interrupted commit")):
            with self.assertRaisesRegex(OSError, "interrupted commit"):
                state.store_verified_proof(self.profile, raw)
        self.assertEqual(self.cache.read_bytes(), saved)
        self.assertEqual(list(self.cache.parent.glob("verified-releases.json.*.tmp")), [])
        state.store_verified_proof(self.profile, raw)
        self.assertEqual(json.loads(self.cache.read_bytes())["highest"], "1.2.3")

    def test_concurrent_equivocation_has_one_winner_and_valid_atomic_state(self):
        values = [release_value("1.2.3"), release_value("1.2.3")]
        values[1]["artifacts"]["setup"]["sha256"] = "e" * 64
        raws = [self.signed(value) for value in values]
        barrier = threading.Barrier(2)
        results = []

        def worker(raw):
            barrier.wait(timeout=5)
            try:
                state.store_verified_proof(self.profile, raw)
                results.append("accepted")
            except signatures.ReleaseSignatureError:
                results.append("refused")

        threads = [threading.Thread(target=worker, args=(raw,)) for raw in raws]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertCountEqual(results, ["accepted", "refused"])
        self.assertIn(state.proof_for(self.profile, "1.2.3"), raws)
        self.assertEqual(json.loads(self.cache.read_bytes())["highest"], "1.2.3")

    def test_real_other_process_lock_refuses_without_losing_existing_proof(self):
        self.store("1.0.0")
        saved = self.cache.read_bytes()
        code = "from pathlib import Path;import sys;from breakkeeper.app_paths import SingleInstanceLock;lock=SingleInstanceLock(Path(sys.argv[1]));assert lock.acquire();Path(sys.argv[2]).write_text('LOCKED');sys.stdin.readline();lock.release()"
        ready = self.root / "child-lock-ready.txt"
        child = subprocess.Popen([sys.executable, "-B", "-S", "-c", code, str(self.cache.parent / "release-state.lock"), str(ready)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 10
            while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(ready.exists(), "Owned lock process did not become ready within 10 seconds")
            self.assertEqual(ready.read_text(), "LOCKED")
            with self.assertRaises(signatures.ReleaseSignatureError):
                self.store("1.2.3")
            self.assertEqual(self.cache.read_bytes(), saved)
        finally:
            try:
                child.communicate("\n", timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.communicate(timeout=5)
        self.assertEqual(child.returncode, 0)
        self.store("1.2.3")

    def test_cached_fetch_validates_trust_and_obeys_preexisting_cancel(self):
        raw = self.store("1.2.3")
        with mock.patch.object(state, "open_allowed_https") as network:
            self.assertEqual(state.fetch_release_proof(self.profile, "1.2.3"), raw)
            event = threading.Event()
            event.set()
            with self.assertRaises(UpdateCancelled):
                state.fetch_release_proof(self.profile, "1.2.3", cancel_event=event)
            network.assert_not_called()
        event.clear()
        original_read = state._read

        def cancel_after_cache_read(profile):
            result = original_read(profile)
            event.set()
            return result

        with mock.patch.object(state, "_read", side_effect=cancel_after_cache_read), \
             mock.patch.object(state, "open_allowed_https") as network:
            with self.assertRaises(UpdateCancelled):
                state.fetch_release_proof(self.profile, "1.2.3", cancel_event=event)
            network.assert_not_called()
        before = self.cache.read_bytes()
        resource = self.resources / "release_keys.json"
        original = resource.read_bytes()
        try:
            resource.write_text('{"schema":1,"keys":[]}', encoding="utf-8")
            with self.assertRaises(signatures.ReleaseSignatureError):
                state.proof_for(self.profile, "1.2.3")
        finally:
            resource.write_bytes(original)
        self.assertEqual(self.cache.read_bytes(), before)

    def test_network_fetch_is_bounded_exact_path_cancellable_and_does_not_persist_unaccepted_offer(self):
        value = release_value()
        raw = self.signed(value)
        url = signatures.proof_url(value["version"])
        response = Response(raw, url)
        with mock.patch.object(state, "open_allowed_https", return_value=response) as network:
            self.assertEqual(state.fetch_release_proof(self.profile, value["version"]), raw)
        network.assert_called_once_with(url, ["eplecy.pl"], timeout=15, user_agent=state.USER_AGENT, exact_host="eplecy.pl")
        self.assertEqual(response.read_limits, [signatures.MAX_ENVELOPE_BYTES + 1])
        self.assertTrue(response.closed)
        self.assertFalse(self.cache.exists())
        event = threading.Event()
        response = Response(raw, url, after_read=event.set)
        with mock.patch.object(state, "open_allowed_https", return_value=response):
            with self.assertRaises(UpdateCancelled):
                state.fetch_release_proof(self.profile, value["version"], cancel_event=event)
        self.assertTrue(response.closed)
        self.assertFalse(self.cache.exists())
        with mock.patch.object(state, "open_allowed_https") as network:
            with self.assertRaises(UpdateCancelled):
                state.fetch_release_proof(self.profile, value["version"], cancel_event=event)
            network.assert_not_called()

    def test_network_missing_corrupt_oversized_redirect_and_wrong_version_preserve_highwater(self):
        self.store("1.0.0")
        before = self.cache.read_bytes()
        url = signatures.proof_url("1.2.3")
        responses = [Response(b"no signature", url), Response(b"x" * 65537, url),
                     Response(self.signed(release_value("1.2.4")), url),
                     Response(self.signed(release_value()), url.replace("1.2.3", "1.2.4")),
                     Response(self.signed(release_value()), url.replace("eplecy.pl", "evil.invalid")),
                     Response(self.signed(release_value()), url, content_type="text/html")]
        for response in responses:
            with self.subTest(url=response.url, size=len(response.raw)):
                with mock.patch.object(state, "open_allowed_https", return_value=response):
                    with self.assertRaises(ValueError):
                        state.fetch_release_proof(self.profile, "1.2.3")
                self.assertTrue(response.closed)
                self.assertEqual(self.cache.read_bytes(), before)
        with mock.patch.object(state, "open_allowed_https", side_effect=urllib.error.HTTPError(url, 404, "missing", {}, None)):
            with self.assertRaises(urllib.error.HTTPError):
                state.fetch_release_proof(self.profile, "1.2.3")
        self.assertEqual(self.cache.read_bytes(), before)

    def test_available_offer_is_not_stored_before_full_portable_binding(self):
        value = release_value()
        raw = self.signed(value)
        url = signatures.proof_url(value["version"])
        bad_offer = offer(value)
        bad_offer.portable.inventory_sha256 = "f" * 64
        with mock.patch.object(state, "open_allowed_https", return_value=Response(raw, url)):
            with self.assertRaises(signatures.ReleaseSignatureError):
                state.verify_available_offer(self.profile, bad_offer, "1.0.0", "stable")
        self.assertFalse(self.cache.exists())
        with mock.patch.object(state, "open_allowed_https", return_value=Response(raw, url)):
            self.assertEqual(state.verify_available_offer(self.profile, offer(value), "1.0.0", "stable"), raw)
        self.assertEqual(state.proof_for(self.profile, "1.2.3"), raw)

    @unittest.skipUnless(os.name == "nt", "Requires native Windows read handles")
    def test_cancel_after_real_runtime_verification_prevents_recovery_state_writes(self):
        image = installed(self.root / "installed")
        value = release_value(runtime=image.read_bytes(), inventory=(image.parent / "inventory.json").read_bytes())
        raw = self.signed(value)
        state.store_verified_proof(self.profile, raw)
        before = self.cache.read_bytes()
        event = threading.Event()

        def pe_name(path):
            event.set()
            return "Przerywnik"

        with mock.patch("breakkeeper.APP_VERSION", "1.2.3"), \
             mock.patch.object(windows_trust, "_product_version_from_path", return_value="1.2.3"), \
             mock.patch.object(windows_trust, "_product_name_from_path", side_effect=pe_name), \
             mock.patch.object(state, "store_verified_proof", wraps=state.store_verified_proof) as store, \
             mock.patch.object(state, "cache_recovery_setup", wraps=state.cache_recovery_setup) as recovery:
            with self.assertRaises(UpdateCancelled):
                state.ensure_current_release(image, self.profile, cancel_event=event)
        store.assert_not_called()
        recovery.assert_not_called()
        self.assertEqual(self.cache.read_bytes(), before)
        self.assertFalse((image.parent / "recovery.json").exists())


if __name__ == "__main__":
    unittest.main()
