from __future__ import annotations

import datetime as dt
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .app_icon import create_app_icon
from .app_paths import SHARE_DIR
from .brand_profile import BrandProfile
from .content_loader import read_content_json
from .logging_utils import log_error
from .polish_inflection import polish_plural, rest_duration


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    names = ["segoeuib.ttf", "arialbd.ttf"] if bold else ["segoeui.ttf", "arial.ttf"]
    for name in names:
        path = Path("C:/Windows/Fonts") / name
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default(size=size)


def _content() -> dict:
    data = read_content_json("ui.json").get("share", {})
    if not isinstance(data, dict) or not isinstance(data.get("card"), dict) or not data.get("templates"):
        raise ValueError("Nie można odczytać treści karty i postów (sekcja share w content/pl/ui.json).")
    return data


def _count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def _week_stats(stats: dict) -> tuple[int, int]:
    date = dt.datetime.now().date()
    week_key = stats.get("_share_week_key") or f"{date.isocalendar().year}-W{date.isocalendar().week:02d}"
    week = stats.get("weekly", {}).get(week_key, {})
    return _count(week.get("breaks_completed")), _count(week.get("seconds", _count(week.get("minutes")) * 60))


def _values(stats: dict) -> dict:
    weekly, seconds = _week_stats(stats)
    streak = _count(stats.get("break_day_streak", stats.get("current_streak", 0)))
    total = _count(stats.get("total_breaks_completed"))
    return {
        "weekly": weekly, "minutes": seconds // 60, "duration": rest_duration(seconds), "streak": streak, "total": total,
        "weekly_breaks": polish_plural(weekly, "przerwa", "przerwy", "przerw"),
        "days_noun": polish_plural(streak, "dzień", "dni", "dni"),
        "breaks_noun": polish_plural(total, "przerwa", "przerwy", "przerw"),
        "completed_noun": polish_plural(total, "ukończona", "ukończone", "ukończonych"),
        "times_noun": "raz" if weekly == 1 else "razy",
    }


def share_text_templates() -> list[dict[str, str]]:
    return [{"id": item["id"], "label": item["label"]} for item in _content()["templates"]]


def next_share_template(current_id: str = "default") -> str:
    options = [item["id"] for item in share_text_templates() if item["id"] != current_id]
    return random.choice(options) if options else current_id


def build_share_text(stats: dict, brand: BrandProfile, template_id: str = "default") -> str:
    templates = _content()["templates"]
    template = next((item for item in templates if item["id"] == template_id), templates[0])
    values = _values(stats)
    return template["zero_text" if values["weekly"] == 0 else "text"].format(**values)


def _wrap_pixels(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> list[str]:
    """Wrap at measured glyph widths, splitting even an unbroken large counter."""
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}".strip()
            if draw.textlength(candidate, font=font) <= width:
                line = candidate
                continue
            if line:
                lines.append(line)
                line = ""
            for char in word:
                if line and draw.textlength(line + char, font=font) > width:
                    lines.append(line)
                    line = ""
                line += char
        lines.append(line)
    return lines


def _block(draw, text, size, width, *, bold=False, spacing=10):
    font = _font(size, bold)
    lines = _wrap_pixels(draw, text, font, width)
    # Anchor lt uses the top of actual ink, independent of ascenders/descenders.
    heights = [draw.textbbox((0, 0), line or " ", font=font, anchor="lt")[3] for line in lines]
    return font, lines, heights, sum(heights) + spacing * max(0, len(lines) - 1), spacing


def _paint(draw, block, xy, color):
    font, lines, heights, _height, spacing = block
    x, y = xy
    for line, height in zip(lines, heights):
        draw.text((x, y), line, font=font, fill=color, anchor="lt")
        y += height + spacing


def render_share_card(stats: dict, brand: BrandProfile, theme: str = "light") -> Image.Image:
    """Single local renderer for both preview and exported PNG; never sends data."""
    content = _content()["card"]
    values = _values(stats)
    dark = theme == "dark"
    bg, fg, muted, accent, pill = (("#111A19", "#F5FAF7", "#CFDBD5", "#83E5B3", "#20332B") if dark else
                                  ("#F4F8F5", "#142B23", "#355347", "#116840", "#E2EDE6"))
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    width, left, inner = 1080, 76, 928
    headline = _block(measure, content["headline"], 50, inner, bold=True, spacing=12)
    subtitle = _block(measure, content["subtitle"], 33, inner, spacing=10)
    pills = [_block(measure, content[key].format(**values), 36, inner - 82, bold=True, spacing=9)
             for key in ("minutes", "streak", "total")]
    cta = _block(measure, content["cta"], 30, inner, spacing=9)
    url = _block(measure, content["url"], 43, inner, bold=True)
    y = 190
    headline_y = y
    y += headline[3] + 38
    subtitle_y = y
    y += subtitle[3] + 48
    pill_positions = []
    for block in pills:
        height = max(98, block[3] + 40)
        pill_positions.append((y, height))
        y += height + 16
    url_y = y + 44
    cta_y = url_y + url[3] + 22
    height = max(1080, cta_y + cta[3] + 76)
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    icon = create_app_icon(64)
    img.paste(icon, (left, 60), icon)
    brand_text = f"{content['app_name']} {content['byline']}"
    brand_block = _block(draw, brand_text, 39, inner - 84, bold=True)
    _paint(draw, brand_block, (left + 80, 75), fg)
    _paint(draw, headline, (left, headline_y), fg)
    _paint(draw, subtitle, (left, subtitle_y), muted)
    for block, (top, box_height) in zip(pills, pill_positions):
        draw.rounded_rectangle((left, top, width - left, top + box_height), radius=24, fill=pill)
        draw.ellipse((left + 24, top + 39, left + 36, top + 51), fill=accent)
        _paint(draw, block, (left + 56, top + (box_height - block[3]) // 2), fg)
    _paint(draw, url, (left, url_y), accent)
    _paint(draw, cta, (left, cta_y), muted)
    return img


def export_share_card(stats: dict, brand: BrandProfile, theme: str = "light", *, image: Image.Image | None = None) -> Path:
    """Save the preview image when supplied, preserving its frozen stats/theme."""
    SHARE_DIR.mkdir(parents=True, exist_ok=True)
    rendered = image if image is not None else render_share_card(stats, brand, theme)
    path = SHARE_DIR / f"przerywnik-{dt.datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.png"
    try:
        rendered.save(path, format="PNG")
    except Exception as exc:
        log_error("Nie udało się wyeksportować karty", exc)
        raise
    return path
