import unittest
from unittest.mock import patch
from breakkeeper import protected_apps
from breakkeeper.protected_apps import AppIdentity, CATALOG, matches, foreground_identity


class ProtectedAppsTests(unittest.TestCase):
    def test_catalog_and_disabled_entries(self):
        teams = AppIdentity(r"C:\Users\me\AppData\Local\Microsoft\Teams\current\Teams.exe")
        self.assertTrue(matches(teams, {"teams"}, []))
        self.assertFalse(matches(teams, set(), []))
        self.assertTrue(matches(AppIdentity("", "MSTeams_8wekyb3d8bbwe"), {"teams"}, []))
        self.assertTrue(matches(AppIdentity("", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"), {"whatsapp"}, []))
        self.assertFalse(matches(AppIdentity(r"C:\Browser\chrome.exe"), {app.id for app in CATALOG}, []))

    def test_custom_path_and_package(self):
        game = AppIdentity(r"C:\Games\one\game.exe")
        self.assertTrue(matches(game, [], [{"exe_path": r"c:\games\one\GAME.exe"}]))
        self.assertFalse(matches(game, [], [{"exe_path": r"C:\Games\two\game.exe"}, {"exe_path": "game.exe"}]))
        self.assertTrue(matches(AppIdentity("", "Family_Name"), [], [{"package_family": "family_name"}]))
        self.assertFalse(matches(None, [], [{"exe_path": "game.exe"}]))

    def test_foreground_query_is_safe(self):
        result = foreground_identity()
        self.assertTrue(result is None or isinstance(result, AppIdentity))



class WindowsFailureTests(unittest.TestCase):
    @unittest.skipUnless(hasattr(protected_apps, "_kernel"), "Windows API")
    def test_denied_process_access_returns_unknown(self):
        with patch.object(protected_apps._kernel, "OpenProcess", return_value=None):
            self.assertIsNone(protected_apps._process_identity(1234))


if __name__ == "__main__":
    unittest.main()
