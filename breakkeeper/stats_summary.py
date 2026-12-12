from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any


DEFAULT_WEEKLY_BREAK_GOAL = 20


@dataclass(frozen=True)
class RhythmLevel:
    threshold: int
    name: str
    note: str


RHYTHM_LEVELS = [
    RhythmLevel(0, "Start rytmu", "Najważniejsze: odpalić i nie negocjować z krzesłem."),
    RhythmLevel(12, "Pierwszy rytm", "To już wygląda jak coś, co może zostać na dłużej."),
    RhythmLevel(40, "Solidny reset", "Małe przerwy zaczynają robić większą robotę."),
    RhythmLevel(90, "Strażnik przerw", "Masz własny system przerywania siedzenia."),
    RhythmLevel(180, "Mistrz mikroruchu", "To już nie aplikacja. To rytuał pracy."),
    RhythmLevel(360, "Legenda wstawania", "Krzesło wie, że nie ma monopolu na Twój dzień."),
]


def current_period_keys(clock: dt.datetime | None = None) -> tuple[str, str, str]:
    date = (clock or dt.datetime.now()).date()
    week = date.isocalendar()
    return date.isoformat(), f"{week.year}-W{week.week:02d}", date.strftime("%Y-%m")


def last_seven_days(stats: dict[str, Any], clock: dt.datetime | None = None) -> list[dict[str, Any]]:
    """Return seven calendar-day buckets, retaining only recorded local history."""
    today = (clock or dt.datetime.now()).date()
    daily = stats.get("daily", {})
    result = []
    for offset in range(6, -1, -1):
        day = today - dt.timedelta(days=offset)
        values = daily.get(day.isoformat(), {}) if isinstance(daily, dict) else {}
        result.append({
            "date": day,
            "label": day.strftime("%a"),
            "breaks": int(values.get("breaks_completed", 0)) if isinstance(values, dict) else 0,
            "seconds": int(values.get("seconds", int(values.get("minutes", 0)) * 60)) if isinstance(values, dict) else 0,
        })
    return result


def bucket(stats: dict[str, Any], name: str, key: str) -> dict[str, int]:
    raw = stats.get(name, {}).get(key, {})
    if not isinstance(raw, dict):
        return {
            "breaks_started": 0,
            "breaks_completed": 0,
            "scheduled_breaks_completed": 0,
            "natural_breaks_completed": 0,
            "snoozes": 0,
            "minutes": 0,
            "seconds": 0,
        }
    seconds = int(raw.get("seconds", int(raw.get("minutes", 0)) * 60))
    return {
        "breaks_started": int(raw.get("breaks_started", 0)),
        "breaks_completed": int(raw.get("breaks_completed", 0)),
        "scheduled_breaks_completed": int(raw.get("scheduled_breaks_completed", raw.get("breaks_completed", 0))),
        "natural_breaks_completed": int(raw.get("natural_breaks_completed", 0)),
        "snoozes": int(raw.get("snoozes", 0)),
        "minutes": seconds // 60,
        "seconds": seconds,
    }


def rhythm_points(stats: dict[str, Any]) -> int:
    breaks = int(stats.get("total_breaks_completed", 0))
    seconds = int(stats.get("total_break_seconds", int(stats.get("total_break_minutes", 0)) * 60))
    minutes = seconds // 60
    best_streak = int(stats.get("best_break_day_streak", stats.get("best_streak", 0)))
    return breaks * 3 + minutes + best_streak * 6


def rhythm_level(points: int) -> tuple[RhythmLevel, RhythmLevel | None, float, int]:
    current = RHYTHM_LEVELS[0]
    next_level: RhythmLevel | None = None
    for index, level in enumerate(RHYTHM_LEVELS):
        if points >= level.threshold:
            current = level
            next_level = RHYTHM_LEVELS[index + 1] if index + 1 < len(RHYTHM_LEVELS) else None
    if not next_level:
        return current, None, 1.0, 0
    span = max(1, next_level.threshold - current.threshold)
    progress = min(1.0, max(0.0, (points - current.threshold) / span))
    return current, next_level, progress, max(0, next_level.threshold - points)


def dashboard_summary(
    stats: dict[str, Any],
    weekly_goal: int = DEFAULT_WEEKLY_BREAK_GOAL,
    clock: dt.datetime | None = None,
) -> dict[str, Any]:
    day_key, week_key, month_key = current_period_keys(clock)
    today = bucket(stats, "daily", day_key)
    week = bucket(stats, "weekly", week_key)
    month = bucket(stats, "monthly", month_key)
    goal = max(1, int(weekly_goal))
    week_completed = int(week["breaks_completed"])
    points = rhythm_points(stats)
    level, next_level, level_progress, points_left = rhythm_level(points)
    week_progress = min(1.0, week_completed / goal)
    started_raw = int(stats.get("total_breaks_started", 0))
    started = max(1, started_raw)
    scheduled_completed = int(stats.get("scheduled_breaks_completed", stats.get("total_breaks_completed", 0)))
    snoozes = int(stats.get("total_snoozes", 0))

    return {
        "today": today,
        "week": week,
        "month": month,
        "weekly_goal": goal,
        "week_progress": week_progress,
        "week_left": max(0, goal - week_completed),
        "points": points,
        "level_name": level.name,
        "level_note": level.note,
        "next_level_name": next_level.name if next_level else "",
        "level_progress": level_progress,
        "points_left": points_left,
        "completion_rate": min(1.0, scheduled_completed / started) if started_raw > 0 else 0.0,
        "snooze_ratio": snoozes / started,
        "break_day_streak": int(stats.get("break_day_streak", stats.get("current_streak", 0))),
        "best_break_day_streak": int(stats.get("best_break_day_streak", stats.get("best_streak", 0))),
        "insight": stats_insight(stats, today, week, goal),
    }


def stats_insight(stats: dict[str, Any], today: dict[str, int], week: dict[str, int], goal: int = DEFAULT_WEEKLY_BREAK_GOAL) -> str:
    streak = int(stats.get("break_day_streak", stats.get("current_streak", 0)))
    days_used = int(stats.get("days_used", 0))
    current_streak = int(stats.get("current_streak", 0))
    if today["breaks_completed"] == 0:
        if days_used > 1 and current_streak <= 1:
            return "Wracasz po przerwie? Spokojnie. Liczymy rytm od nowa, historia zostaje."
        return "Dzisiaj licznik jeszcze czeka. Pierwsza przerwa robi największą różnicę."
    if today["snoozes"] >= 3:
        return "Dzisiaj deadline wygrywa kilka rund. Wystarczy jedna prawdziwa przerwa, żeby odwrócić mecz."
    if streak >= 7:
        return "Passa tygodniowa trzyma rytm. To jest ten nudny fundament, który działa."
    if week["breaks_completed"] >= goal:
        return "Tygodniowy cel zrobiony. Teraz już tylko spokojnie utrzymuj rytm."
    if today["breaks_completed"] >= 3:
        return "Dzisiaj ciało dostało już kilka resetów. Małe, ale konkretne zwycięstwa."
    return "Dobry start dnia. Następna przerwa będzie łatwiejsza niż pierwsza."
