"""Versioned, pinned Ed25519 release proofs. No network key discovery."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

CONTEXT = "eplecy.przerywnik.release.v1"
MESSAGE_PREFIX = CONTEXT.encode("ascii") + b"\x00"
DOWNLOAD_BASE = "https://eplecy.pl/wp-content/uploads/przerywnik-releases"
MAX_ENVELOPE_BYTES = 64 * 1024
MAX_PAYLOAD_BYTES = 16 * 1024
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:0|[1-9A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9A-Za-z-][0-9A-Za-z-]*))*)?\Z")


class ReleaseSignatureError(ValueError):
    """A proof, key resource or signed payload failed closed."""


@dataclass(frozen=True)
class ReleaseProof:
    raw: bytes
    payload: dict
    key_ids: tuple[str, ...]


def _fail() -> None:
    raise ReleaseSignatureError("Nieprawidłowy podpis lub kontrakt wydania.")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            _fail()
        result[key] = value
    return result


def _json(raw: bytes, limit: int) -> dict:
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        _fail()
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                           parse_constant=lambda _: _fail())
    except (ValueError, UnicodeError, RecursionError):
        _fail()
    if type(value) is not dict:
        _fail()
    return value


def _canonical(value: dict) -> bytes:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError):
        _fail()


def _fields(value, names):
    if type(value) is not dict or set(value) != set(names.split()):
        _fail()


def _b64(value, size=None):
    if type(value) is not str:
        _fail()
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        _fail()
    if base64.b64encode(raw).decode("ascii") != value or (size is not None and len(raw) != size):
        _fail()
    return raw


def _hash(value):
    if type(value) is not str or not _HASH.fullmatch(value):
        _fail()


def _version(value):
    if type(value) is not str or len(value) > 128 or not _VERSION.fullmatch(value):
        _fail()


def public_key_id(raw: bytes) -> str:
    if type(raw) is not bytes or len(raw) != 32:
        _fail()
    return hashlib.sha256(raw).hexdigest()


def load_release_keys(resource_dir: Path | None = None) -> dict[str, bytes]:
    if resource_dir is None:
        from .app_paths import RESOURCE_DIR
        resource_dir = RESOURCE_DIR
    try:
        path = Path(os.path.abspath(Path(resource_dir) / "release_keys.json"))
        for item in [*reversed(path.parents), path]:
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise OSError
        with path.open("rb") as stream:
            raw = stream.read(MAX_ENVELOPE_BYTES + 1)
    except OSError:
        raise ReleaseSignatureError("Brak prawidłowego lokalnego zasobu kluczy wydania.") from None
    obj = _json(raw, MAX_ENVELOPE_BYTES)
    _fields(obj, "schema keys")
    if type(obj["schema"]) is not int or obj["schema"] != 1 or type(obj["keys"]) is not list or not 1 <= len(obj["keys"]) <= 8:
        _fail()
    keys = {}
    for item in obj["keys"]:
        _fields(item, "key_id public_key")
        key = _b64(item["public_key"], 32)
        kid = public_key_id(key)
        if item["key_id"] != kid or kid in keys:
            _fail()
        keys[kid] = key
    return keys


def canonical_payload(payload: dict) -> bytes:
    _fields(payload, "schema context product version channel platform release_pack_id download_base artifacts runtime")
    if type(payload["schema"]) is not int or payload["schema"] != 1:
        _fail()
    if payload["context"] != CONTEXT or payload["product"] != "Przerywnik" or payload["platform"] != "windows-x64" or payload["download_base"] != DOWNLOAD_BASE:
        _fail()
    version = payload["version"]
    _version(version)
    if payload["channel"] != ("beta" if "-" in version else "stable"):
        _fail()
    if type(payload["release_pack_id"]) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{5,127}", payload["release_pack_id"]):
        _fail()
    _fields(payload["artifacts"], "setup portable update")
    for kind, template in (("setup", "Przerywnik-Setup-{}.exe"), ("portable", "Przerywnik-portable-{}.zip"), ("update", "Przerywnik-update-{}.zip")):
        item = payload["artifacts"][kind]
        _fields(item, "filename size_bytes sha256")
        maximum = (256 if kind == "setup" else 250) * 1024 * 1024
        if item["filename"] != template.format(version) or type(item["size_bytes"]) is not int or not 0 < item["size_bytes"] <= maximum:
            _fail()
        _hash(item["sha256"])
    _fields(payload["runtime"], "filename sha256 inventory_sha256")
    if payload["runtime"]["filename"] != "Przerywnik.exe":
        _fail()
    _hash(payload["runtime"]["sha256"])
    _hash(payload["runtime"]["inventory_sha256"])
    raw = _canonical(payload)
    if len(raw) > MAX_PAYLOAD_BYTES:
        _fail()
    return raw


def proof_filename(version: str) -> str:
    _version(version)
    return f"Przerywnik-release-{version}.sig"


def proof_url(version: str) -> str:
    return DOWNLOAD_BASE + "/" + proof_filename(version)


def verify_release_proof(raw: bytes, *, trusted_keys: Mapping[str, bytes] | None = None,
                         expected_version: str | None = None) -> ReleaseProof:
    envelope = _json(raw, MAX_ENVELOPE_BYTES)
    _fields(envelope, "schema payload signatures")
    if type(envelope["schema"]) is not int or envelope["schema"] != 1 or raw != _canonical(envelope) + b"\n":
        _fail()
    payload_raw = _b64(envelope["payload"])
    if not 0 < len(payload_raw) <= MAX_PAYLOAD_BYTES:
        _fail()
    signatures = envelope["signatures"]
    if type(signatures) is not list or not 1 <= len(signatures) <= 4:
        _fail()
    keys = load_release_keys() if trusted_keys is None else trusted_keys
    if not isinstance(keys, Mapping) or not 1 <= len(keys) <= 8:
        _fail()
    for kid, key in keys.items():
        if public_key_id(key) != kid:
            _fail()
    seen, verified = set(), []
    for entry in signatures:
        _fields(entry, "key_id signature")
        kid = entry["key_id"]
        _hash(kid)
        signature = _b64(entry["signature"], 64)
        if kid in seen:
            _fail()
        seen.add(kid)
        if kid in keys:
            try:
                Ed25519PublicKey.from_public_bytes(keys[kid]).verify(signature, MESSAGE_PREFIX + payload_raw)
            except (InvalidSignature, ValueError):
                _fail()
            verified.append(kid)
    if not verified:
        _fail()
    # Authentication precedes parsing and every use of signed fields.
    payload = _json(payload_raw, MAX_PAYLOAD_BYTES)
    if canonical_payload(payload) != payload_raw:
        _fail()
    if expected_version is not None and payload["version"] != expected_version:
        _fail()
    return ReleaseProof(raw, payload, tuple(verified))
