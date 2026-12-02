from __future__ import annotations

# ruff: noqa: E402 - isolate local app data before importing app modules.

import datetime as dt
import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1]
os.environ["LOCALAPPDATA"] = str(APP_DIR / ".runtime" / "tests")

import yaml

from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.brand_profile import BrandProfile, BrandProfileManager
from breakkeeper.feed_client import FeedClient, FeedResult
from breakkeeper.quote_repository import QuoteRepository
from breakkeeper.timer_engine import TimerEngine
from breakkeeper.ui import BreakEnforcerApp


class SettingsRemotePolicyTests(unittest.TestCase):
    def test_failed_preset_save_preserves_runtime_and_restores_selected_label(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            app = self.settings_app(path)
            original, original_bytes = deepcopy(app.config), path.read_bytes()
            timer = app.timer_engine.snapshot()
            app.preset_menu_var.get.return_value = "Pomodoro (25 min / 5 min)"
            with mock.patch.object(app.config_manager, "save", side_effect=PermissionError("locked")), mock.patch("breakkeeper.ui.log_error"):
                app.change_preset_from_menu("Pomodoro (25 min / 5 min)")
            self.assertEqual(app.config, original)
            self.assertEqual(path.read_bytes(), original_bytes)
            self.assertEqual(app.timer_engine.snapshot(), timer)
            app.preset_menu_var.set.assert_called_once_with("Domyślny (30 min / 2 min)")

    def settings_app(self, path: Path):
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"onboarding": {"completed": True},
                                      "content": {"remote_content_enabled": False, "promotional_materials_enabled": False}})
        app.config_manager = ConfigManager(path)
        app.config_manager.save(app.config)
        values = {
            "work_time": "40", "break_time": "2", "snooze_short": "30", "snooze_long": "5", "notif_dur": "10",
            "sound": True, "notif": "60, 30", "content_language": "Polski",
            "tone_mode": "Z humorem", "educational_materials": True,
            "promotional_materials": False, "remote_content": True,
            "brand_ad_frequency": "4", "update_checks": True, "points_enabled": True,
            "bg_image": "", "bg_color": "#050505", "app_theme": "Jasny",
            "show_timer": True, "show_checklist": True, "checklist_received": False,
            "show_brand_footer": True, "show_space_hint": True,
            "panel_after_start": "Zawsze zostawiaj panel", "start_timer_on_launch": True,
            "panel_close": "Schowaj do zasobnika",
            "afk_enabled": True, "afk_credit_enabled": True, "afk_threshold": "5",
            "presentation_mode": True, "flow_detection": True, "flow_limit": "90", "eye_care_enabled": False,
            "settings_preset": "Domyślny (30 min / 2 min)",
            "profile_name": "Mój rytm", "profile_save_new": False,
        }
        for key, value in values.items():
            variable = SimpleNamespace(value=value)
            variable.get = lambda variable=variable: variable.value
            variable.set = lambda value, variable=variable: setattr(variable, "value", value)
            setattr(app, f"{key}_var", variable)
        app.language_labels = {"Polski": "pl"}
        app.content_language = "pl"
        app.quote_repo = mock.Mock()
        app.preset_menu_var = mock.Mock()
        app.status_lbl = mock.Mock()
        app._service_wakeup = mock.Mock()
        app.start_background_services_if_allowed = mock.Mock()
        app._apply_points_visibility = mock.Mock()
        app._refresh_stats_labels = mock.Mock()
        app._refresh_next_result = mock.Mock()
        app._remote_content_generation = 0
        app.timer_engine = TimerEngine(clock=lambda: 100.0)
        app.timer_engine.start_work(600)
        app.is_running, app.is_break, app.work_time_left = True, False, 600
        app._update_time_displays = mock.Mock()
        app.root = mock.Mock()
        app.root.winfo_children.return_value = []
        app.brand_manager = mock.Mock()
        app.brand_manager.load.return_value = BrandProfile({})
        return app

    def test_out_of_range_work_is_rejected_before_disk_or_runtime_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            app = self.settings_app(path)
            original, original_bytes = deepcopy(app.config), path.read_bytes()
            timer = app.timer_engine.snapshot()
            app.work_time_var.set("900")
            self.assertFalse(app.save_settings())
            self.assertEqual(app.config, original)
            self.assertEqual(path.read_bytes(), original_bytes)
            self.assertEqual(app.timer_engine.snapshot(), timer)
            self.assertEqual(app.work_time_var.get(), "900")

    def test_invalid_late_field_leaves_configuration_and_quote_state_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            app = self.settings_app(path)
            original, original_bytes = deepcopy(app.config), path.read_bytes()
            timer = app.timer_engine.snapshot()
            app.snooze_long_var.get = lambda: "abc"
            with mock.patch("breakkeeper.ui.log_error"):
                app.save_settings()
            self.assertEqual(app.config, original)
            self.assertEqual(path.read_bytes(), original_bytes)
            self.assertEqual(app.timer_engine.snapshot(), timer)
            app.quote_repo.set_tone.assert_not_called()
            app.quote_repo.set_language.assert_not_called()
            app.preset_menu_var.set.assert_not_called()
            app._service_wakeup.set.assert_not_called()

    def test_invalid_notifications_do_not_silently_commit_other_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            app = self.settings_app(path)
            original = deepcopy(app.config)
            app.notif_var.get = lambda: "60, abc"
            with mock.patch("breakkeeper.ui.log_error"):
                app.save_settings()
            self.assertEqual(app.config, original)

    def test_failed_atomic_save_has_no_runtime_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            app = self.settings_app(path)
            app.language_labels["English"] = "en"
            app.content_language_var.get = lambda: "English"
            original, original_bytes = deepcopy(app.config), path.read_bytes()
            timer = app.timer_engine.snapshot()
            with mock.patch("breakkeeper.config.os.replace", side_effect=PermissionError("locked")), mock.patch("breakkeeper.ui.log_error"):
                app.save_settings()
            self.assertEqual(app.config, original)
            self.assertEqual(path.read_bytes(), original_bytes)
            self.assertEqual(app.timer_engine.snapshot(), timer)
            app.quote_repo.set_tone.assert_not_called()
            app.quote_repo.set_language.assert_not_called()
            app.preset_menu_var.set.assert_not_called()
            self.assertEqual(app._remote_content_generation, 0)

    def test_success_uses_same_normalized_candidate_on_disk_and_in_memory(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            app = self.settings_app(path)
            app.work_time_var.set("720")
            with mock.patch("breakkeeper.ui.ctk.set_appearance_mode"):
                app.save_settings()
            self.assertEqual(app.config["work_time_minutes"], 720)
            self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8")), app.config)
            app.quote_repo.set_tone.assert_called_once_with("humorous")

    def test_successful_toggle_invalidates_callbacks_and_restores_local_brand(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.settings_app(Path(tmp) / "config.yaml")
            with mock.patch("breakkeeper.ui.ctk.set_appearance_mode"):
                app.save_settings()
                self.assertEqual(app._remote_content_generation, 1)
                app.remote_content_var.get = lambda: False
                app.save_settings()
                self.assertEqual(app._remote_content_generation, 2)
                self.assertFalse(app.quote_repo.remote_enabled)
                app.brand_manager.load.assert_called_once_with(include_remote=False)
                self.assertFalse(app._remote_result_is_current(1))
                app.remote_content_var.get = lambda: True
                app.save_settings()
                self.assertEqual(app._remote_content_generation, 3)
                self.assertFalse(app._remote_result_is_current(1))
                self.assertTrue(app._remote_result_is_current(3))

    def repository(self, root: Path):
        local = root / "quotes.json"
        local.write_text(json.dumps({"quotes": [{"id": "local", "text": "LOCAL"}]}), encoding="utf-8")
        repo = QuoteRepository(local, root / "state.json")
        repo.set_remote_quotes([{"id": "remote", "text": "REMOTE", "content_kind": "education"}])
        return repo

    def selection_app(self, repo):
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"content": {"remote_content_enabled": False}})
        app.stats = SimpleNamespace(snapshot=lambda: {"total_breaks_started": 6})
        app.quote_repo = repo
        app.current_quote = {}
        app.remote_materials = [{"id": "remote-material", "text": "REMOTE MATERIAL", "content_kind": "education"}]
        app._brand_nudge_break_id = None
        app._brand_nudge_for_break = None
        app._remote_content_generation = 0
        app._closing = False
        app.brand = SimpleNamespace(project_url="https://eplecy.pl/przerywnik")
        app.root = mock.Mock()
        app.update_lbl = mock.Mock()
        app.brand_manager = mock.Mock()
        app.ui_text = {"break_context": "FALLBACK"}
        return app

    def test_disabled_cached_remote_content_is_skipped_and_can_be_reenabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repository(Path(tmp))
            app = self.selection_app(repo)
            repo._tone_indexes["balanced"] = 1
            self.assertEqual(app._select_primary_quote()["id"], "local")
            nudge = app._select_brand_nudge()
            self.assertNotEqual(nudge and nudge["id"], "remote-material")
            app.config["content"]["remote_content_enabled"] = True
            app._brand_nudge_break_id = None
            self.assertEqual(app._select_brand_nudge()["id"], "remote-material")
            app._select_primary_quote()
            self.assertIn("remote", {q["id"] for q in repo.all_quotes()})

    def test_queued_feed_and_brand_callbacks_cannot_apply_after_disable_reenable(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self.repository(Path(tmp))
            app = self.selection_app(repo)
            original_quotes = deepcopy(repo.remote_quotes)
            original_materials = deepcopy(app.remote_materials)
            result = FeedResult(quotes=[{"id": "stale", "text": "STALE"}])
            app._apply_feed_result(result)
            app._apply_brand_profile(SimpleNamespace(app_name="DISABLED"))
            self.assertEqual(repo.remote_quotes, original_quotes)
            self.assertEqual(app.remote_materials, original_materials)
            app.root.title.assert_not_called()
            app.brand_manager.save.assert_not_called()
            app.config["content"]["remote_content_enabled"] = True
            app._remote_content_generation = 2
            app._apply_feed_result(result, generation=0)
            app._apply_brand_profile(SimpleNamespace(app_name="STALE"), generation=0)
            self.assertEqual(repo.remote_quotes, original_quotes)
            app.root.title.assert_not_called()
            app.brand_manager.save.assert_not_called()
            app._apply_feed_result(result, generation=2)
            self.assertEqual(repo.remote_quotes[0]["id"], "stale")

    def test_remote_off_start_uses_packaged_brand_and_preserves_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "brand.yaml"
            cached = b"project_url: https://eplecy.pl/remote-cache\n"
            path.write_bytes(cached)
            manager = BrandProfileManager(path)
            profile = manager.load(include_remote=False)
            self.assertNotEqual(profile.project_url, "https://eplecy.pl/remote-cache")
            self.assertEqual(path.read_bytes(), cached)
            self.assertEqual(manager.load().project_url, "https://eplecy.pl/remote-cache")

    def test_remote_fetch_is_not_persisted_until_current_callback_accepts_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "brand.yaml"
            original = b"project_url: https://eplecy.pl/original\n"
            path.write_bytes(original)
            manager = BrandProfileManager(path)
            response = mock.MagicMock()
            response.headers = {"Content-Type": "application/json"}
            response.read.return_value = b'{"project_url":"https://eplecy.pl/new"}'
            response.__enter__.return_value = response
            with mock.patch("breakkeeper.brand_profile.open_allowed_https", return_value=response):
                profile = manager.fetch_remote("https://eplecy.pl/brand.json", ["eplecy.pl"], persist=False)
            self.assertIsInstance(profile, BrandProfile)
            self.assertEqual(path.read_bytes(), original)
            app = self.selection_app(self.repository(Path(tmp)))
            app.brand_manager = manager
            app.config["content"]["remote_content_enabled"] = True
            app._remote_content_generation = 2
            app._apply_brand_profile(profile, generation=0)
            self.assertEqual(path.read_bytes(), original)
            app._apply_brand_profile(profile, generation=2)
            self.assertEqual(yaml.safe_load(path.read_text())["project_url"], "https://eplecy.pl/new")

    def test_cached_remote_nudge_is_not_reused_after_remote_is_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.selection_app(self.repository(Path(tmp)))
            app.config["content"]["remote_content_enabled"] = True
            self.assertEqual(app._select_brand_nudge()["id"], "remote-material")
            app.config["content"]["remote_content_enabled"] = False
            self.assertIsNone(app._select_brand_nudge())

    def test_expired_offline_quotes_and_materials_are_skipped_without_cutting_local(self):
        class Date(dt.date):
            day = "2026-10-14"

            @classmethod
            def today(cls):
                return cls.fromisoformat(cls.day)

        feed = {"campaigns": [{"id": "campaign", "active_from": "2026-10-10", "end_at": "2026-10-16", "items": [
            {"id": "remote", "text": "REMOTE", "active_from": "2026-10-12", "end_at": "2026-10-14", "content_kind": "education"},
            {"id": "material", "text": "MATERIAL", "type": "material", "end_at": "2026-10-14", "content_kind": "education"},
        ]}]}
        with tempfile.TemporaryDirectory() as tmp, mock.patch("breakkeeper.feed_client.dt.date", Date):
            result = FeedClient(["eplecy.pl"]).parse(feed)
            self.assertEqual(result.quotes[0]["active_from"], "2026-10-12")
            self.assertEqual(result.quotes[0]["active_to"], "2026-10-14")
            repo = self.repository(Path(tmp))
            repo.set_remote_quotes(result.quotes)
            app = self.selection_app(repo)
            app.config["content"]["remote_content_enabled"] = True
            app.remote_materials = result.materials
            self.assertEqual(app._select_brand_nudge()["id"], "material")
            Date.day = "2026-10-15"
            self.assertEqual({q["id"] for q in repo.all_quotes()}, {"local"})
            self.assertIsNone(app._select_brand_nudge())

    def test_campaign_window_limits_a_wider_item_window(self):
        today = dt.date.today().isoformat()
        result = FeedClient(["eplecy.pl"]).parse({"campaigns": [{"id": "campaign", "start_at": today, "end_at": today, "items": [
            {"text": "REMOTE", "active_from": "1970-01-01", "active_to": "2099-12-31"},
        ]}]})
        self.assertEqual(result.quotes[0]["active_from"], today)
        self.assertEqual(result.quotes[0]["active_to"], today)


if __name__ == "__main__":
    unittest.main()
