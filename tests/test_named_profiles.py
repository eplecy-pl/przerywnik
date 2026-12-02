import unittest
import unicodedata
from copy import deepcopy

from breakkeeper.config import DEFAULT_CONFIG, validate_config
from breakkeeper.presets import (
    DuplicateProfileName, ProfileLimitError, apply_preset, delete_user_profile,
    format_duration, preset_options, resolve_profile, save_user_profile,
    profile_name_key,
)


class NamedProfilesTests(unittest.TestCase):
    def setUp(self):
        self.config = validate_config(deepcopy(DEFAULT_CONFIG))

    def test_factory_does_not_consume_private_slot(self):
        self.assertEqual(self.config["presets"]["user_profiles"], [])

    def test_name_identity_edit_collision_and_protection(self):
        key = save_user_profile(self.config, "  Praca 🧠  ", 41, 20)
        self.assertTrue(key.startswith("user_"))
        self.assertIn(key, preset_options(self.config))
        self.assertEqual(resolve_profile(self.config, key)["name"], "Praca 🧠")
        with self.assertRaises(DuplicateProfileName) as error:
            save_user_profile(self.config, "PRACA 🧠", 50, 30)
        self.assertEqual(error.exception.existing_id, key)
        self.assertEqual(save_user_profile(self.config, "Praca 🧠", 50, 30, overwrite_id=key), key)
        self.assertEqual(save_user_profile(self.config, "Nowa nazwa", 52, 31, profile_id=key), key)
        for name in ("", "   ", "x" * 41, "a\nb", "a\tb", "Pomodoro", "Domyślny", "Własny"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                save_user_profile(self.config, name, 30, 120)
        with self.assertRaises(ValueError):
            delete_user_profile(self.config, "domyslny")
        with self.assertRaises(ValueError):
            save_user_profile(self.config, "Test", 30, 20, profile_id="pomodoro")

    def test_limit_allows_edit_and_delete_active_falls_back(self):
        keys = [save_user_profile(self.config, f"Rytm {index}", 40, 25) for index in range(5)]
        with self.assertRaises(ProfileLimitError):
            save_user_profile(self.config, "Szósty", 40, 25)
        save_user_profile(self.config, "Zmiana", 50, 20, profile_id=keys[0])
        apply_preset(self.config, keys[0])
        self.assertTrue(delete_user_profile(self.config, keys[0]))
        self.assertEqual(self.config["presets"]["active"], "domyslny")
        self.assertEqual(self.config["break_time_seconds"], 120)

    def test_canonical_name_collision_preserves_original_and_requires_confirmation(self):
        original = unicodedata.normalize("NFD", "Nauka Łódź 👩‍💻")
        key = save_user_profile(self.config, original, 41, 20, "manual", [])
        for spelling in (unicodedata.normalize("NFC", original), original.upper()):
            with self.subTest(spelling=spelling), self.assertRaises(DuplicateProfileName) as error:
                save_user_profile(self.config, spelling, 50, 30)
            self.assertEqual(error.exception.existing_id, key)
        self.assertEqual(resolve_profile(self.config, key)["name"], original)
        self.assertEqual(len(self.config["presets"]["user_profiles"]), 1)
        # Updating the same ID may keep or change its canonical spelling.
        save_user_profile(self.config, original, 42, 21, profile_id=key)
        save_user_profile(self.config, unicodedata.normalize("NFC", original), 43, 22, overwrite_id=key)
        other = save_user_profile(self.config, "Drugi", 30, 20)
        with self.assertRaises(DuplicateProfileName) as error:
            save_user_profile(self.config, original, 30, 20, profile_id=other)
        self.assertEqual(error.exception.existing_id, key)

    def test_canonical_builtin_names_are_reserved(self):
        for name in ("Domyślny", "Domyślny (30 min / 2 min)", "Własny", "Reguła 20-20-20"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                save_user_profile(self.config, unicodedata.normalize("NFD", name).upper(), 30, 20)
        self.assertEqual(self.config["presets"]["user_profiles"], [])

    def test_load_disambiguates_canonical_names_without_losing_profiles(self):
        original = unicodedata.normalize("NFD", "Nauka Łódź 🧠")
        records = [dict(id=f"user_{index}", name=name, work_time_minutes=40 + index,
                        break_time_seconds=20 + index, break_time_minutes=1,
                        notifications_mode="manual", notifications_seconds_before=[],
                        private_payload={"order": index})
                   for index, name in enumerate((original, unicodedata.normalize("NFC", original),
                                                 original + " 2", original.upper()))]
        raw = {"presets": {"active": "user_1", "named_profiles_version": 1,
                           "user_profiles": records}}
        clean = validate_config(raw)
        profiles = clean["presets"]["user_profiles"]
        self.assertEqual(len(profiles), len(records))
        self.assertEqual([p["name"] for p in profiles],
                         [original, records[1]["name"] + " 3", original + " 2", original.upper() + " 4"])
        self.assertEqual(len({profile_name_key(p["name"]) for p in profiles}), len(records))
        for before, after in zip(records, profiles):
            self.assertEqual({k: v for k, v in before.items() if k != "name"},
                             {k: v for k, v in after.items() if k != "name"})
        self.assertEqual(clean["presets"]["active"], "user_1")
        self.assertEqual(clean["work_time_minutes"], 41)
        self.assertEqual(clean["break_time_seconds"], 21)
        self.assertEqual(clean["notifications_seconds_before"], [])
        self.assertEqual(validate_config(clean), clean)
        self.assertEqual(validate_config(raw), clean)

    def test_load_retains_old_decomposed_builtin_name_with_readable_suffix(self):
        name = unicodedata.normalize("NFD", "Domyślny")
        raw = {"presets": {"active": "user_old", "named_profiles_version": 1,
                           "user_profiles": [dict(id="user_old", name=name, work_time_minutes=39,
                                                  break_time_seconds=23, notifications_mode="manual",
                                                  notifications_seconds_before=[])]}}
        clean = validate_config(raw)
        self.assertEqual(resolve_profile(clean, "user_old")["name"], name + " 2")
        self.assertEqual(clean["presets"]["active"], "user_old")
        self.assertEqual(clean["notifications_seconds_before"], [])
        self.assertEqual(validate_config(clean), clean)

    def test_load_collision_suffix_keeps_name_length_limit(self):
        name = "Ł" * 40
        records = [dict(id=f"user_{index}", name=name, work_time_minutes=30,
                        break_time_seconds=20) for index in range(2)]
        clean = validate_config({"presets": {"user_profiles": records, "named_profiles_version": 1}})
        self.assertEqual(clean["presets"]["user_profiles"][0]["name"], name)
        self.assertEqual(clean["presets"]["user_profiles"][1]["name"], "Ł" * 38 + " 2")
        self.assertEqual(validate_config(clean), clean)

    def test_legacy_migration_avoids_decomposed_names_deterministically(self):
        config = deepcopy(DEFAULT_CONFIG)
        config["presets"]["custom"].update(work_time_minutes=42, notifications_mode="manual",
                                          notifications_seconds_before=[])
        config["presets"]["user_profiles"] = [
            dict(id=f"user_{index}", name=unicodedata.normalize("NFD", name),
                 work_time_minutes=35, break_time_seconds=20)
            for index, name in enumerate(("Mój rytm", "MÓJ RYTM 2"))]
        clean = validate_config(config)
        migrated = clean["presets"]["user_profiles"][-1]
        self.assertEqual(migrated["name"], "Mój rytm 3")
        self.assertEqual(migrated["work_time_minutes"], 42)
        self.assertEqual(migrated["notifications_seconds_before"], [])
        self.assertEqual(validate_config(clean), clean)
        self.assertEqual(validate_config(config), clean)

    def test_manual_off_and_remembered_alerts_roundtrip(self):
        key = save_user_profile(self.config, "Cisza", 20, 20, "manual", [])
        apply_preset(self.config, key)
        clean = validate_config(self.config)
        self.assertEqual(clean["presets"]["active"], key)
        self.assertEqual(clean["notifications_seconds_before"], [])
        self.assertEqual(clean["break_time_seconds"], 20)
        save_user_profile(clean, "Cisza", 5, 20, "manual", [1200, 120, 30], profile_id=key)
        clean = validate_config(clean)
        self.assertEqual(clean["notifications_seconds_before"], [120, 30])
        self.assertEqual(resolve_profile(clean, key)["notifications_seconds_before"], [1200, 120, 30])
        save_user_profile(clean, "Cisza", 30, 20, profile_id=key)
        self.assertEqual(clean["notifications_seconds_before"], [1200, 120, 30])

    def test_auto_alerts_and_seconds_format(self):
        key = save_user_profile(self.config, "Oczy", 20, 20, "auto")
        apply_preset(self.config, key)
        self.assertEqual(self.config["notifications_seconds_before"], [600, 300, 120, 30])
        self.assertIn("20 sek", preset_options(self.config)[key])
        self.assertEqual(format_duration(125), "2 min 5 sek")

    def test_legacy_active_migration_is_stable_and_preserves_off(self):
        legacy = {"work_time_minutes": 37, "break_time_seconds": 25,
                  "presets": {"active": "custom", "custom": {
                      "work_time_minutes": 37, "break_time_seconds": 25,
                      "notifications_mode": "manual", "notifications_seconds_before": []}}}
        first = validate_config(legacy)
        self.assertEqual(len(first["presets"]["user_profiles"]), 1)
        key = first["presets"]["active"]
        self.assertTrue(key.startswith("user_"))
        self.assertEqual(first["notifications_seconds_before"], [])
        self.assertEqual(first["break_time_seconds"], 25)
        self.assertEqual(validate_config(first), first)
        self.assertEqual(validate_config(legacy)["presets"]["active"], key)

    def test_saved_inactive_modified_custom_migrates_once(self):
        legacy = deepcopy(DEFAULT_CONFIG)
        legacy["presets"]["custom"].update(work_time_minutes=42, notifications_mode="auto")
        first = validate_config(legacy)
        self.assertEqual(first["presets"]["active"], "domyslny")
        self.assertEqual(first["presets"]["user_profiles"][0]["work_time_minutes"], 42)
        self.assertEqual(validate_config(first), first)

    def test_validation_clamps_and_retains_every_valid_profile(self):
        for index in range(5):
            save_user_profile(self.config, f"Profil {index}", 30, 20)
        raw = self.config["presets"]["user_profiles"][0]
        raw.update(work_time_minutes=9999, break_time_seconds=-5,
                   notifications_mode="manual", notifications_seconds_before=[1200, 1200, 30, -1])
        clean = validate_config(self.config)
        self.assertEqual(len(clean["presets"]["user_profiles"]), 5)
        profile = resolve_profile(clean, raw["id"])
        self.assertEqual(profile["work_time_minutes"], 720)
        self.assertEqual(profile["break_time_seconds"], 1)
        self.assertEqual(profile["notifications_seconds_before"], [1200, 30])

    def test_invalid_input_does_not_save_and_malformed_options_are_safe(self):
        for work, pause in ((0, 20), (721, 20), (30, 0), (30, 7201), (True, 20)):
            with self.subTest(work=work, pause=pause), self.assertRaises(ValueError):
                save_user_profile(self.config, "Test", work, pause)
        self.assertEqual(self.config["presets"]["user_profiles"], [])
        for profiles in (None, "broken", [None, {}, {"id": "user_abc"}]):
            malformed = {"presets": {"user_profiles": profiles}}
            self.assertIn("domyslny", preset_options(malformed))
            self.assertEqual(validate_config(malformed)["presets"]["user_profiles"], [])

    def test_legacy_minutes_only_keeps_saved_break_duration(self):
        config = validate_config({"presets": {"active": "custom", "custom": {
            "work_time_minutes": 47, "break_time_minutes": 7, "notifications_mode": "auto"}}})
        self.assertEqual(config["break_time_seconds"], 420)
        self.assertEqual(config["work_time_minutes"], 47)


if __name__ == "__main__":
    unittest.main()
