import unittest
from types import SimpleNamespace
from unittest import mock

from breakkeeper import ui, update_bootstrap, win_utils


class PackageUpdatePolicyTests(unittest.TestCase):
    def test_windows_identity_distinguishes_package_no_package_and_error(self):
        for code, expected in ((122, True), (15700, False)):
            query = mock.Mock(return_value=code)
            with self.subTest(code=code), mock.patch.object(win_utils, "IS_WINDOWS", True), \
                    mock.patch.object(win_utils.ctypes, "WinDLL", return_value=SimpleNamespace(GetCurrentPackageFullName=query)):
                self.assertIs(win_utils.has_package_identity(), expected)
                self.assertIsNone(query.call_args.args[1])
        query = mock.Mock(return_value=5)
        with mock.patch.object(win_utils, "IS_WINDOWS", True), \
                mock.patch.object(win_utils.ctypes, "WinDLL", return_value=SimpleNamespace(GetCurrentPackageFullName=query)):
            with self.assertRaises(OSError):
                win_utils.has_package_identity()

    def test_packaged_and_identity_error_do_not_start_checks_or_dialog(self):
        for status in ("packaged", "error"):
            app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
            app._package_update_status = status
            with self.subTest(status=status), mock.patch.object(ui.threading, "Thread") as thread:
                app._start_update_loop()
                app._begin_update_check()
                app._open_update_dialog(None)
                result = app._check_updates_with_fallback()
                self.assertFalse(result.endpoint_valid)
                thread.assert_not_called()

    def test_store_autostart_opens_windows_settings_without_changing_run_key(self):
        app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
        app._package_update_status = "packaged"
        app.autorun_manager = mock.Mock()
        with mock.patch.object(ui.os, "startfile") as open_settings:
            app.enable_autorun()
            app.disable_autorun()
            self.assertEqual(open_settings.call_args_list, [mock.call("ms-settings:startupapps")] * 2)
        self.assertFalse(app.autorun_manager.mock_calls)

    def test_private_update_bootstrap_fails_closed(self):
        for outcome in (True, OSError("identity unavailable")):
            with self.subTest(outcome=outcome), mock.patch.object(win_utils, "has_package_identity", side_effect=outcome if isinstance(outcome, Exception) else None, return_value=outcome):
                self.assertEqual(update_bootstrap.private_entry(["--update-start", "f" * 32]), 10)


if __name__ == "__main__":
    unittest.main()
