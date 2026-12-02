"""Release-signature trust, deliberately separate from Windows Authenticode."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from pathlib import Path

from . import windows_trust
from .app_paths import _reject_reparse_path
from .release_inventory import verify_installed_inventory
from .release_signatures import ReleaseProof, ReleaseSignatureError, verify_release_proof


@dataclass(frozen=True)
class VerifiedReleaseImage:
    # No Windows certificate publisher is asserted by an Ed25519 signature.
    publisher: str
    sha256: str
    size_bytes: int
    product_version: str
    trust_mode: str = "ed25519"


def descriptor_for_proof(raw: bytes) -> dict:
    from .update_security import validate_descriptor

    value = verify_release_proof(raw).payload
    setup = value["artifacts"]["setup"]
    return validate_descriptor({
        "schema": 1, "version": value["version"], "release_pack_id": value["release_pack_id"],
        "download_url": value["download_base"] + "/" + setup["filename"],
        "sha256": setup["sha256"], "size_bytes": setup["size_bytes"],
        "platform": value["platform"], "channel": value["channel"], "inventory_schema": 1,
    })


def proof_for_descriptor(raw: bytes, descriptor: dict) -> ReleaseProof:
    from .update_security import validate_descriptor

    proof = verify_release_proof(raw)
    if validate_descriptor(descriptor) != descriptor_for_proof(raw):
        raise ReleaseSignatureError("Opis aktualizacji nie odpowiada podpisanemu wydaniu.")
    return proof


def proof_for_offer(raw: bytes, info) -> ReleaseProof:
    """Bind every executable/download identity exposed by the unsigned manifest."""
    descriptor = descriptor_for_proof(raw)
    for name in ("version", "channel", "download_url", "sha256", "package_type", "release_pack_id", "platform", "size_bytes"):
        if getattr(info, name, None) != ("installer" if name == "package_type" else descriptor[name]):
            raise ReleaseSignatureError("Oferta aktualizacji nie odpowiada podpisanemu wydaniu.")
    proof = verify_release_proof(raw)
    portable = getattr(info, "portable", None)
    if portable is not None:
        item = proof.payload["artifacts"]["portable"]
        wanted = {
            "version": descriptor["version"], "channel": descriptor["channel"],
            "release_pack_id": descriptor["release_pack_id"], "platform": descriptor["platform"],
            "download_url": proof.payload["download_base"] + "/" + item["filename"],
            "sha256": item["sha256"], "size_bytes": item["size_bytes"],
            "inventory_sha256": proof.payload["runtime"]["inventory_sha256"],
        }
        if any(getattr(portable, key, None) != value for key, value in wanted.items()):
            raise ReleaseSignatureError("Wersja portable nie odpowiada podpisanemu wydaniu.")
    return proof


def _verify_image(path: Path, *, version: str, digest: str, size: int | None = None,
                  inventory_sha256: str | None = None) -> VerifiedReleaseImage:
    path = Path(path)
    _reject_reparse_path(path)
    resolved = path.resolve(strict=True)
    handle = windows_trust._open_readonly_file(resolved)
    try:
        before = windows_trust._file_identity(handle)
        actual_hash, actual_size = windows_trust._hash_file_handle(handle)
        if (actual_hash != digest or (size is not None and actual_size != size)
                or windows_trust._product_version_from_path(resolved) != version
                # Inno Setup stores ProductName in a fixed-width PE slot and
                # right-pads it with ASCII spaces. No leading/Unicode/control
                # whitespace or different product name is accepted here.
                or windows_trust._product_name_from_path(resolved).rstrip(" ") != "Przerywnik"):
            raise ReleaseSignatureError("Program lub instalator nie odpowiada podpisanemu wydaniu.")
        if inventory_sha256 is not None:
            inventory_path = resolved.parent / "inventory.json"
            _reject_reparse_path(inventory_path)
            inventory_handle = windows_trust._open_readonly_file(inventory_path)
            try:
                inventory_identity = windows_trust._file_identity(inventory_handle)
                # Keep the same no-write/no-delete pin until the full runtime
                # validator has finished reopening and checking the inventory.
                with inventory_path.open("rb") as stream:
                    raw = stream.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024 or hashlib.sha256(raw).hexdigest() != inventory_sha256:
                    raise ReleaseSignatureError("Inventory nie odpowiada podpisanemu wydaniu.")
                verify_installed_inventory(resolved.parent, version, digest)
                if inventory_identity != windows_trust._file_identity(inventory_handle):
                    raise ReleaseSignatureError("Inventory zmieniło się podczas weryfikacji.")
            finally:
                windows_trust._close_readonly_file(inventory_handle)
        if before != windows_trust._file_identity(handle):
            raise ReleaseSignatureError("Program zmienił się podczas weryfikacji.")
        return VerifiedReleaseImage("", actual_hash, actual_size, version)
    finally:
        windows_trust._close_readonly_file(handle)


def verify_setup(path: Path, descriptor: dict, raw: bytes) -> VerifiedReleaseImage:
    value = proof_for_descriptor(raw, descriptor).payload
    setup = value["artifacts"]["setup"]
    return _verify_image(path, version=value["version"], digest=setup["sha256"], size=setup["size_bytes"])


def verify_runtime(executable: Path, raw: bytes, *, expected_version: str | None = None) -> VerifiedReleaseImage:
    value = verify_release_proof(raw, expected_version=expected_version).payload
    return _verify_image(executable, version=value["version"], digest=value["runtime"]["sha256"],
                         inventory_sha256=value["runtime"]["inventory_sha256"])
