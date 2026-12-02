"""Fail-closed descriptor, signed Setup, and recovery-file security gates."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import stat
import unicodedata
import urllib.parse
import uuid
from pathlib import Path
from typing import Iterator, Mapping

from . import windows_trust
from .update_checker import (
    RELEASE_PACK_ID_RE,
    UPDATE_PLATFORM,
    compare_versions,
    valid_sha256,
    valid_version,
    version_is_prerelease,
)
from .windows_trust import VerifiedInstaller


DESCRIPTOR_SCHEMA = 1
MAX_SETUP_BYTES = 256 * 1024 * 1024
TRUST_RESOURCE_NAME = "release_trust.json"
_SETUP_FILENAME_RE = re.compile(r"^Przerywnik-Setup-(.+)\.exe$", re.IGNORECASE)
_REPARSE_POINT = 0x400


class UpdateSecurityError(RuntimeError):
    """The update descriptor, signer, installer, or recovery path is unsafe."""


def validate_descriptor(data: Mapping[str, object]) -> dict:
    """Validate and return the exact serialized update descriptor contract."""
    required = {
        "schema", "version", "release_pack_id", "download_url", "sha256",
        "size_bytes", "platform", "channel", "inventory_schema",
    }
    if not isinstance(data, Mapping) or set(data) != required:
        raise UpdateSecurityError("Update descriptor fields do not match the required schema.")
    if (
        isinstance(data.get("schema"), bool)
        or not isinstance(data.get("schema"), int)
        or data.get("schema") != DESCRIPTOR_SCHEMA
        or isinstance(data.get("inventory_schema"), bool)
        or not isinstance(data.get("inventory_schema"), int)
        or data.get("inventory_schema") != 1
    ):
        raise UpdateSecurityError("Unsupported update descriptor schema.")
    version = data.get("version")
    release_pack_id = data.get("release_pack_id")
    url = data.get("download_url")
    digest = data.get("sha256")
    size = data.get("size_bytes")
    platform = data.get("platform")
    channel = data.get("channel")
    if not isinstance(version, str) or not valid_version(version):
        raise UpdateSecurityError("Update descriptor version is invalid.")
    if not isinstance(release_pack_id, str) or RELEASE_PACK_ID_RE.fullmatch(release_pack_id) is None:
        raise UpdateSecurityError("Update descriptor release pack identity is invalid.")
    if not isinstance(digest, str) or not valid_sha256(digest):
        raise UpdateSecurityError("Update descriptor SHA-256 is invalid.")
    if isinstance(size, bool) or not isinstance(size, int) or not 1 <= size <= MAX_SETUP_BYTES:
        raise UpdateSecurityError("Update descriptor size is outside the permitted installer limit.")
    if platform != UPDATE_PLATFORM or not isinstance(channel, str) or channel not in {"stable", "beta"}:
        raise UpdateSecurityError("Update descriptor platform or channel is unsupported.")
    if (channel == "beta") != version_is_prerelease(version):
        raise UpdateSecurityError("Update descriptor channel does not match its SemVer version.")
    if not isinstance(url, str) or not _is_versioned_production_setup_url(url, version):
        raise UpdateSecurityError("Update descriptor URL is not a versioned production Setup URL.")
    return {
        "schema": DESCRIPTOR_SCHEMA,
        "version": version,
        "release_pack_id": release_pack_id,
        "download_url": url,
        "sha256": digest.lower(),
        "size_bytes": size,
        "platform": UPDATE_PLATFORM,
        "channel": channel,
        "inventory_schema": 1,
    }


def _is_versioned_production_setup_url(url: str, version: str) -> bool:
    if len(url) > 2048 or any(ord(char) < 0x21 or ord(char) == 0x7F for char in url):
        return False
    if "?" in url or "#" in url:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        # Require a literal production authority: no credentials, explicit
        # ports, trailing-dot host aliases, or query/fragment ambiguity.
        authority = parsed.netloc.casefold()
        hostname = parsed.hostname.casefold() if parsed.hostname else ""
        if (
            parsed.scheme.casefold() != "https"
            or authority not in {"eplecy.pl", "www.eplecy.pl"}
            or hostname not in {"eplecy.pl", "www.eplecy.pl"}
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or parsed.query
            or parsed.fragment
            or "%" in parsed.path
            or "\\" in parsed.path
        ):
            return False
    except ValueError:
        return False
    components = parsed.path.split("/")
    if not parsed.path.startswith("/") or any(part in {"", ".", ".."} for part in components[1:-1]):
        return False
    match = _SETUP_FILENAME_RE.fullmatch(components[-1])
    return match is not None and match.group(1) == version


def descriptor_from_offer(info, current_version: str, current_channel: str) -> dict:  # noqa: ANN001
    """Build the strict installer descriptor from a validated update offer.

    Beta may transition to stable, matching UpdateChecker's runtime policy;
    stable installations never accept beta offers.
    """
    if (
        not isinstance(current_version, str)
        or not valid_version(current_version)
        or not isinstance(current_channel, str)
        or current_channel not in {"stable", "beta"}
    ):
        raise UpdateSecurityError("Installed version or channel is invalid.")
    version = getattr(info, "version", None)
    channel = getattr(info, "channel", None)
    if not isinstance(version, str) or not valid_version(version) or compare_versions(version, current_version) <= 0:
        raise UpdateSecurityError("Update offer is not newer than the installed version.")
    if not isinstance(channel, str) or channel not in {"stable", "beta"} or (
        (channel == "beta") != version_is_prerelease(version)
    ):
        raise UpdateSecurityError("Update offer channel does not match its version.")
    if current_channel == "stable" and channel != "stable":
        raise UpdateSecurityError("Stable installations cannot accept beta offers.")
    if getattr(info, "package_type", None) != "installer":
        raise UpdateSecurityError("Only signed Setup installer offers are accepted here.")
    descriptor = {
        "schema": 1,
        "version": version,
        "release_pack_id": getattr(info, "release_pack_id", None),
        "download_url": getattr(info, "download_url", None),
        "sha256": getattr(info, "sha256", None),
        "size_bytes": getattr(info, "size_bytes", None),
        "platform": getattr(info, "platform", None),
        "channel": channel,
        "inventory_schema": 1,
    }
    return validate_descriptor(descriptor)


def load_publishers(resource_dir: Path | None = None) -> tuple[str, ...]:
    """Read signer names only from the bundled release trust resource.

    Missing, malformed, empty, or reparse-backed resources produce an empty
    policy, which native signature verification rejects.
    """
    try:
        if resource_dir is None:
            from .app_paths import RESOURCE_DIR

            root = RESOURCE_DIR
        else:
            root = Path(resource_dir)
        _assert_plain_path(root, require_exists=True)
        if not root.is_dir():
            return ()
        trust_path = root / TRUST_RESOURCE_NAME
        _assert_plain_path(trust_path, require_exists=True)
        if trust_path.stat().st_size > 16_384:
            return ()
        raw = trust_path.read_bytes()
        if len(raw) > 16_384:
            return ()
        payload = json.loads(raw.decode("utf-8"))
        if (
            not isinstance(payload, dict)
            or set(payload) != {"schema", "publishers"}
            or isinstance(payload.get("schema"), bool)
            or payload.get("schema") != 1
            or not isinstance(payload.get("publishers"), list)
            or not payload["publishers"]
            or len(payload["publishers"]) > 16
        ):
            return ()
        publishers: list[str] = []
        seen: set[str] = set()
        for value in payload["publishers"]:
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 256
                or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
            ):
                return ()
            normalized = unicodedata.normalize("NFKC", value.strip()).casefold()
            if normalized in seen:
                return ()
            seen.add(normalized)
            publishers.append(value.strip())
        return tuple(publishers)
    except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError, UpdateSecurityError):
        return ()


def check_setup(path: Path, descriptor: Mapping[str, object], publishers: tuple[str, ...], *, release_proof: bytes | None = None) -> VerifiedInstaller:
    validated = validate_descriptor(descriptor)
    if release_proof is not None:
        from .release_trust import verify_setup
        _assert_plain_path(Path(path), require_exists=True)
        return verify_setup(Path(path), validated, release_proof)
    if not isinstance(publishers, tuple) or not publishers:
        raise UpdateSecurityError("No immutable Authenticode publisher policy is configured.")
    _assert_plain_path(Path(path), require_exists=True)
    try:
        resolved = Path(path).resolve(strict=True)
        verified = windows_trust.verify_installer(
            resolved,
            publishers,
            expected_version=validated["version"],
            expected_product_name="Przerywnik",
        )
    except Exception as exc:
        raise UpdateSecurityError("Windows did not verify the downloaded Setup.") from exc
    _require_descriptor_match(verified, validated)
    return verified


def _require_descriptor_match(verified: VerifiedInstaller, descriptor: Mapping[str, object]) -> None:
    if (
        verified.sha256.casefold() != descriptor["sha256"]
        or verified.size_bytes != descriptor["size_bytes"]
        or verified.product_version != descriptor["version"]
    ):
        raise UpdateSecurityError("Verified Setup bytes do not match the update descriptor.")


@contextlib.contextmanager
def pinned_setup(
    path: Path,
    descriptor: Mapping[str, object],
    publishers: tuple[str, ...],
    *, release_proof: bytes | None = None,
) -> Iterator[Path]:
    """Hold a no-write/no-delete file handle across verification and execution."""
    validated = validate_descriptor(descriptor)
    if release_proof is None and (not isinstance(publishers, tuple) or not publishers):
        raise UpdateSecurityError("No immutable Authenticode publisher policy is configured.")
    candidate = Path(path)
    _assert_plain_path(candidate, require_exists=True)
    resolved = candidate.resolve(strict=True)
    handle: int | None = None
    try:
        handle = windows_trust._open_readonly_file(resolved)
        identity_before = windows_trust._file_identity(handle)
        verified = (check_setup(resolved, validated, publishers) if release_proof is None else
                    check_setup(resolved, validated, publishers, release_proof=release_proof))
        identity_after = windows_trust._file_identity(handle)
        if identity_before != identity_after:
            raise UpdateSecurityError("Setup file identity changed after verification.")
        _require_descriptor_match(verified, validated)
        yield resolved
    finally:
        if handle is not None:
            windows_trust._close_readonly_file(handle)


def cache_recovery_setup(
    source: Path,
    descriptor: Mapping[str, object],
    profile: Path,
    publishers: tuple[str, ...],
    *, release_proof: bytes | None = None,
) -> Path:
    """Cache one verified Setup without replacing existing recovery bytes."""
    validated = validate_descriptor(descriptor)
    if release_proof is None and (not isinstance(publishers, tuple) or not publishers):
        raise UpdateSecurityError("No immutable Authenticode publisher policy is configured.")
    profile_root = Path(profile)
    _assert_plain_path(profile_root, require_exists=True)
    if not profile_root.is_dir():
        raise UpdateSecurityError("Recovery profile is not a plain directory.")
    source_path = Path(source)
    _assert_plain_path(source_path, require_exists=True)
    updates = _ensure_plain_child(profile_root, "updates")
    recovery = _ensure_plain_child(updates, "recovery")
    version_dir = _ensure_plain_child(recovery, validated["version"])
    destination = version_dir / "Setup.exe"
    def verify(path):
        return (check_setup(path, validated, publishers) if release_proof is None else
                check_setup(path, validated, publishers, release_proof=release_proof))
    _assert_plain_path(destination, require_exists=False)
    if _exists_without_following(destination):
        verify(destination)
        return destination

    temporary = version_dir / f".Setup-{uuid.uuid4().hex}.tmp.exe"
    temporary_identity = None
    try:
        options = {} if release_proof is None else {"release_proof": release_proof}
        with pinned_setup(source_path, validated, publishers, **options) as verified_source:
            temporary_identity = _copy_new_file(verified_source, temporary)
        _assert_plain_path(temporary, require_exists=True)
        verify(temporary)
        _assert_plain_path(version_dir, require_exists=True)
        _publish_new_file(temporary, destination)
        _assert_plain_path(destination, require_exists=True)
        verify(destination)
        return destination
    except FileExistsError:
        # A concurrent writer may have published the same version. Accept it
        # only after full signature/hash/version verification; never overwrite.
        if _exists_without_following(destination):
            verify(destination)
            return destination
        raise
    finally:
        if temporary_identity is not None:
            _discard_created_file(temporary, temporary_identity)


def _exists_without_following(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _assert_plain_path(path: Path, *, require_exists: bool) -> None:
    absolute = Path(os.path.abspath(path))
    parts = absolute.parts
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        try:
            details = current.lstat()
        except FileNotFoundError:
            if require_exists:
                raise UpdateSecurityError("A required update path component is missing.")
            continue
        if stat.S_ISLNK(details.st_mode) or getattr(details, "st_file_attributes", 0) & _REPARSE_POINT:
            raise UpdateSecurityError("Update path contains a symbolic link or reparse point.")
    if require_exists and not absolute.exists():
        raise UpdateSecurityError("A required update path is missing.")


def _ensure_plain_child(parent: Path, name: str) -> Path:
    _assert_plain_path(parent, require_exists=True)
    target = parent / name
    try:
        target.mkdir(mode=0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise UpdateSecurityError("Could not create the recovery directory.") from exc
    _assert_plain_path(target, require_exists=True)
    if not target.is_dir():
        raise UpdateSecurityError("Recovery path component is not a directory.")
    return target


def _discard_created_file(path: Path, identity: os.stat_result) -> None:
    # GENERATED_TEMP_OK: same-run rejected copy or copied into durable recovery.
    try:
        _assert_plain_path(path, require_exists=True)
        current = path.stat()
        if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
            path.unlink()
    except (OSError, UpdateSecurityError):
        pass


def _copy_new_file(source: Path, destination: Path) -> os.stat_result:
    _assert_plain_path(destination.parent, require_exists=True)
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(destination, flags, 0o600)
    except OSError as exc:
        raise UpdateSecurityError("Could not create an exclusive recovery Setup file.") from exc
    identity = None
    try:
        with os.fdopen(descriptor, "wb") as outgoing:
            identity = os.fstat(outgoing.fileno())
            with source.open("rb") as incoming:
                shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
            outgoing.flush()
            os.fsync(outgoing.fileno())
            return os.fstat(outgoing.fileno())
    except Exception as exc:
        if identity is not None:
            _discard_created_file(destination, identity)
        raise UpdateSecurityError("Could not copy the verified Setup into recovery storage.") from exc


def _publish_new_file(temporary: Path, destination: Path) -> None:
    _assert_plain_path(destination.parent, require_exists=True)
    if _exists_without_following(destination):
        raise FileExistsError(destination)
    if os.name == "nt":
        # Windows os.rename is atomic and fails if the target already exists.
        os.rename(temporary, destination)
    else:
        # POSIX rename replaces; exclusive hard-link publication does not.
        os.link(temporary, destination)
        temporary.unlink()
