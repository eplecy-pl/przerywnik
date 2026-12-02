"""Closed bootstrap entry points for signed Setup and two-phase GUI startup."""
from __future__ import annotations

from pathlib import Path
import sys
import time

from . import APP_VERSION
from .app_paths import INSTALL_DIR, SingleInstanceLock, _reject_reparse_path, resolve_profile_paths
from .release_inventory import verify_installed_inventory
from .runtime_bundle import verify_runtime_bundle
from .update_process import inspect_identity, is_current_process_in_job
from .update_security import cache_recovery_setup, check_setup, load_publishers, validate_descriptor
from .update_transaction import (NONCE, UpdateTransaction, UpdateTransactionError,
                                 validate_gui_start, write_record)
from .windows_trust import verify_installer


def authorize_setup(nonce: str, target: Path, source: Path) -> int:
    """Read-only; this CLI must be a child of the helper's exact installer job."""
    if not NONCE.fullmatch(nonce):
        return 64
    _reject_reparse_path(target)
    _reject_reparse_path(source)
    target = target.resolve()
    paths = resolve_profile_paths(target)
    transaction = UpdateTransaction(paths.data_dir / "updates" / nonce, allow_missing_executable=True)
    until = time.monotonic() + 5
    while True:
        state = transaction.read_state()
        if state.get("setup") or time.monotonic() >= until:
            break
        time.sleep(0.05)
    if state["phase"] not in {"installing", "recovering"} or transaction.target != target:
        return 10
    if (not state.get("setup") or inspect_identity(state["helper"]) != "running"
            or not is_current_process_in_job(state.get("setup_job_nonce", ""))):
        return 10
    descriptor = transaction.current if state["phase"] == "recovering" else transaction.next
    expected_path = (paths.data_dir / "updates" / "recovery" / transaction.current["version"] / "Setup.exe"
                     if state["phase"] == "recovering" else transaction.root / "candidate.exe")
    if APP_VERSION != descriptor["version"] or source.resolve() != expected_path:
        return 10
    options = (transaction._proof_options(state["phase"] == "recovering")
               if getattr(transaction, "release_proofs", None) is not None else {})
    check_setup(source, descriptor, transaction.publishers, **options)
    helper_path = Path(state["helper"]["image_absolute"])
    verified = (verify_installer(helper_path, transaction.publishers, expected_version=transaction.current["version"], expected_product_name="Przerywnik")
                if getattr(transaction, "release_proofs", None) is None else transaction.verify_image(helper_path, True))
    if (verified.sha256 != transaction.request["helper_sha256"]
            or verified.size_bytes != transaction.request["helper_size_bytes"]):
        return 10
    verify_runtime_bundle(helper_path, transaction.current["version"], verified.sha256,
                          transaction.request.get("helper_inventory_sha256"))
    return 2 if paths.portable else 0


def cache_installed_setup(source: Path) -> int:
    """Signed ordinary Setup invokes this while holding its operation lock."""
    publishers = load_publishers()
    if not publishers:
        return 10
    _reject_reparse_path(source)
    image = verify_installer(INSTALL_DIR / "Przerywnik.exe", publishers, expected_version=APP_VERSION, expected_product_name="Przerywnik")
    verify_installed_inventory(INSTALL_DIR, APP_VERSION, image.sha256)
    verified = verify_installer(source, publishers, expected_version=APP_VERSION, expected_product_name="Przerywnik")
    channel = "beta" if "-" in APP_VERSION else "stable"
    descriptor = validate_descriptor({"schema": 1, "version": APP_VERSION,
        "release_pack_id": f"przerywnik-{channel}-windows-x64-{APP_VERSION}".lower(),
        "download_url": f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-{APP_VERSION}.exe",
        "sha256": verified.sha256, "size_bytes": verified.size_bytes, "platform": "windows-x64",
        "channel": channel, "inventory_schema": 1})
    paths = resolve_profile_paths(INSTALL_DIR)
    if paths.portable:
        return 10
    lock = SingleInstanceLock(paths.data_dir / "app.lock")
    if not lock.acquire():
        return 10
    try:
        cache_recovery_setup(source, descriptor, paths.data_dir, publishers)
        write_record(INSTALL_DIR / "recovery.json", descriptor)
        return 0
    finally:
        lock.release()


def run_updated_gui(nonce: str) -> int:
    """The helper holds update.lock; this GUI owns app.lock and writes health only."""
    paths = resolve_profile_paths(INSTALL_DIR)
    transaction, receipt = validate_gui_start(nonce, paths.install_dir, paths.data_dir)
    lock = SingleInstanceLock(paths.data_dir / "app.lock")
    if not lock.acquire():
        return 2
    app = None
    try:
        transaction, receipt = validate_gui_start(nonce, paths.install_dir, paths.data_dir)
        from .ui import BreakEnforcerApp
        from .logging_utils import read_only_profile_logging
        with read_only_profile_logging():
            app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                                   enable_runtime_callbacks=False, read_only_profile=True)
        app.root.attributes("-disabled", True)
        app.status_lbl.configure(text="Kończę aktualizację i sprawdzam uruchomienie aplikacji…")
        deadline = time.monotonic() + 75
        health_written = False
        def check_commit():
            nonlocal health_written
            try:
                state = transaction.read_state()
                if state["phase"] in {"committed", "recovered"}:
                    app.activate_after_update(transaction.request["resume"], recovered=state["phase"] == "recovered")
                    app.root.attributes("-disabled", False)
                    lock.watch_activation(app)
                    return
                if state["phase"] not in {"waiting_health", "waiting_recovery_health"} or time.monotonic() > deadline:
                    app.root.quit()
                    return
                if not health_written:
                    app.root.update_idletasks()
                    write_record(transaction.root / "health.json", receipt)
                    health_written = True
                if inspect_identity(state["helper"]) != "running":
                    app.root.quit()
                    return
            except (OSError, ValueError, RuntimeError):
                app.root.quit()
                return
            app.root.after(100, check_commit)
        app.root.after(100, check_commit)
        app.run()
        return 0
    finally:
        if app is not None:
            app.root.destroy()
        lock.release()


def private_entry(args: list[str]) -> int | None:
    from .win_utils import has_package_identity

    try:
        if has_package_identity():
            return 10
    except OSError:
        return 10
    if not args:
        # A copied helper opened by hand is a repair entry, never another GUI.
        executable = Path(sys.executable)
        if getattr(sys, "frozen", False) and executable.parent.name == "helper" and NONCE.fullmatch(executable.parent.parent.name):
            from .update_transaction import helper_entry
            try:
                result = helper_entry(executable.parent.parent.name, recover=True)
            except Exception:
                result = 10
            if result == 10 and sys.platform == "win32":
                import ctypes
                ctypes.windll.user32.MessageBoxW(None,
                    "Nie udało się bezpiecznie dokończyć naprawy. Zamknij wszystkie okna Przerywnika i spróbuj ponownie. "
                    "Jeśli problem wróci, skontaktuj się z pomocą eplecy.pl. Nie resetowaliśmy ustawień ani historii.",
                    "Przerywnik - naprawa aktualizacji", 0x10)
            return result
        return None
    flag = args[0]
    if flag not in {"--update-helper", "--update-recover", "--update-start", "--update-setup-authorize", "--cache-setup"}:
        if any(value.startswith("--update-") or value == "--cache-setup" for value in args):
            return 64
        return None
    if not getattr(sys, "frozen", False):
        return 64
    try:
        if flag == "--update-setup-authorize" and len(args) == 4:
            return authorize_setup(args[1], Path(args[2]), Path(args[3]))
        if flag == "--cache-setup" and len(args) == 2:
            return cache_installed_setup(Path(args[1]))
        if len(args) != 2 or not NONCE.fullmatch(args[1]):
            return 64
        if flag == "--update-start":
            return run_updated_gui(args[1])
        from .update_transaction import helper_entry
        return helper_entry(args[1], recover=flag == "--update-recover")
    except Exception:
        return 10
    raise UpdateTransactionError("Nieznana ścieżka uruchomienia aktualizacji.")
