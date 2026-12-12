import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from breakkeeper import ui
from breakkeeper.image_cache import ResizedImageCache


class BreakAssetCacheTests(unittest.TestCase):
    def test_logo_cache_tracks_file_and_monitor_width(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'logo.png'
            Image.new('RGBA', (120, 60), (30, 80, 120, 200)).save(path)
            app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
            app.brand = SimpleNamespace(logo_file='logo.png')
            app.root = mock.Mock()
            with mock.patch('breakkeeper.break_view.ASSETS_DIR', Path(directory)), \
                    mock.patch.object(ui.ImageTk, 'PhotoImage', side_effect=lambda image, **kw: object()) as photo:
                first = app._break_footer_logo(90)
                self.assertIs(first, app._break_footer_logo(90))
                second = app._break_footer_logo(100)
                self.assertIsNot(first, second)
                original_stat = path.stat()
                os.utime(path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 1_000_000_000))
                self.assertIsNot(second, app._break_footer_logo(100))
                self.assertEqual(photo.call_count, 3)

    def test_preparation_uses_primary_monitor_and_background_cache_key(self):
        with tempfile.TemporaryDirectory() as directory:
            background = Path(directory) / 'background.png'
            Image.new('RGB', (30, 30), 'white').save(background)
            app = ui.BreakEnforcerApp.__new__(ui.BreakEnforcerApp)
            app.root = mock.Mock()
            app.config = {'appearance': {'show_brand_footer': True, 'background_image': str(background)}}
            app._break_background_cache = ResizedImageCache()
            app._break_bg_color = lambda: '#050505'
            app._break_footer_logo = mock.Mock()
            monitors = [SimpleNamespace(width=800, height=600), SimpleNamespace(width=1920, height=1080)]
            with mock.patch('breakkeeper.break_view.get_safe_monitors', return_value=monitors), \
                    mock.patch('breakkeeper.break_view.is_primary_monitor', side_effect=lambda m, i, ms: i == 1):
                app._prepare_break_assets()
                app._break_footer_logo.assert_called_once_with(ui.break_layout_metrics(monitors[1])['footer_logo_width'])
                cache = app._break_background_cache
                first = cache.load_resized(background, 800, 600, background_color='#050505')
                self.assertIs(first, cache.load_resized(background, 800, 600, background_color='#050505'))
                self.assertIsNot(first, cache.load_resized(background, 800, 600, background_color='#f4f6f4'))
                self.assertIsNot(first, cache.load_resized(background, 801, 600, background_color='#050505'))


if __name__ == '__main__':
    unittest.main()
