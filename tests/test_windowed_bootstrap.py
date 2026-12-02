"""Regressions for the actual no-console / optional-font startup failure."""
from __future__ import annotations

import importlib
import os
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import sys
import unittest
from unittest import mock


def entry_module():
    loader = SourceFileLoader("przerywnik_windowed_test", str(Path(__file__).resolve().parents[1] / "przerywnik.pyw"))
    module = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class WindowedBootstrapTests(unittest.TestCase):
    def test_console_streams_are_preserved(self):
        entry = entry_module()
        stdout, stderr = sys.stdout, sys.stderr
        entry.ensure_windowed_streams()
        self.assertIs(sys.stdout, stdout)
        self.assertIs(sys.stderr, stderr)

    def test_main_initializes_no_console_streams_before_optional_font_fallback(self):
        import customtkinter.windows.widgets.font as font
        entry = entry_module()
        previous_drawing = font.DrawEngine.preferred_drawing_method
        def startup(_args):
            # Exercise the real third-party import path that crashed compiled
            # EXE before Tk existed when AddFontResourceEx failed.
            font.DrawEngine.preferred_drawing_method = "font_shapes"
            importlib.reload(font)
            self.assertEqual(font.DrawEngine.preferred_drawing_method, "circle_shapes")
            sys.stdout.write("optional notice\n")
            sys.stderr.flush()
            return 0
        try:
            with (
                mock.patch.object(sys, "stdout", None),
                mock.patch.object(sys, "stderr", None),
                mock.patch.object(font.FontManager, "load_font", return_value=False),
                mock.patch.object(entry, "_run", side_effect=startup),
            ):
                try:
                    self.assertEqual(entry.main([]), 0)
                    self.assertEqual(sys.stdout.name, os.devnull)
                    self.assertEqual(sys.stderr.name, os.devnull)
                finally:
                    for stream in (sys.stdout, sys.stderr):
                        if stream is not None:
                            stream.close()
        finally:
            font.DrawEngine.preferred_drawing_method = previous_drawing


if __name__ == "__main__":
    unittest.main()
