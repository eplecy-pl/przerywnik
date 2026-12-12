"""Critical cycle integration: real tick, real engine/statistics, controlled clock."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
from unittest import TestCase, mock
from breakkeeper import ui
from breakkeeper.config import ConfigManager, validate_config
from breakkeeper.presets import PRESET_LABELS, preset_options
from breakkeeper.timer_engine import TimerState
from breakkeeper.win_utils import IdleSeconds
import test_ui_resilience as fixtures


class FlowBudgetCycleTests(TestCase):
    @contextmanager
    def cycle(self, cap=25):
        root = Path(__file__).resolve().parents[1] / '.runtime/flow-budget-next-20261116/temp'
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as directory:
            app, clock = fixtures.UiResilienceTests().runtime(Path(directory) / 'stats.json')
            app.config = validate_config({'work_time_minutes': 1, 'break_time_minutes': 1, 'break_time_seconds': 2,
                                         'behavior': {'afk_enabled': False, 'presentation_mode_enabled': False,
                                         'flow_detection_enabled': True, 'flow_postpone_seconds': 10,
                                         'flow_max_postpone_total_seconds': cap}})
            app.config_manager = ConfigManager(Path(directory) / 'config.yaml')
            app.config_manager.save(app.config)
            app.preset_menu_var = mock.Mock()
            app.time_left_lbl = mock.Mock()
            app.timer_caption_lbl = mock.Mock()
            app._update_time_displays = ui.BreakEnforcerApp._update_time_displays.__get__(app)
            app._set_tray_title = mock.Mock()
            app.timer_engine.start_work(5)
            app.work_time_left = 5
            app.break_time_left = 0
            app._break_ready_to_return = False
            app._reset_notification_tracking()
            with mock.patch('breakkeeper.break_view.get_safe_monitors', return_value=[]), mock.patch.object(app, 'trigger_break', wraps=app.trigger_break) as started:
                yield app, clock, started

    def tick(self, app, clock, now, last=None, *, fullscreen=False):
        clock[0] = now
        value = None if last is None else IdleSeconds(now-last, round(last*1000))
        with mock.patch('breakkeeper.timer_controller.get_idle_seconds', return_value=value), mock.patch('breakkeeper.timer_controller.is_foreground_window_fullscreen', return_value=fullscreen):
            app._tick()

    def continuous(self, app, clock, start, end):
        for now in range(start, end+1):
            self.tick(app, clock, now, now)

    def caption(self, app):
        return app.timer_caption_lbl.configure.call_args.kwargs['text']

    def test_continuous_25_is_10_10_5_then_break_once_and_status_clears(self):
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1005)
            self.assertEqual(app.timer_engine.work_deadline, 1015)
            self.assertEqual(self.caption(app), 'Przerwa odłożona o 10 s z 25 s')
            self.continuous(app, clock, 1006, 1015)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 20)
            self.assertEqual(app.timer_engine.work_deadline, 1025)
            self.continuous(app, clock, 1016, 1025)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 25)
            self.assertEqual(app.timer_engine.work_deadline, 1030)
            self.continuous(app, clock, 1026, 1030)
            self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
            self.assertEqual(app.stats.snapshot()['total_breaks_started'], 1)
            self.assertEqual(started.call_count, 1)
            self.assertNotIn('odłożona', self.caption(app))
            app.show_notification_custom.assert_called_once()
            self.tick(app, clock, 1030, 1030)
            self.assertEqual(started.call_count, 1)

    def test_irregular_ticks_do_not_extend_deadline_or_charge_latency(self):
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1004)
            self.tick(app, clock, 1005.4, 1005.4)
            self.assertAlmostEqual(app.timer_engine.work_deadline, 1015)
            self.continuous(app, clock, 1006, 1014)
            self.tick(app, clock, 1015.7, 1015.7)
            self.assertAlmostEqual(app.timer_engine.work_deadline, 1025)
            self.continuous(app, clock, 1016, 1024)
            self.tick(app, clock, 1025.2, 1025.2)
            self.assertAlmostEqual(app.timer_engine.work_deadline, 1030)
            self.tick(app, clock, 1031.3, 1031.3)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 25)
            self.assertEqual(started.call_count, 1)
            self.assertAlmostEqual(app.timer_engine.worked_seconds, 30)
            app.show_notification_custom.assert_called_once()

    def test_partial_grant_uses_real_remaining_and_long_stall_does_not_revive(self):
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1004)
            self.tick(app, clock, 1007, 1007)
            self.assertEqual(app.timer_engine.work_deadline, 1015)
            self.assertEqual(app.timer_engine.remaining_seconds(), 8)
            call = app.show_notification_custom.call_args
            self.assertEqual(call.args[0], 'Przerwa przesunięta o 10 s; pozostało 8 s.')
            self.assertEqual(call.kwargs['expires_at'], 1015)
            self.tick(app, clock, 1040, 1040)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.assertEqual(started.call_count, 1)
            app.show_notification_custom.assert_called_once()
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1004)
            app.stats.retry_pending_save = lambda: clock.__setitem__(0, 1040.0)
            self.tick(app, clock, 1005, 1005)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
            self.assertEqual(started.call_count, 1)
            app.show_notification_custom.assert_not_called()

    def test_two_second_pause_then_new_activity_and_three_second_boundary(self):
        for age, grants in ((2, 20), (2.999, 20), (3, 10)):
            with self.subTest(age=age), self.cycle() as (app, clock, started):
                self.continuous(app, clock, 1001, 1005)
                for now in (1006, 1007):
                    self.tick(app, clock, now, now)
                self.tick(app, clock, 1008, 1007)
                self.tick(app, clock, 1009, 1007)
                self.assertEqual(app.timer_engine.work_deadline, 1015)
                self.tick(app, clock, 1011, 1011)
                last = 1015-age
                self.tick(app, clock, last, last)
                self.tick(app, clock, 1015, last)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, grants)
                self.assertEqual(started.call_count, int(age == 3))
                app.show_notification_custom.assert_called_once()

    def test_one_movement_and_flow_off_do_not_grant_again(self):
        for mode in ('one', 'off'):
            with self.subTest(mode=mode), self.cycle() as (app, clock, started):
                self.continuous(app, clock, 1001, 1005)
                if mode == 'off':
                    app.config['behavior']['flow_detection_enabled'] = False
                    self.continuous(app, clock, 1006, 1015)
                else:
                    for now in range(1006, 1014):
                        self.tick(app, clock, now, 1005)
                    self.tick(app, clock, 1014, 1014)
                    self.tick(app, clock, 1015, 1014)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
                self.assertEqual(started.call_count, 1)
                app.show_notification_custom.assert_called_once()

    def test_snooze_pause_and_profile_change_cannot_renew_budget(self):
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1005)
            app.pause_work()
            self.tick(app, clock, 1010, 1010)
            app.resume_work()
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.assertEqual(app.timer_engine.work_deadline, 1020)
            self.assertIn('10 s z 25 s', self.caption(app))
            original = app.config['presets']['active']
            app.change_preset_from_menu(PRESET_LABELS['pomodoro'])
            app.change_preset_from_menu(preset_options(app.config)[original])
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            app.trigger_break()
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            app.snooze_break(30)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.assertEqual(app.timer_engine.work_deadline, 1040)
            self.continuous(app, clock, 1011, 1040)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
            app.show_notification_custom.assert_called_once()

    def test_lower_limit_keeps_granted_time_without_impossible_fraction(self):
        with self.cycle(90) as (app, clock, started):
            self.continuous(app, clock, 1001, 1035)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 40)
            self.assertEqual(app.timer_engine.work_deadline, 1045)
            self.assertEqual(self.caption(app), 'Przerwa odłożona o 40 s z 1 min 30 s')
            app.config['behavior']['flow_max_postpone_total_seconds'] = 25
            app._apply_changed_work_interval(60)
            self.assertIn('łącznie o 40 s', self.caption(app))
            self.assertIn('Limit wyczerpany', self.caption(app))
            self.assertNotIn('z 25', self.caption(app))
            self.assertEqual(app.timer_engine.work_deadline, 1045)
            self.continuous(app, clock, 1036, 1045)
            self.assertEqual(started.call_count, 1)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 40)

    def test_two_completed_blocks_each_get_fresh_budget_and_one_notice(self):
        for automatic in (False, True):
            with self.subTest(automatic=automatic), self.cycle() as (app, clock, started):
                app.config['behavior']['auto_close_break_screen'] = automatic
                self.continuous(app, clock, 1001, 1030)
                self.tick(app, clock, 1032)
                if not automatic:
                    self.assertEqual(app.timer_engine.state, TimerState.BREAK_READY)
                    app.return_to_work()
                self.assertEqual(app.timer_engine.state, TimerState.WORKING)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                self.assertEqual(self.caption(app), 'Do przerwy')
                self.continuous(app, clock, 1033, 1117)
                self.assertEqual(app.timer_engine.state, TimerState.BREAK_ACTIVE)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 25)
                self.assertEqual(started.call_count, 2)
                self.assertEqual(app.show_notification_custom.call_count, 2)

    def test_stop_and_natural_and_system_return_start_new_budget(self):
        for action in ('stop', 'natural', 'system'):
            with self.subTest(action=action), self.cycle() as (app, clock, started):
                self.continuous(app, clock, 1001, 1005)
                if action == 'stop':
                    app.stop_timer()
                    app.start_timer(show_choice_dialog=False)
                elif action == 'natural':
                    app.config['behavior']['afk_enabled'] = True
                    self.tick(app, clock, 1605, 1005)
                    self.tick(app, clock, 1606, 1606)
                    self.assertEqual(app.stats.snapshot()['natural_breaks_completed'], 1)
                else:
                    app._reset_after_system_return()
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                self.assertFalse(app._flow_grant_active)
                end = round(clock[0] + 60)
                self.tick(app, clock, end, end)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                self.assertEqual(started.call_count, 1)

    def test_presentation_grace_preserves_flow_budget_and_never_repeats_flow_notice(self):
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1005)
            app.config['behavior']['presentation_mode_enabled'] = True
            self.continuous(app, clock, 1006, 1014)
            self.tick(app, clock, 1015, 1015, fullscreen=True)
            self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.tick(app, clock, 1016, 1016, fullscreen=True)
            self.tick(app, clock, 1017, 1017, fullscreen=False)
            self.assertEqual(app.timer_engine.work_deadline, 1047)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.assertEqual(self.caption(app), 'Do przerwy')
            self.continuous(app, clock, 1018, 1062)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 25)
            self.assertEqual(started.call_count, 1)
            calls = [call.args[0] for call in app.show_notification_custom.call_args_list]
            self.assertEqual(len(calls), 2)
            self.assertIn('Powrót z prezentacji', calls[1])

    def test_short_afk_return_preserves_existing_grant_and_budget(self):
        with self.cycle() as (app, clock, started):
            self.continuous(app, clock, 1001, 1005)
            app.config['behavior']['afk_enabled'] = True
            app.config['break_time_seconds'] = 720
            self.tick(app, clock, 1605, 1005)
            self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
            self.tick(app, clock, 1726, 1724)
            self.assertEqual(app.stats.snapshot()['natural_breaks_completed'], 0)
            self.assertEqual(app.timer_engine.remaining_seconds(), 10)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            self.assertIn('10 s z 25 s', self.caption(app))
            self.continuous(app, clock, 1727, 1751)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 25)
            self.assertEqual(started.call_count, 1)
            app.show_notification_custom.assert_called_once()

    def test_fast_profile_roundtrip_at_30_threshold_does_not_replay_alert(self):
        with self.cycle() as (app, clock, started):
            app.timer_engine.start_work(60)
            app.work_time_left = 60
            app._show_crossed_notification = ui.BreakEnforcerApp._show_crossed_notification.__get__(app)
            app.show_notification = mock.Mock()
            app._reset_notification_tracking()
            self.continuous(app, clock, 1001, 1030)
            app.show_notification.assert_called_once_with(30)
            original = app.config['presets']['active']
            app.change_preset_from_menu(PRESET_LABELS['pomodoro'])
            app.change_preset_from_menu(preset_options(app.config)[original])
            self.continuous(app, clock, 1031, 1060)
            app.show_notification.assert_called_once_with(30)
            self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
            app.show_notification_custom.assert_called_once()

    def test_fresh_activity_after_each_reset_gets_one_new_notice(self):
        for action in ('stop', 'natural', 'system'):
            with self.subTest(action=action), self.cycle() as (app, clock, started):
                self.continuous(app, clock, 1001, 1007)
                if action == 'stop':
                    app.stop_timer()
                    app.start_timer(show_choice_dialog=False)
                elif action == 'natural':
                    app.config['behavior']['afk_enabled'] = True
                    self.tick(app, clock, 1607, 1007)
                    self.tick(app, clock, 1608, 1608)
                else:
                    app._reset_after_system_return()
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                deadline = round(app.timer_engine.work_deadline)
                for now in (deadline-2, deadline-1, deadline):
                    self.tick(app, clock, now, now)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
                flow_notices = [call for call in app.show_notification_custom.call_args_list
                                if call.args[0].startswith('Przerwa odłożona o')]
                self.assertEqual(len(flow_notices), 2)
