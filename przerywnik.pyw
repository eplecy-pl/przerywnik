import os
import subprocess
import sys
from pathlib import Path


def ensure_windowed_streams() -> None:
    """Third-party warning paths must also work without a Windows console."""
    # PyInstaller --windowed and pythonw legitimately supply None. In
    # particular CTk's supported font fallback writes directly to stderr.
    # Null devices keep this independent of profile/log write permission.
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))


def smoke_trace(stage: str) -> None:
    trace_path = os.environ.get("BREAKKEEPER_SMOKE_TRACE", "").strip()
    if not trace_path:
        return
    try:
        with open(trace_path, "a", encoding="utf-8") as handle:
            handle.write(stage + "\n")
    except OSError:
        pass


def ensure_venv():
    """Use an explicitly prepared source environment; never install on launch."""
    if getattr(sys, "frozen", False):
        return
    in_venv = hasattr(sys, "real_prefix") or (hasattr(sys, "base_prefix") and sys.base_prefix != sys.prefix)
    if in_venv:
        return
    venv_dir = Path(__file__).resolve().parent / ".runtime" / "venv-py3148"
    python_path = venv_dir / "Scripts" / "pythonw.exe" if os.name == "nt" else venv_dir / "bin" / "python"
    if not python_path.is_file():
        raise RuntimeError(
            "Brak przygotowanego środowiska developerskiego. "
            "Wykonaj instrukcję środowiska z README i uruchom aplikację jego interpreterem."
        )
    result = subprocess.run(
        [str(python_path)] + sys.argv,
        **({"creationflags": 0x08000000} if os.name == "nt" else {}),
    )
    sys.exit(result.returncode)


def network_smoke_test(args: list[str]) -> int | None:
    flag = "--network-smoke-test"
    if flag not in args:
        return None
    index = args.index(flag)
    if index + 1 >= len(args):
        return 64
    from breakkeeper.networking import open_allowed_https

    try:
        with open_allowed_https(
            args[index + 1],
            ["eplecy.pl"],
            timeout=15,
            user_agent="Przerywnik/ReleaseSmoke",
        ) as response:
            response.read(1)
            status = int(getattr(response, "status", 200))
        return 0 if 200 <= status < 300 else 3
    except Exception:
        return 3


def tray_smoke_test(args: list[str]) -> int | None:
    if "--tray-smoke-test" not in args:
        return None
    import threading

    from breakkeeper.app_icon import create_app_icon
    from breakkeeper.native_tray import Icon, Menu, MenuItem

    icon = Icon(
        "przerywnik-release-smoke",
        create_app_icon(64),
        "Przerywnik - test zasobnika",
        Menu(MenuItem("Test zasobnika", None, enabled=False)),
    )
    errors: list[Exception] = []

    def run_icon() -> None:
        try:
            icon.run()
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=run_icon, daemon=True)
    worker.start()
    ready = icon.ready_event.wait(5)
    was_visible = icon.visible
    if was_visible:
        icon.title = "Przerywnik - zasobnik działa"
    icon.stop()
    worker.join(5)
    return 0 if ready and was_visible and not worker.is_alive() and not errors else 4


def _run(argv: list[str]) -> int:
    ensure_venv()
    smoke_trace("venv-ready")

    args = argv
    if (any(value.startswith("--update-") or value == "--cache-setup" for value in args)
            or (getattr(sys, "frozen", False) and Path(sys.executable).parent.name == "helper")):
        from breakkeeper.update_bootstrap import private_entry

        update_result = private_entry(args)
        if update_result is not None:
            return update_result
    if "--maintenance" in args:
        if not args or args[0] != "--maintenance":
            return 64
        from breakkeeper.maintenance import run_cli

        return run_cli(args[1:])

    network_result = network_smoke_test(args)
    if network_result is not None:
        smoke_trace(f"network-finished:{network_result}")
        return network_result
    tray_result = tray_smoke_test(args)
    if tray_result is not None:
        smoke_trace(f"tray-finished:{tray_result}")
        return tray_result

    smoke_test = "--smoke-test" in args
    from breakkeeper.app_paths import SingleInstanceLock, resolve_profile_paths

    profile_paths = resolve_profile_paths()
    lock = SingleInstanceLock(profile_paths.data_dir / "app.lock")
    from breakkeeper.maintenance import assert_no_pending_update, ProbeUpdateBusy, ProbePendingUpdate

    try:
        assert_no_pending_update(profile_paths)
    except (ProbeUpdateBusy, ProbePendingUpdate):
        if not smoke_test and lock.request_activation(timeout=0):
            return 0
        raise
    if not lock.acquire():
        if smoke_test:
            return 2
        lock.request_activation()
        return 0
    smoke_trace("lock-acquired")

    try:
        from breakkeeper.maintenance import assert_no_pending_update, recover_and_initialize

        # Close the race with Setup: it holds update.lock and first tests
        # app.lock. A GUI that crossed the first check must stop here.
        assert_no_pending_update(profile_paths)
        recover_and_initialize(profile_paths)
        import tkinter as tk
        from tkinter import messagebox
        from breakkeeper.ui import BreakEnforcerApp

        smoke_trace("ui-imports-ready")
        try:
            app = BreakEnforcerApp(
                enable_tray=not smoke_test,
                enable_background_services=not smoke_test,
                enable_runtime_callbacks=not smoke_test,
            )
        except Exception as exc:
            smoke_trace(f"app-error:{type(exc).__name__}:{exc}")
            if smoke_test:
                return 1
            raise
        smoke_trace("app-created")
        if smoke_test:
            app.root.update_idletasks()
            smoke_trace("ui-updated")
            app.root.destroy()
            smoke_trace("ui-destroyed")
            return 0
        lock.watch_activation(app)
        app.run()
        return 0
    finally:
        lock.release()
        smoke_trace("lock-released")


def show_startup_error(error: Exception) -> None:
    """Report startup failures even when Tk or an optional dependency cannot load."""
    message = (
        "Nie udało się uruchomić Przerywnika.\n\n"
        "Spróbuj uruchomić go ponownie. Jeśli problem się powtórzy, "
        "przekaż pomocy eplecy treść tego komunikatu.\n\n"
        f"Szczegóły: {type(error).__name__}: {error}"
    )
    try:
        from breakkeeper.app_paths import LOG_FILE
        from breakkeeper.logging_utils import log_error

        log_error("Błąd uruchamiania aplikacji", error)
        if LOG_FILE.is_file():
            message += f"\n\nDziennik aplikacji: {LOG_FILE}"
    except Exception:
        pass  # A failure to write the log must not hide the original error.
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, "Przerywnik - problem z uruchomieniem", 0x10)
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        ensure_windowed_streams()
        return _run(args)
    except Exception as exc:
        smoke_trace(f"startup-error:{type(exc).__name__}:{exc}")
        if not any(flag in args for flag in ("--smoke-test", "--tray-smoke-test", "--network-smoke-test")):
            show_startup_error(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
