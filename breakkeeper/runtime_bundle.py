"""Copy complete inventory-bound runtimes without profile data or overwrite."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from .app_paths import _reject_reparse_path
from .release_inventory import validate_inventory, verify_installed_inventory


def inventory_digest(root: Path) -> str:
    _reject_reparse_path(root / "inventory.json")
    with (root / "inventory.json").open("rb") as stream:
        raw = stream.read(2 * 1024 * 1024 + 1)
    if len(raw) > 2 * 1024 * 1024:
        raise ValueError("Inventory przekracza dopuszczalny rozmiar.")
    return hashlib.sha256(raw).hexdigest()


def runtime_inventory(executable: Path, release_proof: bytes | None = None) -> dict | None:
    """Return a verified onedir inventory; legacy onefile keeps its old path."""
    executable = Path(executable)
    root = executable.parent
    if release_proof is not None:
        from .release_trust import verify_runtime
        verified = verify_runtime(executable, release_proof)
        from .release_signatures import verify_release_proof
        proof = verify_release_proof(release_proof)
        checked = verify_installed_inventory(root, proof.payload["version"], verified.sha256)
        if any(item["path"] in {"portable.flag", "recovery.json"} for item in checked["files"]):
            raise ValueError("Podpisane inventory zawiera plik stanu instalacji.")
        return checked
    _reject_reparse_path(root / "_internal")
    _reject_reparse_path(root / "inventory.json")
    inventory_path = root / "inventory.json"
    payload = None
    if inventory_path.exists():
        with inventory_path.open("rb") as stream:
            raw = stream.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("Inventory przekracza dopuszczalny rozmiar.")
        payload = validate_inventory(json.loads(raw))
    onedir = (root / "_internal").exists() or (
        payload is not None and any(item["path"].startswith("_internal/") for item in payload["files"])
    )
    if not onedir:
        return None
    if payload is None or not any(item["path"].startswith("_internal/") for item in payload["files"]):
        raise ValueError("Brakuje kompletnego inventory runtime aplikacji.")
    _reject_reparse_path(executable)
    image_hash = hashlib.sha256(executable.read_bytes()).hexdigest()
    checked = verify_installed_inventory(root, payload["version"], image_hash)
    recovery = root / "recovery.json"
    if recovery.exists() and not any(item["path"] == "recovery.json" for item in checked["files"]):
        # Setup's SHA cannot be part of its own payload inventory. Portable's
        # separate descriptor becomes an explicit, pinned entry in this copy.
        from .update_security import load_publishers, validate_descriptor
        from .windows_trust import verify_installer
        if not load_publishers():
            # An Ed25519 installation can start offline without Authenticode.
            # Only a locally verified proof may bind extra recovery metadata.
            from .app_paths import resolve_profile_paths
            from .release_state import proof_for
            try:
                cached = proof_for(resolve_profile_paths(root).data_dir, checked["version"])
            except (OSError, ValueError, RuntimeError):
                cached = None
            if cached:
                return runtime_inventory(executable, release_proof=cached)
            return {**checked, "files": [item for item in checked["files"] if item["path"] != "portable.flag"]}
        _reject_reparse_path(recovery)
        with recovery.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise ValueError("Opis kopii naprawczej przekracza limit.")
        descriptor = validate_descriptor(json.loads(raw))
        if descriptor["version"] != checked["version"]:
            raise ValueError("Opis kopii naprawczej wskazuje inną wersję.")
        verified = verify_installer(executable, load_publishers(),
                                    expected_version=checked["version"], expected_product_name="Przerywnik")
        if verified.sha256 != image_hash:
            raise ValueError("Program zmienił się podczas weryfikacji kopii naprawczej.")
        checked = {**checked, "files": sorted([*checked["files"], {
            "path": "recovery.json", "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
        }], key=lambda item: item["path"].casefold())}
    # portable.flag is a mode selector, never part of the installed copy/helper.
    return {**checked, "files": [item for item in checked["files"] if item["path"] != "portable.flag"]}


def remove_owned_copy(path: Path, identity: os.stat_result) -> None:
    """GENERATED_TEMP_OK: only this invocation's newly created regular copy."""
    try:
        _reject_reparse_path(path)
        current = path.stat()
        if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
            path.unlink()
    except (OSError, RuntimeError):
        pass


def _copy(source: Path, destination: Path) -> os.stat_result:
    for path in (source, destination):
        _reject_reparse_path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _reject_reparse_path(destination.parent)
    identity = None
    try:
        with source.open("rb") as incoming, destination.open("xb") as outgoing:
            identity = os.fstat(outgoing.fileno())
            shutil.copyfileobj(incoming, outgoing)
            outgoing.flush()
            os.fsync(outgoing.fileno())
            return os.fstat(outgoing.fileno())
    except Exception:
        if identity is not None:
            remove_owned_copy(destination, identity)
        raise


def copy_runtime_bundle(source: Path, destination: Path, *, copier=None, owned=None,
                        manifest_prepared: bool = False, release_proof: bytes | None = None) -> dict | None:
    """Exclusive copy, executable last; preserve foreign files on every failure."""
    source, destination = Path(source), Path(destination)
    if release_proof is None and (source.parent / "recovery.json").exists():
        from .update_security import load_publishers
        if not load_publishers():
            from .app_paths import resolve_profile_paths
            from .release_state import proof_for
            try:
                _reject_reparse_path(source.parent / "inventory.json")
                with (source.parent / "inventory.json").open("rb") as stream:
                    cached_inventory = stream.read(2 * 1024 * 1024 + 1)
                if len(cached_inventory) > 2 * 1024 * 1024:
                    raise ValueError("Inventory przekracza limit.")
                release_proof = proof_for(resolve_profile_paths(source.parent).data_dir,
                                          json.loads(cached_inventory)["version"])
            except (OSError, ValueError, RuntimeError, KeyError):
                pass
    inventory = (runtime_inventory(source) if release_proof is None else
                 runtime_inventory(source, release_proof=release_proof))
    copier = copier or _copy
    created = [] if owned is None else owned
    start = len(created)
    try:
        if inventory is None:
            created.append((destination, copier(source, destination)))
            return None
        entries = [item for item in inventory["files"] if item["path"] != "Przerywnik.exe"]
        for item in entries:
            target = destination.parent / item["path"]
            _reject_reparse_path(target)
            created.append((target, copier(source.parent / item["path"], target)))
        # A new manifest excludes portable markers, retaining the exact file hashes.
        manifest = destination.parent / "inventory.json"
        _reject_reparse_path(manifest)
        manifest.parent.mkdir(parents=True, exist_ok=True)
        _reject_reparse_path(manifest.parent)
        raw = (json.dumps(inventory, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")
               if release_proof is None else (source.parent / "inventory.json").read_bytes())
        if release_proof is None and not manifest_prepared:
            original = (source.parent / "inventory.json").read_bytes()
            if validate_inventory(json.loads(original)) == inventory:
                raw = original
        if release_proof is not None:
            from .release_signatures import verify_release_proof
            proof = verify_release_proof(release_proof)
            if hashlib.sha256(raw).hexdigest() != proof.payload["runtime"]["inventory_sha256"]:
                raise ValueError("Podpisane inventory zmieniło się podczas kopiowania.")
        if manifest_prepared:
            if inventory_digest(destination.parent) != hashlib.sha256(raw).hexdigest():
                raise ValueError("Przygotowane inventory nie odpowiada runtime.")
        else:
            with manifest.open("xb") as stream:
                identity = os.fstat(stream.fileno())
                created.append((manifest, identity))
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        _reject_reparse_path(destination)
        created.append((destination, copier(source, destination)))
        verify_runtime_bundle(destination, inventory["version"],
                              next(item["sha256"] for item in inventory["files"] if item["path"] == "Przerywnik.exe"),
                              inventory_digest(destination.parent))
        if release_proof is not None:
            from .release_trust import verify_runtime
            verify_runtime(destination, release_proof, expected_version=inventory["version"])
        return inventory
    except Exception:
        for path, identity in reversed(created[start:]):
            remove_owned_copy(path, identity)
        raise


def bundle_files(root: Path, inventory: dict, *, allow_missing: bool = False) -> set[str]:
    """Bounded exact inventory walk; no reparse points or unlisted helper files."""
    expected = {item["path"] for item in inventory["files"]} | {"inventory.json"}
    allowed_dirs = {parent.as_posix() for name in expected for parent in Path(name).parents
                    if parent.as_posix() != "."}
    seen = set()
    count = 0
    pending = [Path(root)]
    while pending:
        directory = pending.pop()
        _reject_reparse_path(directory)
        for child in directory.iterdir():
            count += 1
            if count > 8192:
                raise ValueError("Runtime przekracza limit wpisów.")
            _reject_reparse_path(child)
            relative = child.relative_to(root).as_posix()
            if child.is_dir():
                if relative not in allowed_dirs:
                    raise ValueError("Nieznany katalog runtime.")
                pending.append(child)
            elif child.is_file() and relative in expected:
                seen.add(relative)
            else:
                raise ValueError("Nieznany plik runtime.")
    if not allow_missing and seen != expected:
        raise ValueError("Niekompletny runtime.")
    return seen


def verify_runtime_bundle(executable: Path, version: str, image_sha256: str,
                          expected_inventory_sha256: str | None) -> None:
    root = Path(executable).parent
    if expected_inventory_sha256 is None:
        # Old pending onefile transactions remain valid, never an unbound onedir.
        if (root / "_internal").exists():
            raise ValueError("Runtime pomocnika nie ma przypisanego inventory.")
        return
    if inventory_digest(root) != expected_inventory_sha256:
        raise ValueError("Inventory pomocnika zmieniło się.")
    checked = verify_installed_inventory(root, version, image_sha256)
    bundle_files(root, checked)
