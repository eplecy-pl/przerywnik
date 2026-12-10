from __future__ import annotations

# ruff: noqa: E402 - isolate app data before importing project modules.

import configparser
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import yaml


APP_DIR = Path(__file__).resolve().parents[1]
TEST_TEMP_ROOT = APP_DIR / ".runtime" / "tests" / "maintenance"
TEST_TEMP_ROOT.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(TEST_TEMP_ROOT / "appdata")

from breakkeeper import APP_VERSION
from breakkeeper.app_paths import ProfilePaths, SingleInstanceLock, resolve_profile_paths
from breakkeeper.autorun import AutorunManager, AutorunState
from breakkeeper.maintenance import (
    MaintenanceError,
    ProbeFilesystemFailure,
    ProbeLockBusy,
    apply_maintenance,
    assert_no_pending_update,
    detect_reset_categories,
    run_cli,
)
from breakkeeper.telemetry import TelemetryClient


class FakeAutorun:
    def __init__(self, *, succeed: bool = True) -> None:
        self.succeed = succeed
        self.enable_calls = 0
        self.disable_calls = 0

    def enable(self, executable: Path) -> SimpleNamespace:
        self.enable_calls += 1
        return SimpleNamespace(success=self.succeed, message="test")

    def disable(self) -> SimpleNamespace:
        self.disable_calls += 1
        return SimpleNamespace(success=self.succeed, message="test")

    def inspect(self, executable: Path | None = None) -> SimpleNamespace:
        state = AutorunState.CURRENT if self.succeed else AutorunState.OFF
        return SimpleNamespace(state=state)


class MemoryRegistryKey:
    def __init__(self, values: dict[str, str]) -> None:
        self.values = values

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class MemoryRegistry:
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_SET_VALUE = 2
    REG_SZ = 1

    def __init__(self, values: dict[str, str] | None = None) -> None:
        self.values = dict(values or {})
        self.deleted: list[str] = []

    def OpenKey(self, *_args):
        return MemoryRegistryKey(self.values)

    def CreateKeyEx(self, *_args):
        return MemoryRegistryKey(self.values)

    def QueryValueEx(self, key: MemoryRegistryKey, name: str):
        if name not in key.values:
            raise FileNotFoundError(name)
        return key.values[name], self.REG_SZ

    def SetValueEx(self, key: MemoryRegistryKey, name: str, _reserved: int, _kind: int, value: str):
        key.values[name] = value

    def DeleteValue(self, key: MemoryRegistryKey, name: str):
        if name not in key.values:
            raise FileNotFoundError(name)
        self.deleted.append(name)
        del key.values[name]


class MaintenanceTests(unittest.TestCase):
    def open_setup_style_lock(self, path: Path):
        if os.name != "nt":
            self.skipTest("Inno Setup lock sharing is a Windows contract")
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create_file = kernel32.CreateFileW
        create_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create_file.restype = wintypes.HANDLE
        handle = create_file(str(path), 0xC0000000, 0, None, 4, 128, None)
        self.assertNotEqual(handle, ctypes.c_void_p(-1).value,
                            f"CreateFileW failed: {ctypes.get_last_error()}")
        return kernel32, handle

    def close_native_handle(self, kernel32, handle) -> None:
        close_handle = kernel32.CloseHandle
        close_handle.argtypes = [wintypes.HANDLE]
        close_handle.restype = wintypes.BOOL
        self.assertTrue(close_handle(handle))

    def setup_marker(
        self,
        paths: ProfilePaths,
        *,
        operation_id: str,
        new_profile: bool,
        version: str = APP_VERSION,
        target: Path | None = None,
        reset: str = "none",
        autostart: str = "keep",
        telemetry: str = "keep",
    ) -> Path:
        paths.data_dir.mkdir(parents=True, exist_ok=True)
        (paths.data_dir / "app.lock").touch(exist_ok=True)
        updates = paths.data_dir / "updates"
        updates.mkdir(exist_ok=True)
        (updates / "update.lock").touch(exist_ok=True)
        marker = updates / "setup-pending.ini"
        marker.write_text(
            "[Install]\n"
            f"Target={target or paths.install_dir}\n"
            f"Version={version}\n"
            f"OperationId={operation_id}\n"
            f"Reset={reset}\n"
            f"Autostart={autostart}\n"
            f"Telemetry={telemetry}\n"
            f"NewProfile={1 if new_profile else 0}\n",
            encoding="utf-8",
        )
        return marker

    def apply_setup_locked(self, paths: ProfilePaths, **kwargs) -> int:
        update_lock = SingleInstanceLock(paths.data_dir / "updates" / "update.lock")
        self.assertTrue(update_lock.acquire())
        try:
            return apply_maintenance(paths, **kwargs)
        finally:
            update_lock.release()

    def test_setup_has_no_analytics_choice_and_retries_only_classified_busy_states(self) -> None:
        source = (APP_DIR / "installer" / "Przerywnik.iss").read_text(encoding="utf-8")
        self.assertNotIn("TelemetryPage", source)
        self.assertNotIn("Wysyłaj lekkie dane diagnostyczne", source)
        choice = source.split("function TelemetryChoice(): String;", 1)[1].split("function FriendlyChoice", 1)[0]
        self.assertIn("if PendingTelemetryChoice <> '' then Result := PendingTelemetryChoice", choice)
        self.assertIn("else Result := 'keep'", choice)
        self.assertNotIn("FreshProfileCandidate", choice)
        self.assertNotIn("Result := 'off'", choice)
        self.assertNotIn("Result := 'on'", choice)
        self.assertIn("PendingTelemetryChoice := ExistingTelemetry", source)
        self.assertIn("(ExistingTelemetry = 'on') or (ExistingTelemetry = 'off') or (ExistingTelemetry = 'keep')", source)
        self.assertIn("--maintenance apply --reset none --autostart off --telemetry keep", source)
        self.assertIn("Result := 'keep';", source)
        self.assertIn("if ResultCode = 4 then", source)
        self.assertIn("else if ResultCode = 5 then", source)
        self.assertIn("ResultCode = 8", source)
        self.assertIn("Sleep(500);", source)
        self.assertNotIn("procedure Sleep(", source)
        self.assertIn("Zamknij Przerywnika przez ikonę obok zegara, a następnie kliknij OK.", source)
        self.assertIn("SysErrorMessage(ResultCode)", source)
        self.assertIn("NewProfile", source)
        self.assertIn("SetIniString('Install', 'NewProfile', '0'", source)
        self.assertIn("--maintenance recover-update", source)
        self.assertIn("if ProbeExistingProfile() and not PendingUpdateRecovery and not ProbeFailed then", source)
        self.assertIn("(ResultCode <> 0) and (ResultCode <> 9)", source)
        self.assertIn("PendingUpdateRecoveryInProgress", source)
        self.assertIn("ResultCode = 17", source)
        self.assertIn("Naprawa poprzedniej aktualizacji nadal trwa. Poczekaj na jej zakończenie, a następnie uruchom instalator ponownie.", source)
        self.assertIn("Zakończenie naprawy nie jest jeszcze potwierdzone. Poczekaj chwilę i ponów instalację.", source)
        prepare = source.index("function PrepareToInstall")
        progress_gate = source.index("if (Result = '') and PendingUpdateRecoveryInProgress then", prepare)
        bridge_gate = source.index("if (Result = '') and PendingUpdateRecovery then", progress_gate)
        self.assertLess(progress_gate, bridge_gate, "ongoing recovery must probe before any bridge retry")
        self.assertNotIn("timeout_seconds=60.0", (APP_DIR / "breakkeeper" / "maintenance.py").read_text(encoding="utf-8"))
        self.assertNotIn("Nie można bezpiecznie sprawdzić danych. Przerywnik może być uruchomiony", source)

    def test_private_setup_revalidates_twice_and_logs_only_fixed_stage_and_numeric_exit(self) -> None:
        source = (APP_DIR / "installer" / "Przerywnik.iss").read_text(encoding="utf-8")
        self.assertIn("SetupLogging=yes", source)
        self.assertIn("ProbeFailed := not AuthorizePrivateSetup('wizard-init');", source)
        self.assertIn("if not AuthorizePrivateSetup('prepare') then", source)
        function = source.split("function AuthorizePrivateSetup(Caller: String): Boolean;", 1)[1].split("function CreateFileW", 1)[0]
        self.assertIn("(Code = 0) and not IsPortableUpdate()", function)
        self.assertIn("(Code = 2) and IsPortableUpdate()", function)
        diagnostics = [line.strip() for line in function.splitlines() if line.strip().startswith("Log(")]
        self.assertEqual(len(diagnostics), 3)
        for line in diagnostics:
            self.assertTrue("IntToStr(Code)" in line or "; stage=exception" in line)
            for forbidden in ("Params", "ExpandConstant", "GetExceptionMessage", "request", "nonce", "proof", "token"):
                self.assertNotIn(forbidden, line)

    def test_setup_fresh_profile_does_not_initialize_diagnostics(self) -> None:
        _directory, paths = self.paths(profile_name="fresh-setup-telemetry")
        self.assertFalse(paths.data_dir.exists())
        operation_id = "b" * 32
        marker = self.setup_marker(paths, operation_id=operation_id, new_profile=True)
        result = self.apply_setup_locked(
            paths,
            operation_id=operation_id,
            reset="none",
            autostart="keep",
            telemetry="keep",
            autorun_manager=FakeAutorun(),
        )
        self.assertEqual(result, 0)
        self.assertFalse(TelemetryClient(paths.data_dir / "telemetry.json").enabled)
        self.assertFalse((paths.data_dir / "telemetry.json").exists())
        self.assertFalse((paths.data_dir / "telemetry.json.consent").exists())
        marker_config = configparser.ConfigParser(interpolation=None)
        marker_config.read(marker, encoding="utf-8")
        marker_config.set("Install", "NewProfile", "0")
        with marker.open("w", encoding="utf-8") as stream:
            marker_config.write(stream)
        self.assertEqual(marker_config.get("Install", "NewProfile"), "0")

    def test_setup_update_preserves_existing_explicit_off(self) -> None:
        _directory, paths = self.paths(profile_name="existing-off-setup")
        paths.data_dir.mkdir(parents=True)
        operation_id = "c" * 32
        self.setup_marker(paths, operation_id=operation_id, new_profile=False)
        client = TelemetryClient(paths.data_dir / "telemetry.json")
        self.assertTrue(client.revoke())
        result = self.apply_setup_locked(
            paths,
            operation_id=operation_id,
            reset="none",
            autostart="keep",
            telemetry="keep",
            autorun_manager=FakeAutorun(),
        )
        self.assertEqual(result, 0)
        self.assertFalse(TelemetryClient(paths.data_dir / "telemetry.json", new_profile=True).enabled)

    def test_interrupted_ordinary_setup_blocks_gui_but_allows_read_only_repair_probe(self) -> None:
        _directory, paths = self.paths(profile_name="ordinary-setup-pending")
        updates = paths.data_dir / "updates"
        updates.mkdir(parents=True)
        pending = updates / "setup-pending.ini"
        pending.write_text("[Install]\nVersion=1.0.0-beta.10\n", encoding="utf-8")
        before = pending.read_bytes()
        with self.assertRaisesRegex(MaintenanceError, "instalacja nie została dokończona"):
            assert_no_pending_update(paths)
        self.assertEqual(detect_reset_categories(paths), 0)
        self.assertEqual(pending.read_bytes(), before)

    def paths(self, *, profile_name: str = "profile") -> tuple[Path, ProfilePaths]:
        # TEST_TEMP_OK: isolated fixture created only under the ignored app runtime.
        temporary = tempfile.TemporaryDirectory(prefix=f"{profile_name}-", dir=TEST_TEMP_ROOT)
        self.addCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        install = directory / "install"
        install.mkdir()
        (install / "Przerywnik.exe").write_bytes(b"test executable")
        local_appdata = directory / "appdata"
        paths = resolve_profile_paths(install, local_appdata=local_appdata)
        return directory, paths

    def test_probe_returns_exact_category_mask_without_creating_profile(self) -> None:
        for config, history, expected in (
            (False, False, 0),
            (True, False, 1),
            (False, True, 2),
            (True, True, 3),
        ):
            with self.subTest(config=config, history=history):
                _directory, paths = self.paths(profile_name="probe")
                paths.data_dir.mkdir(parents=True, exist_ok=True)
                if config:
                    (paths.data_dir / "config.yaml").write_text("work_time_minutes: 44\n", encoding="utf-8")
                if history:
                    (paths.data_dir / "stats.json").write_text("{}", encoding="utf-8")
                before = set(paths.data_dir.iterdir())
                self.assertEqual(detect_reset_categories(paths), expected)
                self.assertEqual(set(paths.data_dir.iterdir()), before)

    def test_probe_of_fresh_profile_creates_nothing_and_bad_args_fail_closed(self) -> None:
        _directory, paths = self.paths(profile_name="fresh-probe")
        self.assertFalse(paths.data_dir.exists())
        self.assertEqual(detect_reset_categories(paths), 0)
        self.assertFalse(paths.data_dir.exists())
        self.assertEqual(run_cli(["apply", "--reset", "anything"]), 64)

    def test_probe_detects_legacy_profile_without_migrating_it(self) -> None:
        _directory, paths = self.paths(profile_name="legacy-probe")
        paths.legacy_data_dir.mkdir(parents=True)
        source = paths.legacy_data_dir / "stats.json"
        source.write_text('{"history":"kept"}', encoding="utf-8")
        self.assertEqual(detect_reset_categories(paths), 2)
        self.assertFalse(paths.data_dir.exists())
        self.assertEqual(source.read_text(encoding="utf-8"), '{"history":"kept"}')

    def test_probe_refuses_busy_app_lock_and_pending_update_without_mutation(self) -> None:
        _directory, paths = self.paths(profile_name="busy-probe")
        paths.data_dir.mkdir(parents=True)
        lock = SingleInstanceLock(paths.data_dir / "app.lock")
        self.assertTrue(lock.acquire())
        try:
            before = set(paths.data_dir.iterdir())
            with self.assertRaisesRegex(MaintenanceError, "używany"):
                detect_reset_categories(paths)
            self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 4)
            self.assertEqual(set(paths.data_dir.iterdir()), before)
        finally:
            lock.release()
        updates = paths.data_dir / "updates"
        updates.mkdir()
        pending = updates / "pending.json"
        pending.write_text("{}", encoding="utf-8")
        self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 7)
        self.assertTrue(pending.exists())

    def test_probe_distinguishes_pending_update_from_invalid_profile_state(self) -> None:
        _directory, paths = self.paths(profile_name="probe-pending-update")
        updates = paths.data_dir / "updates"
        updates.mkdir(parents=True)
        (updates / "pending.json").write_text('{"schema":1,"nonce":"' + "a" * 32 + '"}', encoding="utf-8")
        self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 6)
        (updates / "pending.json").write_text("{}", encoding="utf-8")
        self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 7)

    def test_probe_accepts_valid_interrupted_reset_journal_without_mutating_it(self) -> None:
        _directory, paths = self.paths(profile_name="probe-interrupted-journal")
        paths.data_dir.mkdir(parents=True)
        (paths.data_dir / "config.yaml").write_text("work_time_minutes: 44\n", encoding="utf-8")
        journal = {
            "schema": 1,
            "application": "Przerywnik",
            "version": "1.0.0",
            "operation_id": "a" * 32,
            "profile": str(paths.data_dir),
            "target": str(paths.install_dir),
            "reset": "config",
            "phase": "data_applied",
            "files": [{"name": "config.yaml", "existed": False}],
        }
        journal_path = paths.data_dir / "maintenance.transaction.json"
        journal_path.write_text(json.dumps(journal), encoding="utf-8")
        before = journal_path.read_bytes()
        self.assertEqual(detect_reset_categories(paths), 1)
        self.assertEqual(journal_path.read_bytes(), before)

    def test_completed_beta11_journal_is_terminal_across_helper_and_install_paths(self) -> None:
        _directory, paths = self.paths(profile_name="completed-beta11-journal")
        paths.data_dir.mkdir(parents=True)
        (paths.data_dir / "config.yaml").write_text("work_time_minutes: 46\n", encoding="utf-8")
        journal_path = paths.data_dir / "maintenance.transaction.json"
        journal_path.write_text(json.dumps({
            "schema": 1,
            "application": "Przerywnik",
            "version": "1.0.0-beta.11",
            "operation_id": "a" * 32,
            "profile": str(paths.data_dir),
            "target": "Z:\\old-install\\Przerywnik",
            "reset": "config",
            "phase": "complete",
            "files": [],
        }), encoding="utf-8")
        before = journal_path.read_bytes()
        helper_dir = _directory / "tmp" / "Przerywnik-maintenance"
        helper_dir.mkdir(parents=True)
        (helper_dir / "Przerywnik.exe").write_bytes(b"temporary Setup helper")
        helper_paths = resolve_profile_paths(
            helper_dir, local_appdata=paths.data_dir.parent.parent
        )
        self.assertNotEqual(helper_paths.install_dir, Path("Z:\\old-install\\Przerywnik"))
        self.assertNotEqual(paths.install_dir, Path("Z:\\old-install\\Przerywnik"))
        self.assertNotEqual(helper_paths.install_dir, paths.install_dir)
        self.assertEqual(detect_reset_categories(helper_paths), 1)
        result = self.apply_setup_locked(
            paths,
            operation_id="f" * 32,
            reset="none",
            autostart="keep",
            telemetry="keep",
            autorun_manager=FakeAutorun(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(journal_path.read_bytes(), before)

    def test_setup_recovers_verified_beta11_reset_journal_for_new_target(self) -> None:
        _directory, paths = self.paths(profile_name="recover-beta11-journal")
        paths.data_dir.mkdir(parents=True)
        operation_id = "9" * 32
        original = b"work_time_minutes: 45\n"
        (paths.data_dir / "config.yaml").write_bytes(b"work_time_minutes: 30\n")
        recovery_root = paths.data_dir / "maintenance-recovery" / operation_id
        recovery_root.mkdir(parents=True)
        backup = recovery_root / "config.yaml.bak"
        backup.write_bytes(original)
        journal_path = paths.data_dir / "maintenance.transaction.json"
        journal_path.write_text(json.dumps({
            "schema": 1,
            "application": "Przerywnik",
            "version": "1.0.0-beta.11",
            "operation_id": operation_id,
            "profile": str(paths.data_dir),
            "target": "Z:\\old-install\\Przerywnik",
            "reset": "config",
            "phase": "data_applied",
            "files": [{"name": "config.yaml", "existed": True, "backup": backup.name,
                       "sha256": hashlib.sha256(original).hexdigest()}],
        }), encoding="utf-8")
        setup_operation = "8" * 32
        self.setup_marker(paths, operation_id=setup_operation, new_profile=False)
        helper_dir = _directory / "tmp" / "Przerywnik-maintenance"
        helper_dir.mkdir(parents=True)
        (helper_dir / "Przerywnik.exe").write_bytes(b"temporary Setup helper")
        helper_paths = resolve_profile_paths(
            helper_dir, local_appdata=paths.data_dir.parent.parent
        )
        self.assertNotEqual(helper_paths.install_dir, Path("Z:\\old-install\\Przerywnik"))
        self.assertNotEqual(paths.install_dir, Path("Z:\\old-install\\Przerywnik"))
        self.assertNotEqual(helper_paths.install_dir, paths.install_dir)
        self.assertEqual(detect_reset_categories(helper_paths), 1)
        result = apply_maintenance(
            paths,
            operation_id=setup_operation,
            reset="none",
            autostart="keep",
            telemetry="keep",
            autorun_manager=FakeAutorun(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(
            yaml.safe_load((paths.data_dir / "config.yaml").read_text(encoding="utf-8"))["work_time_minutes"],
            45,
        )
        self.assertEqual(json.loads(journal_path.read_text(encoding="utf-8"))["phase"], "rolled_back")

    def test_terminal_journal_accepts_only_canonical_history_not_newer_than_app(self) -> None:
        with mock.patch("breakkeeper.maintenance.APP_VERSION", "1.0.1"):
            for version in ("1.0.0", "1.0.0-beta.11"):
                for phase in ("complete", "rolled_back"):
                    with self.subTest(version=version, phase=phase):
                        _directory, paths = self.paths(profile_name="probe-terminal-history")
                        paths.data_dir.mkdir(parents=True)
                        journal = {
                            "schema": 1,
                            "application": "Przerywnik",
                            "version": version,
                            "operation_id": "7" * 32,
                            "profile": str(paths.data_dir),
                            "target": "Z:\\old-install\\Przerywnik",
                            "reset": "none",
                            "phase": phase,
                            "files": [],
                        }
                        (paths.data_dir / "maintenance.transaction.json").write_text(
                            json.dumps(journal), encoding="utf-8"
                        )
                        self.assertEqual(
                            run_cli(["probe"], install_dir=paths.install_dir,
                                    local_appdata=paths.data_dir.parent.parent),
                            0,
                        )

            invalid_journals = (
                {"version": "1.0.2"},
                {"version": "01.0.0"},
                {"schema": 2},
                {"schema": True},
                {"profile": "F:/another/users/profile"},
            )
            for override in invalid_journals:
                with self.subTest(invalid=override):
                    _directory, paths = self.paths(profile_name="probe-invalid-terminal-history")
                    paths.data_dir.mkdir(parents=True)
                    journal = {
                        "schema": 1,
                        "application": "Przerywnik",
                        "version": "1.0.0",
                        "operation_id": "6" * 32,
                        "profile": str(paths.data_dir),
                        "target": "Z:\\old-install\\Przerywnik",
                        "reset": "none",
                        "phase": "complete",
                        "files": [],
                    }
                    journal.update(override)
                    (paths.data_dir / "maintenance.transaction.json").write_text(
                        json.dumps(journal), encoding="utf-8"
                    )
                    self.assertEqual(
                        run_cli(["probe"], install_dir=paths.install_dir,
                                local_appdata=paths.data_dir.parent.parent),
                        7,
                    )

    def test_setup_recovery_compatibility_is_a_separate_exact_version_allowlist(self) -> None:
        from breakkeeper.maintenance import _validate_journal_header

        _directory, paths = self.paths(profile_name="setup-recovery-version-allowlist")
        record = {
            "schema": 1,
            "application": "Przerywnik",
            "version": "",
            "operation_id": "5" * 32,
            "profile": str(paths.data_dir),
            "target": "Z:\\old-install\\Przerywnik",
            "reset": "config",
            "phase": "data_applied",
        }
        with mock.patch("breakkeeper.maintenance.APP_VERSION", "1.0.1"):
            for version in ("1.0.0", "1.0.0-beta.11"):
                with self.subTest(version=version):
                    record["version"] = version
                    _validate_journal_header(
                        paths, record, allow_setup_compatibility=True
                    )
            for version in ("1.0.0-beta.10", "1.0.2", "01.0.0"):
                with self.subTest(rejected=version):
                    record["version"] = version
                    with self.assertRaises(MaintenanceError):
                        _validate_journal_header(
                            paths, record, allow_setup_compatibility=True
                        )

    def test_setup_recovery_cli_requires_verified_helper_completion(self) -> None:
        _directory, paths = self.paths(profile_name="setup-pending-recovery-cli")
        base_args = {"attempted": True, "completed": True, "code": "completed", "message": "ok"}
        with mock.patch(
            "breakkeeper.maintenance_update_recovery.recover_pending_update",
            return_value=SimpleNamespace(**base_args, exit_code=3),
        ) as recover:
            self.assertEqual(
                run_cli(["recover-update"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                0,
            )
            recover.assert_called_once_with(resolve_profile_paths(
                paths.install_dir, local_appdata=paths.data_dir.parent.parent
            ))
        with mock.patch(
            "breakkeeper.maintenance_update_recovery.recover_pending_update",
            return_value=SimpleNamespace(attempted=False, completed=False,
                                         code="no_pending", message="none", exit_code=None),
        ):
            self.assertEqual(
                run_cli(["recover-update"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                9,
            )
        with mock.patch(
            "breakkeeper.maintenance_update_recovery.recover_pending_update",
            return_value=SimpleNamespace(**base_args, exit_code=10),
        ):
            self.assertEqual(
                run_cli(["recover-update"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                16,
            )
        with mock.patch(
            "breakkeeper.maintenance_update_recovery.recover_pending_update",
            return_value=SimpleNamespace(attempted=True, completed=False,
                                         code="recovery_in_progress", message="still active", exit_code=None),
        ):
            self.assertEqual(
                run_cli(["recover-update"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                17,
            )

    def test_probe_classifies_unreadable_config_without_rewriting_it(self) -> None:
        _directory, paths = self.paths(profile_name="probe-invalid-config")
        paths.data_dir.mkdir(parents=True)
        config_path = paths.data_dir / "config.yaml"
        config_path.write_text("broken: [yaml\n", encoding="utf-8")
        before = config_path.read_bytes()
        self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 8)
        self.assertEqual(config_path.read_bytes(), before)

    def test_probe_keeps_filesystem_failure_distinct_from_invalid_profile(self) -> None:
        _directory, paths = self.paths(profile_name="probe-filesystem-failure")
        with mock.patch("breakkeeper.maintenance._assert_profile_idle", side_effect=ProbeFilesystemFailure("blocked")):
            self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 14)

    def test_setup_apply_recovers_a_verified_interrupted_reset_after_probe(self) -> None:
        _directory, paths = self.paths(profile_name="setup-recover-journal")
        paths.data_dir.mkdir(parents=True)
        original = b"work_time_minutes: 47\n"
        (paths.data_dir / "config.yaml").write_bytes(b"work_time_minutes: 30\n")
        operation_id = "d" * 32
        recovery_root = paths.data_dir / "maintenance-recovery" / operation_id
        recovery_root.mkdir(parents=True)
        backup = recovery_root / "config.yaml.bak"
        backup.write_bytes(original)
        journal = {
            "schema": 1,
            "application": "Przerywnik",
            "version": APP_VERSION,
            "operation_id": operation_id,
            "profile": str(paths.data_dir),
            "target": str(paths.install_dir),
            "reset": "config",
            "phase": "data_applied",
            "files": [{"name": "config.yaml", "existed": True, "backup": backup.name,
                       "sha256": hashlib.sha256(original).hexdigest()}],
        }
        journal_path = paths.data_dir / "maintenance.transaction.json"
        journal_path.write_text(json.dumps(journal), encoding="utf-8")
        self.assertEqual(detect_reset_categories(paths), 1)
        result = apply_maintenance(
            paths,
            operation_id="e" * 32,
            reset="none",
            autostart="keep",
            telemetry="keep",
            autorun_manager=FakeAutorun(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(yaml.safe_load((paths.data_dir / "config.yaml").read_text(encoding="utf-8"))["work_time_minutes"], 47)
        self.assertEqual(json.loads(journal_path.read_text(encoding="utf-8"))["phase"], "rolled_back")

    def test_probe_refuses_busy_update_operation_lock(self) -> None:
        _directory, paths = self.paths(profile_name="update-lock-probe")
        paths.data_dir.mkdir(parents=True)
        updates = paths.data_dir / "updates"
        updates.mkdir()
        lock = SingleInstanceLock(updates / "update.lock")
        self.assertTrue(lock.acquire())
        try:
            with self.assertRaisesRegex(MaintenanceError, "aktualizacja"):
                detect_reset_categories(paths)
            self.assertEqual(run_cli(["probe"], install_dir=paths.install_dir, local_appdata=paths.data_dir.parent.parent), 5)
        finally:
            lock.release()

    def test_probe_prioritizes_busy_update_over_pending_and_app_locks(self) -> None:
        _directory, paths = self.paths(profile_name="probe-priority-both-locks")
        paths.data_dir.mkdir(parents=True)
        updates = paths.data_dir / "updates"
        updates.mkdir()
        pending = updates / "pending.json"
        pending.write_text('{"schema":1,"nonce":"' + "a" * 32 + '"}', encoding="utf-8")
        app_lock = SingleInstanceLock(paths.data_dir / "app.lock")
        update_lock = SingleInstanceLock(updates / "update.lock")
        self.assertTrue(app_lock.acquire())
        self.assertTrue(update_lock.acquire())
        try:
            def held_lock_contents(lock: SingleInstanceLock) -> str:
                assert lock._handle is not None
                lock._handle.flush()
                lock._handle.seek(0)
                contents = lock._handle.read()
                lock._handle.seek(0)
                return contents

            before = {
                pending.name: pending.read_bytes(),
                app_lock.lock_file.name: held_lock_contents(app_lock),
                update_lock.lock_file.name: held_lock_contents(update_lock),
            }
            self.assertEqual(
                run_cli(["probe"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                5,
            )
            self.assertEqual(pending.read_bytes(), before[pending.name])
            self.assertEqual(held_lock_contents(app_lock), before[app_lock.lock_file.name])
            self.assertEqual(held_lock_contents(update_lock), before[update_lock.lock_file.name])
            app_lock.release()
            self.assertEqual(
                run_cli(["probe"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                5,
            )
            self.assertEqual(pending.read_bytes(), before[pending.name])
            self.assertEqual(held_lock_contents(update_lock), before[update_lock.lock_file.name])
        finally:
            update_lock.release()
            app_lock.release()

    def test_probe_prioritizes_pending_over_busy_app_with_missing_or_empty_update_lock(self) -> None:
        for create_empty_lock in (False, True):
            with self.subTest(create_empty_lock=create_empty_lock):
                _directory, paths = self.paths(profile_name="probe-priority-pending")
                paths.data_dir.mkdir(parents=True)
                updates = paths.data_dir / "updates"
                updates.mkdir()
                pending = updates / "pending.json"
                pending.write_text('{"schema":1,"nonce":"' + "b" * 32 + '"}', encoding="utf-8")
                update_lock_path = updates / "update.lock"
                if create_empty_lock:
                    update_lock_path.touch()
                app_lock = SingleInstanceLock(paths.data_dir / "app.lock")
                self.assertTrue(app_lock.acquire())
                try:
                    before = {pending.name: pending.read_bytes()}
                    if create_empty_lock:
                        before[update_lock_path.name] = update_lock_path.read_bytes()
                    self.assertEqual(
                        run_cli(["probe"], install_dir=paths.install_dir,
                                local_appdata=paths.data_dir.parent.parent),
                        6,
                    )
                    self.assertEqual(pending.read_bytes(), before[pending.name])
                    if create_empty_lock:
                        self.assertEqual(update_lock_path.read_bytes(), before[update_lock_path.name])
                finally:
                    app_lock.release()

    def test_probe_empty_old_update_lock_is_idle_and_read_only(self) -> None:
        _directory, paths = self.paths(profile_name="probe-empty-update-lock")
        updates = paths.data_dir / "updates"
        updates.mkdir(parents=True)
        update_lock = updates / "update.lock"
        update_lock.touch()
        before = update_lock.read_bytes()
        self.assertEqual(
            run_cli(["probe"], install_dir=paths.install_dir,
                    local_appdata=paths.data_dir.parent.parent),
            0,
        )
        self.assertEqual(update_lock.read_bytes(), before)

    def test_probe_classifies_inno_createfile_share_zero_locks_as_busy(self) -> None:
        for lock_name, expected in (("app.lock", 4), ("update.lock", 5)):
            with self.subTest(lock_name=lock_name):
                _directory, paths = self.paths(profile_name="probe-inno-share-zero")
                lock_path = (paths.data_dir / lock_name if lock_name == "app.lock"
                             else paths.data_dir / "updates" / lock_name)
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                kernel32, handle = self.open_setup_style_lock(lock_path)
                try:
                    self.assertEqual(
                        run_cli(["probe"], install_dir=paths.install_dir,
                                local_appdata=paths.data_dir.parent.parent),
                        expected,
                    )
                finally:
                    self.close_native_handle(kernel32, handle)

    def test_win32_sharing_violation_is_busy_but_access_denied_is_filesystem_failure(self) -> None:
        from breakkeeper.maintenance import _classify_win32_lock_open_error

        _directory, paths = self.paths(profile_name="win32-lock-error-classification")
        lock_path = paths.data_dir / "app.lock"
        with self.assertRaises(ProbeLockBusy):
            _classify_win32_lock_open_error(lock_path, 32)
        with self.assertRaises(ProbeLockBusy):
            _classify_win32_lock_open_error(lock_path, 33)
        with self.assertRaises(ProbeFilesystemFailure):
            _classify_win32_lock_open_error(lock_path, 5)

    def test_probe_maps_win32_access_denied_from_createfile_to_filesystem_status(self) -> None:
        from breakkeeper import maintenance

        _directory, paths = self.paths(profile_name="win32-access-denied-probe")
        paths.data_dir.mkdir(parents=True)
        (paths.data_dir / "app.lock").touch()
        create_file = mock.Mock(return_value=ctypes.c_void_p(-1).value)
        fake_kernel32 = SimpleNamespace(CreateFileW=create_file)
        open_probe = maintenance._open_lock_probe_stream

        def denied_at_probe(path):
            # Keep real path/profile validation intact. Replace CreateFile only
            # at the precise lock-open boundary whose error is being tested.
            with mock.patch("breakkeeper.maintenance.ctypes.WinDLL", return_value=fake_kernel32), \
                    mock.patch("breakkeeper.maintenance.ctypes.get_last_error", return_value=5):
                return open_probe(path)

        with mock.patch.object(maintenance, "_open_lock_probe_stream", side_effect=denied_at_probe):
            self.assertEqual(
                run_cli(["probe"], install_dir=paths.install_dir,
                        local_appdata=paths.data_dir.parent.parent),
                14,
            )
        create_file.assert_called_once()

    def test_apply_resets_selected_files_and_keeps_exact_recovery_copies(self) -> None:
        _directory, paths = self.paths(profile_name="apply")
        paths.data_dir.mkdir(parents=True)
        old_config = b"onboarding: {completed: true}\nwork_time_minutes: 42\n"
        old_stats = b'{"total_breaks_completed":9}'
        old_quotes = b'{"nudge_next_index":4}'
        (paths.data_dir / "config.yaml").write_bytes(old_config)
        (paths.data_dir / "stats.json").write_bytes(old_stats)
        (paths.data_dir / "quote_state.json").write_bytes(old_quotes)
        autorun = FakeAutorun()
        revoked: list[Path] = []

        result = apply_maintenance(
            paths,
            operation_id="a" * 32,
            reset="both",
            autostart="on",
            autorun_manager=autorun,
            telemetry_revoke=lambda state_path: revoked.append(state_path) or True,
        )

        self.assertEqual(result, 0)
        self.assertEqual(autorun.enable_calls, 1)
        self.assertEqual(revoked, [paths.data_dir / "telemetry.json"])
        stats = json.loads((paths.data_dir / "stats.json").read_text(encoding="utf-8"))
        self.assertEqual(stats["total_breaks_completed"], 0)
        self.assertEqual(stats["total_breaks_started"], 0)
        self.assertEqual(stats["days_used"], 0)
        self.assertNotEqual((paths.data_dir / "config.yaml").read_bytes(), old_config)
        self.assertEqual((paths.data_dir / "maintenance-recovery" / ("a" * 32) / "config.yaml.bak").read_bytes(), old_config)
        self.assertEqual((paths.data_dir / "maintenance-recovery" / ("a" * 32) / "stats.json.bak").read_bytes(), old_stats)
        receipt = json.loads((paths.data_dir / "maintenance.receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["operation_id"], "a" * 32)
        self.assertEqual(receipt["reset"], "both")
        self.assertEqual(receipt["status"], "success")

    def test_reset_failure_restores_all_files_from_verified_copies(self) -> None:
        _directory, paths = self.paths(profile_name="rollback")
        paths.data_dir.mkdir(parents=True)
        originals = {
            "config.yaml": b"config before\n",
            "stats.json": b"stats before\n",
            "quote_state.json": b"quotes before\n",
        }
        for name, content in originals.items():
            (paths.data_dir / name).write_bytes(content)
        from breakkeeper import maintenance

        real_atomic_write = maintenance._atomic_write
        failed = False

        def fail_stats_reset(path: Path, raw: bytes, *, nonce: str) -> None:
            nonlocal failed
            if path.name == "stats.json" and nonce.startswith("reset-") and not failed:
                failed = True
                raise MaintenanceError("controlled disk failure")
            return real_atomic_write(path, raw, nonce=nonce)

        with mock.patch("breakkeeper.maintenance._atomic_write", side_effect=fail_stats_reset):
            with self.assertRaisesRegex(MaintenanceError, "controlled disk failure"):
                apply_maintenance(
                    paths,
                    operation_id="b" * 32,
                    reset="both",
                    autostart="keep",
                    autorun_manager=FakeAutorun(),
                    telemetry_revoke=lambda _path: True,
                )
        for name, content in originals.items():
            self.assertEqual((paths.data_dir / name).read_bytes(), content)
        journal = json.loads((paths.data_dir / "maintenance.transaction.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["phase"], "rolled_back")

    def test_autostart_retry_after_completed_reset_does_not_repeat_reset(self) -> None:
        _directory, paths = self.paths(profile_name="retry")
        paths.data_dir.mkdir(parents=True)
        (paths.data_dir / "config.yaml").write_text("work_time_minutes: 48\n", encoding="utf-8")
        revoked: list[Path] = []
        failed_autorun = FakeAutorun(succeed=False)
        args = dict(
            paths=paths,
            operation_id="c" * 32,
            reset="config",
            autostart="on",
            telemetry_revoke=lambda path: revoked.append(path) or True,
        )
        self.assertEqual(apply_maintenance(**args, autorun_manager=failed_autorun), 15)
        self.assertEqual(len(revoked), 1)
        successful_autorun = FakeAutorun()
        self.assertEqual(apply_maintenance(**args, autorun_manager=successful_autorun), 0)
        self.assertEqual(len(revoked), 1)
        self.assertEqual(successful_autorun.enable_calls, 1)

    def test_same_operation_id_cannot_be_reused_with_different_parameters(self) -> None:
        _directory, paths = self.paths(profile_name="id-reuse")
        paths.data_dir.mkdir(parents=True)
        apply_maintenance(
            paths,
            operation_id="d" * 32,
            reset="none",
            autostart="keep",
            autorun_manager=FakeAutorun(),
        )
        with self.assertRaisesRegex(MaintenanceError, "innymi parametrami"):
            apply_maintenance(
                paths,
                operation_id="d" * 32,
                reset="history",
                autostart="keep",
                autorun_manager=FakeAutorun(),
            )

    def test_explicit_telemetry_choice_uses_consent_tombstone_without_polling(self) -> None:
        _directory, paths = self.paths(profile_name="telemetry-choice")
        paths.data_dir.mkdir(parents=True)
        self.assertEqual(
            apply_maintenance(
                paths,
                operation_id="e" * 32,
                reset="none",
                autostart="keep",
                telemetry="on",
                autorun_manager=FakeAutorun(),
            ),
            0,
        )
        state_path = paths.data_dir / "telemetry.json"
        client = TelemetryClient(state_path, transport=lambda *_args: self.fail("Setup sent telemetry"))
        self.assertTrue(client.enabled)
        self.assertTrue((paths.data_dir / "telemetry.json.consent").is_file())
        config = (paths.data_dir / "config.yaml").read_text(encoding="utf-8")
        self.assertIn("installer_choices_applied: true", config)
        saved_config = yaml.safe_load(config)
        self.assertNotIn("enabled", saved_config.get("telemetry", {}))

    def test_config_reset_revokes_before_same_setup_can_grant_explicit_consent(self) -> None:
        _directory, paths = self.paths(profile_name="telemetry-reset")
        paths.data_dir.mkdir(parents=True)
        config_path = paths.data_dir / "config.yaml"
        config_path.write_text("onboarding:\n  completed: true\n", encoding="utf-8")
        client = TelemetryClient(paths.data_dir / "telemetry.json")
        self.assertTrue(client.set_enabled(True, explicit=True))
        old_token = (paths.data_dir / "telemetry.json.consent").read_text(encoding="ascii")

        self.assertEqual(
            apply_maintenance(
                paths,
                operation_id="1" * 32,
                reset="config",
                autostart="keep",
                telemetry="on",
                autorun_manager=FakeAutorun(),
            ),
            0,
        )
        new_client = TelemetryClient(paths.data_dir / "telemetry.json")
        new_token = (paths.data_dir / "telemetry.json.consent").read_text(encoding="ascii")
        self.assertTrue(new_client.enabled)
        self.assertNotEqual(new_token, old_token)

    def test_cli_requires_strict_telemetry_enum(self) -> None:
        self.assertEqual(
            run_cli([
                "apply", "--reset", "none", "--autostart", "keep",
                "--telemetry", "maybe", "--operation-id", "f" * 32,
            ]),
            64,
        )

    def test_autorun_read_error_is_not_reported_as_off(self) -> None:
        manager = AutorunManager(local_appdata=TEST_TEMP_ROOT)
        with mock.patch.object(manager, "is_supported", return_value=True), mock.patch.object(
            manager, "_read_entries", return_value=None
        ):
            snapshot = manager.inspect()
        self.assertEqual(snapshot.state, AutorunState.ERROR)
        self.assertIsNone(snapshot.enabled)

    def test_disable_preserves_unknown_entries_under_both_names(self) -> None:
        registry = MemoryRegistry({
            "Przerywnik": '"C:\\Other\\app.exe" --autostart',
            "WymuszaczPrzerw": '"C:\\Unknown\\old.exe" --autostart',
        })
        manager = AutorunManager(local_appdata=TEST_TEMP_ROOT, registry=registry)
        with mock.patch.object(manager, "is_supported", return_value=True):
            result = manager.disable()
        self.assertFalse(result.success)
        self.assertEqual(len(registry.deleted), 0)
        self.assertEqual(set(registry.values), {"Przerywnik", "WymuszaczPrzerw"})

    def test_enable_does_not_ignore_unknown_legacy_key_when_current_key_is_owned(self) -> None:
        local = TEST_TEMP_ROOT / "autorun-enable-owner"
        executable = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
        registry = MemoryRegistry({
            "Przerywnik": f'"{executable}" --autostart',
            "WymuszaczPrzerw": '"C:\\Other\\app.exe" --autostart',
        })
        manager = AutorunManager(local_appdata=local, registry=registry)
        with mock.patch.object(manager, "is_supported", return_value=True):
            result = manager.enable(executable)
        self.assertFalse(result.success)
        self.assertEqual(registry.values["WymuszaczPrzerw"], '"C:\\Other\\app.exe" --autostart')

    def test_disable_removes_only_verified_current_and_previous_commands(self) -> None:
        local = TEST_TEMP_ROOT / "autorun-owner"
        current_exe = local / "Programs" / "Przerywnik" / "Przerywnik.exe"
        previous_exe = local / "Programs" / "WymuszaczPrzerw" / "WymuszaczPrzerw.exe"
        registry = MemoryRegistry({
            "Przerywnik": f'"{current_exe}" --autostart',
            "WymuszaczPrzerw": f'"{previous_exe}" --autostart',
        })
        manager = AutorunManager(local_appdata=local, registry=registry)
        with mock.patch.object(manager, "is_supported", return_value=True):
            result = manager.disable()
        self.assertTrue(result.success)
        self.assertEqual(registry.deleted, ["Przerywnik", "WymuszaczPrzerw"])
        self.assertEqual(registry.values, {})


if __name__ == "__main__":
    unittest.main()
