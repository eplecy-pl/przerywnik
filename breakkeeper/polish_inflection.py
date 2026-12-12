"""Polish integer noun forms shared by local statistics and social copy."""
from __future__ import annotations


def polish_plural(value: int, singular: str, few: str, many: str) -> str:
    number = abs(int(value))
    if number == 1:
        return singular
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return few
    return many


def break_count(count: int) -> str:
    return f"{count} {polish_plural(count, 'przerwa', 'przerwy', 'przerw')}"


def day_count(count: int) -> str:
    return f"{count} {polish_plural(count, 'dzień', 'dni', 'dni')}"


def rest_duration(seconds: int) -> str:
    minutes, remainder = divmod(seconds, 60)
    if not remainder:
        return f"{minutes} min"
    return f"{minutes} min {remainder} s" if minutes else f"{remainder} s"
