"""Polish integer noun forms shared by local statistics and social copy."""
from __future__ import annotations


def polish_plural(value: int, singular: str, few: str, many: str) -> str:
    number = abs(int(value))
    if number == 1:
        return singular
    if 2 <= number % 10 <= 4 and not 12 <= number % 100 <= 14:
        return few
    return many
