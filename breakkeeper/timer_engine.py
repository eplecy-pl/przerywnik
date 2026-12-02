from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Callable


class FlowActivity:
    """Track fresh session input without recording its content or source.

    Two independently observed Windows input timestamps within five seconds
    are required, with the latest input less than three seconds old. A failed
    or incomplete sample discards the evidence.
    """

    def __init__(self) -> None:
        self._last_input: int | None = None
        self._last_input_at: float | None = None
        self._last_observed: float | None = None
        self._changes: deque[float] = deque()

    def reset(self) -> None:
        self._last_input = None
        self._last_input_at = None
        self._last_observed = None
        self._changes.clear()

    def observe(self, now: float, idle_seconds: float | None, *, sampled_at: float | None = None) -> bool:
        token = getattr(idle_seconds, "input_tick", None)
        sampled_at = now if sampled_at is None else sampled_at
        if (token is None or not math.isfinite(idle_seconds) or idle_seconds < 0
                or not math.isfinite(now) or not math.isfinite(sampled_at) or sampled_at > now
                or (self._last_observed is not None and now < self._last_observed)):
            self.reset()
            return False
        self._last_observed = now
        input_at = sampled_at - idle_seconds
        age = now - input_at
        if age >= 5.0:
            self.reset()
            return False
        if self._last_input is None:
            self._last_input = token
            self._last_input_at = input_at
        else:
            # LASTINPUTINFO may move backwards (including injected input).
            # Advance only for a forward DWORD sequence, including wrap.
            delta = (token - self._last_input) & 0xFFFFFFFF
            if 0 < delta < 0x80000000:
                if input_at < self._last_input_at:
                    self.reset()
                    return False
                self._changes.append(input_at)
                self._last_input = token
                self._last_input_at = input_at
        while self._changes and self._changes[0] <= now - 5.0:
            self._changes.popleft()
        accepted_age = now - self._last_input_at
        return 0 <= accepted_age < 3.0 and len(self._changes) >= 2

    def consume(self) -> None:
        """Require new activity after a granted postponement."""
        self._changes.clear()


class TimerState(str, Enum):
    STOPPED = "stopped"
    WORKING = "working"
    AFK_PAUSED = "afk_paused"
    FULLSCREEN_PAUSED = "fullscreen_paused"
    MANUAL_PAUSED = "manual_paused"
    BREAK_ACTIVE = "break_active"
    BREAK_READY = "break_ready"


class TimerEvent(str, Enum):
    WORK_DUE = "work_due"
    BREAK_DUE = "break_due"
    EYE_CARE_DUE = "eye_care_due"


@dataclass(frozen=True)
class TimerSnapshot:
    state: TimerState
    remaining_seconds: float
    flow_accumulated_seconds: int
    eye_care_elapsed_seconds: float
    worked_seconds: float = 0.0

    def update_resume(self) -> dict:
        """Keep the old updater/rollback schema; an old GUI safely stays stopped.

        A real STOP clears remaining/worked/flow, whereas this stopped envelope
        retains the frozen work cycle. New GUIs can therefore recover the pause.
        """
        return {"state": (TimerState.STOPPED if self.state == TimerState.MANUAL_PAUSED else self.state).value,
                "remaining_seconds": self.remaining_seconds,
                "flow_accumulated_seconds": self.flow_accumulated_seconds,
                "eye_care_elapsed_seconds": self.eye_care_elapsed_seconds,
                "worked_seconds": self.worked_seconds}

    @classmethod
    def from_update_resume(cls, value: dict) -> TimerSnapshot:
        state = TimerState(value["state"])
        if state == TimerState.STOPPED and any(value.get(key, 0) > 0 for key in
                                               ("remaining_seconds", "worked_seconds", "flow_accumulated_seconds")):
            state = TimerState.MANUAL_PAUSED
        return cls(state, value["remaining_seconds"], value["flow_accumulated_seconds"],
                   value["eye_care_elapsed_seconds"], value.get("worked_seconds", 0.0))


class TimerEngine:
    """Deterministyczny zegar runtime niezalezny od Tk i czasu sciennego."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self.clock = clock or time.monotonic
        self.state = TimerState.STOPPED
        self._deadline: float | None = None
        self._paused_remaining = 0.0
        self._last_observed = self.clock()
        self.flow_accumulated_seconds = 0
        self.eye_care_elapsed_seconds = 0.0
        self.worked_seconds = 0.0

    def start_work(self, seconds: int, *, reset_flow: bool = True, preserve_worked: bool = False) -> None:
        if not preserve_worked:
            self.worked_seconds = 0.0
        now = self.clock()
        self.state = TimerState.WORKING
        self._deadline = now + max(1, int(seconds))
        self._paused_remaining = 0.0
        self._last_observed = now
        if reset_flow:
            self.flow_accumulated_seconds = 0

    def stop(self) -> None:
        self.worked_seconds = 0.0
        self.state = TimerState.STOPPED
        self._deadline = None
        self._paused_remaining = 0.0
        self._last_observed = self.clock()
        self.flow_accumulated_seconds = 0

    def restart_after_system_return(self, seconds: int) -> None:
        """A real return starts a fresh cycle but never releases manual pause."""
        if self.state != TimerState.MANUAL_PAUSED:
            self.start_work(seconds)
            self.reset_eye_care()

    def change_work_interval(self, old_seconds: float, new_seconds: float) -> None:
        """Change the rhythm without restarting work or resuming a pause.

        The caller excludes explicit snoozes, whose chosen deadline is independent
        of the work interval. Flow extensions already granted remain in place.
        A shortened, elapsed interval becomes due on the next normal tick.
        """
        difference = float(new_seconds) - float(old_seconds)
        self._accrue_active(self.clock())
        if difference == 0:
            return
        if self.state == TimerState.WORKING and self._deadline is not None:
            self._deadline = max(self.clock(), self._deadline + difference)
        elif self.state in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED, TimerState.MANUAL_PAUSED}:
            self._paused_remaining = max(0.0, self._paused_remaining + difference)

    def begin_break(self, seconds: int) -> None:
        now = self.clock()
        self._accrue_active(now)
        self.state = TimerState.BREAK_ACTIVE
        self._deadline = now + max(1, int(seconds))
        self._paused_remaining = 0.0
        self._last_observed = now
    def mark_break_ready(self) -> None:
        self.state = TimerState.BREAK_READY
        self._deadline = None
        self._paused_remaining = 0.0
        self._last_observed = self.clock()

    def pause(self, state: TimerState, *, effective_at: float | None = None) -> None:
        if state not in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED}:
            raise ValueError("Nieprawidlowy stan pauzy timera.")
        if self.state != TimerState.WORKING:
            return
        now = self.clock()
        effective = now if effective_at is None else min(now, float(effective_at))
        if effective < self._last_observed:
            accrued_until = min(self._last_observed, self._deadline) if self._deadline is not None else self._last_observed
            self.worked_seconds = max(0.0, self.worked_seconds - max(0.0, accrued_until - effective))
            self.eye_care_elapsed_seconds = max(
                0.0,
                self.eye_care_elapsed_seconds - (self._last_observed - effective),
            )
        else:
            self._accrue_active(effective)
        self._paused_remaining = max(0.0, float(self._deadline or effective) - effective)
        self.state = state
        self._deadline = None
        self._last_observed = now

    def pause_work(self) -> None:
        """Only an explicit resume may release this pause, including AFK/Flow."""
        if self.state in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED}:
            self.state = TimerState.MANUAL_PAUSED
        elif self.state == TimerState.WORKING:
            self.pause(TimerState.AFK_PAUSED)
            self.state = TimerState.MANUAL_PAUSED

    def resume_work(self, *, delay_seconds: int | None = None, manual: bool = False) -> None:
        if self.state == TimerState.MANUAL_PAUSED:
            if not manual:
                return
        elif self.state not in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED}:
            return
        remaining = self._paused_remaining if delay_seconds is None else max(1, int(delay_seconds))
        now = self.clock()
        self.state = TimerState.WORKING
        self._deadline = now + max(0.0, remaining)
        self._paused_remaining = 0.0
        self._last_observed = now

    def postpone_work(self, seconds: int, maximum_total_seconds: int) -> int:
        if self.state != TimerState.WORKING or self._deadline is None:
            return 0
        allowance = max(0, int(maximum_total_seconds) - self.flow_accumulated_seconds)
        applied = min(max(0, int(seconds)), allowance)
        if applied <= 0:
            return 0
        now = self.clock()
        old_deadline = self._deadline
        new_deadline = old_deadline + applied
        if now >= new_deadline:
            return 0
        self._accrue_active(now)
        # A late tick clipped accrual at the old deadline. Once the extension is
        # granted, that elapsed interval was active work and is counted once.
        overdue = max(0.0, now - old_deadline)
        self.worked_seconds += overdue
        self.eye_care_elapsed_seconds += overdue
        self._deadline = new_deadline
        self._last_observed = now
        self.flow_accumulated_seconds += applied
        return applied

    @property
    def work_deadline(self) -> float | None:
        return self._deadline if self.state == TimerState.WORKING else None

    def tick(self) -> list[TimerEvent]:
        now = self.clock()
        events: list[TimerEvent] = []
        if self.state == TimerState.WORKING:
            self._accrue_active(now)
            while self.eye_care_elapsed_seconds >= 1200:
                self.eye_care_elapsed_seconds -= 1200
                events.append(TimerEvent.EYE_CARE_DUE)
            if self._deadline is not None and now >= self._deadline:
                events.append(TimerEvent.WORK_DUE)
        elif self.state == TimerState.BREAK_ACTIVE:
            self._last_observed = now
            if self._deadline is not None and now >= self._deadline:
                events.append(TimerEvent.BREAK_DUE)
        else:
            self._last_observed = now
        return events

    def remaining_seconds(self) -> int:
        if self.state in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED, TimerState.MANUAL_PAUSED}:
            return max(0, int(math.ceil(self._paused_remaining)))
        if self.state == TimerState.BREAK_READY:
            return 0
        if self._deadline is None:
            return 0
        return max(0, int(math.ceil(self._deadline - self.clock())))

    def reset_eye_care(self) -> None:
        self.eye_care_elapsed_seconds = 0.0

    def snapshot_before_absence(self, start: float | None) -> TimerSnapshot:
        return self.snapshot(observed_at=self._last_observed if start is None else start)

    def snapshot(self, *, observed_at: float | None = None) -> TimerSnapshot:
        now = self.clock()
        observed = now if observed_at is None else min(now, observed_at)
        self._accrue_active(observed)
        # Keep subsecond precision: repeated previews must not add time.
        remaining = self._paused_remaining if self.state in {
            TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED, TimerState.MANUAL_PAUSED,
        } else (max(0.0, self._deadline - observed) if self._deadline is not None else 0.0)
        return TimerSnapshot(
            state=self.state,
            remaining_seconds=remaining,
            flow_accumulated_seconds=self.flow_accumulated_seconds,
            eye_care_elapsed_seconds=self.eye_care_elapsed_seconds,
            worked_seconds=self.worked_seconds,
        )

    def restore(self, snapshot: TimerSnapshot) -> None:
        now = self.clock()
        self.state = snapshot.state
        self.flow_accumulated_seconds = max(0, int(snapshot.flow_accumulated_seconds))
        self.eye_care_elapsed_seconds = max(0.0, float(snapshot.eye_care_elapsed_seconds))
        self.worked_seconds = max(0.0, float(snapshot.worked_seconds))
        self._last_observed = now
        if snapshot.state in {TimerState.WORKING, TimerState.BREAK_ACTIVE}:
            self._deadline = now + max(0.0, float(snapshot.remaining_seconds))
            self._paused_remaining = 0.0
        elif snapshot.state in {TimerState.AFK_PAUSED, TimerState.FULLSCREEN_PAUSED, TimerState.MANUAL_PAUSED}:
            self._deadline = None
            self._paused_remaining = max(0.0, float(snapshot.remaining_seconds))
        else:
            self._deadline = None
            self._paused_remaining = 0.0

    def _accrue_active(self, observed: float) -> None:
        if self.state != TimerState.WORKING:
            self._last_observed = observed
            return
        active_until = min(observed, self._deadline) if self._deadline is not None else observed
        if active_until > self._last_observed:
            self.worked_seconds += active_until - self._last_observed
            self.eye_care_elapsed_seconds += active_until - self._last_observed
        self._last_observed = max(self._last_observed, observed)
