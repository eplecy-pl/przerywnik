"""One updater owns the journal; the new GUI supplies a separate health receipt.

No shell, user-controlled command, network fetch or profile migration happens
in this coordinator. Both exact signed installers are prepared before handoff.
An uncertain/live process leaves the transaction pending for manual recovery.
"""
from __future__ import annotations

import hashlib
import base64
import itertools
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time

from . import APP_VERSION
from .app_paths import SingleInstanceLock, _reject_reparse_path, resolve_profile_paths
from .release_inventory import verify_installed_inventory
from .runtime_bundle import copy_runtime_bundle, runtime_inventory, verify_runtime_bundle
from .update_checker import compare_versions
from .update_process import (OwnedProcess, ProcessIdentity, current_identity,
                             current_parent_identity, inspect_identity, is_current_process_in_job, pin_process)
from .update_security import (cache_recovery_setup, check_setup, descriptor_from_offer,
                              load_publishers, pinned_setup, validate_descriptor)
from .windows_trust import verify_installer

NONCE = re.compile(r"[a-f0-9]{32}")
PHASES = frozenset({"waiting_app", "installing", "starting", "waiting_health", "aborting",
                    "recovering", "starting_recovery", "waiting_recovery_health", "committed",
                    "recovered", "cancelled", "manual_repair"})
FINAL = frozenset({"committed", "recovered", "cancelled"})
REQUEST_TTL_SECONDS = 15 * 60
MAX_REQUEST_BYTES = 256 * 1024


class UpdateTransactionError(RuntimeError):
    pass


def decode_release_proofs(value, current: dict, next_release: dict) -> dict[str, bytes] | None:
    if value is None:
        return None
    from .release_signatures import _b64, MAX_ENVELOPE_BYTES
    from .release_trust import proof_for_descriptor
    if type(value) is not dict or set(value) != {"current", "next"}:
        raise UpdateTransactionError("Nieprawidłowy zestaw podpisów aktualizacji.")
    proofs = {}
    for key, descriptor in (("current", current), ("next", next_release)):
        raw = _b64(value[key])
        if len(raw) > MAX_ENVELOPE_BYTES:
            raise UpdateTransactionError("Podpis wydania przekracza limit.")
        proof_for_descriptor(raw, descriptor)
        proofs[key] = raw
    return proofs


def read_record(path: Path, limit: int = MAX_REQUEST_BYTES) -> dict:
    _reject_reparse_path(path)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise UpdateTransactionError("Plik aktualizacji przekracza dopuszczalny rozmiar.")
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise UpdateTransactionError("Powtórzone pole zapisu aktualizacji.")
            value[key] = item
        return value
    value = json.loads(raw, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise UpdateTransactionError("Nieprawidłowy zapis aktualizacji.")
    return value


def record_bytes(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def write_record(path: Path, value: dict, *, exclusive: bool = False) -> None:
    _reject_reparse_path(path)
    raw = record_bytes(value)
    if len(raw) > MAX_REQUEST_BYTES:
        raise UpdateTransactionError("Zbyt duży zapis aktualizacji.")
    path.parent.mkdir(parents=True, exist_ok=True)
    _reject_reparse_path(path.parent)
    if exclusive:
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        return
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    with temporary.open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def validate_resume(value: dict) -> dict:
    required = {"state", "remaining_seconds", "flow_accumulated_seconds", "eye_care_elapsed_seconds"}
    if not isinstance(value, dict) or set(value) not in (required, required | {"worked_seconds"}):
        raise UpdateTransactionError("Nieprawidłowy stan timera.")
    if value["state"] not in {"stopped", "working", "afk_paused", "fullscreen_paused"}:
        raise UpdateTransactionError("Poczekaj na zakończenie i potwierdzenie przerwy.")
    for key, maximum in (("remaining_seconds", 43200), ("flow_accumulated_seconds", 86400), ("eye_care_elapsed_seconds", 86400)):
        number = value[key]
        if type(number) not in {int, float} or not math.isfinite(number) or not 0 <= number <= maximum:
            raise UpdateTransactionError("Nieprawidłowy licznik timera.")
    if type(value["flow_accumulated_seconds"]) is not int:
        raise UpdateTransactionError("Nieprawidłowy licznik skupienia.")
    worked = value.get("worked_seconds", 0.0)
    if type(worked) not in {int, float} or not math.isfinite(worked) or not 0 <= worked <= 604800:
        raise UpdateTransactionError("Nieprawidłowy czas pracy.")
    return dict(value)


def validate_target(target: Path, profile: Path, mode: str, *, require_executable: bool = True) -> None:
    for path in (target, profile, target / "Przerywnik.exe", profile / "updates"):
        _reject_reparse_path(path)
    expected = resolve_profile_paths(target)
    if mode not in {"installed", "portable"} or expected.portable != (mode == "portable") or expected.data_dir != profile:
        raise UpdateTransactionError("Nie można potwierdzić folderu aplikacji i jej danych.")
    executable = target / "Przerywnik.exe"
    if (require_executable or executable.exists()) and not executable.is_file():
        raise UpdateTransactionError("Brakuje programu w folderze docelowym.")
    if mode == "installed":
        if os.name != "nt":
            raise UpdateTransactionError("Aktualizacja instalacji wymaga Windows.")
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{4FE473A6-9F5C-4B85-9F0E-B2CF79B593E9}_is1") as key:
                location, _ = winreg.QueryValueEx(key, "InstallLocation")
            if Path(location).resolve() != target:
                raise UpdateTransactionError("Instalacja Windows wskazuje inny folder. Użyj pełnego instalatora.")
        except OSError as exc:
            raise UpdateTransactionError("Nie można potwierdzić zainstalowanej wersji. Użyj pełnego instalatora.") from exc


def _remove_owned_copy(path: Path, identity: os.stat_result) -> None:
    # GENERATED_TEMP_OK: only this call's rejected, newly created copy.
    # A replaced or reparsed path is preserved, including on cleanup failure.
    try:
        _reject_reparse_path(path)
        current = path.stat()
        if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
            path.unlink()
    except (OSError, RuntimeError):
        pass


def copy_new(source: Path, target: Path) -> os.stat_result:
    for path in (source, target):
        _reject_reparse_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_reparse_path(target.parent)
    identity = None
    try:
        with source.open("rb") as src, target.open("xb") as dst:
            identity = os.fstat(dst.fileno())
            shutil.copyfileobj(src, dst, 1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
            return os.fstat(dst.fileno())
    except Exception:
        if identity is not None:
            _remove_owned_copy(target, identity)
        raise


def _write_owned_record(path: Path, value: dict, owned: list, *, limit: int = MAX_REQUEST_BYTES) -> None:
    _reject_reparse_path(path)
    raw = record_bytes(value)
    if len(raw) > limit:
        raise UpdateTransactionError("Zbyt duży zapis przygotowania aktualizacji.")
    with path.open("xb") as stream:
        owned.append((path, os.fstat(stream.fileno())))
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _remove_owned_directory(path: Path, identity: os.stat_result) -> None:
    # GENERATED_TEMP_OK: exact empty directory created by this preparation.
    try:
        _reject_reparse_path(path)
        current = path.stat()
        if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
            path.rmdir()  # Never recursively removes unexpected or foreign data.
    except (OSError, RuntimeError):
        pass


def prepare_request(info, candidate: Path, recovery: Path, *, target: Path, profile: Path,
                    resume: dict, publishers: tuple[str, ...], executable: Path | None = None,
                    release_proofs: dict[str, bytes] | None = None) -> Path:
    """Runs in the download worker, while the original GUI still owns app.lock."""
    executable = Path(executable or sys.executable)
    _reject_reparse_path(Path(target))
    _reject_reparse_path(Path(profile))
    target, profile = Path(target).resolve(), Path(profile).resolve()
    if target == Path(target.anchor) or profile == Path(profile.anchor):
        raise UpdateTransactionError("Folderem aplikacji ani danych nie może być katalog główny dysku.")
    mode = "portable" if resolve_profile_paths(target).portable else "installed"
    validate_target(target, profile, mode)
    proofs = None
    if release_proofs is not None:
        if type(release_proofs) is not dict or set(release_proofs) != {"current", "next"} or any(type(raw) is not bytes for raw in release_proofs.values()):
            raise UpdateTransactionError("Nieprawidłowy zestaw podpisów aktualizacji.")
        from .release_trust import descriptor_for_proof, proof_for_descriptor, verify_runtime
        proofs = release_proofs
        current = descriptor_for_proof(proofs["current"])
    else:
        current = validate_descriptor(read_record(target / "recovery.json"))
    if current["version"] != APP_VERSION:
        raise UpdateTransactionError("Opis kopii naprawczej nie odpowiada bieżącej wersji.")
    next_release = descriptor_from_offer(info, APP_VERSION, current["channel"])
    if proofs is not None:
        from .release_state import require_newer_offer
        proof_for_descriptor(proofs["current"], current)
        proof_for_descriptor(proofs["next"], next_release)
        require_newer_offer(profile, current, next_release, proofs["next"])
    options = {} if proofs is None else {"release_proof": proofs["next"]}
    check_setup(candidate, next_release, publishers, **options)
    if executable.resolve() != target / "Przerywnik.exe":
        raise UpdateTransactionError("Uruchomiony program nie należy do aktualizowanej instalacji.")
    current_exe = (verify_installer(executable, publishers, expected_version=APP_VERSION, expected_product_name="Przerywnik")
                   if proofs is None else verify_runtime(executable, proofs["current"], expected_version=APP_VERSION))
    bundle = (runtime_inventory(executable) if proofs is None else
              runtime_inventory(executable, release_proof=proofs["current"]))
    if bundle is not None and bundle["version"] != APP_VERSION:
        raise UpdateTransactionError("Inventory runtime opisuje inną wersję aplikacji.")
    bundle_size = sum(item["size_bytes"] for item in bundle["files"]) if bundle else executable.stat().st_size
    required = (Path(candidate).stat().st_size + Path(recovery).stat().st_size + bundle_size) * 3 + 50 * 1024 * 1024
    for volume in (profile, target):
        if shutil.disk_usage(volume).free < required:
            raise UpdateTransactionError("Za mało wolnego miejsca na aktualizację i jej naprawę.")
    if (profile / "updates" / "pending.json").exists():
        raise UpdateTransactionError("Najpierw dokończ poprzednią aktualizację.")
    resume = validate_resume(resume)
    parent = current_identity()
    bootloader = current_parent_identity()
    if bootloader is not None and (Path(bootloader.image_absolute) != Path(parent.image_absolute)
                                  or bootloader.created_filetime > parent.created_filetime):
        bootloader = None
    if getattr(sys, "frozen", False) and bootloader is None and bundle is None:
        raise UpdateTransactionError("Nie można potwierdzić procesu rozruchowego aplikacji.")
    from .update_cache import quarantine_preparations
    prepared_cleanup = quarantine_preparations(profile)
    if prepared_cleanup.get("blocked"):
        if str(prepared_cleanup["blocked"]).startswith("preparation_archive"):
            raise UpdateTransactionError(
                f"Zachowane przerwane przygotowania wymagają sprawdzenia: {profile / 'updates' / 'preparation-recovery'}. "
                "Możesz przenieść ten folder poza updates, zachowując go jako kopię, i ponowić aktualizację. "
                "Możesz też użyć pełnego instalatora. Niczego nie usunęliśmy."
            )
        raise UpdateTransactionError("Nie można bezpiecznie uporządkować przerwanego przygotowania aktualizacji. "
                                     "Zachowaliśmy pliki. Sprawdź folder updates lub użyj pełnego instalatora.")
    if (profile / "updates").exists() and sum(1 for _ in itertools.islice((profile / "updates").iterdir(), 129)) > 128:
        raise UpdateTransactionError("Folder aktualizacji zawiera zbyt wiele operacji. Użyj pełnego instalatora lub sprawdź lokalny folder updates.")
    current_options = {} if proofs is None else {"release_proof": proofs["current"]}
    cache_recovery_setup(recovery, current, profile, publishers, **current_options)
    root = profile / "updates" / secrets.token_hex(16)
    _reject_reparse_path(root)
    root.mkdir(parents=True, exist_ok=False)
    directories = [(root, root.stat())]
    created_at = int(time.time())
    value = {"schema": 1, "nonce": root.name, "target": str(target), "profile": str(profile), "mode": mode,
             "current": current, "next": next_release, "resume": resume,
             "helper_sha256": current_exe.sha256, "helper_size_bytes": current_exe.size_bytes, "parent": parent.to_dict(),
             "parent_bootloader": bootloader.to_dict() if bootloader else None,
             "created_at": created_at, "expires_at": created_at + REQUEST_TTL_SECONDS}
    value["preparation_identity"] = {"device": directories[0][1].st_dev, "inode": directories[0][1].st_ino}
    if bundle is not None:
        value["helper_inventory_sha256"] = hashlib.sha256(record_bytes(bundle) if proofs is None else (executable.parent / "inventory.json").read_bytes()).hexdigest()
    if proofs is not None:
        value["release_proofs"] = {key: base64.b64encode(raw).decode("ascii") for key, raw in proofs.items()}
    owned = []
    try:
        _write_owned_record(root / "request.json", value, owned)
        relatives = [Path("helper")]
        if bundle is not None:
            relatives.extend(Path("helper") / Path(item["path"]).parent for item in bundle["files"])
        all_parents = {parent for relative in relatives for parent in (relative, *relative.parents)
                       if parent.as_posix() != "."}
        for relative in sorted(all_parents, key=lambda path: (len(path.parts), path.as_posix())):
            directory = root / relative
            _reject_reparse_path(directory)
            directory.mkdir(exist_ok=False)
            directories.append((directory, directory.stat()))
        if bundle is not None:
            if proofs is None:
                _write_owned_record(root / "helper" / "inventory.json", bundle, owned, limit=2 * 1024 * 1024)
            else:
                copied_inventory = root / "helper" / "inventory.json"
                owned.append((copied_inventory, copy_new(executable.parent / "inventory.json", copied_inventory)))
        destination = root / "candidate.exe"
        owned.append((destination, copy_new(candidate, destination)))
        copy_runtime_bundle(executable, root / "helper" / "Przerywnik.exe", copier=copy_new,
                            owned=owned, manifest_prepared=bundle is not None, **current_options)
        helper = (verify_installer(root / "helper" / "Przerywnik.exe", publishers, expected_version=APP_VERSION, expected_product_name="Przerywnik")
                  if proofs is None else verify_runtime(root / "helper" / "Przerywnik.exe", proofs["current"], expected_version=APP_VERSION))
        if (helper.sha256, helper.size_bytes) != (current_exe.sha256, current_exe.size_bytes):
            raise UpdateTransactionError("Kopia pomocnicza aplikacji nie jest zgodna ze źródłem.")
    except Exception:
        for destination, identity in reversed(owned):
            _remove_owned_copy(destination, identity)
        for directory, identity in reversed(directories):
            _remove_owned_directory(directory, identity)
        raise
    return root


def launch_helper(root: Path, *, recover: bool = False):
    if not NONCE.fullmatch(root.name):
        raise UpdateTransactionError("Nieprawidłowy identyfikator aktualizacji.")
    _reject_reparse_path(root / "helper" / "Przerywnik.exe")
    return subprocess.Popen([str(root / "helper" / "Przerywnik.exe"),
                             "--update-recover" if recover else "--update-helper", root.name],
                            cwd=str(root / "helper"), creationflags=0x08000000)


class UpdateTransaction:
    def __init__(self, root: Path, *, publishers=None, launcher=OwnedProcess.launch,
                 inspect=inspect_identity, clock=time.monotonic, sleep=time.sleep,
                 allow_missing_executable: bool = False):
        self.root = Path(root)
        _reject_reparse_path(self.root)
        if not NONCE.fullmatch(self.root.name) or self.root.parent.name != "updates":
            raise UpdateTransactionError("Nieprawidłowy folder aktualizacji.")
        self.request = read_record(self.root / "request.json")
        required = {"schema", "nonce", "target", "profile", "mode", "current", "next", "resume", "helper_sha256", "helper_size_bytes", "parent", "parent_bootloader", "created_at", "expires_at"}
        optional = {"helper_inventory_sha256", "preparation_identity", "release_proofs"}
        if (not required.issubset(self.request) or set(self.request) - required - optional or type(self.request["schema"]) is not int
                or self.request["schema"] != 1 or self.request["nonce"] != self.root.name
                or type(self.request["created_at"]) is not int or self.request["created_at"] <= 0
                or type(self.request["expires_at"]) is not int
                or self.request["expires_at"] - self.request["created_at"] != REQUEST_TTL_SECONDS):
            raise UpdateTransactionError("Nieprawidłowe żądanie aktualizacji.")
        if "preparation_identity" in self.request:
            identity = self.request["preparation_identity"]
            if (not isinstance(identity, dict) or set(identity) != {"device", "inode"}
                    or any(type(identity[key]) is not int or identity[key] < 0 for key in identity)):
                raise UpdateTransactionError("Nieprawidłowa własność przygotowania aktualizacji.")
            current_root = self.root.stat()
            if identity != {"device": current_root.st_dev, "inode": current_root.st_ino}:
                raise UpdateTransactionError("Folder przygotowania aktualizacji został zastąpiony.")
        if ("helper_inventory_sha256" in self.request and
                (not isinstance(self.request["helper_inventory_sha256"], str)
                 or not re.fullmatch(r"[a-f0-9]{64}", self.request["helper_inventory_sha256"]))):
            raise UpdateTransactionError("Nieprawidłowe inventory pomocnika.")
        self.target, self.profile = Path(self.request["target"]), Path(self.request["profile"])
        if self.root.parent.parent != self.profile or not self.target.is_absolute() or not self.profile.is_absolute():
            raise UpdateTransactionError("Folder aktualizacji nie należy do profilu.")
        validate_target(self.target, self.profile, self.request["mode"], require_executable=not allow_missing_executable)
        self.current = validate_descriptor(self.request["current"])
        self.next = validate_descriptor(self.request["next"])
        if "release_proofs" in self.request and self.request["release_proofs"] is None:
            raise UpdateTransactionError("Brak wymaganych podpisów wydania.")
        self.release_proofs = decode_release_proofs(self.request.get("release_proofs"), self.current, self.next)
        if self.release_proofs is not None:
            from .release_signatures import verify_release_proof
            current_proof = verify_release_proof(self.release_proofs["current"])
            if (self.request.get("helper_inventory_sha256") != current_proof.payload["runtime"]["inventory_sha256"]
                    or self.request["helper_sha256"] != current_proof.payload["runtime"]["sha256"]):
                raise UpdateTransactionError("Pomocnik nie odpowiada podpisanemu wydaniu.")
        if (compare_versions(self.next["version"], self.current["version"]) <= 0
                or self.current["channel"] == "stable" and self.next["channel"] != "stable"):
            raise UpdateTransactionError("Żądanie nie wskazuje nowszego wydania dozwolonego kanału.")
        validate_resume(self.request["resume"])
        ProcessIdentity.from_value(self.request["parent"])
        if self.request["parent_bootloader"] is not None:
            ProcessIdentity.from_value(self.request["parent_bootloader"])
        if not re.fullmatch(r"[a-f0-9]{64}", self.request["helper_sha256"]):
            raise UpdateTransactionError("Nieprawidłowa integralność pomocnika.")
        if type(self.request["helper_size_bytes"]) is not int or not 1 <= self.request["helper_size_bytes"] <= 250 * 1024 * 1024:
            raise UpdateTransactionError("Nieprawidłowy rozmiar pomocnika.")
        self.publishers = load_publishers() if publishers is None else publishers
        self.launcher, self.inspect, self.clock, self.sleep = launcher, inspect, clock, sleep
        self.state = {}
        self.pending = self.profile / "updates" / "pending.json"
        self.operation_lock = SingleInstanceLock(self.profile / "updates" / "update.lock")
        self.app_lock = SingleInstanceLock(self.profile / "app.lock")
        self.setup_process = self.gui_process = None
        if allow_missing_executable:
            # Only an already journalled, uncommitted operation may repair an
            # absent image. This is never a way to begin a fresh installation.
            if (read_record(self.pending) != {"schema": 1, "nonce": self.root.name}
                    or (not (self.target / "Przerywnik.exe").is_file() and self.read_state()["phase"] in FINAL)):
                raise UpdateTransactionError("Brak oczekującej, niezatwierdzonej operacji naprawy.")

    def _proof_options(self, recovery: bool) -> dict:
        return {} if self.release_proofs is None else {"release_proof": self.release_proofs["current" if recovery else "next"]}

    def verify_image(self, executable: Path, recovery: bool):
        descriptor = self.current if recovery else self.next
        if self.release_proofs is None:
            return verify_installer(executable, self.publishers, expected_version=descriptor["version"], expected_product_name="Przerywnik")
        from .release_trust import verify_runtime
        return verify_runtime(executable, self.release_proofs["current" if recovery else "next"], expected_version=descriptor["version"])

    def read_state(self) -> dict:
        value = read_record(self.root / "state.json", 2 * 1024 * 1024)
        if value.get("schema") != 1 or value.get("nonce") != self.root.name or value.get("phase") not in PHASES or value.get("request_sha256") != hashlib.sha256(record_bytes(self.request)).hexdigest():
            raise UpdateTransactionError("Dziennik aktualizacji nie pasuje do żądania.")
        return value

    def _write(self, phase: str, **fields) -> None:
        if phase not in PHASES:
            raise UpdateTransactionError("Nieznany etap aktualizacji.")
        self.state.update(schema=1, nonce=self.root.name, phase=phase,
                          request_sha256=hashlib.sha256(record_bytes(self.request)).hexdigest(), **fields)
        write_record(self.root / "state.json", self.state)

    def _clear_pending(self) -> None:
        if read_record(self.pending) != {"schema": 1, "nonce": self.root.name}:
            raise UpdateTransactionError("Wskaźnik należy do innej aktualizacji.")
        os.replace(self.pending, self.root / "completed-pointer.json")

    def _record_result(self, descriptor: dict, recovery: bool) -> None:
        try:
            write_record(self.profile / "updates" / "last-result.json", {
                "schema": 1, "version": descriptor["version"], "status": "recovered" if recovery else "updated",
                "completed_at": int(time.time()),
            })
        except (OSError, ValueError, RuntimeError):
            pass  # Optional About text never changes a durable COMMIT.

    def _wait(self, predicate, timeout: float) -> bool:
        until = self.clock() + timeout
        while self.clock() < until:
            if predicate():
                return True
            self.sleep(0.1)
        return False

    def _setup(self, recovery: bool) -> None:
        descriptor = self.current if recovery else self.next
        setup = (self.profile / "updates" / "recovery" / self.current["version"] / "Setup.exe") if recovery else self.root / "candidate.exe"
        job_nonce = secrets.token_hex(16)
        self._write("recovering" if recovery else "installing", setup=None, gui=None, recovery=recovery, setup_job_nonce=job_nonce)
        with pinned_setup(setup, descriptor, self.publishers, **self._proof_options(recovery)):
            process = self.launcher([str(setup), "/SILENT", "/SP-", "/NORESTART", "/NORESTARTAPPLICATIONS",
                                     "/NOCLOSEAPPLICATIONS", f"/DIR={self.target}", f"/PRZERYWNIKUPDATE={self.root.name}"],
                                    self.target, job_nonce)
            self.setup_process = process
            self._write(self.state["phase"], setup=process.identity.to_dict())
            if not recovery:
                try:
                    from .telemetry import TelemetryClient
                    TelemetryClient(self.profile / "telemetry.json", build=self.current["version"],
                                    mode=self.request["mode"]).record("update_setup", stage="setup")
                except Exception:
                    pass  # Optional counters never prevent a verified installation.
            code = process.wait(900)
            # The bootstrap's exit code alone does not prove its child exited.
            if code is None or not process.wait_tree(30):
                raise UpdateTransactionError("Instalator nie zakończył wszystkich swoich procesów.")
            process.close()
            self.setup_process = None
            if code != 0:
                raise UpdateTransactionError("Instalator nie potwierdził powodzenia.")

    def _health_matches(self, version: str, image_hash: str) -> bool:
        try:
            receipt = read_record(self.root / "health.json")
            return (set(receipt) == {"schema", "nonce", "version", "image_sha256", "process", "launcher", "event_loop"}
                    and receipt["schema"] == 1 and receipt["nonce"] == self.root.name
                    and receipt["version"] == version and receipt["image_sha256"] == image_hash
                    and receipt["event_loop"] is True and receipt["launcher"] == self.state.get("gui")
                    and self.gui_process is not None and self.gui_process.owns_identity(receipt["process"])
                    and Path(receipt["process"]["image_absolute"]) == self.target / "Przerywnik.exe"
                    and self.inspect(receipt["launcher"]) == "running")
        except (OSError, ValueError, TypeError, KeyError, UpdateTransactionError):
            return False

    def _start_and_commit(self, recovery: bool) -> None:
        descriptor = self.current if recovery else self.next
        executable = self.target / "Przerywnik.exe"
        verified = self.verify_image(executable, recovery)
        verify_installed_inventory(self.target, descriptor["version"], verified.sha256)
        # Trust/network checks may take time: finish them before the GUI's
        # bounded read-only health wait and while the helper still owns app.lock.
        cache_recovery_setup(self.profile / "updates" / "recovery" / self.current["version"] / "Setup.exe"
                             if recovery else self.root / "candidate.exe", descriptor, self.profile, self.publishers, **self._proof_options(recovery))
        if self.release_proofs is not None:
            from .release_state import store_verified_proof
            store_verified_proof(self.profile, self.release_proofs["current" if recovery else "next"],
                                 protect_versions=(self.current["version"], self.next["version"]))
        write_record(self.target / "recovery.json", descriptor)
        job_nonce = secrets.token_hex(16)
        self._write("starting_recovery" if recovery else "starting", expected_version=descriptor["version"],
                    expected_image_sha256=verified.sha256, gui=None, gui_actual=None, gui_job_nonce=job_nonce)
        self.app_lock.release()
        process = self.launcher([str(executable), "--update-start", self.root.name], self.target, job_nonce)
        self.gui_process = process
        self._write("waiting_recovery_health" if recovery else "waiting_health", gui=process.identity.to_dict())
        if not self._wait(lambda: self._health_matches(descriptor["version"], verified.sha256), 45):
            raise UpdateTransactionError("Nowa aplikacja nie potwierdziła gotowości.")
        self._write(self.state["phase"], gui_actual=read_record(self.root / "health.json")["process"])
        # No profile data writes after app.lock was handed to the new GUI.
        self._write("recovered" if recovery else "committed")
        self._record_result(descriptor, recovery)
        process.detach_after_commit()
        process.close()
        self.gui_process = None
        self._clear_pending()

    def _stop_children(self) -> bool:
        for name in ("gui_process", "setup_process"):
            process = getattr(self, name)
            if process is not None:
                if not process.terminate_and_wait(10):
                    return False
                process.close()
                setattr(self, name, None)
        return True

    def run(self, *, recover: bool = False) -> int:
        relaunch = False
        parent_pins = []
        if not self.operation_lock.acquire():
            raise UpdateTransactionError("Inna aktualizacja lub instalacja już trwa.")
        try:
            if not recover:
                if self.release_proofs is not None:
                    from .release_state import require_newer_offer
                    require_newer_offer(self.profile, self.current, self.next, self.release_proofs["next"])
                check_setup(self.root / "candidate.exe", self.next, self.publishers, **self._proof_options(False))
            check_setup(self.profile / "updates" / "recovery" / self.current["version"] / "Setup.exe", self.current, self.publishers, **self._proof_options(True))
            if recover:
                self.state = self.read_state()
                if read_record(self.pending) != {"schema": 1, "nonce": self.root.name}:
                    raise UpdateTransactionError("Brakuje własnego wskaźnika naprawy.")
                if self.state["phase"] in FINAL:
                    # Finishing a committed operation never reinstalls version N.
                    if self.state["phase"] != "cancelled":
                        descriptor = self.current if self.state["phase"] == "recovered" else self.next
                        verified = self.verify_image(self.target / "Przerywnik.exe", self.state["phase"] == "recovered")
                        if verified.sha256 != self.state.get("expected_image_sha256"):
                            raise UpdateTransactionError("Zatwierdzony plik zmienił się; potrzebna ręczna naprawa.")
                    identities = [self.state[key] for key in ("gui", "gui_actual") if self.state.get(key)]
                    statuses = [self.inspect(identity) for identity in identities]
                    if "unknown" in statuses:
                        raise UpdateTransactionError("Nie można potwierdzić stanu zatwierdzonej aplikacji.")
                    actual = self.state.get("gui_actual")
                    actual_status = self.inspect(actual) if actual else "exited"
                    needs_relaunch = actual_status != "running"
                    if needs_relaunch:
                        launcher = self.state.get("gui")
                        if launcher and not self._wait(lambda: self.inspect(launcher) == "exited", 30):
                            raise UpdateTransactionError("Proces rozruchowy nadal się zamyka. Ponów naprawę po jego zakończeniu.")
                        if not self.app_lock.acquire():
                            raise UpdateTransactionError("Profil jest używany. Nie uruchomimy kolejnej instancji.")
                    self._clear_pending()
                    if self.state["phase"] != "cancelled":
                        self._record_result(descriptor, self.state["phase"] == "recovered")
                    relaunch = needs_relaunch
                    return 0
                from .update_process import inspect_job
                for key in ("setup_job_nonce", "gui_job_nonce"):
                    if self.state.get(key) and inspect_job(self.state[key]) != "exited":
                        raise UpdateTransactionError("Proces poprzedniej aktualizacji nadal działa lub jego stan jest nieznany.")
                for key in ("helper", "setup", "gui", "gui_actual"):
                    identity = self.state.get(key)
                    if identity and self.inspect(identity) != "exited":
                        raise UpdateTransactionError("Nie można potwierdzić zakończenia poprzedniego procesu. Naprawa pozostaje wstrzymana.")
                if (self.state["phase"] in {"installing", "recovering"} and not self.state.get("setup")
                        and not self.state.get("setup_job_nonce")):
                    raise UpdateTransactionError("Niepełny zapis procesu instalacji wymaga ręcznej naprawy.")
                if not self.app_lock.acquire():
                    raise UpdateTransactionError("Profil jest używany. Zamknij Przerywnika przed naprawą.")
                self.state["helper"] = current_identity().to_dict()
            else:
                now = time.time()
                if now < self.request["created_at"] - 300 or now > self.request["expires_at"]:
                    raise UpdateTransactionError("Zgoda na tę operację wygasła. Rozpocznij aktualizację ponownie w aplikacji.")
                if (self.root / "state.json").exists() or self.pending.exists():
                    raise UpdateTransactionError("Operacja była już uruchomiona; nie powtarzamy jej automatycznie.")
                # Hold the verified process objects before ACK permits the GUI
                # to close. PID-only reopening loses objects after their exit.
                for identity in (self.request["parent"], self.request["parent_bootloader"]):
                    if identity is not None:
                        parent_pins.append(pin_process(identity))
                write_record(self.pending, {"schema": 1, "nonce": self.root.name}, exclusive=True)
                self._write("waiting_app", helper=current_identity().to_dict(), setup=None, gui=None)
                write_record(self.root / "ready.json", {"nonce": self.root.name, "request_sha256": self.state["request_sha256"]}, exclusive=True)
                def parent_finished():
                    return (self.root / "cancel.json").exists() or all(process.exited() for process in parent_pins)
                if not self._wait(parent_finished, 60) or (self.root / "cancel.json").exists():
                    self._write("cancelled")
                    self._clear_pending()
                    return 2
                if not self.app_lock.acquire():
                    raise UpdateTransactionError("Profil nadal jest zajęty.")
            try:
                try:
                    from .update_cache import cleanup_completed
                    cleanup_completed(self.profile, keep_versions={self.current["version"], self.next["version"]},
                                      active_nonce=self.root.name)
                except Exception:
                    pass  # Optional staging cleanup never authorizes rollback.
                self._setup(recover)
                self._start_and_commit(recover)
                return 3 if recover else 0
            except Exception:
                if self.state.get("phase") in {"committed", "recovered"}:
                    # COMMIT is irreversible: the GUI may already edit its profile.
                    return 10
                # A timeout never authorizes replacing files used by a live GUI.
                self._write("aborting")
                if not self._stop_children():
                    self._write("manual_repair", error="live_process")
                    return 10
                self.app_lock.release()
                if not self.app_lock.acquire():
                    self._write("manual_repair", error="profile_busy")
                    return 10
                if recover:
                    self._write("manual_repair", error="recovery_failed")
                    return 10
                try:
                    self._setup(True)
                    self._start_and_commit(True)
                    return 3
                except Exception:
                    if self.state.get("phase") in {"committed", "recovered"}:
                        return 10
                    self._stop_children()
                    self._write("manual_repair", error="recovery_failed")
                    return 10
        finally:
            for process in parent_pins:
                try:
                    process.close()
                except Exception:
                    pass  # Handle cleanup cannot undo an installation COMMIT.
            self.app_lock.release()
            self.operation_lock.release()
            if relaunch:
                subprocess.Popen([str(self.target / "Przerywnik.exe")], cwd=str(self.target), creationflags=0x08000000)


def helper_entry(nonce: str, *, recover: bool = False) -> int:
    if not getattr(sys, "frozen", False) or not NONCE.fullmatch(nonce):
        return 64
    executable = Path(sys.executable)
    _reject_reparse_path(executable)
    root = executable.parent.parent
    if executable.parent.name != "helper" or root.name != nonce:
        return 64
    transaction = UpdateTransaction(root, allow_missing_executable=recover)
    verified = (verify_installer(executable, transaction.publishers, expected_version=transaction.current["version"], expected_product_name="Przerywnik")
                if getattr(transaction, "release_proofs", None) is None else transaction.verify_image(executable, True))
    if (verified.sha256 != transaction.request["helper_sha256"]
            or verified.size_bytes != transaction.request["helper_size_bytes"]
            or APP_VERSION != transaction.current["version"]):
        return 65
    verify_runtime_bundle(executable, transaction.current["version"], verified.sha256,
                          transaction.request.get("helper_inventory_sha256"))
    return transaction.run(recover=recover)


def validate_gui_start(nonce: str, target: Path, profile: Path):
    if not NONCE.fullmatch(nonce):
        raise UpdateTransactionError("Nieprawidłowe uruchomienie po aktualizacji.")
    transaction = UpdateTransaction(profile / "updates" / nonce)
    if transaction.target != target or transaction.profile != profile:
        raise UpdateTransactionError("Aktualizacja wskazuje inny profil.")
    if read_record(transaction.pending) != {"schema": 1, "nonce": nonce}:
        raise UpdateTransactionError("Brakuje oczekującej aktualizacji.")
    me = current_identity().to_dict()
    def acknowledged():
        state = transaction.read_state()
        transaction.state = state
        return bool(state.get("gui")) or state["phase"] not in {"starting", "starting_recovery"}
    if not transaction._wait(acknowledged, 5):
        raise UpdateTransactionError("Pomocnik nie potwierdził uruchomienia.")
    state = transaction.state
    if (state["phase"] not in {"waiting_health", "waiting_recovery_health"} or not state.get("gui")
            or not is_current_process_in_job(state.get("gui_job_nonce", ""))
            or Path(me["image_absolute"]) != target / "Przerywnik.exe"
            or Path(state["gui"]["image_absolute"]) != target / "Przerywnik.exe"
            or inspect_identity(state["gui"]) != "running"
            or state.get("expected_version") != APP_VERSION or inspect_identity(state["helper"]) != "running"):
        raise UpdateTransactionError("Nie można potwierdzić właściciela aktualizacji.")
    verified = transaction.verify_image(target / "Przerywnik.exe", state["phase"] == "waiting_recovery_health")
    if verified.sha256 != state["expected_image_sha256"]:
        raise UpdateTransactionError("Plik uruchomionej aplikacji zmienił się.")
    return transaction, {"schema": 1, "nonce": nonce, "version": APP_VERSION,
                         "image_sha256": verified.sha256, "process": me, "launcher": state["gui"], "event_loop": True}
