from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import warnings

from PIL import Image, ImageColor, ImageEnhance, ImageOps


MAX_SOURCE_BYTES = 12 * 1024 * 1024
MAX_SOURCE_PIXELS = 32_000_000
MAX_SOURCE_EDGE = 9000
# Even a white source stays dark enough for the break screen's #ff5555 text.
BACKGROUND_BRIGHTNESS = 0.16
ImageCacheKey = tuple[str, int, int, int, int, tuple[int, int, int]]


class ResizedImageCache:
    """Small LRU cache for expensive per-monitor background resizes."""

    def __init__(self, *, max_entries: int = 6, max_target_pixels: int = 40_000_000) -> None:
        self.max_entries = max(1, int(max_entries))
        self.max_target_pixels = max(1, int(max_target_pixels))
        self._items: OrderedDict[ImageCacheKey, tuple[Image.Image, int]] = OrderedDict()
        self._target_pixels = 0

    def clear(self) -> None:
        self._items.clear()
        self._target_pixels = 0

    def load_resized(
        self, path: str | Path, width: int, height: int, *, background_color: str = "#000000"
    ) -> Image.Image | None:
        """Return a cropped, opaque, once-dimmed background ready for display."""
        try:
            image_path = Path(path)
            target_width, target_height = int(width), int(height)
            cost = target_width * target_height
            if target_width <= 0 or target_height <= 0 or cost > self.max_target_pixels:
                return None
            base_color = ImageColor.getrgb(background_color)
            if len(base_color) != 3:
                return None
            stat = image_path.stat()
            normalized_path = str(image_path.resolve()).casefold()
        except (OSError, ValueError, TypeError, OverflowError):
            return None
        if not image_path.is_file() or stat.st_size > MAX_SOURCE_BYTES:
            return None

        key = (
            normalized_path,
            int(stat.st_mtime_ns),
            int(stat.st_size),
            target_width,
            target_height,
            base_color,
        )
        cached = self._items.pop(key, None)
        if cached is not None:
            self._items[key] = cached
            return cached[0]

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(image_path) as source:
                    source_width, source_height = source.size
                    if (
                        source_width <= 0
                        or source_height <= 0
                        or source_width > MAX_SOURCE_EDGE
                        or source_height > MAX_SOURCE_EDGE
                        or source_width * source_height > MAX_SOURCE_PIXELS
                    ):
                        return None
                    oriented = ImageOps.exif_transpose(source)
                    fitted = ImageOps.fit(
                        oriented.convert("RGBA"),
                        (target_width, target_height),
                        method=Image.Resampling.LANCZOS,
                    )
                    backdrop = Image.new("RGBA", fitted.size, (*base_color, 255))
                    composite = Image.alpha_composite(backdrop, fitted).convert("RGB")
                    resized = ImageEnhance.Brightness(composite).enhance(BACKGROUND_BRIGHTNESS)
        except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            return None

        self._drop_stale_path_entries(key[0], keep=key)
        if cost <= self.max_target_pixels:
            self._evict_for(cost)
            self._items[key] = (resized, cost)
            self._target_pixels += cost
        return resized

    def _drop_stale_path_entries(self, normalized_path: str, *, keep: ImageCacheKey) -> None:
        source_identity = keep[1:3]
        stale = [
            key
            for key in self._items
            if key[0] == normalized_path and key[1:3] != source_identity
        ]
        for key in stale:
            _image, cost = self._items.pop(key)
            self._target_pixels -= cost

    def _evict_for(self, incoming_pixels: int) -> None:
        while self._items and (
            len(self._items) >= self.max_entries
            or self._target_pixels + incoming_pixels > self.max_target_pixels
        ):
            _key, (_image, cost) = self._items.popitem(last=False)
            self._target_pixels -= cost
