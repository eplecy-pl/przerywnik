"""Native layout of the editable, automatically sized share description."""
import datetime as dt
import unittest
from unittest import mock

import customtkinter as ctk
from breakkeeper.share_card import build_share_text
from test_status_panel import status_app
from test_view_readiness import invoke_tab, prepare_until
from test_stats_text_layout import reveal


def settle(root):
    root.after(350, root.quit)
    root.mainloop()


class ShareTextHeightTests(unittest.TestCase):
    def test_default_descriptions_fit_and_long_text_has_bounded_scroll(self):
        with status_app(screen=(1920, 1080), scale=1, prepare_settings=False) as app:
            app.root.geometry("660x820")
            prepare_until(app, lambda: "stats-overview" in app._prepared_views)
            invoke_tab(app.tabview, "Statystyki")
            with mock.patch.object(app, "_start_share_prepare"):
                app._show_stats_view("Udostępnij")
                settle(app.root)
                text = app.share_textbox._textbox
                iso = dt.date.today().isocalendar()
                week = f"{iso.year}-W{iso.week:02d}"
                for count in (0, 4):
                    snapshot = {"_share_week_key": week, "weekly": {week: {"breaks_completed": count, "minutes": 8}}}
                    value = build_share_text(snapshot, app.brand, "default")
                    self.assertIn("Polecam", value)
                    text.delete("1.0", "end")
                    text.insert("1.0", value)
                    settle(app.root)
                    self.assertEqual(text.get("1.0", "end-1c"), value)
                    first, last = text.yview()
                    self.assertAlmostEqual(first, 0.0, places=3)
                    self.assertAlmostEqual(last, 1.0, places=3)
                long_value = ("Długi własny opis z zachowaniem edycji. " * 200) + "KONIEC"
                text.delete("1.0", "end")
                text.insert("1.0", long_value)
                settle(app.root)
                self.assertEqual(text.get("1.0", "end-1c"), long_value)
                self.assertLessEqual(app.share_textbox.cget("height"), 320)
                self.assertLess(text.yview()[1], 1.0)
                text.see("end-1c")
                settle(app.root)
                self.assertAlmostEqual(text.yview()[1], 1.0, places=3)
                self.assertTrue(app.share_textbox.winfo_ismapped())
                self.assertTrue(app.stats_view_buttons["Udostępnij"].winfo_ismapped())
                controls = [child for group in app.share_actions.winfo_children()
                            for child in group.winfo_children() if isinstance(child, ctk.CTkButton)]
                buttons = {button.cget("text"): button for button in controls}
                for label in ("Zmień tekst", "Kopiuj tekst"):
                    self.assertTrue(reveal(app, buttons[label]), label)
