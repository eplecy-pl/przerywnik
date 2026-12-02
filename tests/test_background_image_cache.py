from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageChops, ImageDraw

from breakkeeper.image_cache import ResizedImageCache


class BackgroundImageCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "background.png"

    def test_portrait_cover_keeps_circle_round_and_crops_center(self) -> None:
        source = Image.new("RGB", (120, 360), "white")
        draw = ImageDraw.Draw(source)
        draw.rectangle((0, 0, 119, 100), fill="red")
        draw.rectangle((0, 260, 119, 359), fill="green")
        draw.ellipse((40, 160, 79, 199), fill="blue")
        source.save(self.path)
        before = self.path.read_bytes()
        result = ResizedImageCache().load_resized(self.path, 240, 120)
        self.assertEqual(result.size, (240, 120))
        self.assertEqual(result.mode, "RGB")
        self.assertEqual(result.getpixel((0, 0)), (40, 40, 40))
        red, _green, blue = result.split()
        bounds = ImageChops.subtract(blue, red).point(lambda v: 255 if v > 10 else 0).getbbox()
        self.assertIsNotNone(bounds)
        self.assertLessEqual(abs((bounds[2] - bounds[0]) - (bounds[3] - bounds[1])), 2)
        self.assertGreater(bounds[2] - bounds[0], 75)
        self.assertEqual(self.path.read_bytes(), before)

    def test_alpha_composited_on_base_before_single_dimming(self) -> None:
        source = Image.new("RGBA", (90, 30), (255, 0, 0, 0))
        source.paste((255, 255, 255, 128), (30, 0, 60, 30))
        source.paste((255, 0, 0, 255), (60, 0, 90, 30))
        source.save(self.path)
        cache = ResizedImageCache()
        result = cache.load_resized(self.path, 90, 30, background_color="#0000ff")
        self.assertEqual(result.getpixel((15, 15)), (0, 0, 40))
        self.assertEqual(result.getpixel((45, 15)), (20, 20, 40))
        self.assertEqual(result.getpixel((75, 15)), (40, 0, 0))
        self.assertIs(result, cache.load_resized(self.path, 90, 30, background_color="blue"))
        default = cache.load_resized(self.path, 90, 30)
        self.assertIsNot(default, result)
        self.assertEqual(default.getpixel((15, 15)), (0, 0, 0))
        self.assertEqual(default.getpixel((45, 15)), (20, 20, 20))

    def test_bright_pattern_is_dimmed_everywhere_and_readable(self) -> None:
        source = Image.new("RGB", (80, 80), "white")
        draw = ImageDraw.Draw(source)
        for x in range(0, 80, 10):
            draw.rectangle((x, 0, x + 4, 79), fill=(255, 230, 0))
        source.save(self.path)
        result = ResizedImageCache().load_resized(self.path, 160, 90)
        self.assertTrue(all(0 <= low <= high <= 40 for low, high in result.getextrema()))

        def luminance(rgb: tuple[int, int, int]) -> float:
            channels = [value / 255 for value in rgb]
            linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
            return sum(value * weight for value, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

        for text in ((255, 255, 255), (255, 85, 85), (68, 255, 68)):
            with self.subTest(text=text):
                self.assertGreaterEqual((luminance(text) + 0.05) / (luminance((40, 40, 40)) + 0.05), 4.5)

    def test_supported_formats_keep_source_bytes_and_exact_target_geometry(self) -> None:
        for extension, image_format in (("png", "PNG"), ("jpg", "JPEG"), ("webp", "WEBP"), ("bmp", "BMP")):
            with self.subTest(image_format=image_format):
                path = self.path.with_suffix("." + extension)
                source = Image.new("RGB", (35, 90), "white")
                ImageDraw.Draw(source).rectangle((10, 25, 25, 65), fill="navy")
                source.save(path, format=image_format)
                original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                result = ResizedImageCache().load_resized(path, 160, 90)
                self.assertIsNotNone(result)
                self.assertEqual(result.size, (160, 90))
                self.assertEqual(result.mode, "RGB")
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), original_hash)

    def test_exif_orientation_is_applied_before_cover(self) -> None:
        path = self.path.with_suffix(".jpg")
        source = Image.new("RGB", (80, 40), "red")
        source.paste("blue", (40, 0, 80, 40))
        exif = Image.Exif()
        exif[274] = 6
        source.save(path, exif=exif, quality=100, subsampling=0)
        before = path.read_bytes()
        result = ResizedImageCache().load_resized(path, 40, 80)
        top, bottom = result.getpixel((20, 10)), result.getpixel((20, 70))
        self.assertGreater(top[0], top[2] + 30)
        self.assertGreater(bottom[2], bottom[0] + 30)
        self.assertEqual(path.read_bytes(), before)

    def test_hit_decodes_once_and_changed_source_invalidates_all_variants(self) -> None:
        Image.new("RGBA", (20, 20), (255, 255, 255, 128)).save(self.path)
        cache = ResizedImageCache()
        with mock.patch("breakkeeper.image_cache.Image.open", wraps=Image.open) as opened:
            first = cache.load_resized(self.path, 40, 30)
            self.assertIs(first, cache.load_resized(self.path, 40, 30))
            self.assertEqual(opened.call_count, 1)
            other_base = cache.load_resized(self.path, 40, 30, background_color="white")
            self.assertEqual(opened.call_count, 2)
            Image.new("RGBA", (20, 20), (255, 0, 0, 255)).save(self.path)
            stat = self.path.stat()
            os.utime(self.path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
            changed = cache.load_resized(self.path, 40, 30)
            self.assertIsNot(first, changed)
            self.assertEqual(changed.getpixel((0, 0)), (40, 0, 0))
            self.assertEqual(len(cache._items), 1)
            self.assertIsNot(other_base, cache.load_resized(self.path, 40, 30, background_color="white"))

    def test_lru_pixel_budget_entries_and_clear(self) -> None:
        Image.new("RGB", (20, 20), "white").save(self.path)
        cache = ResizedImageCache(max_entries=2, max_target_pixels=300)
        first = cache.load_resized(self.path, 10, 10)
        second = cache.load_resized(self.path, 10, 15)
        self.assertIs(first, cache.load_resized(self.path, 10, 10))
        cache.load_resized(self.path, 10, 12)
        self.assertEqual(len(cache._items), 2)
        self.assertEqual(cache._target_pixels, 220)
        self.assertIsNot(second, cache.load_resized(self.path, 10, 15))
        self.assertLessEqual(cache._target_pixels, 300)
        cache.clear()
        self.assertEqual(cache._target_pixels, 0)
        self.assertEqual(len(cache._items), 0)

    def test_bad_paths_source_and_target_limits_return_none_before_decode(self) -> None:
        cache = ResizedImageCache(max_target_pixels=100)
        self.assertIsNone(cache.load_resized(self.path, 10, 10))
        self.assertIsNone(cache.load_resized(Path(self.directory.name), 10, 10))
        self.path.write_bytes(b"not-an-image")
        self.assertIsNone(cache.load_resized(self.path, 10, 10))
        Image.new("RGB", (20, 20), "white").save(self.path)
        with mock.patch("breakkeeper.image_cache.Image.open", wraps=Image.open) as opened:
            for width, height in ((0, 10), (-1, 10), (11, 10), (10**12, 10**12)):
                self.assertIsNone(cache.load_resized(self.path, width, height))
            with mock.patch("breakkeeper.image_cache.MAX_SOURCE_BYTES", 1):
                self.assertIsNone(cache.load_resized(self.path, 10, 10))
            self.assertIsNone(cache.load_resized(self.path, 10, 10, background_color="not-a-color"))
            self.assertEqual(opened.call_count, 0)
        for limit in ("MAX_SOURCE_PIXELS", "MAX_SOURCE_EDGE"):
            with self.subTest(limit=limit), mock.patch("breakkeeper.image_cache." + limit, 10):
                self.assertIsNone(cache.load_resized(self.path, 10, 10))
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 300):
            self.assertIsNone(cache.load_resized(self.path, 10, 10))  # Real Pillow warning at open.
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            self.assertIsNone(cache.load_resized(self.path, 10, 10))  # Real Pillow bomb error at open.


if __name__ == "__main__":
    unittest.main()
