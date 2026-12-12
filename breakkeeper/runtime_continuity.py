from __future__ import annotations

import threading
import time
from collections.abc import Callable


class RuntimeContinuity:
    """Small mailbox between the existing Win32 tray thread and the Tk tick.

    Automatic wake is not evidence of a person returning. Keep the timer
    inactive until interactive resume/unlock/logon. One absence can produce
    several Windows messages, but must restart a work interval only once.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._start: float | None = None
        self._sleep_duration: float | None = None
        self._absence: tuple[float | None, float | None, float] | None = None
        self._lock = threading.Lock()
        self._sleeping = False
        self._locked = False
        self._disconnected = False
        self._awaiting_person = False
        self._returned = False
        self._reset_pending = False

    def notify(self, event: str, *, sleep_duration: float | None = None) -> None:
        # No Tk calls, I/O or work proportional to the duration of an absence.
        with self._lock:
            now = self._clock()
            if event in {"suspend", "lock", "disconnect"}:
                if not self._awaiting_person:
                    self._start = None
                    self._sleep_duration = None
                    self._absence = None
                if event in {"suspend", "lock"} and self._start is None:
                    self._start = now
                self._returned = False
                self._reset_pending = False
                self._awaiting_person = True
                if event == "suspend":
                    self._sleeping = True
                elif event == "lock":
                    self._locked = True
                else:
                    self._disconnected = True
            elif event == "resume_automatic":
                self._sleeping = False
                if not self._returned:
                    self._awaiting_person = True
            elif event == "sleep_clock_gap":
                if self._reset_pending:
                    return  # Native return already represents this same sleep.
                if not self._awaiting_person:
                    self._start = None  # Detection time is not the sleep start.
                    self._absence = None
                if sleep_duration is not None and 0 < sleep_duration < float("inf"):
                    self._sleep_duration = sleep_duration
                self._sleeping = False  # The process is executing again.
                self._returned = False
                self._reset_pending = False
                self._awaiting_person = True
            elif event in {"resume", "unlock", "logon", "connect", "input_after_sleep"}:
                self._sleeping = False
                if event in {"unlock", "logon"}:
                    self._locked = False
                if event in {"unlock", "logon", "connect"}:
                    self._disconnected = False
                if not self._locked and not self._disconnected and not self._returned:
                    self._awaiting_person = False
                    native_duration = (now - self._start
                                       if self._start is not None and now >= self._start
                                       else None)
                    if self._sleep_duration is not None and (native_duration is None
                            or self._sleep_duration > native_duration):
                        self._absence = (None, None, self._sleep_duration)
                    elif native_duration is not None:
                        self._absence = (self._start, now, native_duration)
                    self._start = None
                    self._sleep_duration = None
                    self._reset_pending = True
                    self._returned = True

    @property
    def away(self) -> bool:
        """Read the session state without consuming its pending return event."""
        with self._lock:
            return self._sleeping or self._locked or self._disconnected or self._awaiting_person

    def consume_with_absence(self) -> tuple[bool, bool, tuple[float | None, float | None, float] | None]:
        """Atomically consume the return and its confirmed duration.

        Native event bounds use the injected monotonic clock. For a missed sleep
        only its duration is known, so its two bounds are None.
        """
        with self._lock:
            away = self._sleeping or self._locked or self._disconnected or self._awaiting_person
            reset = self._reset_pending and not away
            absence = self._absence if reset else None
            self._reset_pending = False
            self._absence = None
            return away, reset, absence

    def consume(self) -> tuple[bool, bool]:
        """Return (away, reset_once) on Tk's thread before touching the timer."""
        away, reset, _ = self.consume_with_absence()
        return away, reset


class SleepClockMonitor:
    """Fallback for missed Win32 messages, independent of the wall clock/Tk lag.

    Windows uptime includes sleep, unbiased interrupt time excludes it. Their
    difference changes across sleep but not when a busy process misses ticks.
    250 ms tolerance exceeds the ordinary 10-16 ms clock quantization and the
    small non-atomic sampling interval. Sub-tolerance gaps are not sleep proof.
    """

    def __init__(self) -> None:
        self.last_sleep_duration: float | None = None
        self._sleep_total: float | None = None
        self._last_input: float | None = None
        self._awaiting_input = False

    def observe(self, clocks: tuple[float, float] | None,
                idle_seconds: float | None) -> tuple[bool, bool]:
        self.last_sleep_duration = None
        if clocks is None:
            return False, False
        uptime, awake = clocks
        total = uptime - awake
        slept = self._sleep_total is not None and total - self._sleep_total > 0.250
        if slept:
            self.last_sleep_duration = total - self._sleep_total
            self._awaiting_input = True
        self._sleep_total = total
        current_input = None if idle_seconds is None else uptime - idle_seconds
        returned = (self._awaiting_input and current_input is not None
                    and self._last_input is not None and current_input > self._last_input + 0.050)
        if returned:
            self._awaiting_input = False
        if current_input is not None:
            # Never turn backwards/synthetic timestamps or API failure into a return.
            self._last_input = max(current_input, self._last_input or current_input)
        return slept, returned

    def acknowledge_return(self, *, clocks_known: bool) -> None:
        self._awaiting_input = False
        if not clocks_known:
            self._sleep_total = None  # Do not rediscover an already handled sleep on API recovery.
