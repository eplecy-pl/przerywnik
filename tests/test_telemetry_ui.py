from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from breakkeeper.config import validate_config
from breakkeeper.stats_store import StatsStore
from breakkeeper.telemetry import TelemetryClient
from breakkeeper.timer_engine import TimerEngine
from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.wizard import FirstRunWizard


class TelemetryUiTests(unittest.TestCase):
    def app(self, path):
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({})
        app.telemetry = TelemetryClient(path / 'telemetry.json')
        app._telemetry_runtime_enabled = True
        app.is_test_break = False
        app.is_break = False
        app.is_running = False
        app._closing = False
        app.timer_engine = TimerEngine()
        app.stats = StatsStore(path / 'stats.json')
        app.telemetry_enabled_var = mock.Mock(get=lambda: True)
        for name in ('_refresh_telemetry_status', '_sync_status_buttons', '_update_time_displays',
                     '_refresh_next_result', '_close_break_windows', '_refresh_stats_labels',
                     '_refresh_welcome', '_queue_milestone', '_ensure_main_gui',
                     '_show_main_after_onboarding'):
            setattr(app, name, mock.Mock())
        app.status_lbl = mock.Mock()
        app.time_left_lbl = mock.Mock()
        app.tray_icon = None
        app.root = mock.Mock()
        return app

    def test_off_has_no_id_and_user_optin_records_only_current_gui(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.app(Path(tmp))
            app._telemetry_event('timer_started', stage='timer')
            self.assertFalse(app.telemetry.path.exists())
            self.assertEqual(app.telemetry.preview()['days'], [])
            self.assertTrue(app.change_telemetry_choice())
            app.change_telemetry_choice()  # Repeated same choice must be idempotent.
            rows = app.telemetry.preview()['days']
            self.assertEqual(rows[0]['c'], {'gui_opened': 1})
            self.assertEqual(rows[0]['f'], 86)
            self.assertEqual(rows[0]['p'], 'default')

    def test_preview_and_smoke_do_not_collect_and_draft_does_not_contain_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.app(Path(tmp))
            app.telemetry.set_enabled(True, explicit=True)
            app.is_test_break = True
            self.assertFalse(app._telemetry_event('break_completed'))
            app.is_test_break = False
            app._telemetry_runtime_enabled = False
            self.assertFalse(app._telemetry_event('gui_opened'))
            self.assertEqual(app.telemetry.preview()['days'], [])
            self.assertNotIn('telemetry_enabled_var', app._settings_variables())

    def test_event_owners_count_return_and_stop_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self.app(Path(tmp))
            app.telemetry.set_enabled(True, explicit=True)
            app.start_timer(show_choice_dialog=False)
            app.start_timer(show_choice_dialog=False)
            app.is_break = True
            app._break_ready_to_return = False
            app._break_auto_close = False
            app._show_break_ready = mock.Mock()
            app._active_break_seconds = 120
            app.timer_engine.begin_break(120)
            app._complete_break()
            app._complete_break()
            app.return_to_work()
            app.return_to_work()
            app.stop_timer()
            app.stop_timer()
            counters = app.telemetry.preview()['days'][0]['c']
            self.assertEqual(counters, {'timer_started': 1, 'break_completed': 1, 'work_return': 1, 'stop': 1})
            raw = json.dumps(app.telemetry.preview())
            for secret in ('credential', 'bootstrap', 'consent_token', str(Path(tmp))):
                self.assertNotIn(secret, raw)

    def test_installer_wizard_does_not_change_windows_autorun(self):
        with tempfile.TemporaryDirectory() as tmp:
            from breakkeeper.config import ConfigManager
            app = self.app(Path(tmp))
            app.config['onboarding']['installer_choices_applied'] = True
            app.config_manager = ConfigManager(Path(tmp) / 'config.yaml')
            app.autorun_manager = mock.Mock()
            app.autorun_manager.inspect.return_value = SimpleNamespace(enabled=False)
            app.start_timer = mock.Mock()
            app.start_background_services_if_allowed = mock.Mock()
            app.work_time_left = 0
            wizard = SimpleNamespace(app=app, _last_step=3, destroy=mock.Mock())
            for name, value in {'autorun': True, 'start_timer_on_launch': True, 'tone_mode': 'balanced',
                                'points_enabled': True, 'update_checks': True}.items():
                setattr(wizard, name + '_var', SimpleNamespace(get=lambda v=value: v))
            with mock.patch('breakkeeper.wizard.ctk.set_appearance_mode'):
                FirstRunWizard.finish(wizard)
            app.autorun_manager.enable.assert_not_called()
            app.autorun_manager.disable.assert_not_called()
            self.assertFalse(app.config['autorun']['enabled'])
            app.start_timer.assert_called_once()


if __name__ == '__main__':
    unittest.main()
