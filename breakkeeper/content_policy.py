from __future__ import annotations

from typing import Any


FIRST_BRAND_MATERIAL_BREAK = 6


def brand_material_due(
    breaks_started: Any,
    frequency: Any,
    *,
    first_break: int = FIRST_BRAND_MATERIAL_BREAK,
) -> bool:
    """Return True only for one bounded, predictable material slot.

    ``frequency`` is the single owner for local, remote, educational and
    promotional brand materials. A value of 0 disables the slot entirely.
    """

    try:
        started = max(0, int(breaks_started))
    except (TypeError, ValueError):
        started = 0
    try:
        every = max(0, int(frequency))
    except (TypeError, ValueError):
        every = 0
    first = max(1, int(first_break))
    if every == 0 or started < first:
        return False
    return (started - first) % every == 0
