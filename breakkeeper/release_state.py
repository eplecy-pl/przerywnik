"""Bounded verified proof cache and durable anti-downgrade high-water mark.

Only technical updater state is written. No expiry is imposed on valid recovery
proofs. Deletion/restoration by the local account and server freeze are outside
this mechanism's guarantees.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from functools import cmp_to_key
import json
import os
from pathlib import Path
import secrets
import threading

from .app_paths import SingleInstanceLock, _reject_reparse_path
from .feed_client import USER_AGENT
from .networking import JSON_CONTENT_TYPES, open_allowed_https, require_content_type
from .release_signatures import MAX_ENVELOPE_BYTES, ReleaseSignatureError, proof_url, verify_release_proof
from .release_trust import descriptor_for_proof, proof_for_descriptor, proof_for_offer, verify_runtime
from .update_checker import UpdateInfo, compare_versions
from .update_security import cache_recovery_setup, descriptor_from_offer, validate_descriptor

_STATE_NAME = "verified-releases.json"
_MAX_STATE_BYTES = 8 * (MAX_ENVELOPE_BYTES * 4 // 3 + 1024)
_THREAD_LOCK = threading.RLock()


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReleaseSignatureError("Powtórzone pole stanu podpisanych wydań.")
        result[key] = value
    return result


def _read(profile: Path) -> dict[str, bytes]:
    path = Path(profile) / "updates" / _STATE_NAME
    _reject_reparse_path(path)
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_STATE_BYTES + 1)
    except FileNotFoundError:
        return {}
    if len(raw) > _MAX_STATE_BYTES:
        raise ReleaseSignatureError("Stan podpisanych wydań przekracza limit.")
    try:
        state = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs)
        if (type(state) is not dict or set(state) != {"schema", "highest", "proofs"}
                or type(state["schema"]) is not int or state["schema"] != 1
                or type(state["proofs"]) is not dict or not 1 <= len(state["proofs"]) <= 8):
            raise ValueError
        proofs = {}
        for version, encoded in state["proofs"].items():
            if type(encoded) is not str:
                raise ValueError
            decoded = base64.b64decode(encoded, validate=True)
            if base64.b64encode(decoded).decode("ascii") != encoded:
                raise ValueError
            verify_release_proof(decoded, expected_version=version)
            proofs[version] = decoded
        if state["highest"] != max(proofs, key=cmp_to_key(compare_versions)):
            raise ValueError
        return proofs
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        raise ReleaseSignatureError("Uszkodzony stan podpisanych wydań. Zachowano go do naprawy.") from exc


@contextmanager
def _state_lock(profile: Path):
    with _THREAD_LOCK:
        root = Path(profile) / "updates"
        _reject_reparse_path(root)
        root.mkdir(parents=True, exist_ok=True)
        _reject_reparse_path(root)
        lock = SingleInstanceLock(root / "release-state.lock")
        if not lock.acquire():
            raise ReleaseSignatureError("Inny proces zapisuje stan podpisanych wydań. Spróbuj ponownie.")
        try:
            yield
        finally:
            lock.release()


def _write(profile: Path, proofs: dict[str, bytes], protect_versions=()) -> None:
    ordered = sorted(proofs, key=cmp_to_key(compare_versions), reverse=True)
    protected = {v for v in protect_versions if v in proofs} | {ordered[0]}
    if len(protected) > 8:
        raise ReleaseSignatureError("Zbyt wiele aktywnych dowodów wydania.")
    keep = set(protected)
    for version in ordered:
        if len(keep) >= 8:
            break
        keep.add(version)
    value = {"schema": 1, "highest": ordered[0], "proofs": {
        version: base64.b64encode(proofs[version]).decode("ascii") for version in ordered if version in keep}}
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    if len(raw) > _MAX_STATE_BYTES:
        raise ReleaseSignatureError("Zbyt duży stan podpisanych wydań.")
    path = Path(profile) / "updates" / _STATE_NAME
    _reject_reparse_path(path)
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    identity = None
    try:
        with temporary.open("xb") as stream:
            identity = os.fstat(stream.fileno())
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        _reject_reparse_path(path)
        _reject_reparse_path(path.parent)
        os.replace(temporary, path)
    finally:
        if identity is not None:
            # GENERATED_TEMP_OK: exclusive temporary created by this call only.
            from .runtime_bundle import remove_owned_copy
            remove_owned_copy(temporary, identity)


def proof_for(profile: Path, version: str) -> bytes:
    proofs = _read(profile)
    if version not in proofs:
        raise ReleaseSignatureError("Brakuje zweryfikowanego podpisu tej wersji.")
    return proofs[version]


def store_verified_proof(profile: Path, raw: bytes, *, protect_versions=()) -> None:
    proof = verify_release_proof(raw)
    with _state_lock(profile):
        proofs = _read(profile)
        version = proof.payload["version"]
        if version in proofs and verify_release_proof(proofs[version]).payload != proof.payload:
            raise ReleaseSignatureError("Inne wydanie ma już tę samą wersję. Wymagana jest nowa wersja.")
        proofs[version] = raw
        _write(profile, proofs, protect_versions)


def _accept_offer(profile: Path, current_version: str, current_channel: str, descriptor: dict, raw: bytes) -> None:
    proof_for_descriptor(raw, descriptor)
    if compare_versions(descriptor["version"], current_version) <= 0 or (current_channel == "stable" and descriptor["channel"] != "stable"):
        raise ReleaseSignatureError("Aktualizacja nie jest nowszym wydaniem tego kanału.")
    with _state_lock(profile):
        proofs = _read(profile)
        if proofs and compare_versions(descriptor["version"], max(proofs, key=cmp_to_key(compare_versions))) < 0:
            raise ReleaseSignatureError("Oferta jest starsza od już zweryfikowanego wydania.")
        version = descriptor["version"]
        if version in proofs and verify_release_proof(proofs[version]).payload != verify_release_proof(raw).payload:
            raise ReleaseSignatureError("Powtórzona wersja ma inne podpisane pliki.")
        proofs[version] = raw
        _write(profile, proofs, (current_version, version))


def require_newer_offer(profile: Path, current_descriptor: dict, next_descriptor: dict, raw: bytes) -> None:
    current = validate_descriptor(current_descriptor)
    candidate = validate_descriptor(next_descriptor)
    _accept_offer(profile, current["version"], current["channel"], candidate, raw)


def _require_active(cancel_event) -> None:
    from .update_installer import UpdateCancelled
    if cancel_event is not None and cancel_event.is_set():
        raise UpdateCancelled()


def fetch_release_proof(profile: Path, version: str, *, cancel_event=None) -> bytes:
    _require_active(cancel_event)
    cached = _read(profile).get(version)
    if cached is not None:
        _require_active(cancel_event)
        return cached
    url = proof_url(version)
    with open_allowed_https(url, ["eplecy.pl"], timeout=15, user_agent=USER_AGENT, exact_host="eplecy.pl") as response:
        require_content_type(response, JSON_CONTENT_TYPES)
        # Redirects within the domain must not substitute another version/path.
        if response.geturl() != url:
            raise ReleaseSignatureError("Serwer przekierował podpis wydania pod inny adres.")
        raw = response.read(MAX_ENVELOPE_BYTES + 1)
    _require_active(cancel_event)
    verify_release_proof(raw, expected_version=version)
    return raw


def verify_available_offer(profile: Path, info: UpdateInfo, current_version: str, current_channel: str) -> bytes:
    descriptor = descriptor_from_offer(info, current_version, current_channel)
    raw = fetch_release_proof(profile, descriptor["version"])
    proof_for_offer(raw, info)
    _accept_offer(profile, current_version, current_channel, descriptor, raw)
    return raw


def ensure_current_release(executable: Path, profile: Path, cancel_event=None) -> tuple[dict, bytes, Path]:
    """Prepare authenticated recovery before any in-app update; never at startup."""
    from . import APP_VERSION
    from .update_installer import UpdateInstaller

    raw = fetch_release_proof(profile, APP_VERSION, cancel_event=cancel_event)
    descriptor = descriptor_for_proof(raw)
    verify_runtime(executable, raw, expected_version=APP_VERSION)
    _require_active(cancel_event)
    store_verified_proof(profile, raw, protect_versions=(APP_VERSION,))
    installer = UpdateInstaller(["eplecy.pl"], updates_dir=Path(profile) / "updates", app_dir=Path(executable).parent)
    cached = Path(profile) / "updates" / "recovery" / APP_VERSION / "Setup.exe"
    if cached.exists():
        from .update_security import check_setup
        check_setup(cached, descriptor, (), release_proof=raw)
        source = cached
    else:
        source = installer.download(UpdateInfo(descriptor["version"], descriptor["channel"], "optional", "", "",
            descriptor["download_url"], descriptor["sha256"], "0.0.0", package_type="installer",
            release_pack_id=descriptor["release_pack_id"], platform=descriptor["platform"], size_bytes=descriptor["size_bytes"]),
            cancel=cancel_event)
    _require_active(cancel_event)
    cached = cache_recovery_setup(source, descriptor, profile, (), release_proof=raw)
    # The descriptor is derived solely from the signed proof, never a raw cache.
    from .update_transaction import write_record
    _require_active(cancel_event)
    write_record(Path(executable).parent / "recovery.json", descriptor)
    return descriptor, raw, cached
