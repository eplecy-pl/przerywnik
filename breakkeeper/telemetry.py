"""Preference-gated, bounded product counters; no system observation or event log.

Call ``record`` only from real application event owners. ``tick(timer_running)``
belongs on the existing GUI loop; ``poll`` starts at most one daemon request.
New profiles may initialize diagnostics enabled by policy; explicit user opt-in
for a later re-enable still requires ``set_enabled(True, explicit=True)``. A
sibling consent marker survives recovery of an old config/state backup. Include
that marker in reset/recovery policy.

Transport contract: callable(endpoint, body_bytes, credential) -> Response.
Bootstrap body contains a private idempotency key, not a client-chosen profile.
Server must retain its idempotent result for retry and store credential hashes.
Reports must never upsert an unknown profile. No payload or credentials are logged.
"""
from __future__ import annotations

import datetime as dt
import http.client
import hashlib
import json
import os
import re
import secrets
import ssl
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

BASE_PATH = "/wp-json/eplecy/v1/przerywnik/"
DAY = 86400
MAX_BODY = 8192
MAX_STATE = 65536
COUNTERS = frozenset({
    "gui_opened", "timer_started", "timer_day", "break_started",
    "break_completed", "natural_break_completed", "snooze", "stop",
    "work_return", "update_attempt", "update_downloaded", "update_setup",
    "update_healthy", "update_recovery", "update_rejected", "feedback_response",
})
STAGES = frozenset({"none", "gui", "timer", "break", "return", "quit",
                    "download", "signature", "setup", "health", "recovery"})
ERRORS = frozenset({"none", "network", "timeout", "storage", "signature",
                    "hash", "setup", "health", "recovery", "schema"})
FEEDBACK = frozenset({"rhythm_ok", "too_often", "too_rare", "screen", "technical"})
PRESETS = frozenset({"default", "25_5", "20_20", "60_5", "custom"})
DESCRIPTION = (
    "Pomagasz nam dopracować Przerywnika. Aplikacja zbiera krótkie podsumowania: "
    "uruchomienia, przerwy, wybrane funkcje i wynik aktualizacji. "
    "W instalacji ze Store samodzielnie włączasz diagnostykę w Ustawieniach. "
    "Małe podsumowania są wysyłane okresowo, jeśli usługa jest dostępna. "
    "Bez treści dokumentów, nazw plików, adresu e-mail ani historii przeglądania. "
    "Aplikacja nie skanuje komputera. Możesz wyłączyć diagnostykę w każdej chwili."
)


def _json(value: object) -> bytes:
    return json.dumps(value, separators=(",", ":"), sort_keys=True,
                      ensure_ascii=True).encode("ascii")


@dataclass(frozen=True)
class Response:
    status: int
    data: dict = field(default_factory=dict)
    retry_after: int = 0


class HttpsTransport:
    """One exact-host HTTPS POST, TLS verification, no redirect following."""

    def __call__(self, endpoint: str, body: bytes, credential: str) -> Response:
        if endpoint not in {"bootstrap", "report", "delete"} or len(body) > MAX_BODY:
            raise ValueError("Invalid telemetry request")
        headers = {"Content-Type": "application/json", "Accept": "application/json",
                   "User-Agent": "Przerywnik/telemetry-v1"}
        if credential:
            headers["Authorization"] = "Bearer " + credential
        connection = http.client.HTTPSConnection("eplecy.pl", timeout=8,
                                               context=ssl.create_default_context())
        try:
            connection.request("POST", BASE_PATH + endpoint, body, headers)
            response = connection.getresponse()
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                return Response(502)
            try:
                data = json.loads(raw) if raw else {}
            except (ValueError, UnicodeError):
                return Response(502)
            if not isinstance(data, dict):
                return Response(502)
            retry = response.getheader("Retry-After", "0")
            return Response(response.status, data, int(retry) if retry.isdigit() else 0)
        finally:
            connection.close()


class TelemetryClient:
    def __init__(self, state_path: Path, *, transport: Callable | None = None,
                 clock: Callable[[], float] = time.time, build: str = "unknown",
                 mode: str = "installed", windows: str = "other", read_only: bool = False,
                 new_profile: bool = False):
        if not re.fullmatch(r"[A-Za-z0-9.+_-]{1,48}", build):
            raise ValueError("Build must be a bounded release identifier")
        if mode not in {"installed", "portable"} or windows not in {"10", "11", "other"}:
            raise ValueError("Invalid telemetry dimension")
        self.path = Path(state_path)
        self.marker = self.path.with_name(self.path.name + ".consent")
        self.transport = transport or HttpsTransport()
        self.clock, self.build, self.mode, self.windows = clock, build, mode, windows
        self.read_only = read_only
        self._lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self._generation = 0
        self._state = self._empty()
        self.status = "off"
        state_missing = False
        marker_missing = False
        try:
            state_stat = self.path.stat()
        except FileNotFoundError:
            state_missing = True
            state_stat = None
        except OSError:
            # An unreadable/uncertain profile is never a new-profile signal.
            state_stat = None
        if state_stat is not None:
            try:
                if state_stat.st_size > MAX_STATE:
                    raise ValueError("Telemetry state exceeds its recovery budget")
                value = json.loads(self.path.read_text(encoding="utf-8"))
                try:
                    marker = self.marker.read_text(encoding="ascii")
                except FileNotFoundError:
                    marker_missing = True
                    marker = ""
                # Exact legacy schema only; preserve all deletion authorities.
                if isinstance(value, dict) and set(value) == set(self._empty()) - {"delete_retry"}:
                    value = {**value, "delete_retry": None}
                if self._valid_state(value):
                    self._state.update(value)
                    self._state["enabled"] = bool(value.get("enabled") and
                        marker == value.get("consent_token") and len(marker) == 32)
                    if not self._state["enabled"]:
                        self._state["pending"] = None
                        self._state["days"] = {}
            except (OSError, ValueError, TypeError):
                pass
        try:
            self.marker.stat()
        except FileNotFoundError:
            marker_missing = True
        except OSError:
            pass
        # Only an explicitly identified new profile with both consent artifacts
        # provably absent can receive the initialization policy. Existing OFF,
        # migration, recovery, and unreadable/corrupt state remain fail-closed.
        if (new_profile and state_missing and marker_missing and not self.read_only
                and self._initialize_new_profile()):
            self.status = "ready"
        repaired = False
        # Older clients permanently stopped DELETE after a credential 401. Only
        # that exact historical sentinel is migrated, never arbitrary deadlines.
        if self.deletion_pending and self._state["retry_at"] == 253402214400:
            identity = self._deletion_identity()
            if identity is not None:
                has_secret = bool(identity.get("bootstrap"))
                self._state.update(
                    delete_retry={"identity": self._identity_token(identity),
                                  "mode": "bootstrap" if has_secret else "unverified"},
                    retry_at=0 if has_secret else self.clock() + DAY,
                    failures=0,
                )
                repaired = True
        retry = self._state["delete_retry"]
        self.status = ("delete_unverified" if self.deletion_pending and retry and retry["mode"] == "unverified"
                       else "delete_pending" if self.deletion_pending else "ready" if self.enabled
                       else "deleted" if retry and retry["mode"] == "confirmed" else "off")
        if repaired and not self.read_only:
            self._save()

    @staticmethod
    def _valid_state(value: object) -> bool:
        """Recovery is fail-closed: never upload arbitrary recovered JSON."""
        try:
            if not isinstance(value, dict) or set(value) != set(TelemetryClient._empty()):
                return False
            if value["version"] != 1 or not isinstance(value["days"], dict) or len(value["days"]) > 28:
                return False
            for key in ("next_due", "retry_at", "failures", "lost_days", "last_clock"):
                if type(value[key]) not in {int, float} or not 0 <= value[key] <= 253402214400:
                    return False
            for key in ("enabled", "delete_pending", "first_sent", "first_due"):
                if type(value[key]) is not bool:
                    return False
            for key, expression in (("profile", r"[A-Za-z0-9_-]{16,64}"),
                                    ("credential", r"[A-Za-z0-9_-]{32,128}"),
                                    ("bootstrap", r"[a-f0-9]{64}"),
                                    ("consent_token", r"[a-f0-9]{32}")):
                if value[key] != "" and not re.fullmatch(expression, value[key]):
                    return False
            if not isinstance(value["retired"], list) or len(value["retired"]) > 8:
                return False
            for identity in value["retired"]:
                if not isinstance(identity, dict):
                    return False
                if set(identity) == {"bootstrap"}:
                    if not re.fullmatch(r"[a-f0-9]{64}", identity["bootstrap"]):
                        return False
                elif set(identity) not in ({"profile", "credential"}, {"profile", "credential", "bootstrap"}) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", identity["profile"]) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", identity["credential"]):
                    return False
                elif "bootstrap" in identity and not re.fullmatch(r"[a-f0-9]{64}", identity["bootstrap"]):
                    return False
            deletion = value["delete_retry"]
            if deletion is not None:
                if not isinstance(deletion, dict) or set(deletion) != {"identity", "mode"}:
                    return False
                if deletion["mode"] == "confirmed":
                    if deletion["identity"] != "" or value["delete_pending"] or value["enabled"] or value["profile"] or value["bootstrap"] or value["credential"] or value["retired"]:
                        return False
                elif deletion["mode"] not in {"bootstrap", "unverified"} or not re.fullmatch(r"[a-f0-9]{64}", deletion["identity"]):
                    return False
                elif not value["delete_pending"] or deletion["identity"] not in {
                    TelemetryClient._identity_token(identity)
                    for identity in [value, *value["retired"]]
                    if identity.get("bootstrap") or identity.get("credential")
                }:
                    return False
                elif deletion["mode"] == "bootstrap" and not any(
                    identity.get("bootstrap") and TelemetryClient._identity_token(identity) == deletion["identity"]
                    for identity in [value, *value["retired"]]
                ):
                    return False
            if not isinstance(value["revisions"], dict) or len(value["revisions"]) > 6:
                return False
            if not isinstance(value["acked_days"], dict) or len(value["acked_days"]) > 35:
                return False
            for day, digest in value["acked_days"].items():
                dt.date.fromisoformat(day)
                if not re.fullmatch(r"[a-f0-9]{64}", digest):
                    return False
            for week, revision in value["revisions"].items():
                dt.date.fromisoformat(week)
                if set(revision) != {"revision", "hash"} or type(revision["revision"]) is not int or not 1 <= revision["revision"] <= 100000 or not re.fullmatch(r"[a-f0-9]{64}", revision["hash"]):
                    return False
            for day, row in value["days"].items():
                dt.date.fromisoformat(day)
                if row["d"] != day or set(row) - {"d", "c", "b", "f", "p", "coverage", "stage", "error", "feedback"}:
                    return False
                if set(row["c"]) - COUNTERS or any(type(n) is not int or not 0 <= n <= 100000 for n in row["c"].values()):
                    return False
                if not re.fullmatch(r"[A-Za-z0-9.+_-]{1,48}", row["b"]) or row["p"] not in PRESETS:
                    return False
                if row.get("stage", "none") not in STAGES or row.get("error", "none") not in ERRORS or row.get("feedback", "rhythm_ok") not in FEEDBACK:
                    return False
                if type(row["f"]) is not int or not 0 <= row["f"] <= 65535 or row["coverage"] != 1:
                    return False
            pending = value["pending"]
            if pending:
                if set(pending) != {"body", "hash"} or len(pending["body"].encode("ascii")) > MAX_BODY:
                    return False
                parsed = json.loads(pending["body"])
                # Validate its rows through the same closed recovery schema.
                trial = TelemetryClient._empty()
                trial["days"] = {row["d"]: row for row in parsed["days"]}
                if len(parsed["days"]) > 7 or not TelemetryClient._valid_state(trial):
                    return False
                if set(parsed) != {"schema", "consent", "profile", "week", "revision", "operation", "mode", "windows", "lost_days", "days"}:
                    return False
                if parsed["profile"] != value["profile"] or parsed["mode"] not in {"installed", "portable"} or parsed["windows"] not in {"10", "11", "other"}:
                    return False
                week = dt.date.fromisoformat(parsed["week"])
                if week.weekday() != 0 or parsed["schema"] != 1 or parsed["consent"] != 1:
                    return False
                if type(parsed["revision"]) is not int or not 1 <= parsed["revision"] <= 100000:
                    return False
                if type(parsed["lost_days"]) is not int or not 0 <= parsed["lost_days"] <= 999999:
                    return False
                if not re.fullmatch(r"[a-f0-9]{32}", parsed["operation"]) or any(
                        TelemetryClient._week(row["d"]) != parsed["week"] for row in parsed["days"]):
                    return False
                if not re.fullmatch(r"[a-f0-9]{64}", pending["hash"]):
                    return False
            return True
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            return False

    @staticmethod
    def _empty() -> dict:
        return {"version": 1, "enabled": False, "profile": "", "credential": "",
                "consent_token": "", "bootstrap": "", "days": {}, "revisions": {},
                "pending": None, "delete_pending": False, "first_sent": False,
                "first_due": False, "next_due": 0, "retry_at": 0, "failures": 0,
                "lost_days": 0, "last_clock": 0, "retired": [], "acked_days": {}, "delete_retry": None}

    def _initialize_new_profile(self) -> bool:
        """Persist the new-profile default without impersonating an opt-in click."""
        token = secrets.token_hex(16)
        try:
            self.marker.parent.mkdir(parents=True, exist_ok=True)
            self.marker.write_text(token, encoding="ascii")
        except OSError:
            self.status = "storage_error"
            return False
        self._state.update(
            enabled=True,
            consent_token=token,
            bootstrap=f"{int(self.clock()):012x}" + secrets.token_hex(26),
            next_due=self.clock() + 7 * DAY + secrets.randbelow(DAY),
        )
        if not self._save():
            self._state = self._empty()
            return False
        return True

    @property
    def enabled(self) -> bool:
        return bool(self._state["enabled"])

    @property
    def deletion_pending(self) -> bool:
        return bool(self._state["delete_pending"])

    def summary(self) -> dict:
        """Safe UI status without credentials, raw bodies or private state."""
        with self._lock:
            return {"enabled": self.enabled, "status": self.status,
                    "deletion_pending": self.deletion_pending,
                    "profile": self._state["profile"],
                    "pending_days": len(self._state["days"]),
                    "lost_days": self._state["lost_days"],
                    "next_due": self._state["next_due"]}

    def preview(self) -> dict:
        """Show actual collected counters, never bootstrap secrets or credentials."""
        with self._lock:
            return {"schema": 1, "mode": self.mode, "windows": self.windows,
                    "lost_days": self._state["lost_days"],
                    "days": json.loads(_json(list(self._state["days"].values())))}

    def _save(self) -> bool:
        if self.read_only:
            return False
        try:
            raw = _json(self._state)
            if len(raw) > MAX_STATE:
                raise OSError("Telemetry state budget exceeded")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(self.path.name + ".tmp")
            temporary.write_bytes(raw)
            os.replace(temporary, self.path)
            return True
        except OSError:
            self.status = "storage_error"
            return False

    def set_enabled(self, enabled: bool, *, explicit: bool = False) -> bool:
        with self._lock:
            if self.read_only:
                return False
            if not enabled:
                return self.revoke()
            if self.enabled:
                return True
            if not explicit or self.deletion_pending or self._worker is not None:
                return False
            retired = list(self._state["retired"])
            if self._state["credential"]:
                identity = {"profile": self._state["profile"], "credential": self._state["credential"]}
                if self._state["bootstrap"]:
                    identity["bootstrap"] = self._state["bootstrap"]
                retired.append(identity)
            elif self._state["bootstrap"]:
                retired.append({"bootstrap": self._state["bootstrap"]})
            if len(retired) > 8:
                self.status = "delete_required"
                return False
            token = secrets.token_hex(16)
            try:
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                self.marker.write_text(token, encoding="ascii")
            except OSError:
                self.status = "storage_error"
                return False
            self._generation += 1
            self._state = self._empty()
            self._state["retired"] = retired
            self._state.update(enabled=True, consent_token=token,
                               bootstrap=f"{int(self.clock()):012x}" + secrets.token_hex(26),
                               next_due=self.clock() + 7 * DAY + secrets.randbelow(DAY))
            if not self._save():
                self._state["enabled"] = False
                return False
            self.status = "ready"
            return True

    def revoke(self) -> bool:
        with self._lock:
            if self.read_only:
                return False
            self._generation += 1
            deletion = {key: self._state[key] for key in
                        ("profile", "credential", "bootstrap", "retired", "delete_pending", "delete_retry")}
            self._state = self._empty()
            self._state.update(deletion)
            # Credential remains solely for an explicit delete action.
            try:
                self.marker.parent.mkdir(parents=True, exist_ok=True)
                self.marker.write_text("revoked", encoding="ascii")
            except OSError:
                self.status = "storage_error"
                return False
            saved = self._save()
            if saved:
                retry = self._state["delete_retry"]
                self.status = ("delete_unverified" if self.deletion_pending and retry and retry["mode"] == "unverified"
                               else "delete_pending" if self.deletion_pending else "off")
            return saved

    def delete(self) -> bool:
        """Explicit user action; offline deletion stays pending until server ACK."""
        with self._lock:
            if self.read_only:
                return False
            saved = self.revoke()
            self._state["delete_pending"] = True
            if self._state["delete_retry"] and self._state["delete_retry"]["mode"] == "confirmed":
                self._state["delete_retry"] = None
            self._state["retry_at"] = 0
            saved = self._save() and saved
            self.status = "delete_pending"
        self.poll()
        return saved

    def _today(self) -> str:
        now = self.clock()
        # Refuse a backwards wall clock rather than rewrite activity history.
        if now < self._state["last_clock"] - 300:
            raise ValueError("Clock moved backwards")
        self._state["last_clock"] = max(now, self._state["last_clock"])
        return dt.datetime.fromtimestamp(now, dt.timezone.utc).date().isoformat()

    def _prune(self, today: str) -> None:
        minimum = (dt.date.fromisoformat(today) - dt.timedelta(days=27)).isoformat()
        for day in list(self._state["days"]):
            if day < minimum:
                row_hash = hashlib.sha256(_json(self._state["days"][day])).hexdigest()
                acknowledged = self._state["acked_days"].pop(day, None) == row_hash
                del self._state["days"][day]
                if not acknowledged:
                    self._state["lost_days"] = min(999999, self._state["lost_days"] + 1)
        weeks = {self._week(day) for day in self._state["days"]}
        self._state["revisions"] = {key: value for key, value in
                                    self._state["revisions"].items() if key in weeks}
        # An immutable pending body can expire; drop it whole, never rewrite retry.
        pending = self._state["pending"]
        if pending and all(row["d"] < minimum for row in json.loads(pending["body"])["days"]):
            self._state["pending"] = None

    @staticmethod
    def _week(day: str) -> str:
        date = dt.date.fromisoformat(day)
        return (date - dt.timedelta(days=date.weekday())).isoformat()

    def record(self, event: str, *, features: int = 0, preset: str = "default",
               stage: str = "none", error: str = "none", feedback: str | None = None) -> bool:
        if event not in COUNTERS or type(features) is not int or not 0 <= features <= 65535:
            raise ValueError("Unknown event or feature mask")
        if preset not in PRESETS or stage not in STAGES or error not in ERRORS or (
                feedback is not None and feedback not in FEEDBACK):
            raise ValueError("Unknown telemetry dimension")
        with self._lock:
            if self.read_only or not self.enabled:
                return False
            try:
                day = self._today()
                self._prune(day)
            except ValueError:
                self.status = "clock_error"
                return False
            row = self._state["days"].setdefault(day, {"d": day, "c": {}, "b": self.build,
                                                      "f": features, "p": preset, "coverage": 1})
            if row["b"] != self.build:
                row["b"] = "mixed"
            counters = row["c"]
            counters[event] = min(100000, counters.get(event, 0) + 1)
            row.update(f=features, p=preset, stage=stage, error=error)
            if feedback:
                row["feedback"] = feedback
            if event in {"break_completed", "natural_break_completed"} and not self._state["first_sent"]:
                self._state["first_due"] = True
            return self._save()

    def tick(self, timer_running: bool = False, *, features: int = 0,
             preset: str = "default") -> None:
        """Existing GUI loop records timer presence once per UTC day, then polls."""
        with self._lock:
            if self.read_only:
                return
            if self.enabled and timer_running:
                try:
                    row = self._state["days"].get(self._today(), {})
                    if not row.get("c", {}).get("timer_day"):
                        self.record("timer_day", stage="timer", features=features, preset=preset)
                except ValueError:
                    self.status = "clock_error"
        self.poll()

    def on_quit(self) -> None:
        with self._lock:
            if self.read_only:
                return
            if self.enabled:
                try:
                    row = self._state["days"].get(self._today())
                    if row:
                        row["stage"] = "quit"
                except ValueError:
                    pass
                if not self._state["first_sent"]:
                    self._state["first_due"] = True
                self._save()
        self.poll()  # Daemon only: never join or wait during application quit.

    def _report(self) -> bytes | None:
        state = self._state
        if state["pending"]:
            return state["pending"]["body"].encode("ascii")
        if not state["days"]:
            return None
        # Drain one oldest dirty week per cadence; later weeks stay queued locally.
        weeks = sorted({self._week(day) for day in state["days"]})
        for week in weeks:
            rows = [state["days"][day] for day in sorted(state["days"]) if self._week(day) == week]
            previous = state["revisions"].get(week, {"revision": 0, "hash": ""})
            digest = hashlib.sha256(_json(rows)).hexdigest()
            if digest == previous["hash"]:
                continue
            revision = previous["revision"] + 1
            body = _json({"schema": 1, "consent": 1, "profile": state["profile"],
                          "week": week, "revision": revision, "operation": secrets.token_hex(16),
                          "mode": self.mode, "windows": self.windows,
                          "lost_days": state["lost_days"], "days": rows})
            if len(body) > MAX_BODY:
                self.status = "budget_error"
                return None
            state["pending"] = {"body": body.decode("ascii"), "hash": digest}
            return body
        return None

    def _identities(self) -> list[dict]:
        current = [self._state] if self._state["bootstrap"] or self._state["credential"] else []
        return current + self._state["retired"]

    @staticmethod
    def _identity_token(identity: dict) -> str:
        proof = ({"bootstrap": identity["bootstrap"]} if identity.get("bootstrap") else
                 {key: identity[key] for key in ("profile", "credential")})
        return hashlib.sha256(_json(proof)).hexdigest()

    def _deletion_identity(self) -> dict | None:
        state = self._state
        ordered = ([state] if state["credential"] else []) + state["retired"]
        if state["bootstrap"] and not state["credential"]:
            ordered.append(state)
        # Resolve identities with a retained idempotent deletion proof first;
        # an unverifiable legacy credential must not strand a newer profile.
        return next((identity for identity in ordered if identity.get("bootstrap")),
                    ordered[0] if ordered else None)

    def _matching_delete(self, deletion: dict, credential: str) -> dict | None:
        for identity in self._identities():
            if "bootstrap" in deletion:
                if identity.get("bootstrap") == deletion["bootstrap"]:
                    return identity
            elif identity.get("profile") == deletion["profile"] and identity.get("credential") == credential:
                return identity
        return None

    def _delete_ack(self, body: bytes, credential: str, response: dict) -> bool:
        deletion = json.loads(body)
        matches = (response.get("operation") == hashlib.sha256(deletion["bootstrap"].encode("ascii")).hexdigest()
                   if "bootstrap" in deletion else response.get("profile") == deletion["profile"])
        if not matches or response.get("deleted") is not True:
            return False
        identity = self._matching_delete(deletion, credential)
        if identity is None:
            return True  # Late ACK for an identity already resolved; never clear another one.
        token = self._identity_token(identity)
        if identity is self._state:
            self._state.update(profile="", credential="", bootstrap="")
        else:
            self._state["retired"].remove(identity)
        retry = self._state["delete_retry"]
        if retry and retry["identity"] == token:
            self._state["delete_retry"] = None
        if self.deletion_pending:
            if self._identities():
                retry = self._state["delete_retry"]
                self.status = "delete_unverified" if retry and retry["mode"] == "unverified" else "delete_pending"
            else:
                self._state.update(delete_pending=False, delete_retry={"identity": "", "mode": "confirmed"})
                self.status = "deleted"
        return True

    def _delete_failure(self, body: bytes, credential: str, status: int, retry_after: int) -> None:
        identity = self._matching_delete(json.loads(body), credential)
        if identity is not None and status == 401 and "profile" in json.loads(body) and identity.get("bootstrap"):
            self._state.update(delete_retry={"identity": self._identity_token(identity), "mode": "bootstrap"},
                               retry_at=0, failures=0)
            self.status = "delete_pending"
            return
        # Unknown/auth/schema failure is not an ACK. Keep every authority and use
        # finite retries, including legacy profile-only records without a secret.
        self._failure(503 if 300 <= status < 500 and status != 429 else status, retry_after)
        if identity is not None and 300 <= status < 500 and status != 429:
            self._state["delete_retry"] = {"identity": self._identity_token(identity), "mode": "unverified"}
        if self._state["delete_retry"] and self._state["delete_retry"]["mode"] == "unverified":
            self.status = "delete_unverified"

    def poll(self) -> bool:
        with self._lock:
            if self.read_only:
                return False
            state = self._state
            if self._worker is not None or self.clock() < state["retry_at"]:
                return False
            if state["delete_pending"]:
                # An uncertain bootstrap is deleted directly, never registered again.
                identity = self._deletion_identity()
                if identity is None:
                    state["delete_pending"] = False
                    state["delete_retry"] = {"identity": "", "mode": "confirmed"}
                    self._save()
                    self.status = "deleted"
                    return False
                retry = state["delete_retry"]
                bootstrap_route = bool(retry and retry["identity"] == self._identity_token(identity) and retry["mode"] == "bootstrap")
                if identity.get("credential") and not bootstrap_route:
                    endpoint, body = "delete", _json({"schema": 1, "profile": identity["profile"]})
                    credential = identity["credential"]
                else:
                    endpoint, body = "delete", _json({"schema": 1, "bootstrap": identity["bootstrap"]})
                    credential = ""
            elif not self.enabled:
                return False
            elif not state["credential"]:
                consented_at = int(state["bootstrap"][:12], 16)
                if not self.clock() - 28 * DAY <= consented_at <= self.clock() + 300:
                    self.status = "registration_expired"
                    return False
                endpoint, body = "bootstrap", self._bootstrap_body()
            elif state["first_due"] or state["pending"] or self.clock() >= state["next_due"]:
                try:
                    self._prune(self._today())
                except ValueError:
                    self.status = "clock_error"
                    return False
                endpoint, body = "report", self._report()
                if body is None:
                    return False
            else:
                return False
            if not self._save():
                return False
            generation = self._generation
            if endpoint != "delete":
                credential = state["credential"]
            self._worker = threading.Thread(target=self._send,
                args=(generation, endpoint, body, credential), daemon=True,
                name="PrzerywnikTelemetry")
            self.status = "sending"
            self._worker.start()
            return True

    def _bootstrap_body(self) -> bytes:
        return _json({"schema": 1, "consent": 1, "operation": self._state["bootstrap"]})

    def _send(self, generation: int, endpoint: str, body: bytes, credential: str) -> None:
        try:
            response = self.transport(endpoint, body, credential)
            if not isinstance(response, Response) or not isinstance(response.data, dict):
                response = Response(502)
        except Exception:
            response = Response(503)
        with self._lock:
            try:
                state = self._state
                if generation != self._generation:
                    # Keep late bootstrap credentials for deliberate deletion only.
                    if endpoint == "bootstrap" and response.status == 200:
                        self._accept_identity(response.data, json.loads(body)["operation"])
                        self._save()
                    elif endpoint == "delete" and response.status == 200:
                        self._delete_ack(body, credential, response.data)
                        self._save()
                    return
                if response.status == 200:
                    if endpoint == "bootstrap":
                        if not self._accept_identity(response.data, json.loads(body)["operation"]):
                            self._failure(502, 0)
                            return
                    elif endpoint == "delete":
                        if not self._delete_ack(body, credential, response.data):
                            self._failure(502, 0)
                            return
                    else:
                        sent = json.loads(body)
                        ack = response.data
                        expired_days = ack.get("expired_days", [])
                        if not isinstance(expired_days, list) or len(expired_days) > 7 or any(
                                not isinstance(day, str) or day not in {row["d"] for row in sent["days"]}
                                for day in expired_days):
                            self._failure(502, 0)
                            return
                        if any(ack.get(key) != sent[key] for key in ("profile", "week", "revision")) or ack.get("status") not in {"accepted", "duplicate", "partial", "superseded", "expired"}:
                            self._failure(502, 0)
                            return
                        # ACK removes only the exact immutable operation it names.
                        if state["pending"] and state["pending"]["body"].encode("ascii") == body:
                            state["revisions"][sent["week"]] = {"revision": sent["revision"], "hash": state["pending"]["hash"]}
                            state["pending"] = None
                            if ack["status"] not in {"expired", "superseded"}:
                                expired = set(expired_days)
                                for row in sent["days"]:
                                    if row["d"] not in expired:
                                        state["acked_days"][row["d"]] = hashlib.sha256(_json(row)).hexdigest()
                            state["first_due"] = False
                            state["first_sent"] = True
                            state["next_due"] = self.clock() + 7 * DAY + secrets.randbelow(DAY)
                            # Catch-up sends at most one old week per day, never a burst.
                            current_week = self._week(dt.datetime.fromtimestamp(self.clock(), dt.timezone.utc).date().isoformat())
                            for week in {self._week(day) for day in state["days"] if self._week(day) < current_week}:
                                rows = [state["days"][day] for day in sorted(state["days"]) if self._week(day) == week]
                                digest = hashlib.sha256(_json(rows)).hexdigest()
                                if state["revisions"].get(week, {}).get("hash") != digest:
                                    state["next_due"] = self.clock() + DAY
                                    break
                    self._state.update(failures=0, retry_at=0)
                    if self.status not in {"deleted", "delete_unverified"}:
                        self.status = "delete_pending" if self.deletion_pending else "sent"
                else:
                    if endpoint == "delete":
                        self._delete_failure(body, credential, response.status, response.retry_after)
                    else:
                        self._failure(response.status, response.retry_after)
                self._save()
            finally:
                self._worker = None

    def _accept_identity(self, data: dict, operation: str) -> bool:
        profile, credential = data.get("profile"), data.get("credential")
        if not isinstance(profile, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{16,64}", profile):
            return False
        if not isinstance(credential, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", credential):
            return False
        for identity in self._identities():
            if identity.get("bootstrap") == operation:
                if identity.get("profile") and identity["profile"] != profile:
                    return False
                if identity.get("credential") and identity["credential"] != credential:
                    return False
                identity.update(profile=profile, credential=credential)
                return True
        return False  # The request belongs to neither current nor retained consent.

    def _failure(self, status: int, retry_after: int) -> None:
        state = self._state
        state["failures"] = min(8, state["failures"] + 1)
        if 400 <= status < 500 and status != 429 or 300 <= status < 400:
            state["retry_at"] = 253402214400  # Stop invalid/auth/redirect requests.
            self.status = "rejected"
        else:
            delay = max(DAY, min(7 * DAY, DAY * 2 ** (state["failures"] - 1)))
            if status == 429:
                delay = max(delay, min(7 * DAY, retry_after))
            state["retry_at"] = self.clock() + delay + secrets.randbelow(3600)
            self.status = "offline_pending"
