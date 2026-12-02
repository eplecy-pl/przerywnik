import unittest
from breakkeeper.runtime_continuity import RuntimeContinuity, SleepClockMonitor

class SystemAbsenceTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.box = RuntimeContinuity(clock=lambda: self.now)

    def event(self, event, at, **kwargs):
        self.now = at
        self.box.notify(event, **kwargs)

    def test_transient_events_measured_at_ingestion(self):
        self.event('lock', 10)
        self.event('unlock', 17)
        self.now = 100
        self.assertEqual(self.box.consume_with_absence(), (False, True, (10, 17, 7)))
        self.assertEqual(self.box.consume_with_absence(), (False, False, None))

    def test_overlapping_lock_sleep_and_duplicate_returns(self):
        self.event('lock', 10)
        self.event('suspend', 12)
        self.event('resume_automatic', 100)
        self.assertEqual(self.box.consume_with_absence(), (True, False, None))
        self.event('resume', 101)
        self.event('unlock', 105)
        self.assertEqual(self.box.consume_with_absence(), (False, True, (10, 105, 95)))
        self.event('resume', 106)
        self.event('unlock', 107)
        self.assertEqual(self.box.consume_with_absence(), (False, False, None))

    def test_fallback_duration_has_no_invented_bounds(self):
        monitor = SleepClockMonitor()
        monitor.observe((100, 90), 5)
        self.assertEqual(monitor.observe((250, 100), 0), (True, True))
        self.event('sleep_clock_gap', 500, sleep_duration=monitor.last_sleep_duration)
        self.event('input_after_sleep', 510)
        self.assertEqual(self.box.consume_with_absence(), (False, True, (None, None, 140)))
        monitor.observe((251, 101), 0)
        self.assertIsNone(monitor.last_sleep_duration)

    def test_unknown_gap_and_duplicate_do_not_create_duration(self):
        self.event('sleep_clock_gap', 20)
        self.event('input_after_sleep', 30)
        self.assertEqual(self.box.consume_with_absence(), (False, True, None))
        self.event('unlock', 40)
        self.assertEqual(self.box.consume_with_absence(), (False, False, None))

    def test_native_return_then_fallback_is_one_absence(self):
        self.event('suspend', 10)
        self.event('resume', 30)
        self.event('sleep_clock_gap', 31, sleep_duration=20)
        self.assertEqual(self.box.consume_with_absence(), (False, True, (10, 30, 20)))

    def test_legacy_consume_consumes_same_record(self):
        self.event('lock', 2)
        self.event('unlock', 4)
        self.assertEqual(self.box.consume(), (False, True))
        self.assertEqual(self.box.consume_with_absence(), (False, False, None))

    def test_disconnect_alone_resets_without_counted_absence(self):
        self.event('disconnect', 10)
        self.event('connect', 100)
        self.assertEqual(self.box.consume_with_absence(), (False, True, None))

    def test_disconnect_before_lock_counts_only_from_lock(self):
        self.event('disconnect', 10)
        self.event('lock', 40)
        self.event('connect', 90)
        self.event('unlock', 100)
        self.assertEqual(self.box.consume_with_absence(), (False, True, (40, 100, 60)))

    def test_verified_sleep_larger_than_native_interval_has_no_false_bounds(self):
        self.event('lock', 50)
        self.event('sleep_clock_gap', 60, sleep_duration=100)
        self.event('unlock', 70)
        self.assertEqual(self.box.consume_with_absence(), (False, True, (None, None, 100)))
