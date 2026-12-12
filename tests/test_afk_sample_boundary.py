"""AFK credit ends at observed input, not at delayed UI processing."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
from unittest import TestCase, mock
from breakkeeper import ui
from breakkeeper.config import validate_config
from breakkeeper.stats_store import StatsStore
from breakkeeper.timer_engine import TimerEngine, TimerState
from breakkeeper.win_utils import IdleSeconds


class AfkSampleBoundaryTests(TestCase):
    @contextmanager
    def runtime(self, *, fullscreen=False):
        out = Path(__file__).resolve().parents[1] / ".runtime/afk-nfc-20261116/temp"
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=out) as directory:
            clock = [0.0]
            app = object.__new__(ui.BreakEnforcerApp)
            app.config = validate_config({"work_time_minutes": 45, "break_time_minutes": 12,
                                         "break_time_seconds": 720, "behavior": {"flow_detection_enabled": False,
                                         "presentation_mode_enabled": fullscreen}})
            app.timer_engine = TimerEngine(lambda: clock[0])
            app.timer_engine.start_work(2700)
            app.stats = StatsStore(Path(directory) / "stats.json")
            app.is_running = True
            app.is_break = app.is_test_break = app._closing = False
            app.work_time_left = 2700
            app._session_started_monotonic = 0.0
            app._afk_start_time = None
            app._is_user_afk = False
            app._status_snoozed = app._fixed_snooze = False
            for name in ("_schedule_tick", "_refresh_storage_notice", "_update_time_displays", "_show_crossed_notification",
                         "show_notification_custom", "_refresh_stats_labels", "_refresh_next_result", "_queue_milestone"):
                setattr(app, name, mock.Mock())
            yield app, clock

    def tick(self, app, clock, now, idle, *, fullscreen=False):
        clock[0] = now
        with mock.patch("breakkeeper.timer_controller.get_idle_seconds", return_value=None if idle is None else IdleSeconds(idle, 1)), mock.patch("breakkeeper.timer_controller.is_foreground_window_fullscreen", return_value=fullscreen):
            app._tick()

    def establish_absence(self, app, clock):
        self.tick(app, clock, 100, 0)
        self.tick(app, clock, 700, 600)
        self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
        self.assertEqual(app._afk_start_time, 100)
        self.assertEqual(app.timer_engine.remaining_seconds(), 2600)

    def test_real_tick_short_return_does_not_credit_delayed_processing(self):
        with self.runtime() as (app, clock):
            self.establish_absence(app, clock)
            # Return at 819, UI handles the sample at 821: 11:59, not 12:01.
            self.tick(app, clock, 821, 2)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)
            self.assertEqual(app.timer_engine.remaining_seconds(), 2600)

    def test_real_tick_exact_threshold_credits_once(self):
        with self.runtime() as (app, clock):
            self.establish_absence(app, clock)
            self.tick(app, clock, 822, 2)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)
            self.assertEqual(app.timer_engine.remaining_seconds(), 2700)
            self.tick(app, clock, 823, 0)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)

    def test_processing_gap_after_sample_does_not_extend_absence(self):
        with self.runtime() as (app, clock):
            self.establish_absence(app, clock)
            # The input sample was taken at 821; a storage/UI delay reaches 900.
            app.stats.retry_pending_save = lambda: clock.__setitem__(0, 900.0)
            self.tick(app, clock, 821, 2)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
            self.assertEqual(app.timer_engine.remaining_seconds(), 2600)

    def test_unknown_and_invalid_samples_do_not_release_or_credit_afk(self):
        for sample in (None, float("nan"), float("inf"), -1):
            with self.subTest(sample=sample), self.runtime() as (app, clock):
                self.establish_absence(app, clock)
                self.tick(app, clock, 900, sample)
                self.assertEqual(app.timer_engine.state, TimerState.AFK_PAUSED)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
                self.tick(app, clock, 901, 2)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 1)

    def test_backwards_observation_drops_credit_evidence(self):
        with self.runtime() as (app, clock):
            self.establish_absence(app, clock)
            self.tick(app, clock, 650, 0)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
            self.tick(app, clock, 901, 0)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
            self.assertEqual(app.timer_engine.state, TimerState.WORKING)

    def test_fullscreen_afk_short_return_defers_to_presentation_owner(self):
        for qualifying in (False, True):
            with self.subTest(qualifying=qualifying), self.runtime(fullscreen=True) as (app, clock):
                self.tick(app, clock, 100, 0)
                app.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
                self.tick(app, clock, 700, 600, fullscreen=True)
                self.tick(app, clock, 822 if qualifying else 821, 2, fullscreen=True)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], int(qualifying))
                self.assertEqual(app.timer_engine.state, TimerState.WORKING if qualifying else TimerState.FULLSCREEN_PAUSED)
                self.tick(app, clock, 823, 0, fullscreen=True)
                self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], int(qualifying))

    def test_none_during_known_fullscreen_afk_does_not_invent_return(self):
        with self.runtime(fullscreen=True) as (app, clock):
            self.tick(app, clock, 100, 0)
            app.timer_engine.pause(TimerState.FULLSCREEN_PAUSED)
            self.tick(app, clock, 700, 600, fullscreen=True)
            self.tick(app, clock, 900, None, fullscreen=False)
            self.assertEqual(app.timer_engine.state, TimerState.FULLSCREEN_PAUSED)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)

    def test_manual_pause_never_runs_afk_credit(self):
        with self.runtime() as (app, clock):
            self.establish_absence(app, clock)
            app.timer_engine.pause_work()
            self.tick(app, clock, 900, 0)
            self.assertEqual(app.timer_engine.state, TimerState.MANUAL_PAUSED)
            self.assertEqual(app.stats.snapshot()["natural_breaks_completed"], 0)
