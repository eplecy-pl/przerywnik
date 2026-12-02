from pathlib import Path
import unittest

from PIL import Image

from breakkeeper.app_icon import ICO_SIZES, create_app_icon


class ProductIconTests(unittest.TestCase):
    def test_packaged_assets_match_the_generator_and_all_windows_sizes(self):
        assets = Path(__file__).resolve().parents[1] / "assets"
        with Image.open(assets / "Przerywnik.png") as png:
            self.assertEqual(png.convert("RGBA").tobytes(), create_app_icon(256).tobytes())
        with Image.open(assets / "Przerywnik.ico") as ico:
            self.assertEqual(ico.ico.sizes(), {(size, size) for size in ICO_SIZES})
            for size in ICO_SIZES:
                image = ico.ico.getimage((size, size)).convert("RGBA")
                self.assertEqual(image.getpixel((0, 0))[3], 0)
                red, green, blue, _ = image.getpixel((size // 2, size // 2))
                self.assertGreater(green - red, 60)
                self.assertGreater(green - blue, 35)
                for x in (103, 153):
                    self.assertGreater(min(image.getpixel((int(size * x / 256), size // 2))[:3]), 235)
