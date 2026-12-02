"""Explicit Setup recovery bridge; never execute a pointer-selected untrusted image.

The current Setup supplies the trusted verifier/keyring. The old signed runtime
retains its own version and updater protocol. Probing must not call this module.
"""
from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path

from .app_paths import ProfilePaths, SingleInstanceLock, _reject_reparse_path, resolve_profile_paths
from . import windows_trust
from .release_inventory import validate_inventory
from .release_trust import verify_runtime
from .runtime_bundle import verify_runtime_bundle
from .update_process import OwnedProcess, inspect_identity, inspect_job
from .update_transaction import NONCE, UpdateTransaction, UpdateTransactionError, read_record


@dataclass(frozen=True)
class PendingUpdateRecoveryResult:
    attempted: bool
    completed: bool
    code: str
    message: str
    exit_code: int | None = None


# A Setup attempt has one bridge process. Repeated calls in that process must
# not replay an uncertain operation; the caller also invokes its CLI only once.
_attempts: set[tuple[Path, str]] = set()


def _recovery_job_nonce(nonce: str) -> str:
    # Reuse the adapter's atomic named-Job collision guard across controllers.
    # A separate domain keeps this stable recovery identity distinct from R8's
    # independently random setup/gui Job nonces without a new lock or journal.
    return hashlib.sha256(("Przerywnik.SetupRecovery:" + nonce).encode("ascii")).hexdigest()[:32]


def _pin(stack: ExitStack, path: Path) -> int:
    _reject_reparse_path(path)
    handle = windows_trust._open_readonly_file(path)
    stack.callback(windows_trust._close_readonly_file, handle)
    return handle


def _assert_previous_processes_exited(transaction: UpdateTransaction, state: dict) -> None:
    identities = [transaction.request["parent"], transaction.request["parent_bootloader"]]
    identities.extend(state.get(key) for key in ("helper", "setup", "gui", "gui_actual"))
    for identity in identities:
        if identity is not None and inspect_identity(identity) != "exited":
            raise UpdateTransactionError("Poprzedni proces nadal działa lub jego stan jest nieznany. Zamknij Przerywnika i ponów instalację.")
    for key in ("setup_job_nonce", "gui_job_nonce"):
        if state.get(key) and inspect_job(state[key]) != "exited":
            raise UpdateTransactionError("Nie można potwierdzić zakończenia poprzedniej aktualizacji.")
    # Do not retain these locks: the original helper must acquire them itself.
    for path in (transaction.profile / "app.lock", transaction.profile / "updates" / "update.lock"):
        _reject_reparse_path(path)
        lock = SingleInstanceLock(path)
        if not lock.acquire():
            raise UpdateTransactionError("Przerywnik lub inna instalacja używa profilu. Zamknij program i ponów instalację.")
        lock.release()


def _pin_verified_runtime(stack: ExitStack, transaction: UpdateTransaction) -> tuple[Path, list[int]]:
    if transaction.release_proofs is None:
        # An unsigned inventory/hash in a writable profile is no trust anchor.
        # Authenticode alone authenticates the EXE, not this complete DLL tree.
        raise UpdateTransactionError("Brak podpisanego dowodu wydania starego pomocnika. Pliki zachowano; potrzebna jest ręczna naprawa instalacji.")
    helper = transaction.root / "helper" / "Przerywnik.exe"
    manifest = helper.parent / "inventory.json"
    handles = [_pin(stack, manifest)]
    inventory = validate_inventory(read_record(manifest, 2 * 1024 * 1024))
    # Pin EVERY inventoried payload before invoking the existing complete trust
    # validators. Windows handles deny writes and deletion until child exit.
    for entry in inventory["files"]:
        handles.append(_pin(stack, helper.parent / entry["path"]))
    verified = verify_runtime(helper, transaction.release_proofs["current"],
                              expected_version=transaction.current["version"])
    if (verified.sha256 != transaction.request["helper_sha256"]
            or verified.size_bytes != transaction.request["helper_size_bytes"]):
        raise UpdateTransactionError("Stary pomocnik nie odpowiada podpisanemu żądaniu aktualizacji.")
    verify_runtime_bundle(helper, transaction.current["version"], verified.sha256,
                          transaction.request.get("helper_inventory_sha256"))
    return helper, handles


def _completed(transaction: UpdateTransaction) -> bool:
    _reject_reparse_path(transaction.pending)
    if transaction.pending.exists():
        return False
    state = transaction.read_state()
    if state["phase"] not in {"committed", "recovered", "cancelled"}:
        return False
    if read_record(transaction.root / "completed-pointer.json") != {"schema": 1, "nonce": transaction.root.name}:
        return False
    if state["phase"] != "cancelled":
        recovery = state["phase"] == "recovered"
        image = transaction.verify_image(transaction.target / "Przerywnik.exe", recovery)
        if image.sha256 != state.get("expected_image_sha256"):
            return False
    return True


def recover_pending_update(paths: ProfilePaths, *, timeout_seconds: float = 1200.0) -> PendingUpdateRecoveryResult:
    """Run once after explicit Install; caller MUST freshly probe before install.

    ``completed`` requires exit 0/3, a matching final journal and completed
    pointer, absence of pending, and a freshly verified committed target. It
    does not assert profile idleness (the original updater may relaunch GUI).
    """
    attempted = False
    exit_code = None
    try:
        if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float))
                or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 1200):
            raise ValueError("Limit naprawy musi wynosić od ponad 0 do 1200 sekund.")
        expected = resolve_profile_paths(paths.install_dir)
        if paths.portable or paths != expected:
            raise UpdateTransactionError("Nie można potwierdzić własnego zainstalowanego profilu.")
        for path in (paths.install_dir, paths.data_dir, paths.legacy_data_dir):
            _reject_reparse_path(path)
        pending = paths.data_dir / "updates" / "pending.json"
        _reject_reparse_path(pending)
        if not pending.exists():
            return PendingUpdateRecoveryResult(False, False, "no_pending", "Brak oczekującej aktualizacji.")
        pointer = read_record(pending)
        nonce = pointer.get("nonce")
        if (type(pointer.get("schema")) is not int or pointer.get("schema") != 1
                or set(pointer) != {"schema", "nonce"} or not isinstance(nonce, str) or not NONCE.fullmatch(nonce)):
            raise UpdateTransactionError("Nieprawidłowy wskaźnik oczekującej aktualizacji.")
        key = (paths.data_dir, nonce)
        if key in _attempts:
            return PendingUpdateRecoveryResult(False, False, "already_attempted", "Naprawę już podjęto w tej próbie instalacji. Sprawdź stan przed ponowną instalacją.")
        _attempts.add(key)
        root = pending.parent / nonce
        with ExitStack() as pins:
            request_pin = _pin(pins, root / "request.json")
            transaction = UpdateTransaction(root, allow_missing_executable=True)
            # Setup runs this bridge from its extracted temporary runtime.
            # The request's prior target is accepted only after the transaction
            # validates it against this user's Windows uninstall registration.
            if (transaction.profile != paths.data_dir or transaction.request["mode"] != "installed"
                    or resolve_profile_paths(transaction.target).data_dir != paths.data_dir):
                raise UpdateTransactionError("Aktualizacja wskazuje inną instalację lub profil.")
            state = transaction.read_state()
            job_nonce = _recovery_job_nonce(nonce)
            if job_nonce in {state.get("setup_job_nonce"), state.get("gui_job_nonce")}:
                raise UpdateTransactionError("Tożsamość procesu naprawy koliduje z poprzednią operacją. Pliki zachowano; potrzebna jest ręczna naprawa.")
            _assert_previous_processes_exited(transaction, state)
            helper, handles = _pin_verified_runtime(pins, transaction)
            if read_record(pending) != pointer or transaction.read_state() != state:
                raise UpdateTransactionError("Stan aktualizacji zmienił się podczas weryfikacji. Ponów instalację.")
            _assert_previous_processes_exited(transaction, state)
            # Treat a launch API error as an uncertain attempted operation: it
            # can occur after CreateProcess succeeded, before identity readback.
            attempted = True
            process = OwnedProcess.launch_recovery(
                [str(helper), "--update-recover", nonce], helper.parent, job_nonce,
                pinned_handles=[request_pin, *handles])
            try:
                # CreateProcess has atomically inherited duplicates. The old
                # helper now pins its own complete runtime until it exits, even
                # when this controller times out, errors or closes its handles.
                pins.close()
                exit_code = process.wait(timeout_seconds)
                if exit_code is None:
                    return PendingUpdateRecoveryResult(True, False, "recovery_in_progress", "Naprawa może nadal trwać. Nie uruchamiaj kolejnej instalacji; poczekaj na jej zakończenie i sprawdź ponownie stan profilu.")
                completed = _completed(transaction)
                if completed and exit_code in {0, 3}:
                    return PendingUpdateRecoveryResult(True, True, "completed", "Zakończono naprawę oczekującej aktualizacji. Sprawdź ponownie stan profilu.", exit_code)
                return PendingUpdateRecoveryResult(True, False, "incomplete", "Pomocnik nie potwierdził zakończenia naprawy. Pliki zachowano.", exit_code)
            finally:
                process.close()
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
        return PendingUpdateRecoveryResult(attempted, False, "blocked", str(exc), exit_code)
