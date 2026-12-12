from types import SimpleNamespace
from unittest import TestCase, mock

from breakkeeper.config import validate_config
from breakkeeper.timer_engine import FlowActivity, TimerEngine
from breakkeeper.ui import BreakEnforcerApp
from breakkeeper.win_utils import IdleSeconds


def sample(now, idle):
    return None if idle is None else IdleSeconds(idle, round((now - idle) * 1000))


class FlowActivityTests(TestCase):
    def test_repeated_same_input_and_one_twitch_are_not_sustained(self):
        activity = FlowActivity()
        for now, idle in ((100, 1), (101, 2), (102, .2), (103, 1.2), (104, 2.2)):
            self.assertFalse(activity.observe(now, sample(now, idle)))

    def test_sustained_activity_is_consumed_and_threshold_is_strict(self):
        for age, expected in ((2.999, True), (3.0, False), (5.0, False)):
            with self.subTest(age=age):
                activity = FlowActivity()
                activity.observe(100, sample(100, 1))
                activity.observe(101.999, sample(101.999, 0))
                activity.observe(102, sample(102, 0))
                self.assertEqual(activity.observe(102 + age, sample(102 + age, age)), expected)
        activity = FlowActivity()
        for now in (100, 101, 102):
            active = activity.observe(now, sample(now, 0))
        self.assertTrue(active)
        activity.consume()
        self.assertFalse(activity.observe(103, sample(103, 1)))
        self.assertFalse(activity.observe(104, sample(104, 0)))
        self.assertTrue(activity.observe(105, sample(105, 0)))

    def test_activity_resumes_after_two_second_pause(self):
        activity = FlowActivity()
        self.assertFalse(activity.observe(100, sample(100, 0)))
        self.assertFalse(activity.observe(101, sample(101, 0)))
        self.assertFalse(activity.observe(103, sample(103, 2)))
        self.assertTrue(activity.observe(104, sample(104, 0)))

    def test_processing_delay_counts_toward_latest_input_age(self):
        for delay, expected in ((2.999, True), (3.0, False)):
            with self.subTest(delay=delay):
                activity = FlowActivity()
                activity.observe(100, sample(100, 0))
                activity.observe(101, sample(101, 0))
                self.assertEqual(activity.observe(102 + delay, sample(102, 0), sampled_at=102), expected)

    def test_invalid_sample_time_discards_evidence(self):
        for sampled_at in (float("nan"), float("inf"), 104):
            with self.subTest(sampled_at=sampled_at):
                activity = FlowActivity()
                activity.observe(100, sample(100, 0))
                activity.observe(101, sample(101, 0))
                self.assertFalse(activity.observe(103, sample(102, 0), sampled_at=sampled_at))
                self.assertFalse(activity.observe(104, sample(104, 0)))
                self.assertFalse(activity.observe(105, sample(105, 0)))
                self.assertTrue(activity.observe(106, sample(106, 0)))

    def test_break_does_not_reset_flow_until_new_work_cycle(self):
        engine = TimerEngine(clock=lambda: 100.0)
        engine.start_work(5)
        self.assertEqual(engine.postpone_work(5, 10), 5)
        engine.begin_break(30)
        engine.start_work(5, reset_flow=False, preserve_worked=True)
        self.assertEqual(engine.postpone_work(10, 10), 5)
        engine.begin_break(30)
        engine.start_work(5)
        self.assertEqual(engine.flow_accumulated_seconds, 0)

    def test_postponements_extend_deadline_without_accumulating_tick_delay(self):
        clock = SimpleNamespace(value=100.0)
        engine = TimerEngine(clock=lambda: clock.value)
        engine.start_work(5)
        for now, grant, deadline in ((105.4, 10, 115), (115.7, 10, 125), (125.2, 5, 130)):
            clock.value = now
            engine.tick()
            self.assertEqual(engine.postpone_work(10, 25), grant)
            self.assertEqual(engine.work_deadline, deadline)
        self.assertEqual(engine.flow_accumulated_seconds, 25)
        self.assertAlmostEqual(engine.worked_seconds, 25.2)
        self.assertAlmostEqual(engine.eye_care_elapsed_seconds, 25.2)
        engine.tick()
        self.assertAlmostEqual(engine.worked_seconds, 25.2)
        self.assertAlmostEqual(engine.eye_care_elapsed_seconds, 25.2)

    def test_expired_extension_does_not_revive_or_credit_work(self):
        for now in (115, 115.1, 131):
            with self.subTest(now=now):
                clock = SimpleNamespace(value=100.0)
                engine = TimerEngine(clock=lambda: clock.value)
                engine.start_work(5)
                clock.value = now
                engine.tick()
                self.assertEqual(engine.postpone_work(10, 25), 0)
                self.assertEqual(engine.work_deadline, 105)
                self.assertEqual(engine.flow_accumulated_seconds, 0)
                self.assertEqual(engine.worked_seconds, 5)
                self.assertEqual(engine.eye_care_elapsed_seconds, 5)

    def test_failed_sample_clears_evidence_and_jitter_is_not_input(self):
        activity = FlowActivity()
        activity.observe(100, IdleSeconds(0, 123))
        self.assertFalse(activity.observe(101, IdleSeconds(.99, 123)))
        self.assertFalse(activity.observe(102, IdleSeconds(1.98, 123)))
        activity.observe(103, sample(103, 0))
        self.assertFalse(activity.observe(104, None))
        self.assertFalse(activity.observe(105, sample(105, 0)))
        self.assertFalse(activity.observe(106, sample(106, 0)))
        self.assertTrue(activity.observe(107, sample(107, 0)))

    def test_reversed_and_replayed_tokens_do_not_count_as_new_input(self):
        activity = FlowActivity()
        for now, token in ((100, 10), (101, 11), (102, 10), (103, 11)):
            self.assertFalse(activity.observe(now, IdleSeconds(0, token)))
        self.assertTrue(activity.observe(104, IdleSeconds(0, 12)))

    def test_replayed_or_repeated_token_cannot_refresh_input_age(self):
        for token in (11, 12):
            with self.subTest(token=token):
                activity = FlowActivity()
                for now, value in ((100, 10), (101, 11), (102, 12)):
                    activity.observe(now, IdleSeconds(0, value))
                self.assertFalse(activity.observe(105, IdleSeconds(0, token)))

    def test_clock_rollback_and_forward_token_with_older_input_clear_evidence(self):
        for now, idle in ((101.5, 0), (103, 2)):
            with self.subTest(now=now, idle=idle):
                activity = FlowActivity()
                for at, token in ((100, 10), (101, 11), (102, 12)):
                    activity.observe(at, IdleSeconds(0, token))
                self.assertFalse(activity.observe(now, IdleSeconds(idle, 13)))
                self.assertFalse(activity.observe(104, IdleSeconds(0, 14)))
                self.assertFalse(activity.observe(105, IdleSeconds(0, 15)))
                self.assertTrue(activity.observe(106, IdleSeconds(0, 16)))

    def test_dword_wrap_is_forward_activity(self):
        activity = FlowActivity()
        self.assertFalse(activity.observe(100, IdleSeconds(0, 0xFFFFFFFE)))
        self.assertFalse(activity.observe(101, IdleSeconds(0, 0xFFFFFFFF)))
        self.assertTrue(activity.observe(102, IdleSeconds(0, 0)))

    def test_long_idle_resets_baseline_before_new_work(self):
        activity = FlowActivity()
        activity.observe(100, IdleSeconds(0, 1))
        activity.observe(200, IdleSeconds(100, 1))
        self.assertFalse(activity.observe(201, IdleSeconds(0, 0x90000000)))
        self.assertFalse(activity.observe(202, IdleSeconds(0, 0x90000001)))
        self.assertTrue(activity.observe(203, IdleSeconds(0, 0x90000002)))


class FlowTickTests(TestCase):
    def make_app(self):
        clock = SimpleNamespace(value=100.0)
        app = object.__new__(BreakEnforcerApp)
        app.config = validate_config({"behavior": {"flow_detection_enabled": True,
                                                   "flow_postpone_seconds": 5,
                                                   "flow_max_postpone_total_seconds": 10,
                                                   "presentation_mode_enabled": False}})
        app.timer_engine = TimerEngine(clock=lambda: clock.value)
        app.timer_engine.start_work(5)
        app.is_running = True
        app.is_break = False
        app.is_test_break = False
        app._closing = False
        app._status_snoozed = False
        app._fixed_snooze = False
        app.work_time_left = 5
        app.stats = SimpleNamespace(retry_pending_save=mock.Mock())
        app._flow_activity = FlowActivity()
        for method in ("_schedule_tick", "_refresh_storage_notice", "_update_time_displays",
                       "show_notification", "trigger_break", "show_notification_custom"):
            setattr(app, method, mock.Mock())
        app._handle_afk_state = mock.Mock(return_value=False)
        app._handle_fullscreen_pause = mock.Mock(return_value=False)
        return app, clock

    def tick(self, app, clock, now, idle):
        clock.value = now
        with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=sample(now, idle)), \
                mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=False):
            app._tick()

    def test_actual_tick_postpones_once_then_breaks_when_input_stops(self):
        app, clock = self.make_app()
        for now in range(101, 106):
            self.tick(app, clock, now, 0)
        self.assertEqual(app.timer_engine.flow_accumulated_seconds, 5)
        self.assertEqual(app.timer_engine.remaining_seconds(), 5)
        app.trigger_break.assert_not_called()
        app.show_notification_custom.assert_called_once_with("Przerwa odłożona o 5 s, bo nadal pracujesz.", sound=False, duration_seconds=5, expires_at=110.0)
        app.show_notification.assert_not_called()
        for now in range(106, 111):
            self.tick(app, clock, now, now - 105)
        self.assertEqual(app.timer_engine.flow_accumulated_seconds, 5)
        app.trigger_break.assert_called_once()
        app.show_notification_custom.assert_called_once_with("Przerwa odłożona o 5 s, bo nadal pracujesz.", sound=False, duration_seconds=5, expires_at=110.0)
        app.show_notification.assert_not_called()

    def test_one_twitch_and_delayed_tick_do_not_postpone(self):
        app, clock = self.make_app()
        self.tick(app, clock, 101, 1)
        self.tick(app, clock, 102, 0)
        self.tick(app, clock, 106, 4)
        self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
        app.trigger_break.assert_called_once()

    def test_flow_off_and_fixed_snooze_override_activity(self):
        for option in ("off", "snooze"):
            with self.subTest(option=option):
                app, clock = self.make_app()
                if option == "off":
                    app.config["behavior"]["flow_detection_enabled"] = False
                else:
                    app._status_snoozed = app._fixed_snooze = True
                for now in range(101, 106):
                    self.tick(app, clock, now, 0)
                self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
                app.trigger_break.assert_called_once()

    def test_continuous_input_reaches_cap_and_breaks(self):
        app, clock = self.make_app()
        for now in range(101, 116):
            self.tick(app, clock, now, 0)
        self.assertEqual(app.timer_engine.flow_accumulated_seconds, 10)
        app.trigger_break.assert_called_once()
        app.show_notification_custom.assert_called_once_with("Przerwa odłożona o 5 s, bo nadal pracujesz.", sound=False, duration_seconds=5, expires_at=110.0)

    def test_failed_sample_at_deadline_never_authorizes_postponement(self):
        app, clock = self.make_app()
        for now in range(101, 105):
            self.tick(app, clock, now, 0)
        self.tick(app, clock, 105, None)
        self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
        app.trigger_break.assert_called_once()

    def test_pause_and_resume_between_ticks_discards_old_activity(self):
        app, clock = self.make_app()
        for name in ("_sync_status_buttons", "_set_tray_title", "_tray_title_text"):
            setattr(app, name, mock.Mock())
        for now in (101, 102, 103):
            self.tick(app, clock, now, 0)
        app.pause_work()
        app.resume_work()
        self.tick(app, clock, 104, 0)
        self.tick(app, clock, 105, 0)
        self.assertEqual(app.timer_engine.flow_accumulated_seconds, 0)
        app.trigger_break.assert_called_once()
