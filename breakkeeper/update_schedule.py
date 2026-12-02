"""Persistent, restart-safe scheduling for automatic update checks."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import random
import tempfile
import time
from pathlib import Path
from typing import Callable


class UpdateSchedule:
    """Track the next automatic check; manual checks do not consult this class."""

    MAX_JITTER_SECONDS = 60 * 60
    FAILED_RETRY_SECONDS = 60 * 60

    def __init__(
        self,
        path: Path,
        clock: Callable[[], float | dt.datetime] = time.time,
        *,
        jitter_source: Callable[[], int] | None = None,
    ) -> None:
        self.path = Path(path)
        self.clock = clock
        self._jitter_source = jitter_source or (lambda: random.SystemRandom().randint(0, self.MAX_JITTER_SECONDS))

    def due(self) -> bool:
        state = self._read()
        return state is None or max(0, math.ceil(state["next_check_at"] - self._timestamp())) <= 0

    def remaining_seconds(self) -> int:
        state = self._read()
        if state is None:
            return 0
        now = self._timestamp()
        # A clock rollback must wait out the originally persisted deadline;
        # restart or rollback must never turn a recent check into a new GET.
        return max(0, math.ceil(state["next_check_at"] - now))

    def mark_checked(self, success: bool, interval_hours: int = 24) -> None:
        if isinstance(interval_hours, bool) or not isinstance(interval_hours, int) or not 1 <= interval_hours <= 168:
            raise ValueError("interval_hours must be an integer from 1 through 168")
        checked_at = self._timestamp()
        if success:
            jitter = self._jitter_source()
            if isinstance(jitter, bool) or not isinstance(jitter, int) or not 0 <= jitter <= self.MAX_JITTER_SECONDS:
                raise ValueError("jitter must be an integer from 0 through 3600")
            delay = interval_hours * 3600 + jitter
        else:
            jitter = 0
            delay = self.FAILED_RETRY_SECONDS
        self._write(
            {
                "schema_version": 1,
                "last_checked_at": checked_at,
                "next_check_at": checked_at + delay,
                "success": bool(success),
                "interval_hours": interval_hours,
                "jitter_seconds": jitter,
            }
        )

    def _timestamp(self) -> float:
        value = self.clock()
        if isinstance(value, dt.datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=dt.timezone.utc)
            return value.timestamp()
        timestamp = float(value)
        if not math.isfinite(timestamp):
            raise ValueError("clock must return a finite timestamp")
        return timestamp

    def _read(self) -> dict | None:
        try:
            if self.path.stat().st_size > 4096:
                return None
            value = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(value, dict) or value.get("schema_version") != 1:
                return None
            last = value.get("last_checked_at")
            next_check = value.get("next_check_at")
            if (
                isinstance(last, bool)
                or not isinstance(last, (int, float))
                or isinstance(next_check, bool)
                or not isinstance(next_check, (int, float))
                or not math.isfinite(float(last))
                or not math.isfinite(float(next_check))
                or next_check < last
            ):
                return None
            return {"last_checked_at": float(last), "next_check_at": float(next_check)}
        except (OSError, UnicodeError, json.JSONDecodeError, ValueError, TypeError):
            return None

    def _write(self, value: dict) -> None:
        encoded = (json.dumps(value, separators=(",", ":")) + "\n").encode("utf-8")
        temporary: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
