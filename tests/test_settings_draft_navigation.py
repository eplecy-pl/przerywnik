"""Draft and navigation behavior without creating a Tk interpreter or windows."""
from copy import deepcopy
from unittest import TestCase, mock

from breakkeeper.config import validate_config
from breakkeeper.ui import BreakEnforcerApp


class FakeVariable:
    def __init__(self, value=None):
        self.value = value
        self.callbacks = []

    def get(self):
        return self.value

    def set(self, value):
        self.value = value
        for callback in self.callbacks:
            callback()

    def trace_add(self, _mode, callback):
        self.callbacks.append(callback)
        return str(len(self.callbacks))


class SettingsDraftNavigationTests(TestCase):
    def setUp(self):
        self.app = app = BreakEnforcerApp.__new__(BreakEnforcerApp)
        app.config = validate_config({"onboarding": {"completed": True}})
        app.language_options = [{"label": "Polski", "code": "pl"}]
        app.content_language = "pl"
        app.root = mock.Mock()
        app._ask_settings_changes = mock.Mock(return_value="stay")
        app.save_settings = mock.Mock(return_value=True)
        with mock.patch("breakkeeper.ui.ctk.StringVar", FakeVariable), mock.patch(
                "breakkeeper.ui.ctk.BooleanVar", FakeVariable):
            app._initialize_settings_variables()
        app.settings_dirty_lbl = mock.Mock()

    def make_dirty(self):
        self.app.work_time_var.set("43")
        self.assertTrue(self.app.settings_dirty())

    def test_reverting_edit_clears_dirty_without_dialog_or_save(self):
        app = self.app
        saved = deepcopy(app._settings_saved_values)
        self.make_dirty()
        app.work_time_var.set(saved["work_time_var"])
        self.assertFalse(app.settings_dirty())
        self.assertEqual(app.settings_dirty_lbl.configure.call_args.kwargs, {"text": ""})
        self.assertTrue(app._resolve_settings_navigation())
        app._ask_settings_changes.assert_not_called()
        app.save_settings.assert_not_called()

    def test_refreshing_identical_draft_does_not_open_dialog(self):
        app = self.app
        for variable in app._settings_variables().values():
            variable.set(variable.get())
        app._settings_changed()
        app._settings_changed()
        self.assertFalse(app.settings_dirty())
        self.assertTrue(app._resolve_settings_navigation())
        app._ask_settings_changes.assert_not_called()
        app.save_settings.assert_not_called()

    def test_discard_restores_every_initialized_setting_and_preserves_config(self):
        app = self.app
        saved_config = deepcopy(app.config)
        saved = deepcopy(app._settings_saved_values)
        # Discover actual initialized controls independently of the draft registry:
        # a newly added control omitted from that registry must fail this check.
        controls = {name: value for name, value in vars(app).items()
                    if isinstance(value, FakeVariable) and name != "preview_state_var"}
        self.assertEqual(set(controls), set(saved))
        self.assertGreater(len(controls), 30)
        for name, variable in controls.items():
            value = saved[name]
            variable.set(not value if isinstance(value, bool) else str(value) + " edited")
        self.assertTrue(app.settings_dirty())
        app._ask_settings_changes.return_value = "discard"
        self.assertTrue(app._resolve_settings_navigation())
        self.assertEqual({name: variable.get() for name, variable in controls.items()}, saved)
        self.assertFalse(app.settings_dirty())
        self.assertEqual(app.config, saved_config)
        app.save_settings.assert_not_called()

    def test_save_navigation_obeys_success_and_failure(self):
        self.make_dirty()
        self.app._ask_settings_changes.return_value = "save"
        for result in (False, True):
            with self.subTest(saved=result):
                self.app.save_settings.return_value = result
                self.assertEqual(self.app._resolve_settings_navigation(), result)
                self.assertFalse(self.app._resolving_settings_navigation)
        self.assertEqual(self.app.save_settings.call_count, 2)

    def test_stay_preserves_draft_and_reentrant_navigation_does_not_prompt_twice(self):
        app = self.app
        self.make_dirty()
        draft = app._settings_form_values()
        self.assertFalse(app._resolve_settings_navigation())
        self.assertEqual(app._settings_form_values(), draft)
        self.assertFalse(app._resolving_settings_navigation)
        app._resolving_settings_navigation = True
        self.assertFalse(app._resolve_settings_navigation())
        app._ask_settings_changes.assert_called_once_with()
        app.save_settings.assert_not_called()

    def test_save_exception_releases_navigation_guard_and_preserves_draft(self):
        app = self.app
        self.make_dirty()
        draft = app._settings_form_values()
        app._ask_settings_changes.return_value = "save"
        app.save_settings.side_effect = OSError("profile unavailable")
        with self.assertRaises(OSError):
            app._resolve_settings_navigation()
        self.assertFalse(app._resolving_settings_navigation)
        self.assertEqual(app._settings_form_values(), draft)

    def test_x_defaults_to_hide_preserving_dirty_draft_without_prompt(self):
        app = self.app
        self.make_dirty()
        draft = app._settings_form_values()
        app.minimize_to_tray = mock.Mock()
        app.quit_app = mock.Mock()
        for action in (None, "hide", "ask"):
            with self.subTest(action=action):
                if action is None:
                    app.config["appearance"].pop("panel_close_action", None)
                else:
                    app.config["appearance"]["panel_close_action"] = action
                app.request_close()
                self.assertEqual(app._settings_form_values(), draft)
        self.assertEqual(app.minimize_to_tray.call_count, 3)
        app.quit_app.assert_not_called()
        app._ask_settings_changes.assert_not_called()
        app.save_settings.assert_not_called()

    def test_x_with_quit_policy_requests_exit(self):
        app = self.app
        app.config["appearance"]["panel_close_action"] = "quit"
        app.minimize_to_tray = mock.Mock()
        app.quit_app = mock.Mock()
        app.request_close()
        app.quit_app.assert_called_once_with()
        app.minimize_to_tray.assert_not_called()

    def test_quit_cannot_continue_after_failed_save(self):
        app = self.app
        self.make_dirty()
        app._closing = False
        app._ask_settings_changes.return_value = "save"
        app.save_settings.return_value = False
        app._save_panel_position = mock.Mock()
        app.timer_engine = mock.Mock()
        app.quit_app()
        self.assertFalse(app._closing)
        app._save_panel_position.assert_not_called()
        app.timer_engine.stop.assert_not_called()
        app.root.quit.assert_not_called()

    def test_main_tab_navigation_stays_on_settings_when_save_fails(self):
        app = self.app
        self.make_dirty()
        app.tabview = mock.Mock()
        app.tabview.get.return_value = "Statystyki"
        app._last_ready_main_tab = "Ustawienia"
        app._ask_settings_changes.return_value = "save"
        app.save_settings.return_value = False
        app._select_tab_immediately = mock.Mock()
        app._request_prepared_view = mock.Mock()
        app._refresh_stats_labels = mock.Mock()
        app._on_tab_selected()
        app._select_tab_immediately.assert_called_once_with(app.tabview, "Ustawienia")
        app._request_prepared_view.assert_not_called()
        app._refresh_stats_labels.assert_not_called()
        self.assertEqual(app._last_ready_main_tab, "Ustawienia")

    def test_settings_subtab_stay_and_discard(self):
        app = self.app
        self.make_dirty()
        app.settings_tabs = mock.Mock()
        app.settings_tabs.get.return_value = "Wygląd"
        app._last_ready_settings_tab = "Najważniejsze"
        app._prepared_views = {"settings-appearance"}
        app._select_tab_immediately = mock.Mock()
        app._release_view_prepaint = mock.Mock()
        app._on_settings_tab_selected()
        app._select_tab_immediately.assert_called_once_with(app.settings_tabs, "Najważniejsze")
        self.assertEqual(app._last_ready_settings_tab, "Najważniejsze")
        app._ask_settings_changes.return_value = "discard"
        app._on_settings_tab_selected()
        self.assertEqual(app._last_ready_settings_tab, "Wygląd")
        self.assertFalse(app.settings_dirty())
        app.settings_tabs.tab.return_value.lift.assert_called_once_with()
