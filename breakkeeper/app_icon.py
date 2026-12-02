from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
ICON_GREEN = (22, 155, 80, 255)


def create_app_icon(size: int = 64) -> Image.Image:
    """Render the approved circle/pause geometry from the single product owner."""
    safe_size = max(16, int(size))
    render_size = max(256, safe_size * 4)
    factor = render_size / 256
    image = Image.new("RGBA", (render_size, render_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse(tuple(value * factor for value in (16, 16, 240, 240)), fill=ICON_GREEN)
    for left in (90, 140):
        draw.rounded_rectangle(
            tuple(value * factor for value in (left, 70, left + 26, 186)),
            radius=6 * factor, fill=(255, 255, 255, 255),
        )
    return image.resize((safe_size, safe_size), Image.Resampling.LANCZOS)


def export_app_icons(directory: Path) -> tuple[Path, Path]:
    """Export reusable assets without a second shape definition or SVG parser."""
    directory.mkdir(parents=True, exist_ok=True)
    png, ico = directory / "Przerywnik.png", directory / "Przerywnik.ico"
    image = create_app_icon(256)
    image.save(png, format="PNG")
    image.save(ico, format="ICO", sizes=[(size, size) for size in ICO_SIZES])
    return png, ico


def apply_window_icon(window) -> None:
    """Use public Tk/CTk methods, including the ICO that prevents CTk's delayed override."""
    from PIL import ImageTk
    from .app_paths import ASSETS_DIR

    root = window._root()
    photo = getattr(root, "_przerywnik_icon_photo", None)
    if photo is None:
        # A Tk image belongs to one interpreter and can serve all its windows.
        photo = ImageTk.PhotoImage(create_app_icon(64), master=root)
        root._przerywnik_icon_photo = photo
    window.iconphoto(True, photo)
    if os.name == "nt":
        window.iconbitmap(str(ASSETS_DIR / "Przerywnik.ico"))
