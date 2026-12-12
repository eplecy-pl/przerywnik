"""Native settings, preview and deadline-bound notice integration on private Tk."""
import math
from unittest import TestCase, mock
from breakkeeper import ui, window_placement as placement
from breakkeeper.timer_engine import TimerEngine
from breakkeeper.win_utils import IdleSeconds
from test_status_panel import status_app
from test_settings_viewport import settle


class FlowBudgetSettingsTests(TestCase):
    def begin(self, app):
        clock = [1000.0]
        app.timer_engine = TimerEngine(lambda: clock[0])
        app.timer_engine.start_work(5)
        app.is_running = True
        app.work_time_left = 5
        app._reset_notification_tracking()
        return clock

    def tick(self, app, clock, now):
        clock[0] = now
        with mock.patch('breakkeeper.timer_controller.get_idle_seconds', return_value=IdleSeconds(0, round(now*1000))):
            app._tick()

    def test_default_saved_cap_and_unsaved_cap_draft_are_shared_and_validated(self):
        for original in (90, 17):
            with self.subTest(original=original), status_app(initial_config={'behavior': {'flow_max_postpone_total_seconds': original}}) as app:
                self.assertEqual(app.flow_limit_var.get(), str(original))
                app.flow_limit_var.set('25')
                app.change_preset_from_menu('Własny')
                app.custom_name_var.set('Nowy rytm')
                self.assertTrue(app._save_custom_rhythm())
                self.assertEqual(app.config['behavior']['flow_max_postpone_total_seconds'], original)
                self.assertEqual(app.flow_limit_var.get(), '25')
                self.assertTrue(app.settings_dirty())
                self.assertTrue(app.save_settings())
                self.assertEqual(app.config_manager.load()['behavior']['flow_max_postpone_total_seconds'], 25)
                self.assertFalse(app.settings_dirty())
                saved = app.config_manager.user_file.read_bytes()
                for value in ('', '0', '4', '-1', '86401', '∞', 'nan', '2.5'):
                    app.flow_limit_var.set(value)
                    self.assertFalse(app.save_settings())
                    self.assertEqual(app.flow_limit_var.get(), value)
                    self.assertEqual(app.config_manager.user_file.read_bytes(), saved)
                app._discard_settings_draft()
                self.assertEqual(app.flow_limit_var.get(), '25')
                self.assertFalse(app.settings_dirty())

    def test_lowering_real_settings_keeps_grant_and_manual_off_profile(self):
        initial = {'work_time_minutes': 45, 'break_time_minutes': 7, 'break_time_seconds': 420,
                   'presets': {'active': 'custom', 'custom': {'work_time_minutes': 45, 'break_time_seconds': 420,
                   'notifications_mode': 'manual', 'notifications_seconds_before': []}},
                   'notifications_seconds_before': [],
                   'behavior': {'afk_enabled': False, 'presentation_mode_enabled': False}}
        with status_app(initial_config=initial) as app:
            clock = self.begin(app)
            with mock.patch.object(app, '_schedule_tick'), mock.patch.object(app, 'show_notification_custom') as notice:
                for now in range(1001, 1036):
                    self.tick(app, clock, now)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 40)
                deadline = app.timer_engine.work_deadline
                app.flow_limit_var.set('25')
                self.assertTrue(app.save_settings())
                self.assertEqual(app.timer_engine.work_deadline, deadline)
                text = app.timer_caption_lbl.cget('text')
                self.assertIn('łącznie o 40 s', text)
                self.assertIn('Limit wyczerpany', text)
                self.assertNotIn('z 25', text)
                self.assertEqual(app.config['notifications_seconds_before'], [])
                profile = next(p for p in app.config['presets']['user_profiles'] if p['id'] == app.config['presets']['active'])
                self.assertEqual(profile['notifications_mode'], 'manual')
                self.assertEqual(profile['notifications_seconds_before'], [])
                notice.assert_called_once()

    def test_preview_preserves_budget_remaining_and_active_status_without_old_samples(self):
        with status_app(initial_config={'behavior': {'afk_enabled': False, 'presentation_mode_enabled': False,
                                                     'flow_max_postpone_total_seconds': 25}}) as app:
            clock = self.begin(app)
            with mock.patch.object(app, '_schedule_tick'), mock.patch.object(app, 'show_notification_custom') as notice, mock.patch('breakkeeper.break_view.get_safe_monitors', return_value=[]):
                for now in range(1001, 1006):
                    self.tick(app, clock, now)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
                app.trigger_test_break()
                clock[0] = 1025
                app._finish_preview()
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
                self.assertEqual(app.timer_engine.remaining_seconds(), 10)
                self.assertIn('10 s z 25 s', app.timer_caption_lbl.cget('text'))
                self.tick(app, clock, 1035)
                self.assertTrue(app.is_break)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
                notice.assert_called_once()

    def test_notice_timer_never_outlives_actual_deadline(self):
        with status_app(prepare_settings=False) as app:
            clock = self.begin(app)
            timers = {}
            original = ui.tk.Toplevel.after
            def after(window, delay, callback=None, *args):
                result = original(window, delay, callback, *args)
                timers[result] = delay
                return result
            with mock.patch.object(ui.tk.Toplevel, 'after', new=after), mock.patch.object(placement, 'get_work_areas', return_value=[placement.get_work_areas()[0]]):
                app.show_notification_custom('Flow: pozostała sekunda', sound=False, duration_seconds=6, expires_at=1001.25)
                settle(app.root)
                self.assertEqual(len(app.overlay_windows), 1)
                top = app.overlay_windows[0]
                self.assertLessEqual(timers[top._breakkeeper_close_after_id], 1250)
                self.assertGreater(timers[top._breakkeeper_close_after_id], 0)
                clock[0] = 1002
                app.show_notification_custom('Wygasły', sound=False, duration_seconds=6, expires_at=1001.25)
                settle(app.root)
                self.assertEqual(app.overlay_windows, [])
                self.assertFalse(top.winfo_exists())
