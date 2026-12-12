from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper import APP_VERSION
from breakkeeper.config import ConfigManager
from breakkeeper.stats_store import StatsStore
from breakkeeper.telemetry import TelemetryClient
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.update_bootstrap import authorize_setup, private_entry
from breakkeeper.update_security import UpdateSecurityError
from breakkeeper.update_transaction import record_bytes, write_record
from scripts.build_release import APP_ROOT


NONCE = "a" * 32
JOB_NONCE = "b" * 32
HELPER_DIGEST = "c" * 64


def profile_snapshot(root: Path) -> dict[str, tuple[str, int]]:
    result: dict[str, tuple[str, int]] = {}
    for path in root.rglob("*"):
        if path.is_file():
            result[path.relative_to(root).as_posix()] = (
                hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns
            )
    return result


class UpdateBootstrapTests(unittest.TestCase):
    def test_read_only_log_scope_cannot_create_profile_logs_and_restores_normal_logging(self) -> None:
        from breakkeeper.logging_utils import log_error, read_only_profile_logging
        with mock.patch("breakkeeper.logging_utils._write_error_record") as write:
            with self.assertRaises(ValueError):
                with read_only_profile_logging():
                    log_error("pre-health read failed", PermissionError("denied"))
                    with read_only_profile_logging():
                        log_error("nested", ValueError("invalid"))
                    raise ValueError("startup failed")
            write.assert_not_called()
            log_error("after commit", "normal diagnostics")
            write.assert_called_once_with("after commit", "normal diagnostics")

    def tempdir(self) -> tempfile.TemporaryDirectory[str]:
        return tempfile.TemporaryDirectory(dir=APP_ROOT / ".runtime" / "tests")

    def make_authorization_case(self, root: Path) -> tuple[Path, Path, Path, SimpleNamespace, dict]:
        target = root / "install"
        target.mkdir()
        helper_path = target / "Przerywnik.exe"
        helper_path.write_bytes(b"helper fixture")
        local_appdata = root / "localappdata"
        data_dir = local_appdata / "eplecy" / "Przerywnik"
        transaction_root = data_dir / "updates" / NONCE
        transaction_root.mkdir(parents=True)
        candidate = transaction_root / "candidate.exe"
        candidate.write_bytes(b"setup fixture")
        descriptor = {
            "schema": 1,
            "version": APP_VERSION,
            "release_pack_id": f"przerywnik-stable-windows-x64-{APP_VERSION}".lower(),
            "download_url": f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-{APP_VERSION}.exe",
            "sha256": "d" * 64,
            "size_bytes": 123,
            "platform": "windows-x64",
            "channel": "beta" if "-" in APP_VERSION else "stable",
            "inventory_schema": 1,
        }
        helper_identity = {"pid": 42, "created_filetime": 1234, "image_absolute": str(helper_path)}
        state = {
            "phase": "installing",
            "setup": {"pid": 43, "created_filetime": 2345, "image_absolute": str(candidate)},
            "helper": helper_identity,
            "setup_job_nonce": JOB_NONCE,
        }
        transaction = SimpleNamespace(
            root=transaction_root,
            target=target,
            request={"helper_sha256": HELPER_DIGEST, "helper_size_bytes": 123},
            current=descriptor,
            next=descriptor,
            publishers=("Verified test publisher",),
            read_state=mock.Mock(return_value=state),
        )
        return target, candidate, helper_path, transaction, state

    def make_journal_authorization_case(self, root: Path) -> tuple[Path, Path, Path, Path, dict, dict]:
        target = root / "portable-install"
        target.mkdir()
        data_dir = target / "data"
        data_dir.mkdir()
        helper_path = target / "Przerywnik.exe"
        helper_path.write_bytes(b"verified helper fixture")
        transaction_root = data_dir / "updates" / NONCE
        transaction_root.mkdir(parents=True)
        candidate = transaction_root / "candidate.exe"
        candidate.write_bytes(b"signed setup fixture")
        channel = "beta" if "-" in APP_VERSION else "stable"
        descriptor = {
            "schema": 1,
            "version": APP_VERSION,
            "release_pack_id": f"przerywnik-{channel}-windows-x64-{APP_VERSION}".lower(),
            "download_url": f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-{APP_VERSION}.exe",
            "sha256": "d" * 64,
            "size_bytes": 123,
            "platform": "windows-x64",
            "channel": channel,
            "inventory_schema": 1,
        }
        request = {
            "schema": 1,
            "nonce": NONCE,
            "target": str(target),
            "profile": str(data_dir),
            "mode": "portable",
            "current": descriptor,
            "next": descriptor,
            "resume": {
                "state": "stopped",
                "remaining_seconds": 0.0,
                "flow_accumulated_seconds": 0,
                "eye_care_elapsed_seconds": 0.0,
            },
            "helper_sha256": HELPER_DIGEST,
            "helper_size_bytes": 123,
            "parent": {"pid": 51, "created_filetime": 5678, "image_absolute": str(Path(sys.executable).resolve())},
            "parent_bootloader": None,
            "created_at": 1, "expires_at": 901,
        }
        # This CLI belongs to the candidate; the copied helper is version N.
        previous = "0.9.0-beta.1" if channel == "beta" else "0.9.0"
        request["current"] = dict(descriptor, version=previous, channel=channel,
            release_pack_id=f"przerywnik-{channel}-windows-x64-{previous}",
            download_url=f"https://eplecy.pl/wp-content/uploads/przerywnik-releases/Przerywnik-Setup-{previous}.exe")
        write_record(transaction_root / "request.json", request, exclusive=True)
        write_record(data_dir / "updates" / "pending.json", {"schema": 1, "nonce": NONCE}, exclusive=True)
        state = {
            "schema": 1,
            "nonce": NONCE,
            "phase": "installing",
            "request_sha256": hashlib.sha256(record_bytes(request)).hexdigest(),
            "setup": {"pid": 52, "created_filetime": 6789, "image_absolute": str(candidate)},
            "helper": {"pid": 51, "created_filetime": 5678, "image_absolute": str(helper_path)},
            "setup_job_nonce": JOB_NONCE,
            "gui_job_nonce": "f" * 32,
        }
        write_record(transaction_root / "state.json", state)
        return target, candidate, helper_path, transaction_root, request, state

    def test_private_entry_requires_frozen_closed_argv_and_exact_shapes(self) -> None:
        with mock.patch.object(sys, "frozen", False, create=True):
            self.assertEqual(private_entry(["--update-start", NONCE]), 64)
            self.assertEqual(private_entry(["--cache-setup", "C:/setup.exe"]), 64)
            self.assertEqual(private_entry(["--update-start", NONCE, "extra"]), 64)
            self.assertEqual(private_entry(["--update-setup-authorize", NONCE, "target", "source", "extra"]), 64)
            self.assertEqual(private_entry(["--ordinary-argument"]), None)

        with (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch("breakkeeper.update_bootstrap.run_updated_gui", return_value=7) as run_gui,
            mock.patch("breakkeeper.update_bootstrap.authorize_setup", return_value=0) as authorize,
            mock.patch("breakkeeper.update_bootstrap.cache_installed_setup", return_value=0) as cache_setup,
        ):
            self.assertEqual(private_entry(["--update-start", NONCE]), 7)
            run_gui.assert_called_once_with(NONCE)
            self.assertEqual(private_entry(["--update-setup-authorize", NONCE, "target", "source"]), 0)
            authorize.assert_called_once_with(NONCE, Path("target"), Path("source"))
            self.assertEqual(private_entry(["--cache-setup", "C:/setup.exe"]), 0)
            cache_setup.assert_called_once_with(Path("C:/setup.exe"))
            self.assertEqual(private_entry(["--update-helper", "not-a-nonce"]), 64)

    def test_no_argument_recovery_entry_is_only_for_frozen_helper_with_valid_nonce(self) -> None:
        with self.tempdir() as tmp:
            helper_exe = Path(tmp) / NONCE / "helper" / "Przerywnik.exe"
            with (
                mock.patch.object(sys, "frozen", True, create=True),
                mock.patch.object(sys, "executable", str(helper_exe)),
                mock.patch("breakkeeper.update_transaction.helper_entry", return_value=9) as helper_entry,
            ):
                self.assertEqual(private_entry([]), 9)
                helper_entry.assert_called_once_with(NONCE, recover=True)
            with (
                mock.patch.object(sys, "frozen", False, create=True),
                mock.patch.object(sys, "executable", str(helper_exe)),
            ):
                self.assertIsNone(private_entry([]))

    def test_authorize_setup_requires_matching_target_phase_version_source_and_job(self) -> None:
        with self.tempdir() as tmp:
            root = Path(tmp)
            target, candidate, helper_path, transaction, state = self.make_authorization_case(root)
            setup_check = mock.Mock()
            helper_verify = SimpleNamespace(sha256=HELPER_DIGEST, size_bytes=123)
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root / "localappdata")} ),
                mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=transaction) as transaction_factory,
                mock.patch("breakkeeper.update_bootstrap.inspect_identity", return_value="running"),
                mock.patch("breakkeeper.update_bootstrap.is_current_process_in_job", return_value=True) as job_check,
                mock.patch("breakkeeper.update_bootstrap.check_setup", setup_check),
                mock.patch("breakkeeper.update_bootstrap.verify_installer", return_value=helper_verify) as verify_helper,
            ):
                self.assertEqual(authorize_setup(NONCE, target, candidate), 0)

            transaction_factory.assert_called_once_with((root / "localappdata" / "eplecy" / "Przerywnik" / "updates" / NONCE), allow_missing_executable=True)
            job_check.assert_called_once_with(JOB_NONCE)
            setup_check.assert_called_once_with(candidate, transaction.next, transaction.publishers)
            verify_helper.assert_called_once_with(
                helper_path, transaction.publishers, expected_version=APP_VERSION,
                expected_product_name="Przerywnik",
            )

            denied_cases = (
                ("phase", "waiting_app"),
                ("helper", {"pid": 42, "created_filetime": 1234, "image_absolute": str(helper_path)}),
                ("setup_job_nonce", "e" * 32),
            )
            for key, value in denied_cases:
                with self.subTest(key=key), self.tempdir() as case_tmp:
                    case_root = Path(case_tmp)
                    case_target, case_source, case_helper, tx, case_state = self.make_authorization_case(case_root)
                    case_state[key] = value
                    patches = (
                        mock.patch.dict(os.environ, {"LOCALAPPDATA": str(case_root / "localappdata")}),
                        mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=tx),
                        mock.patch("breakkeeper.update_bootstrap.inspect_identity", return_value="exited" if key == "helper" else "running"),
                        mock.patch("breakkeeper.update_bootstrap.is_current_process_in_job", return_value=False if key == "setup_job_nonce" else True),
                        mock.patch("breakkeeper.update_bootstrap.check_setup"),
                        mock.patch("breakkeeper.update_bootstrap.verify_installer", return_value=helper_verify),
                    )
                    with patches[0], patches[1], patches[2], patches[3], patches[4] as check_setup, patches[5]:
                        self.assertEqual(authorize_setup(NONCE, case_target, case_source), 10)
                        check_setup.assert_not_called()

            with self.tempdir() as case_tmp:
                case_root = Path(case_tmp)
                case_target, case_source, _, tx, _ = self.make_authorization_case(case_root)
                tx.target = case_root / "different-install"
                with (
                    mock.patch.dict(os.environ, {"LOCALAPPDATA": str(case_root / "localappdata")} ),
                    mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=tx),
                ):
                    self.assertEqual(authorize_setup(NONCE, case_target, case_source), 10)

            with self.tempdir() as case_tmp:
                case_root = Path(case_tmp)
                case_target, case_source, _, tx, _ = self.make_authorization_case(case_root)
                wrong_source = case_root / "unrelated.exe"
                wrong_source.write_bytes(b"other setup")
                with (
                    mock.patch.dict(os.environ, {"LOCALAPPDATA": str(case_root / "localappdata")} ),
                    mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=tx),
                ):
                    self.assertEqual(authorize_setup(NONCE, case_target, wrong_source), 10)

            with self.tempdir() as case_tmp:
                case_root = Path(case_tmp)
                case_target, case_source, _, tx, _ = self.make_authorization_case(case_root)
                mismatched_version = "0.0.0" if APP_VERSION != "0.0.0" else "9.9.9"
                tx.next = {**tx.next, "version": mismatched_version}
                with (
                    mock.patch.dict(os.environ, {"LOCALAPPDATA": str(case_root / "localappdata")} ),
                    mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=tx),
                    mock.patch("breakkeeper.update_bootstrap.APP_VERSION", APP_VERSION),
                ):
                    self.assertEqual(authorize_setup(NONCE, case_target, case_source), 10)

    def test_authorize_setup_rejects_failed_signature_gate_and_replay_outside_job(self) -> None:
        with self.tempdir() as tmp:
            root = Path(tmp)
            target, candidate, _, transaction, _ = self.make_authorization_case(root)
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root / "localappdata")} ),
                mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=transaction),
                mock.patch("breakkeeper.update_bootstrap.inspect_identity", return_value="running"),
                mock.patch("breakkeeper.update_bootstrap.is_current_process_in_job", return_value=False),
                mock.patch("breakkeeper.update_bootstrap.check_setup") as check_setup,
            ):
                self.assertEqual(authorize_setup(NONCE, target, candidate), 10)
                check_setup.assert_not_called()

            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root / "localappdata")} ),
                mock.patch.object(sys, "frozen", True, create=True),
                mock.patch("breakkeeper.update_bootstrap.UpdateTransaction", return_value=transaction),
                mock.patch("breakkeeper.update_bootstrap.inspect_identity", return_value="running"),
                mock.patch("breakkeeper.update_bootstrap.is_current_process_in_job", return_value=True),
                mock.patch("breakkeeper.update_bootstrap.check_setup", side_effect=UpdateSecurityError("bad signer")),
                mock.patch("breakkeeper.update_bootstrap.verify_installer", return_value=SimpleNamespace(sha256=HELPER_DIGEST, size_bytes=123)),
            ):
                self.assertEqual(private_entry(["--update-setup-authorize", NONCE, str(target), str(candidate)]), 10)

    def test_authorize_setup_reads_nonce_bound_journal_and_rejects_replayed_request(self) -> None:
        with self.tempdir() as tmp:
            root = Path(tmp)
            target, candidate, helper_path, transaction_root, request, _state = self.make_journal_authorization_case(root)
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root / "localappdata")} ),
                mock.patch("breakkeeper.update_transaction.load_publishers", return_value=("Verified test publisher",)),
                mock.patch("breakkeeper.update_bootstrap.inspect_identity", return_value="running"),
                mock.patch("breakkeeper.update_bootstrap.is_current_process_in_job", return_value=True) as job_check,
                mock.patch("breakkeeper.update_bootstrap.check_setup") as setup_check,
                mock.patch("breakkeeper.update_bootstrap.verify_installer", return_value=SimpleNamespace(sha256=HELPER_DIGEST, size_bytes=123)) as helper_check,
            ):
                self.assertEqual(authorize_setup(NONCE, target, candidate), 2)
            job_check.assert_called_once_with(JOB_NONCE)
            setup_check.assert_called_once_with(candidate, request["next"], ("Verified test publisher",))
            helper_check.assert_called_once_with(
                helper_path, ("Verified test publisher",), expected_version=request["current"]["version"],
                expected_product_name="Przerywnik",
            )

            replay_request = dict(request, nonce="e" * 32)
            write_record(transaction_root / "request.json", replay_request)
            with (
                mock.patch.dict(os.environ, {"LOCALAPPDATA": str(root / "localappdata")} ),
                mock.patch("breakkeeper.update_transaction.load_publishers", return_value=("Verified test publisher",)),
                mock.patch.object(sys, "frozen", True, create=True),
            ):
                self.assertEqual(
                    private_entry(["--update-setup-authorize", NONCE, str(target), str(candidate)]), 10
                )

    def test_read_only_config_and_stats_never_save_or_recover_corrupt_files(self) -> None:
        with self.tempdir() as tmp:
            root = Path(tmp)
            config_path = root / "config.yaml"
            config_path.write_text("onboarding:\n  completed: true\nappearance:\n  app_theme: dark\n", encoding="utf-8")
            stats_path = root / "stats.json"
            stats_path.write_text("{}", encoding="utf-8")
            before = profile_snapshot(root)

            config = ConfigManager(config_path, read_only=True)
            self.assertTrue(config.load()["onboarding"]["completed"])
            with self.assertRaises(RuntimeError):
                config.save({})
            stats = StatsStore(stats_path, read_only=True)
            with self.assertRaises(RuntimeError):
                stats.save()
            self.assertEqual(profile_snapshot(root), before)

        with self.tempdir() as tmp:
            root = Path(tmp)
            corrupt_config = root / "config.yaml"
            corrupt_config.write_bytes(b"onboarding: [unterminated")
            corrupt_stats = root / "stats.json"
            corrupt_stats.write_bytes(b"{\"total_breaks_started\":")
            before = profile_snapshot(root)
            with self.assertRaises(ValueError):
                ConfigManager(corrupt_config, read_only=True).load()
            with self.assertRaises(ValueError):
                StatsStore(corrupt_stats, read_only=True)
            self.assertEqual(profile_snapshot(root), before)
            self.assertEqual({path.name for path in root.iterdir()}, {"config.yaml", "stats.json"})

    def test_activate_after_update_restores_stop_and_float_pause_with_one_tick(self) -> None:
        from breakkeeper.ui import BreakEnforcerApp

        for resume, recovered, expected_state in (
            ({"state": "stopped", "remaining_seconds": 0.0, "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0.0}, False, TimerState.STOPPED),
            ({"state": "afk_paused", "remaining_seconds": 17.25, "flow_accumulated_seconds": 27, "eye_care_elapsed_seconds": 1199.75}, True, TimerState.AFK_PAUSED),
        ):
            with self.subTest(state=resume["state"]):
                app = BreakEnforcerApp.__new__(BreakEnforcerApp)
                app.config_manager = SimpleNamespace(read_only=True)
                app.stats = SimpleNamespace(read_only=True, mark_app_opened=mock.Mock())
                app.telemetry = SimpleNamespace(read_only=True)
                app.timer_engine = TimerEngine(clock=lambda: 100.0)
                from breakkeeper.config import validate_config
                app.config = validate_config({"onboarding": {"completed": True}})
                app.root = SimpleNamespace(after=mock.Mock())
                app.status_lbl = SimpleNamespace(configure=mock.Mock())
                app._telemetry_event = mock.Mock()
                app._setup_tray = mock.Mock()
                app.start_background_services_if_allowed = mock.Mock()
                app._schedule_tick = mock.Mock()
                app._schedule_view_warmup = mock.Mock()
                app._refresh_autorun_status = mock.Mock()
                app._sync_status_buttons = mock.Mock()
                app._update_time_displays = mock.Mock()

                app.activate_after_update(resume, recovered=recovered)
                app.activate_after_update(
                    {"state": "stopped", "remaining_seconds": 0.0,
                     "flow_accumulated_seconds": 0, "eye_care_elapsed_seconds": 0.0},
                    recovered=not recovered,
                )

                self.assertFalse(app.config_manager.read_only)
                self.assertFalse(app.stats.read_only)
                self.assertFalse(app.telemetry.read_only)
                app.stats.mark_app_opened.assert_called_once_with()
                self.assertEqual(app.timer_engine.state, expected_state)
                self.assertEqual(app.timer_engine.snapshot().remaining_seconds, resume["remaining_seconds"])
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, resume["flow_accumulated_seconds"])
                self.assertEqual(app.timer_engine.eye_care_elapsed_seconds, resume["eye_care_elapsed_seconds"])
                app._schedule_tick.assert_called_once_with()
                app._schedule_view_warmup.assert_called_once_with()
                app._setup_tray.assert_called_once_with()
                app.start_background_services_if_allowed.assert_called_once_with()
                app._refresh_autorun_status.assert_called_once_with()
                app._sync_status_buttons.assert_called_once_with()
                app._update_time_displays.assert_called_once_with()
                events = [call.args[0] for call in app._telemetry_event.call_args_list]
                self.assertEqual(events.count("update_recovery" if recovered else "update_healthy"), 1)
                self.assertEqual(events.count("gui_opened"), 1)
                app.root.after.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "real Tk smoke requires the Windows desktop runtime")
    def test_real_tk_read_only_boot_preserves_isolated_profile_bytes_and_mtimes(self) -> None:
        with self.tempdir() as tmp:
            root = Path(tmp)
            local_appdata = root / "localappdata"
            roaming = root / "roaming"
            local_appdata.mkdir()
            roaming.mkdir()
            profile = local_appdata / "eplecy" / "Przerywnik"
            profile.mkdir(parents=True)
            (profile / "config.yaml").write_text(
                "onboarding:\n  completed: true\nappearance:\n  app_theme: dark\n", encoding="utf-8"
            )
            (profile / "stats.json").write_text("{}", encoding="utf-8")
            (profile / "brand_profile.yaml").write_text("app_name: Read-only smoke\n", encoding="utf-8")
            (profile / "quote_state.json").write_text(
                json.dumps({"tone_state": {"balanced": {"next_index": 0, "last_key": ""}}, "nudge_next_index": 0}),
                encoding="utf-8",
            )
            legacy_telemetry = TelemetryClient._empty()
            legacy_telemetry.update(profile="p" * 21, credential="c" * 41,
                                    bootstrap="b" * 64, delete_pending=True, retry_at=253402214400)
            del legacy_telemetry["delete_retry"]
            (profile / "telemetry.json").write_text(json.dumps(legacy_telemetry), encoding="utf-8")
            (profile / "telemetry.json.consent").write_text("a" * 32, encoding="ascii")
            before = profile_snapshot(profile)
            script = r'''
import hashlib, json, socket, sys
from pathlib import Path
def blocked(*args, **kwargs):
    raise AssertionError("network access attempted during read-only bootstrap")
socket.create_connection = blocked
import winreg
for name in ("SetValue", "SetValueEx", "CreateKey", "CreateKeyEx", "DeleteValue", "DeleteKey", "DeleteKeyEx"):
    if hasattr(winreg, name):
        setattr(winreg, name, blocked)
from breakkeeper.ui import BreakEnforcerApp
app = BreakEnforcerApp(enable_tray=False, enable_background_services=False,
                       enable_runtime_callbacks=False, read_only_profile=True)
app.root.withdraw()
app.root.update_idletasks()
app.root.update()
assert app.config_manager.read_only and app.stats.read_only
assert app.telemetry.read_only
assert not app._background_threads_started
assert app.telemetry._worker is None
app.root.destroy()
root = Path(sys.argv[1])
files = {}
for path in root.rglob("*"):
    if path.is_file():
        files[path.relative_to(root).as_posix()] = [hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns]
print(json.dumps(files, sort_keys=True))
'''
            env = os.environ.copy()
            env.update({"LOCALAPPDATA": str(local_appdata), "APPDATA": str(roaming), "TEMP": str(root), "TMP": str(root)})
            result = subprocess.run(
                [sys.executable, "-B", "-c", script, str(profile)],
                cwd=str(APP_ROOT), env=env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            after = json.loads(result.stdout.strip().splitlines()[-1])
            expected = {name: [digest, mtime] for name, (digest, mtime) in before.items()}
            differences = {
                name: {"before": expected.get(name), "after": after.get(name)}
                for name in expected.keys() | after.keys()
                if expected.get(name) != after.get(name)
            }
            detail = ""
            log_path = profile / "przerywnik.log"
            if log_path.exists():
                detail = f"\nCreated log:\n{log_path.read_text(encoding='utf-8', errors='replace')}"
            self.assertEqual(after, expected, f"Read-only boot changed profile: {differences}{detail}")


if __name__ == "__main__":
    unittest.main()
