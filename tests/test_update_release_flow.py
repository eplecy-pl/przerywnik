"""GUI handoff contract: actual Ed25519 proofs, private synthetic application."""
from contextlib import ExitStack
from dataclasses import replace
import json
import os
import queue
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import customtkinter as ctk

import breakkeeper
from breakkeeper import app_paths, release_state, update_dialog, windows_trust
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.update_checker import UpdateCheckResult
from test_release_state import Response
from test_release_trust import EphemeralReleaseCase, descriptor, installed, release_value


def immediate_thread(*, target, daemon):
    """Run the real worker synchronously; do not create an unowned thread."""
    return SimpleNamespace(start=target)


class UpdateReleaseFlowTests(EphemeralReleaseCase):
    def worker_dialog(self, info):
        dialog = object.__new__(update_dialog.UpdateDialog)
        engine = TimerEngine(clock=lambda: 100.0)
        engine.start_work(1337)
        dialog.app = SimpleNamespace(
            brand=SimpleNamespace(app_version="1.2.3"), root=mock.Mock(),
            update_checker=SimpleNamespace(current_channel="stable"),
            timer_engine=engine, _closing=False, _updating=False, is_running=True,
            is_break=False, _telemetry_event=mock.Mock(), quit_app=mock.Mock(),
            stats=SimpleNamespace(save=mock.Mock(return_value=True)),
            _resolve_settings_before_exit=mock.Mock(return_value=True),
            _sync_status_buttons=mock.Mock(), _update_time_displays=mock.Mock(),
        )
        dialog.info, dialog.cancel, dialog.messages = info, threading.Event(), queue.Queue()
        dialog.busy = dialog.handoff = False
        dialog.files = dialog.release_proofs = dialog.request_root = dialog.previous_timer = None
        dialog.release_signed, dialog.publishers = True, ()
        dialog.window, dialog.action, dialog.cancel_button = mock.Mock(), mock.Mock(), mock.Mock()
        dialog.status, dialog.progress = mock.Mock(), mock.Mock()
        return dialog

    @unittest.skipUnless(os.name == "nt", "Native Windows application controls")
    def test_frozen_ed_keys_enable_download_without_windows_publishers_but_manual_paths_remain(self):
        root = ctk.CTk()
        root.withdraw()
        self.addCleanup(root.destroy)
        info = update_dialog.info_from_descriptor(descriptor(release_value("1.3.0")))
        app = SimpleNamespace(root=root, _closing=False, _open_link_safe=mock.Mock())
        for frozen, keys, enabled in ((True, self.resources, True),
                                      (True, self.root / "missing", False),
                                      (False, self.resources, False)):
            with self.subTest(frozen=frozen, keys_present=keys == self.resources), \
                 mock.patch.object(sys, "frozen", frozen, create=True), \
                 mock.patch.object(app_paths, "RESOURCE_DIR", keys), \
                 mock.patch.object(update_dialog, "load_publishers", return_value=()):
                dialog = update_dialog.UpdateDialog(app, info)
                try:
                    dialog.window.withdraw()
                    self.assertEqual(dialog.action.cget("state"), "normal" if enabled else "disabled")
                    actions = dialog.action.master.winfo_children()
                    manual = [item for item in actions if isinstance(item, ctk.CTkButton)
                              and item.cget("text") == "Otwórz pobieranie na eplecy.pl"]
                    self.assertEqual(len(manual), int(not enabled))
                    if manual:
                        manual[0].invoke()
                        app._open_link_safe.assert_called_with(info.download_url)
                finally:
                    for job in dialog.window.tk.splitlist(dialog.window.tk.call("after", "info")):
                        # Tcl cancels scheduling; each owning widget destroys its
                        # own registered command (Tk.after_cancel on another
                        # widget would delete that command twice during cleanup).
                        dialog.window.tk.call("after", "cancel", job)
                    dialog.window.destroy()

    @unittest.skipUnless(os.name == "nt", "Actual protected Windows runtime/Setup handles")
    def test_worker_verifies_current_recovery_and_offer_then_passes_both_raw_proofs(self):
        profile, target = self.root / "profile", self.root / "installed"
        image = installed(target)
        current = release_value(runtime=image.read_bytes(), inventory=(target / "inventory.json").read_bytes())
        next_value = release_value("1.3.0", setup=b"MZ next unsigned Setup")
        current_raw, next_raw = self.signed(current), self.signed(next_value)
        release_state.store_verified_proof(profile, current_raw)
        recovery = profile / "updates/recovery/1.2.3/Setup.exe"
        recovery.parent.mkdir(parents=True)
        recovery.write_bytes(b"MZ synthetic Setup")
        candidate = self.root / "next.exe"
        candidate.write_bytes(b"MZ next unsigned Setup")
        dialog = self.worker_dialog(update_dialog.info_from_descriptor(descriptor(next_value)))
        downloader = mock.Mock()
        downloader.download.return_value = candidate
        with ExitStack() as stack:
            for patch in (
                mock.patch.object(update_dialog, "INSTALL_DIR", target),
                mock.patch.object(update_dialog, "USER_DATA_DIR", profile),
                mock.patch.object(breakkeeper, "APP_VERSION", "1.2.3"),
                mock.patch.object(update_dialog.threading, "Thread", side_effect=immediate_thread),
                mock.patch.object(update_dialog, "UpdateInstaller", return_value=downloader),
                mock.patch.object(release_state, "open_allowed_https", side_effect=lambda url, *a, **kw: Response(next_raw, url)),
                mock.patch.object(windows_trust, "_product_version_from_path", side_effect=lambda path: "1.3.0" if path == candidate else "1.2.3"),
                mock.patch.object(windows_trust, "_product_name_from_path", return_value="Przerywnik"),
            ):
                stack.enter_context(patch)
            dialog.download()
            dialog.poll()
            self.assertEqual(dialog.files, (candidate, recovery))
            self.assertEqual(dialog.release_proofs, {"current": current_raw, "next": next_raw})
            self.assertEqual(dialog.app.timer_engine.state, TimerState.WORKING)
            dialog.app.quit_app.assert_not_called()
            # Stop at the transaction boundary: no helper process is created here.
            with mock.patch.object(update_dialog, "prepare_request", side_effect=ValueError("test boundary")) as prepare, \
                 mock.patch.object(update_dialog, "launch_helper") as launch:
                dialog.install()
                prepare.assert_called_once()
                args, options = prepare.call_args
                self.assertEqual(args, (dialog.info, candidate, recovery))
                self.assertEqual(options["release_proofs"], {"current": current_raw, "next": next_raw})
                self.assertEqual((options["target"], options["profile"], options["publishers"]), (target, profile, ()))
                self.assertEqual(options["resume"]["remaining_seconds"], 1337)
                launch.assert_not_called()
            dialog.poll()
            self.assertEqual(dialog.app.timer_engine.state, TimerState.WORKING)
            dialog.app.quit_app.assert_not_called()

    def test_bad_signature_manifest_or_cancel_never_stops_application_or_launches_helper(self):
        from breakkeeper import ui

        value = release_value("1.3.0")
        signed = self.signed(value)
        broken = json.loads(signed)
        broken["signatures"][0]["signature"] = "A" * 86 + "=="
        invalid_raw = json.dumps(broken, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        for failure in ("signature", "manifest", "cancel"):
            with self.subTest(failure=failure):
                profile = self.root / failure
                info = update_dialog.info_from_descriptor(descriptor(value))
                if failure == "manifest":
                    info = replace(info, size_bytes=info.size_bytes + 1)
                dialog = self.worker_dialog(info)
                raw = invalid_raw if failure == "signature" else signed
                def response(url, *args, **kwargs):
                    return Response(raw, url, after_read=dialog.cancel.set if failure == "cancel" else None)
                with mock.patch.object(update_dialog, "USER_DATA_DIR", profile), \
                     mock.patch.object(update_dialog.threading, "Thread", side_effect=immediate_thread), \
                     mock.patch.object(release_state, "open_allowed_https", side_effect=response), \
                     mock.patch.object(update_dialog, "UpdateInstaller") as installer, \
                     mock.patch.object(update_dialog, "launch_helper") as launch, \
                     mock.patch.object(dialog.app.timer_engine, "stop", wraps=dialog.app.timer_engine.stop) as stop:
                    dialog.download()
                    dialog.poll()
                    self.assertIsNone(dialog.files)
                    self.assertFalse(dialog.busy)
                    self.assertEqual(dialog.app.timer_engine.state, TimerState.WORKING)
                    self.assertEqual(dialog.app.timer_engine.remaining_seconds(), 1337)
                    self.assertTrue(dialog.app.is_running)
                    stop.assert_not_called()
                    installer.assert_not_called()
                    launch.assert_not_called()
                    dialog.app.quit_app.assert_not_called()
                    if failure != "cancel":
                        dialog.window.destroy.assert_not_called()
                        checker = SimpleNamespace(config={"content": {"allowed_domains": ["eplecy.pl"]}},
                            brand=dialog.app.brand, update_checker=SimpleNamespace(current_channel="stable",
                                check_endpoint=mock.Mock(return_value=UpdateCheckResult(True, info))))
                        with mock.patch.object(sys, "frozen", True, create=True), \
                             mock.patch.object(ui, "USER_DATA_DIR", profile), \
                             mock.patch("breakkeeper.update_controller.endpoint_candidates", return_value=["https://eplecy.pl/update.json"]), \
                             mock.patch.object(ui, "log_error"):
                            result = ui.BreakEnforcerApp._check_updates_with_fallback(checker)
                        self.assertIsNone(result.info)
                        self.assertFalse(result.endpoint_valid)
                        self.assertTrue(result.error)


if __name__ == "__main__":
    unittest.main()
