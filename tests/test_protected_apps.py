import unittest
from unittest.mock import patch
from breakkeeper import protected_apps
from breakkeeper.protected_apps import (AppIdentity, CATALOG, matches, foreground_identity,
                                        list_running_processes, normalize_exe_name, custom_entry_key)
from breakkeeper.config import validate_config


class ProtectedAppsTests(unittest.TestCase):
    def test_catalog_and_disabled_entries(self):
        teams = AppIdentity(r"C:\Users\me\AppData\Local\Microsoft\Teams\current\Teams.exe")
        self.assertTrue(matches(teams, {"teams"}, []))
        self.assertFalse(matches(teams, set(), []))
        self.assertTrue(matches(AppIdentity("", "MSTeams_8wekyb3d8bbwe"), {"teams"}, []))
        self.assertTrue(matches(AppIdentity("", "5319275A.WhatsAppDesktop_cv1g1gvanyjgm"), {"whatsapp"}, []))
        self.assertTrue(matches(AppIdentity(r"C:\ProgramData\Webex\atmgr.exe"), {"webex"}, []))
        self.assertTrue(matches(AppIdentity(r"C:\Users\me\GoTo.exe"), {"goto"}, []))
        self.assertFalse(matches(AppIdentity(r"C:\Browser\chrome.exe"), {app.id for app in CATALOG}, []))

    def test_custom_path_and_package(self):
        game = AppIdentity(r"C:\Games\one\game.exe")
        self.assertTrue(matches(game, [], [{"exe_path": r"c:\games\one\GAME.exe"}]))
        self.assertFalse(matches(game, [], [{"exe_path": r"C:\Games\two\game.exe"}, {"exe_path": "game.exe"}]))
        self.assertTrue(matches(AppIdentity("", "Family_Name"), [], [{"package_family": "family_name"}]))
        self.assertFalse(matches(None, [], [{"exe_path": "game.exe"}]))

    def test_custom_executable_name_and_disabled_entry(self):
        running = AppIdentity(r"C:\Tools\ChatClient.EXE")
        entry = {"exe_name": "chatclient.exe"}
        self.assertTrue(matches(running, [], [entry]))
        self.assertFalse(matches(running, [], [{**entry, "enabled": False}]))
        self.assertEqual("chatclient.exe", normalize_exe_name(" ChatClient.EXE "))
        self.assertIsNone(normalize_exe_name(r"C:\Tools\chatclient.exe"))
        self.assertFalse(matches(running, [], [{"exe_name": r"C:\Tools\ChatClient.exe"}]))
        self.assertEqual(("exe_name", "chatclient.exe"), custom_entry_key(entry))
        self.assertEqual(("exe_name", "chatclient.exe"),
                         custom_entry_key({**entry, "enabled": False}))

    def test_running_process_api_returns_only_names(self):
        names = list_running_processes()
        self.assertIsInstance(names, list)
        self.assertTrue(all(isinstance(name, str) and "\\" not in name and "/" not in name
                            for name in names))
        self.assertTrue(all(name.casefold().endswith(".exe") for name in names))

    def test_custom_process_name_config_and_legacy_migration(self):
        clean = validate_config({"behavior": {"protected_apps_custom": [
            {"exe_path": r"C:\Tools\ChatClient.exe"},
            {"exe_name": "ChatClient.EXE", "enabled": False},
            {"exe_name": "chatclient.exe", "enabled": True},
            {"exe_name": r"C:\Tools\ignored.exe"},
        ]}})
        self.assertEqual([
            {"exe_path": r"C:\Tools\ChatClient.exe"},
            {"exe_name": "chatclient.exe", "enabled": False},
        ], clean["behavior"]["protected_apps_custom"])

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
