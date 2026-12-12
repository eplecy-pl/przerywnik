from __future__ import annotations

import datetime as dt
import json
import os
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable

from .app_paths import USER_STATS_FILE
from .local_data_recovery import local_file_exists, preserve_invalid_file
from .logging_utils import log_error
from .milestones import ACHIEVEMENT_CATALOG, RECOGNIZED_MILESTONE_IDS, unlocked_milestone_ids


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def today_str() -> str:
    return dt.date.today().isoformat()


DEFAULT_STATS: dict[str, Any] = {
    "version": 2,
    "first_run_at": "",
    "last_used_date": "",
    "days_used": 0,
    "current_streak": 0,
    "best_streak": 0,
    "last_break_date": "",
    "days_with_breaks": 0,
    "break_day_streak": 0,
    "best_break_day_streak": 0,
    "total_breaks_started": 0,
    "total_breaks_completed": 0,
    "scheduled_breaks_completed": 0,
    "natural_breaks_completed": 0,
    "total_work_returns": 0,
    "total_snoozes": 0,
    "max_consecutive_snoozes": 0,
    "current_snooze_streak": 0,
    "total_break_minutes": 0,
    "first_break_seconds": 0,
    "total_break_seconds": 0,
    "last_break_completed_at": "",
    "last_opened_at": "",
    "milestone_ids_shown": [],
    "achievement_ids_unlocked": [],
    "milestone_earned_dates": {},
    "exported_share_cards": 0,
    "daily": {},
    "weekly": {},
    "monthly": {},
}


INT_FIELDS = {
    "version",
    "days_used",
    "current_streak",
    "best_streak",
    "days_with_breaks",
    "break_day_streak",
    "best_break_day_streak",
    "total_breaks_started",
    "total_breaks_completed",
    "scheduled_breaks_completed",
    "natural_breaks_completed",
    "total_work_returns",
    "total_snoozes",
    "max_consecutive_snoozes",
    "current_snooze_streak",
    "total_break_minutes",
    "first_break_seconds",
    "total_break_seconds",
    "exported_share_cards",
}
STRING_FIELDS = {"first_run_at", "last_used_date", "last_break_date", "last_break_completed_at", "last_opened_at"}
PERIOD_FIELDS = {"daily", "weekly", "monthly"}
# Counts and durations beyond signed int64 are corrupt local data, not usable history.
MAX_STAT_VALUE = 2**63 - 1


def coerce_int(value: Any, default: int = 0) -> int:
    try:
        result = max(0, int(value))
    except (TypeError, ValueError):
        return default
    if result > MAX_STAT_VALUE:
        raise OverflowError("Licznik statystyk przekracza obsługiwany zakres.")
    return result


def normalize_periods(raw: Any) -> dict[str, dict[str, int]]:
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, dict[str, int]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict):
            continue
        clean[str(key)] = {
            "breaks_started": coerce_int(value.get("breaks_started")),
            "breaks_completed": coerce_int(value.get("breaks_completed")),
            "scheduled_breaks_completed": coerce_int(
                value.get("scheduled_breaks_completed", value.get("breaks_completed"))
            ),
            "natural_breaks_completed": coerce_int(value.get("natural_breaks_completed")),
            "snoozes": coerce_int(value.get("snoozes")),
            "minutes": coerce_int(value.get("minutes")),
            "seconds": coerce_int(value.get("seconds", coerce_int(value.get("minutes")) * 60)),
        }
    return clean


def normalize_stats(raw: Any) -> dict[str, Any]:
    data = deepcopy(DEFAULT_STATS)
    if not isinstance(raw, dict):
        return data
    for key, value in raw.items():
        if key in INT_FIELDS:
            data[key] = coerce_int(value, int(DEFAULT_STATS.get(key, 0)))
        elif key in STRING_FIELDS:
            data[key] = str(value) if isinstance(value, str) else ""
        elif key == "milestone_ids_shown":
            data[key] = _normalize_ids(value)
        elif key == "achievement_ids_unlocked":
            data[key] = _normalize_ids(value)
        elif key == "milestone_earned_dates":
            data[key] = _normalize_milestone_dates(value)
        elif key in PERIOD_FIELDS:
            data[key] = normalize_periods(value)
    if "total_break_seconds" not in raw:
        data["total_break_seconds"] = coerce_int(data["total_break_minutes"] * 60)
    data["total_break_minutes"] = data["total_break_seconds"] // 60
    data["best_break_day_streak"] = max(data["best_break_day_streak"], data["break_day_streak"])
    data["max_consecutive_snoozes"] = max(
        data["max_consecutive_snoozes"],
        data["current_snooze_streak"],
    )
    if "scheduled_breaks_completed" not in raw:
        data["scheduled_breaks_completed"] = min(
            data["total_breaks_started"],
            data["total_breaks_completed"],
        )
    data["version"] = 2
    return data


def _normalize_ids(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(str(item) for item in value if str(item).strip()))


def _normalize_milestone_dates(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    valid = {}
    known = RECOGNIZED_MILESTONE_IDS
    for milestone_id, earned_date in value.items():
        if not isinstance(milestone_id, str) or milestone_id not in known or not isinstance(earned_date, str):
            continue
        try:
            dt.date.fromisoformat(earned_date)
        except ValueError:
            continue
        valid[milestone_id] = earned_date
    return valid


class StatsStore:
    SAVE_RETRY_INTERVAL_SECONDS = 30.0

    def __init__(
        self,
        path: Path = USER_STATS_FILE,
        clock: Callable[[], dt.datetime] | None = None,
        retry_clock: Callable[[], float] | None = None,
        *,
        read_only: bool = False,
    ) -> None:
        self.path = path
        self.read_only = read_only
        self.clock = clock or dt.datetime.now
        self.retry_clock = retry_clock or time.monotonic
        self.save_error = ""
        self._last_save_failure_at: float | None = None
        self.recovery_path: Path | None = None
        self.recovery_notice = ""
        self._newly_unlocked_ids: set[str] = set()
        self.data = self._load()
        if not self.read_only:
            self._migrate_achievement_ids()
        self.was_first_run = not bool(self.data.get("first_run_at"))
        if not self.read_only:
            self.mark_app_opened()

    def snapshot(self) -> dict[str, Any]:
        result = deepcopy(self.data)
        # This is an in-memory delivery queue. Reading a snapshot never consumes it.
        result["newly_unlocked_ids"] = [
            milestone_id
            for milestone_id in (item.id for item in ACHIEVEMENT_CATALOG)
            if milestone_id in self._newly_unlocked_ids
        ]
        return result

    def _migrate_achievement_ids(self) -> None:
        known_shown = set(self.data["milestone_ids_shown"]) & RECOGNIZED_MILESTONE_IDS
        proven = unlocked_milestone_ids(self.data)
        merged = list(dict.fromkeys((*self.data["achievement_ids_unlocked"], *known_shown, *proven)))
        self.data["achievement_ids_unlocked"] = merged

    def _refresh_achievement_ids(self) -> None:
        already = set(self.data["achievement_ids_unlocked"])
        earned = unlocked_milestone_ids(self.data)
        newly_earned = earned - already
        self._newly_unlocked_ids.update(newly_earned)
        earned_dates = self.data.setdefault("milestone_earned_dates", {})
        earned_date = self._today_str()
        for milestone_id in newly_earned:
            earned_dates.setdefault(milestone_id, earned_date)
        self.data["achievement_ids_unlocked"] = list(dict.fromkeys((*already, *earned)))

    def mark_app_opened(self) -> None:
        self._assert_writable()
        current_day = self._today_str()
        if not self.data["first_run_at"]:
            self.data["first_run_at"] = self._now_iso()
        self.data["last_opened_at"] = self._now_iso()
        self._touch_day(current_day)
        self.save()

    def mark_break_started(self) -> None:
        self._assert_writable()
        self.data["total_breaks_started"] += 1
        self._touch_periods(started=1)
        self.save()

    def mark_break_completed(self, break_seconds: int) -> bool:
        self._assert_writable()
        if self.data["scheduled_breaks_completed"] >= self.data["total_breaks_started"]:
            return False
        seconds = max(1, int(break_seconds))
        if not self.data["total_breaks_completed"]:
            self.data["first_break_seconds"] = seconds
        self.data["total_breaks_completed"] += 1
        self.data["scheduled_breaks_completed"] += 1
        self.data["total_break_seconds"] += seconds
        self.data["total_break_minutes"] = self.data["total_break_seconds"] // 60
        self.data["current_snooze_streak"] = 0
        self.data["last_break_completed_at"] = self._now_iso()
        self._touch_day(self._today_str())
        self._touch_break_day(self._today_str())
        self._touch_periods(completed=1, scheduled_completed=1, seconds=seconds)
        self.save()
        return True

    def mark_work_return(self) -> None:
        """Count the explicit/automatic transition after a completed break."""
        self._assert_writable()
        self.data["total_work_returns"] += 1
        self.save()

    def mark_natural_break_completed(self, break_seconds: int) -> None:
        self._assert_writable()
        seconds = max(1, int(break_seconds))
        if not self.data["total_breaks_completed"]:
            self.data["first_break_seconds"] = seconds
        self.data["total_breaks_completed"] += 1
        self.data["natural_breaks_completed"] += 1
        self.data["total_work_returns"] += 1
        self.data["total_break_seconds"] += seconds
        self.data["total_break_minutes"] = self.data["total_break_seconds"] // 60
        self.data["current_snooze_streak"] = 0
        self.data["last_break_completed_at"] = self._now_iso()
        self._touch_day(self._today_str())
        self._touch_break_day(self._today_str())
        self._touch_periods(completed=1, natural_completed=1, seconds=seconds)
        self.save()

    def mark_snooze(self) -> None:
        self._assert_writable()
        self.data["total_snoozes"] += 1
        self.data["current_snooze_streak"] += 1
        self.data["max_consecutive_snoozes"] = max(
            self.data["max_consecutive_snoozes"],
            self.data["current_snooze_streak"],
        )
        self._touch_day(self._today_str())
        self._touch_periods(snoozes=1)
        self.save()

    def mark_share_exported(self) -> None:
        self._assert_writable()
        self.data["exported_share_cards"] += 1
        self.save()

    def mark_milestone_seen(self, milestone_id: str) -> None:
        self._assert_writable()
        if milestone_id not in self.data["milestone_ids_shown"]:
            self.data["milestone_ids_shown"].append(milestone_id)
        # Suppress repeated display in this process, retaining the delivery delta
        # until this acknowledgement is durably written (including a later retry).
        self.save()

    def reset(self) -> None:
        self._assert_writable()
        self.data = deepcopy(DEFAULT_STATS)
        self._newly_unlocked_ids.clear()
        self.mark_app_opened()

    def _touch_day(self, current_day: str) -> None:
        last_day = self.data.get("last_used_date", "")
        if last_day == current_day:
            return

        self.data["days_used"] += 1
        if last_day:
            try:
                gap = (dt.date.fromisoformat(current_day) - dt.date.fromisoformat(last_day)).days
            except ValueError:
                gap = 99
            self.data["current_streak"] = self.data["current_streak"] + 1 if gap == 1 else 1
        else:
            self.data["current_streak"] = 1
        self.data["best_streak"] = max(self.data["best_streak"], self.data["current_streak"])
        self.data["last_used_date"] = current_day

    def _touch_break_day(self, current_day: str) -> None:
        last_day = self.data.get("last_break_date", "")
        if last_day == current_day:
            return

        self.data["days_with_breaks"] += 1
        if last_day:
            try:
                gap = (dt.date.fromisoformat(current_day) - dt.date.fromisoformat(last_day)).days
            except ValueError:
                gap = 99
            self.data["break_day_streak"] = self.data["break_day_streak"] + 1 if gap == 1 else 1
        else:
            self.data["break_day_streak"] = 1
        self.data["best_break_day_streak"] = max(self.data["best_break_day_streak"], self.data["break_day_streak"])
        self.data["last_break_date"] = current_day

    def _touch_periods(
        self,
        started: int = 0,
        completed: int = 0,
        scheduled_completed: int = 0,
        natural_completed: int = 0,
        snoozes: int = 0,
        seconds: int = 0,
    ) -> None:
        date = self._today_date()
        week_key = f"{date.isocalendar().year}-W{date.isocalendar().week:02d}"
        month_key = date.strftime("%Y-%m")
        for bucket_name, key in (("daily", date.isoformat()), ("weekly", week_key), ("monthly", month_key)):
            bucket = self.data[bucket_name].setdefault(
                key,
                {
                    "breaks_started": 0,
                    "breaks_completed": 0,
                    "scheduled_breaks_completed": 0,
                    "natural_breaks_completed": 0,
                    "snoozes": 0,
                    "minutes": 0,
                    "seconds": 0,
                },
            )
            bucket["breaks_started"] += started
            bucket["breaks_completed"] += completed
            bucket["scheduled_breaks_completed"] = bucket.get("scheduled_breaks_completed", 0) + scheduled_completed
            bucket["natural_breaks_completed"] = bucket.get("natural_breaks_completed", 0) + natural_completed
            bucket["snoozes"] += snoozes
            bucket["seconds"] = bucket.get("seconds", bucket.get("minutes", 0) * 60) + seconds
            bucket["minutes"] = bucket["seconds"] // 60

    def _now(self) -> dt.datetime:
        return self.clock()

    def _now_iso(self) -> str:
        return self._now().isoformat(timespec="seconds")

    def _today_date(self) -> dt.date:
        return self._now().date()

    def _today_str(self) -> str:
        return self._today_date().isoformat()

    def _load(self) -> dict[str, Any]:
        data = deepcopy(DEFAULT_STATS)
        if not local_file_exists(self.path):
            return data
        original = self.path.read_bytes()
        try:
            raw = json.loads(original.decode("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("Plik statystyk musi zawierać obiekt JSON.")
            data = normalize_stats(raw)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, OverflowError) as exc:
            if self.read_only:
                raise ValueError("Statystyki wymagają odzyskania przed aktualizacją.") from exc
            log_error("Nie udało się odczytać statystyk", exc)
            self.recovery_path = preserve_invalid_file(self.path, original)
            self.recovery_notice = f"Uszkodzony plik statystyk zachowano w kopii: {self.recovery_path}"
        return data

    def _assert_writable(self) -> None:
        if self.read_only:
            raise RuntimeError("Profil oczekuje na zatwierdzenie aktualizacji.")

    def save(self, *, force: bool = False) -> bool:
        self._assert_writable()
        self._refresh_achievement_ids()
        attempt_at = self.retry_clock()
        if self.save_error:
            if not force and (
                self._last_save_failure_at is not None
                and attempt_at - self._last_save_failure_at < self.SAVE_RETRY_INTERVAL_SECONDS
            ):
                return False

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            was_already_failing = bool(self.save_error)
            self.save_error = str(exc).strip() or type(exc).__name__
            self._last_save_failure_at = self.retry_clock()
            if not was_already_failing:
                try:
                    log_error("Nie udało się zapisać statystyk; ponowienie nastąpi po przerwie.", exc)
                except Exception:
                    pass
            return False

        self.save_error = ""
        self._last_save_failure_at = None
        self._newly_unlocked_ids.difference_update(self.data["milestone_ids_shown"])
        return True

    def retry_pending_save(self) -> bool:
        if not self.save_error:
            return True
        return self.save()
