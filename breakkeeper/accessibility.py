from __future__ import annotations

import re


HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_BREAK_BACKGROUND = "#050505"
MIN_TEXT_CONTRAST = 4.5

# Najciemniejszy tekst używany na ekranie przerwy wyznacza bezpieczny próg
# dla konfigurowalnego tła. Pozostałe podstawowe teksty są jaśniejsze.
BREAK_FOREGROUND_COLORS = ("#777777", "#2ecc71")


def normalize_hex_color(value: object) -> str | None:
    candidate = str(value).strip() if isinstance(value, str) else ""
    if not HEX_COLOR_RE.fullmatch(candidate):
        return None
    return candidate.lower()


def relative_luminance(color: str) -> float:
    normalized = normalize_hex_color(color)
    if normalized is None:
        raise ValueError("Kolor musi mieć format #RRGGBB.")

    def linear_channel(pair: str) -> float:
        channel = int(pair, 16) / 255
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    red = linear_channel(normalized[1:3])
    green = linear_channel(normalized[3:5])
    blue = linear_channel(normalized[5:7])
    return (0.2126 * red) + (0.7152 * green) + (0.0722 * blue)


def contrast_ratio(first: str, second: str) -> float:
    light, dark = sorted((relative_luminance(first), relative_luminance(second)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


def validate_break_background(value: object) -> str:
    normalized = normalize_hex_color(value)
    if normalized is None:
        raise ValueError("Kolor tła musi mieć format #RRGGBB, na przykład #050505.")
    if any(contrast_ratio(normalized, foreground) < MIN_TEXT_CONTRAST for foreground in BREAK_FOREGROUND_COLORS):
        raise ValueError("Wybierz ciemniejszy kolor tła, aby wszystkie napisy pozostały czytelne.")
    return normalized


def safe_break_background(value: object) -> str:
    try:
        return validate_break_background(value)
    except ValueError:
        return DEFAULT_BREAK_BACKGROUND
