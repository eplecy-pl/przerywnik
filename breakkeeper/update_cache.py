"""Bounded cleanup for this app's own verified updater staging and recovery cache.

Runtime deletion is limited to completed, owner-bounded update artifacts. This
is classified as USER_STATE_RESET_OK for finished recovery state and follows
the existing Przerywnik updater-staging owner boundary in SAFETY_POLICY_LEDGER.
No profile-wide, recursive, wildcard, or user-data cleanup is performed.
"""
from __future__ import annotations

import hashlib
import base64
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from .update_checker import valid_version
from .update_security import MAX_SETUP_BYTES, UpdateSecurityError, validate_descriptor
from .release_inventory import validate_inventory
from .runtime_bundle import bundle_files
from .app_paths import SingleInstanceLock
from .update_process import inspect_identity

_NONCE = re.compile(r"[a-f0-9]{32}\Z")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")
_MAX_ENTRIES = 128
_MAX_RECORD = 256 * 1024
_MAX_STATE = 8 * 1024 * 1024
_REPARSE_POINT = 0x400
_TOP_LEVEL_FILES = {
    "update.lock", "pending.json", "last-result.json", "manifest-cache.json",
    "check-schedule.json", "setup-pending.ini",
    "verified-releases.json", "release-state.lock",
}
_SETUP_COMPLETE = re.compile(r"setup-complete-[a-f0-9]{32}\.ini\Z")
_RELEASE_STATE_TEMP = re.compile(r"verified-releases\.json\.[a-f0-9]{16}\.tmp\Z")
_OPERATION_FILES = {
    "request.json", "state.json", "ready.json", "health.json", "cancel.json",
    "completed-pointer.json", "candidate.exe", "helper",
}
_OPTIONAL_METADATA = ("ready.json", "health.json", "cancel.json")
_CLEANUP_PROGRESS = "cleanup_progress"


def cleanup_completed(
    profile: Path,
    *,
    keep_versions: set[str],
    active_nonce: str | None,
) -> dict[str, Any]:
    """Remove only verified completed transaction staging and stale Setup caches.

    The caller owns update.lock and app.lock. An invalid top-level inventory,
    reparse point, malformed pending pointer, or overlarge scan causes a no-op.
    Active/pending/unknown transactions are left untouched.
    """
    result: dict[str, Any] = {
        "scanned_operations": 0,
        "removed_operations": 0,
        "removed_operation_bytes": 0,
        "removed_recovery_versions": 0,
        "removed_recovery_bytes": 0,
        "skipped_active": 0,
        "skipped_pending": 0,
        "skipped_unknown": 0,
        "skipped_changed": 0,
        "skipped_locked": 0,
        "bounded": True,
        "blocked": "",
    }

    root = Path(os.path.abspath(profile))
    if (not root.is_absolute() or root == Path(root.anchor)
            or not _plain_path(root, require_exists=True) or not root.is_dir()):
        result["blocked"] = "profile_path"
        return result
    updates = root / "updates"
    if not _plain_path(updates, require_exists=True) or not updates.is_dir():
        result["blocked"] = "updates_path"
        return result
    if active_nonce is not None and not _NONCE.fullmatch(active_nonce):
        result["blocked"] = "active_nonce"
        return result
    try:
        keeps = set(keep_versions)
    except TypeError:
        result["blocked"] = "keep_versions"
        return result
    if any(not isinstance(version, str) or not valid_version(version) for version in keeps):
        result["blocked"] = "keep_versions"
        return result

    entries = _bounded_entries(updates)
    if entries is None:
        result["bounded"] = False
        result["blocked"] = "entry_limit"
        return result
    for path, details in entries:
        name = path.name
        if name == "recovery":
            if not _is_plain_directory(path, details):
                result["blocked"] = "recovery_path"
                return result
        elif name in {"downloads", "preparation-recovery"}:
            # DownloadCache owns this directory. Its contents are outside this
            # cleanup's scope; accept only the plain directory and never walk it.
            if not _is_plain_directory(path, details):
                result["blocked"] = "downloads_path"
                return result
        elif _NONCE.fullmatch(name):
            if not _is_plain_directory(path, details):
                result["blocked"] = "transaction_path"
                return result
        elif name in _TOP_LEVEL_FILES or _SETUP_COMPLETE.fullmatch(name) or _RELEASE_STATE_TEMP.fullmatch(name):
            if not stat.S_ISREG(details.st_mode):
                result["blocked"] = "top_level_file"
                return result
        else:
            result["blocked"] = "unknown_top_level"
            return result

    pending_path = updates / "pending.json"
    pending_nonce: str | None = None
    if _exists(pending_path):
        try:
            pointer = _read_json(pending_path, 1_024)
            if (set(pointer) != {"schema", "nonce"} or type(pointer["schema"]) is not int or pointer["schema"] != 1
                    or not isinstance(pointer["nonce"], str) or not _NONCE.fullmatch(pointer["nonce"])
                    or not _plain_path(pending_path, require_exists=True)):
                raise ValueError("invalid pending pointer")
            pending_nonce = pointer["nonce"]
        except (OSError, ValueError, TypeError):
            result["blocked"] = "pending_pointer"
            return result

    # Retain Setup versions needed by the active or pending request even if a
    # caller's keep set is stale. An unreadable request prevents cache pruning.
    recovery_proof_incomplete = False
    for protected_nonce in {nonce for nonce in (active_nonce, pending_nonce) if nonce is not None}:
        protected_folder = updates / protected_nonce
        try:
            protected_request = _read_json(protected_folder / "request.json", _MAX_RECORD)
            protected_descriptors = _validate_request(protected_request, root, protected_nonce)
            keeps.update((protected_descriptors["current"]["version"],
                          protected_descriptors["next"]["version"]))
        except (OSError, ValueError, TypeError, UpdateSecurityError, _ChangedFile):
            recovery_proof_incomplete = True

    recovery = updates / "recovery"
    recovery_entries: list[tuple[Path, os.stat_result]] = []
    if _exists(recovery):
        scanned_recovery = _bounded_entries(recovery)
        if scanned_recovery is None:
            result["bounded"] = False
            result["blocked"] = "recovery_entry_limit"
            return result
        recovery_entries = scanned_recovery

    plans: list[dict[str, Any]] = []
    descriptors_by_version: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for path, _details in entries:
        nonce = path.name
        if not _NONCE.fullmatch(nonce):
            continue
        result["scanned_operations"] += 1
        if nonce == active_nonce:
            result["skipped_active"] += 1
            continue
        if nonce == pending_nonce:
            result["skipped_pending"] += 1
            continue
        try:
            plan = _load_operation(root, path, nonce)
        except _ChangedFile:
            result["skipped_changed"] += 1
            continue
        except (OSError, ValueError, TypeError, UpdateSecurityError):
            result["skipped_unknown"] += 1
            continue
        if plan is None:
            result["skipped_unknown"] += 1
            continue
        plans.append(plan)
        for descriptor in (plan["current"], plan["next"]):
            descriptors_by_version.setdefault(descriptor["version"], []).append((descriptor, nonce))

    protected_operations: set[str] = set()
    recovery_plans: list[dict[str, Any]] = []
    for path, details in recovery_entries:
        if recovery_proof_incomplete:
            break
        version = path.name
        if not valid_version(version) or not _is_plain_directory(path, details):
            continue
        if version in keeps:
            continue
        candidates = descriptors_by_version.get(version, [])
        if not candidates:
            continue
        normalized = {json.dumps(item[0], sort_keys=True, separators=(",", ":")) for item in candidates}
        if len(normalized) != 1:
            protected_operations.update(nonce for _descriptor, nonce in candidates)
            result["skipped_changed"] += 1
            continue
        descriptor = candidates[0][0]
        try:
            children = _bounded_entries(path)
            if children is None or len(children) > 1:
                raise _ChangedFile("unknown recovery entry")
            setup = path / "Setup.exe"
            if children:
                child, child_stat = children[0]
                if child.name != "Setup.exe" or not stat.S_ISREG(child_stat.st_mode):
                    raise _ChangedFile("unknown recovery entry")
                actual = _file_identity(setup)
                if actual != (descriptor["size_bytes"], descriptor["sha256"]):
                    raise _ChangedFile("recovery cache does not match its descriptor")
                cache_size = actual[0]
            else:
                cache_size = 0
            recovery_plans.append({"path": path, "version": version, "descriptor": descriptor,
                                   "size": cache_size, "nonces": {nonce for _item, nonce in candidates}})
        except (OSError, ValueError, _ChangedFile):
            protected_operations.update(nonce for _descriptor, nonce in candidates)
            result["skipped_changed"] += 1

    # Verified Setup bytes are removed before their transaction receipts, so a
    # locked cache leaves its completed request available to prove ownership on retry.
    for plan in recovery_plans:
        setup = plan["path"] / "Setup.exe"
        try:
            if _exists(setup):
                _unlink_exact(setup)
            _rmdir_empty(plan["path"])
            result["removed_recovery_versions"] += 1
            result["removed_recovery_bytes"] += plan["size"]
        except _ChangedFile:
            protected_operations.update(plan["nonces"])
            result["skipped_changed"] += 1
        except OSError:
            protected_operations.update(plan["nonces"])
            result["skipped_locked"] += 1

    for plan in plans:
        if plan["nonce"] in protected_operations:
            continue
        try:
            removed_bytes = _remove_operation(plan)
        except _ChangedFile:
            result["skipped_changed"] += 1
            continue
        except OSError:
            result["skipped_locked"] += 1
            continue
        if removed_bytes is not None:
            result["removed_operations"] += 1
            result["removed_operation_bytes"] += removed_bytes

    return result


class _ChangedFile(Exception):
    pass


def quarantine_preparations(profile: Path) -> dict[str, Any]:
    """Preserve abandoned, inode-bound preparation bytes outside the live queue.

    The original GUI owns app.lock. This function additionally owns update.lock;
    a live/uncertain owner, a pending pointer, a journal or foreign entry wins.
    Partial files are never deleted. The recovery archive is bounded separately
    to 128 operations and remains available for exact operator inspection.
    """
    result = {"quarantined": 0, "skipped": 0, "blocked": ""}
    profile = Path(os.path.abspath(profile))
    if profile == Path(profile.anchor) or not _plain_path(profile, require_exists=True) or not profile.is_dir():
        result["blocked"] = "profile_path"
        return result
    updates = profile / "updates"
    if not _exists(updates):
        return result
    if os.name != "nt" or not _plain_path(updates, require_exists=True) or not updates.is_dir():
        result["blocked"] = "updates_path"
        return result
    lock = SingleInstanceLock(updates / "update.lock")
    if not lock.acquire():
        result["blocked"] = "update_lock"
        return result
    try:
        if _exists(updates / "pending.json"):
            result["blocked"] = "pending_update"
            return result
        entries = _bounded_entries(updates)
        if entries is None:
            result["blocked"] = "entry_limit"
            return result
        archive = updates / "preparation-recovery"
        if _exists(archive):
            if not _plain_path(archive, require_exists=True) or not archive.is_dir():
                result["blocked"] = "preparation_archive_path"
                return result
            archived = _bounded_entries(archive)
            if archived is None or any(not _NONCE.fullmatch(path.name) or not _is_plain_directory(path, details)
                                       for path, details in archived):
                result["blocked"] = "preparation_archive_inventory"
                return result
            archive_count = len(archived)
        else:
            archive_count = 0
        for folder, details in entries:
            if not _NONCE.fullmatch(folder.name) or not _is_plain_directory(folder, details):
                continue
            try:
                if _exists(folder / "state.json"):
                    continue
                # Windows DirEntry.stat may report zero inode/device values.
                # Obtain the real file identity through Path.stat instead.
                folder_identity = folder.stat()
                request = _read_json(folder / "request.json", _MAX_RECORD)
                descriptors = _validate_request(request, profile, folder.name)
                identity = request.get("preparation_identity")
                if identity != {"device": folder_identity.st_dev, "inode": folder_identity.st_ino}:
                    raise _ChangedFile("preparation folder was replaced or predates ownership receipt")
                if any(inspect_identity(request[key]) != "exited" for key in ("parent", "parent_bootloader")
                       if request[key] is not None):
                    continue
                children = _bounded_entries(folder)
                if children is None or any(path.name not in {"request.json", "candidate.exe", "helper"}
                                           for path, _details in children):
                    raise _ChangedFile("unknown preparation entry")
                candidate = folder / "candidate.exe"
                helper = folder / "helper"
                if _exists(candidate) and (not _plain_path(candidate, require_exists=True)
                        or not candidate.is_file() or candidate.stat().st_size > descriptors["next"]["size_bytes"]):
                    raise _ChangedFile("unexpected preparation candidate")
                if _exists(helper):
                    if not _plain_path(helper, require_exists=True) or not helper.is_dir():
                        raise _ChangedFile("unsafe helper directory")
                    if "helper_inventory_sha256" in request:
                        manifest = helper / "inventory.json"
                        try:
                            payload = _read_json(manifest, _MAX_STATE)
                            binaries = _runtime_binaries(payload, descriptors["current"]["version"],
                                request["helper_sha256"], request["helper_size_bytes"], request["helper_inventory_sha256"],
                                manifest.read_bytes() if "release_proofs" in request else None)
                        except (OSError, ValueError, TypeError, UpdateSecurityError, _ChangedFile):
                            # No binary copying starts before this manifest is durable.
                            if _exists(candidate):
                                raise _ChangedFile("candidate exists without a valid preparation plan") from None
                            payload, binaries = {"files": []}, {}
                        bundle_files(helper, payload, allow_missing=True)
                        for name, expected in binaries.items():
                            path = folder / name
                            if _exists(path) and path.stat().st_size > expected["size_bytes"]:
                                raise _ChangedFile("oversized preparation file")
                    else:
                        helper_entries = _bounded_entries(helper)
                        if helper_entries is None or any(path.name != "Przerywnik.exe" or not stat.S_ISREG(info.st_mode)
                                                         or info.st_size > request["helper_size_bytes"]
                                                         for path, info in helper_entries):
                            raise _ChangedFile("unknown legacy helper entry")
            except (OSError, ValueError, TypeError, UpdateSecurityError, _ChangedFile):
                result["skipped"] += 1
                continue
            if archive_count >= _MAX_ENTRIES:
                result["blocked"] = "preparation_archive_limit"
                break
            archive.mkdir(exist_ok=True)
            if not _plain_path(archive, require_exists=True):
                result["blocked"] = "preparation_archive_path"
                break
            destination = archive / folder.name
            if _exists(destination):
                result["skipped"] += 1
                continue
            # USER_STATE_RESET_OK: Windows rename is atomic and no-clobber;
            # every byte, including an incomplete copy, remains recoverable.
            current = folder.stat()
            if (current.st_dev, current.st_ino) != (folder_identity.st_dev, folder_identity.st_ino):
                result["skipped"] += 1
                continue
            os.rename(folder, destination)
            archive_count += 1
            result["quarantined"] += 1
        return result
    finally:
        lock.release()


def _runtime_binaries(payload: Any, version: str, image_sha256: str, image_size: int,
                      expected_digest: str | None = None, raw_inventory: bytes | None = None) -> dict[str, dict[str, Any]]:
    inventory = validate_inventory(payload)
    if inventory["version"] != version or not any(item["path"].startswith("_internal/") for item in inventory["files"]):
        raise _ChangedFile("invalid runtime inventory")
    images = [item for item in inventory["files"] if item["path"] == "Przerywnik.exe"]
    if len(images) != 1 or images[0]["sha256"] != image_sha256 or images[0]["size_bytes"] != image_size:
        raise _ChangedFile("runtime image mismatch")
    if any(item["path"] == "portable.flag" for item in inventory["files"]):
        raise _ChangedFile("portable marker in helper")
    if sum(item["size_bytes"] for item in inventory["files"]) > 500 * 1024 * 1024:
        raise _ChangedFile("runtime size limit")
    raw = _record_bytes(inventory) if raw_inventory is None else raw_inventory
    if raw_inventory is not None:
        from .release_signatures import _json
        if validate_inventory(_json(raw_inventory, 2 * 1024 * 1024)) != inventory:
            raise _ChangedFile("raw inventory does not match its fields")
    digest = hashlib.sha256(raw).hexdigest()
    if expected_digest is not None and digest != expected_digest:
        raise _ChangedFile("runtime inventory digest mismatch")
    binaries = {"helper/" + item["path"]: {"size_bytes": item["size_bytes"], "sha256": item["sha256"]}
                for item in inventory["files"]}
    binaries["helper/inventory.json"] = {"size_bytes": len(raw), "sha256": digest}
    return binaries


def _load_operation(profile: Path, folder: Path, nonce: str) -> dict[str, Any] | None:
    if not _plain_path(folder, require_exists=True):
        raise _ChangedFile("reparse transaction directory")
    children = _bounded_entries(folder)
    if children is None:
        raise _ChangedFile("transaction entry limit")
    names = {path.name for path, _details in children}
    if not names.issubset(_OPERATION_FILES) or "state.json" not in names:
        raise _ChangedFile("unexpected transaction item")
    state_path = folder / "state.json"
    state = _read_json(state_path, _MAX_STATE)
    if not _valid_state(state, nonce, profile):
        return None
    progress = state.get(_CLEANUP_PROGRESS)
    helper_inventory = progress.get("helper_inventory") if isinstance(progress, dict) else None
    helper_inventory_raw = progress.get("helper_inventory_raw") if isinstance(progress, dict) else None

    request_path = folder / "request.json"
    request: dict[str, Any] | None = None
    if _exists(request_path):
        request = _read_json(request_path, _MAX_RECORD)
        expected = _validate_request(request, profile, nonce)
        if "preparation_identity" in request:
            current_folder = folder.stat()
            if request["preparation_identity"] != {"device": current_folder.st_dev, "inode": current_folder.st_ino}:
                raise _ChangedFile("prepared transaction directory changed")
        digest = hashlib.sha256(_record_bytes(request)).hexdigest()
        if digest != state.get("request_sha256"):
            raise _ChangedFile("request digest mismatch")
        if state["phase"] not in {"committed", "recovered", "cancelled"}:
            return None
        pointer_path = folder / "completed-pointer.json"
        if _exists(pointer_path):
            pointer = _read_json(pointer_path, 1_024)
            if pointer != {"schema": 1, "nonce": nonce}:
                raise _ChangedFile("completed pointer mismatch")
        elif not _progress_allows_missing(progress, request, digest, profile, nonce):
            return None
        elif not progress.get("metadata_started"):
            return None
        _verify_optional_metadata(folder, state, request, progress)
    elif _progress_valid(progress, state, profile, nonce) and progress.get("metadata_started"):
        expected = {"current": progress["current"], "next": progress["next"],
                    "helper_sha256": progress["helper_sha256"],
                    "helper_size_bytes": progress["helper_size_bytes"]}
        _verify_remaining_metadata(folder, progress)
    else:
        return None

    if state["phase"] not in {"committed", "recovered", "cancelled"}:
        return None
    digest = state["request_sha256"]
    if request is None:
        if progress["request_sha256"] != digest:
            raise _ChangedFile("cleanup request digest mismatch")
        current, next_release = progress["current"], progress["next"]
        helper_sha256 = progress["helper_sha256"]
        helper_size_bytes = progress["helper_size_bytes"]
        expected_binaries = progress["binaries"]
    else:
        current, next_release = expected["current"], expected["next"]
        helper_sha256 = expected["helper_sha256"]
        helper_size_bytes = expected["helper_size_bytes"]
        expected_binaries = {
            "candidate.exe": {"size_bytes": next_release["size_bytes"], "sha256": next_release["sha256"]},
            "helper/Przerywnik.exe": {"size_bytes": helper_size_bytes, "sha256": helper_sha256},
        }
        helper_inventory = None
        if "helper_inventory_sha256" in request:
            manifest = folder / "helper" / "inventory.json"
            helper_inventory = (_read_json(manifest, _MAX_STATE) if _exists(manifest)
                                else progress.get("helper_inventory") if isinstance(progress, dict) else None)
            if "release_proofs" in request and _exists(manifest):
                if not _plain_path(manifest, require_exists=True) or manifest.stat().st_size > 2 * 1024 * 1024:
                    raise _ChangedFile("unsafe raw inventory")
                helper_inventory_raw = base64.b64encode(manifest.read_bytes()).decode("ascii")
            from .release_signatures import _b64
            raw_inventory = _b64(helper_inventory_raw) if "release_proofs" in request and helper_inventory_raw is not None else None
            if "release_proofs" in request and raw_inventory is None:
                raise _ChangedFile("missing signed raw inventory")
            expected_binaries.update(_runtime_binaries(helper_inventory, current["version"], helper_sha256, helper_size_bytes,
                                                       request["helper_inventory_sha256"], raw_inventory))
        if progress is not None and not _progress_matches(progress, state, request, expected_binaries):
            raise _ChangedFile("cleanup progress does not match request")

    if state["phase"] in {"committed", "recovered"}:
        installed = next_release if state["phase"] == "committed" else current
        if state.get("expected_version") != installed["version"]:
            raise _ChangedFile("final phase does not match its request descriptor")

    for name, manifest in expected_binaries.items():
        binary = folder / name
        if _exists(binary):
            actual = _file_identity(binary)
            if actual != (manifest["size_bytes"], manifest["sha256"]):
                raise _ChangedFile("staged binary changed")

    helper_dir = folder / "helper"
    if _exists(helper_dir):
        if request is None:
            helper_inventory = progress.get("helper_inventory")
        if helper_inventory is not None:
            bundle_files(helper_dir, helper_inventory, allow_missing=True)
        else:
            helper_children = _bounded_entries(helper_dir)
            if helper_children is None or any(path.name != "Przerywnik.exe" for path, _ in helper_children):
                raise _ChangedFile("unknown helper entry")
    return {"folder": folder, "nonce": nonce, "state": state, "request": request,
            "current": current, "next": next_release, "helper_sha256": helper_sha256,
            "helper_size_bytes": helper_size_bytes, "binaries": expected_binaries,
            "progress": progress, "request_sha256": digest,
            "helper_inventory": helper_inventory, "helper_inventory_raw": helper_inventory_raw}


def _validate_request(request: dict[str, Any], profile: Path, nonce: str) -> dict[str, Any]:
    required = {"schema", "nonce", "target", "profile", "mode", "current", "next", "resume",
                "helper_sha256", "helper_size_bytes", "parent", "parent_bootloader", "created_at", "expires_at"}
    optional = {"helper_inventory_sha256", "preparation_identity", "release_proofs"}
    if (not required.issubset(request) or set(request) - required - optional or type(request.get("schema")) is not int or request.get("schema") != 1 or request.get("nonce") != nonce
            or request.get("mode") not in {"installed", "portable"}
            or not isinstance(request.get("target"), str) or not Path(request["target"]).is_absolute()
            or not isinstance(request.get("profile"), str)
            or os.path.normcase(os.path.abspath(request["profile"])) != os.path.normcase(str(profile))
            or not isinstance(request.get("helper_sha256"), str)
            or not _SHA256.fullmatch(request["helper_sha256"])
            or isinstance(request.get("helper_size_bytes"), bool)
            or not isinstance(request.get("helper_size_bytes"), int)
            or not 1 <= request["helper_size_bytes"] <= MAX_SETUP_BYTES
            or type(request.get("created_at")) is not int or request["created_at"] <= 0
            or type(request.get("expires_at")) is not int
            or request["expires_at"] - request["created_at"] != 900):
        raise _ChangedFile("invalid request schema/profile/nonce")
    if "preparation_identity" in request:
        identity = request["preparation_identity"]
        if (not isinstance(identity, dict) or set(identity) != {"device", "inode"}
                or any(type(identity[key]) is not int or identity[key] < 0 for key in identity)):
            raise _ChangedFile("invalid preparation identity")
    if ("helper_inventory_sha256" in request and
            (not isinstance(request["helper_inventory_sha256"], str)
             or not _SHA256.fullmatch(request["helper_inventory_sha256"]))):
        raise _ChangedFile("invalid helper inventory digest")
    current = validate_descriptor(request["current"])
    next_release = validate_descriptor(request["next"])
    if "release_proofs" in request:
        _validate_proofs(request, current, next_release)
    resume = request["resume"]
    if (not isinstance(resume, dict)
            or set(resume) not in ({"state", "remaining_seconds", "flow_accumulated_seconds", "eye_care_elapsed_seconds"}, {"state", "remaining_seconds", "flow_accumulated_seconds", "eye_care_elapsed_seconds", "worked_seconds"})
            or resume.get("state") not in {"stopped", "working", "afk_paused", "fullscreen_paused"}
            or type(resume.get("flow_accumulated_seconds")) is not int
            or not 0 <= resume["flow_accumulated_seconds"] <= 86_400):
        raise _ChangedFile("invalid resume schema")
    worked = resume.get("worked_seconds", 0.0)
    if type(worked) not in {int, float} or not 0 <= worked <= 604800:
        raise _ChangedFile("invalid worked time")
    for key, maximum in (("remaining_seconds", 43_200), ("flow_accumulated_seconds", 86_400),
                         ("eye_care_elapsed_seconds", 86_400)):
        number = resume[key]
        if type(number) not in {int, float} or not 0 <= number <= maximum:
            raise _ChangedFile("invalid resume bounds")
    for key in ("parent", "parent_bootloader"):
        identity = request[key]
        if identity is None and key == "parent_bootloader":
            continue
        if (not isinstance(identity, dict) or set(identity) != {"pid", "created_filetime", "image_absolute"}
                or type(identity["pid"]) is not int or identity["pid"] <= 0
                or type(identity["created_filetime"]) is not int or identity["created_filetime"] < 0
                or not isinstance(identity["image_absolute"], str) or not Path(identity["image_absolute"]).is_absolute()):
            raise _ChangedFile("invalid process identity")
    return {"current": current, "next": next_release,
            "helper_sha256": request["helper_sha256"],
            "helper_size_bytes": request["helper_size_bytes"]}


def _validate_proofs(value, current, next_release):
    from .update_transaction import decode_release_proofs
    from .release_signatures import verify_release_proof
    if value["release_proofs"] is None:
        raise _ChangedFile("missing release proofs")
    try:
        proofs = decode_release_proofs(value["release_proofs"], current, next_release)
    except (ValueError, RuntimeError, TypeError):
        raise _ChangedFile("invalid signed release proofs") from None
    proof = verify_release_proof(proofs["current"])
    if (value.get("helper_inventory_sha256") != proof.payload["runtime"]["inventory_sha256"]
            or value["helper_sha256"] != proof.payload["runtime"]["sha256"]):
        raise _ChangedFile("release proof does not bind helper")
    return proofs


def _valid_state(state: dict[str, Any], nonce: str, profile: Path) -> bool:
    if (type(state.get("schema")) is not int or state.get("schema") != 1 or state.get("nonce") != nonce
            or state.get("phase") not in {"committed", "recovered", "cancelled"}
            or not isinstance(state.get("request_sha256"), str)
            or not _SHA256.fullmatch(state["request_sha256"])):
        return False
    allowed = {"schema", "nonce", "phase", "request_sha256", "helper", "setup", "gui", "gui_actual",
               "setup_job_nonce", "gui_job_nonce", "recovery", "expected_version", "expected_image_sha256",
               "error", _CLEANUP_PROGRESS}
    if set(state) - allowed:
        return False
    if state["phase"] in {"committed", "recovered"}:
        if (not isinstance(state.get("expected_version"), str)
                or not isinstance(state.get("expected_image_sha256"), str)
                or not _SHA256.fullmatch(state["expected_image_sha256"])):
            return False
    progress = state.get(_CLEANUP_PROGRESS)
    if progress is not None and not _progress_valid(progress, state, profile, nonce):
        return False
    return True


def _progress_valid(progress: Any, state: dict[str, Any], profile: Path, nonce: str) -> bool:
    if not isinstance(progress, dict):
        return False
    required = {"schema", "nonce", "profile", "phase", "request_sha256", "current", "next",
                "helper_sha256", "helper_size_bytes", "binaries", "files", "metadata_started"}
    if (not required.issubset(progress) or set(progress) - required - {"helper_inventory", "preparation_identity", "release_proofs", "helper_inventory_raw", "helper_inventory_sha256"}
            or type(progress.get("schema")) is not int or progress.get("schema") != 1 or progress.get("nonce") != nonce):
        return False
    if "preparation_identity" in progress:
        try:
            identity = (profile / "updates" / nonce).stat()
            if progress["preparation_identity"] != {"device": identity.st_dev, "inode": identity.st_ino}:
                return False
        except OSError:
            return False
    if (progress.get("profile") != str(profile) or progress.get("phase") != state.get("phase")
            or progress.get("request_sha256") != state.get("request_sha256")
            or progress.get("phase") not in {"committed", "recovered", "cancelled"}
            or type(progress.get("metadata_started")) is not bool):
        return False
    try:
        current = validate_descriptor(progress["current"])
        next_release = validate_descriptor(progress["next"])
    except (TypeError, UpdateSecurityError):
        return False
    if (current != progress["current"] or next_release != progress["next"]
            or not isinstance(progress.get("helper_sha256"), str)
            or not _SHA256.fullmatch(progress["helper_sha256"])
            or isinstance(progress.get("helper_size_bytes"), bool)
            or not isinstance(progress.get("helper_size_bytes"), int)
            or not 1 <= progress["helper_size_bytes"] <= MAX_SETUP_BYTES):
        return False
    expected_binaries = {
        "candidate.exe": {"size_bytes": next_release["size_bytes"], "sha256": next_release["sha256"]},
        "helper/Przerywnik.exe": {"size_bytes": progress["helper_size_bytes"], "sha256": progress["helper_sha256"]},
    }
    if "helper_inventory" in progress:
        try:
            raw_inventory = None
            expected_digest = None
            if "release_proofs" in progress:
                from .release_signatures import _b64
                _validate_proofs(progress, current, next_release)
                raw_inventory = _b64(progress["helper_inventory_raw"])
                expected_digest = progress["helper_inventory_sha256"]
            expected_binaries.update(_runtime_binaries(progress["helper_inventory"], current["version"],
                                                       progress["helper_sha256"], progress["helper_size_bytes"], expected_digest, raw_inventory))
        except (ValueError, RuntimeError, TypeError, KeyError, _ChangedFile):
            return False
    elif "release_proofs" in progress:
        return False
    if progress.get("binaries") != expected_binaries:
        return False
    files = progress.get("files")
    if not isinstance(files, dict) or set(files) - {"request.json", "ready.json", "health.json", "cancel.json", "completed-pointer.json"}:
        return False
    for item in files.values():
        if (not isinstance(item, dict) or set(item) != {"size_bytes", "sha256"}
                or isinstance(item["size_bytes"], bool) or not isinstance(item["size_bytes"], int)
                or not 1 <= item["size_bytes"] <= _MAX_RECORD
                or not isinstance(item["sha256"], str) or not _SHA256.fullmatch(item["sha256"])):
            return False
    return True


def _progress_matches(progress: dict[str, Any], state: dict[str, Any], request: dict[str, Any], binaries: dict[str, Any]) -> bool:
    return (_progress_valid(progress, state, Path(request["profile"]), request["nonce"])
            and progress["current"] == request["current"] and progress["next"] == request["next"]
            and progress["helper_sha256"] == request["helper_sha256"]
            and progress["helper_size_bytes"] == request["helper_size_bytes"]
            and progress.get("preparation_identity") == request.get("preparation_identity")
            and progress.get("release_proofs") == request.get("release_proofs")
            and progress["binaries"] == binaries)


def _progress_allows_missing(progress: Any, request: dict[str, Any], digest: str, profile: Path, nonce: str) -> bool:
    state = {"phase": progress.get("phase") if isinstance(progress, dict) else None,
             "request_sha256": digest}
    return (_progress_valid(progress, state, profile, nonce)
            and progress["request_sha256"] == digest
            and progress["current"] == request["current"] and progress["next"] == request["next"])


def _verify_optional_metadata(folder: Path, state: dict[str, Any], request: dict[str, Any], progress: Any) -> None:
    if isinstance(progress, dict):
        _verify_remaining_metadata(folder, progress)
        return
    nonce = request["nonce"]
    ready = folder / "ready.json"
    if _exists(ready):
        if _read_json(ready, 1_024) != {"nonce": nonce, "request_sha256": state["request_sha256"]}:
            raise _ChangedFile("ready receipt mismatch")
    cancel = folder / "cancel.json"
    if _exists(cancel) and _read_json(cancel, 1_024) != {"nonce": nonce}:
        raise _ChangedFile("cancel receipt mismatch")
    health = folder / "health.json"
    if _exists(health):
        receipt = _read_json(health, 4_096)
        if (set(receipt) != {"schema", "nonce", "version", "image_sha256", "process", "launcher", "event_loop"}
                or type(receipt.get("schema")) is not int or receipt.get("schema") != 1 or receipt.get("nonce") != nonce
                or receipt.get("event_loop") is not True
                or receipt.get("version") not in {request["current"]["version"], request["next"]["version"]}
                or not isinstance(receipt.get("image_sha256"), str)
                or not _SHA256.fullmatch(receipt["image_sha256"])):
            raise _ChangedFile("health receipt mismatch")
        expected_descriptor = request["next"] if state["phase"] == "committed" else request["current"]
        if (state["phase"] == "cancelled"
                or receipt["version"] != expected_descriptor["version"]
                or receipt["image_sha256"] != state.get("expected_image_sha256")
                or receipt["process"] != state.get("gui_actual")
                or receipt["launcher"] != state.get("gui")):
            raise _ChangedFile("health receipt does not match committed state")


def _verify_remaining_metadata(folder: Path, progress: dict[str, Any]) -> None:
    allowed = {"request.json", *_OPTIONAL_METADATA, "completed-pointer.json"}
    for name in allowed - set(progress["files"]):
        if _exists(folder / name):
            raise _ChangedFile("unexpected transaction metadata")
    for name, expected in progress["files"].items():
        path = folder / name
        if _exists(path) and _file_identity(path) != (expected["size_bytes"], expected["sha256"]):
            raise _ChangedFile("transaction metadata changed")


def _remove_operation(plan: dict[str, Any]) -> int | None:
    folder: Path = plan["folder"]
    state_path = folder / "state.json"
    state = plan["state"]
    progress = plan["progress"]
    removed = 0

    # A progress receipt is written only after all operation binaries have
    # passed exact size/hash checks and were removed. If a later binary is
    # locked, persist the receipt after the earlier verified binary removal.
    for name, manifest in plan["binaries"].items():
        binary = folder / name
        if not _exists(binary):
            continue
        if _file_identity(binary) != (manifest["size_bytes"], manifest["sha256"]):
            raise _ChangedFile("staged binary changed immediately before removal")
        size = binary.stat().st_size
        try:
            _unlink_exact(binary)
        except OSError:
            if progress is None and removed:
                progress = _make_progress(plan)
                state[_CLEANUP_PROGRESS] = progress
                _write_state_in_place(state_path, state)
            raise
        removed += size

    if progress is None:
        progress = _make_progress(plan)
        state[_CLEANUP_PROGRESS] = progress
        _write_state_in_place(state_path, state)

    helper_dir = folder / "helper"
    if _exists(helper_dir):
        directories = {parent for name in plan["binaries"] for parent in Path(name).parents
                       if str(parent) not in {".", "helper"}}
        for relative in sorted(directories, key=lambda item: len(item.parts), reverse=True):
            if _exists(folder / relative):
                _rmdir_empty(folder / relative)
        _rmdir_empty(helper_dir)

    if not progress["metadata_started"]:
        progress["metadata_started"] = True
        _write_state_in_place(state_path, state)

    _verify_remaining_metadata(folder, progress)
    for name in (*_OPTIONAL_METADATA, "completed-pointer.json", "request.json"):
        path = folder / name
        if _exists(path):
            _unlink_exact(path)
            removed += progress["files"].get(name, {}).get("size_bytes", 0)

    # The state journal is the final proof and is always the last file removed.
    if _exists(state_path):
        size = state_path.stat().st_size
        _unlink_exact(state_path)
        removed += size
    _rmdir_empty(folder)
    return removed


def _make_progress(plan: dict[str, Any]) -> dict[str, Any]:
    files: dict[str, dict[str, Any]] = {}
    for name in ("request.json", *_OPTIONAL_METADATA, "completed-pointer.json"):
        item = plan["folder"] / name
        if _exists(item):
            size, digest = _file_identity(item)
            files[name] = {"size_bytes": size, "sha256": digest}
    progress = {
        "schema": 1,
        "nonce": plan["nonce"],
        "profile": str(plan["request"]["profile"]),
        "phase": plan["state"]["phase"],
        "request_sha256": plan["request_sha256"],
        "current": plan["current"],
        "next": plan["next"],
        "helper_sha256": plan["helper_sha256"],
        "helper_size_bytes": plan["helper_size_bytes"],
        "binaries": plan["binaries"],
        "files": files,
        "metadata_started": False,
    }
    if plan.get("helper_inventory") is not None:
        progress["helper_inventory"] = plan["helper_inventory"]
    if "release_proofs" in plan["request"]:
        progress["release_proofs"] = plan["request"]["release_proofs"]
        progress["helper_inventory_sha256"] = plan["request"]["helper_inventory_sha256"]
        progress["helper_inventory_raw"] = plan["helper_inventory_raw"]
    if "preparation_identity" in plan["request"]:
        progress["preparation_identity"] = plan["request"]["preparation_identity"]
    return progress


def _write_state_in_place(path: Path, value: dict[str, Any]) -> None:
    if not _plain_path(path, require_exists=True):
        raise _ChangedFile("state journal path changed")
    raw = _record_bytes(value)
    if len(raw) > _MAX_STATE:
        raise _ChangedFile("state journal size limit")
    # This is an owner-bounded journal update after all binaries are removed.
    # A torn write causes the next run to preserve the whole remaining record.
    with path.open("r+b") as stream:
        stream.seek(0)
        stream.write(raw)
        stream.truncate()
        stream.flush()
        os.fsync(stream.fileno())


def _read_json(path: Path, limit: int) -> dict[str, Any]:
    if not _plain_path(path, require_exists=True):
        raise _ChangedFile("reparse metadata file")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise _ChangedFile("metadata file size limit")

    def no_duplicates(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=no_duplicates)
    if not isinstance(value, dict):
        raise ValueError("record must be an object")
    return value


def _record_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _file_identity(path: Path) -> tuple[int, str]:
    if not _plain_path(path, require_exists=True):
        raise _ChangedFile("non-plain file")
    details = path.stat()
    if not stat.S_ISREG(details.st_mode) or details.st_size > MAX_SETUP_BYTES:
        raise _ChangedFile("not a bounded regular file")
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_SETUP_BYTES:
                raise _ChangedFile("file exceeded size bound while reading")
            digest.update(chunk)
    after = path.stat()
    if (details.st_size, details.st_mtime_ns, getattr(details, "st_ino", 0)) != (
            after.st_size, after.st_mtime_ns, getattr(after, "st_ino", 0)):
        raise _ChangedFile("file changed during hashing")
    return size, digest.hexdigest()


def _plain_path(path: Path, *, require_exists: bool) -> bool:
    absolute = Path(os.path.abspath(path))
    parts = absolute.parts
    if not parts:
        return False
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        try:
            details = current.lstat()
        except FileNotFoundError:
            if require_exists:
                return False
            continue
        if _is_reparse(details) or stat.S_ISLNK(details.st_mode):
            return False
    return not require_exists or absolute.exists()


def _is_reparse(details: os.stat_result) -> bool:
    return bool(getattr(details, "st_file_attributes", 0) & _REPARSE_POINT)


def _is_plain_directory(path: Path, details: os.stat_result | None = None) -> bool:
    try:
        info = details or path.lstat()
        return stat.S_ISDIR(info.st_mode) and not _is_reparse(info) and not stat.S_ISLNK(info.st_mode)
    except OSError:
        return False


def _bounded_entries(path: Path) -> list[tuple[Path, os.stat_result]] | None:
    entries: list[tuple[Path, os.stat_result]] = []
    try:
        with os.scandir(path) as iterator:
            for item in iterator:
                if len(entries) >= _MAX_ENTRIES:
                    return None
                entries.append((Path(item.path), item.stat(follow_symlinks=False)))
    except OSError:
        return None
    return entries


def _exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def _unlink_exact(path: Path) -> None:
    # USER_STATE_RESET_OK: only a previously verified named staging/recovery file.
    if not _plain_path(path, require_exists=True):
        raise _ChangedFile("file path changed before removal")
    details = path.lstat()
    if not stat.S_ISREG(details.st_mode) or _is_reparse(details):
        raise _ChangedFile("refusing to remove non-regular file")
    path.unlink()


def _rmdir_empty(path: Path) -> None:
    # USER_STATE_RESET_OK: remove only an empty, verified updater-owned directory.
    if not _plain_path(path, require_exists=True) or not _is_plain_directory(path):
        raise _ChangedFile("directory path changed before removal")
    children = _bounded_entries(path)
    if children is None or children:
        raise _ChangedFile("directory is not empty")
    path.rmdir()

