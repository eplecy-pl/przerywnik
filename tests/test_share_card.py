from __future__ import annotations

import datetime as dt
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from breakkeeper.brand_profile import BrandProfile
from breakkeeper import share_card as share
from breakkeeper import content_loader


def stats(count=15):
    date = dt.date.today().isocalendar()
    return {"weekly": {f"{date.year}-W{date.week:02d}": {"breaks_completed": count, "minutes": count}},
            "break_day_streak": count, "total_breaks_completed": count}


class ShareCardTests(unittest.TestCase):
    def test_short_break_uses_seconds_in_card_and_description(self):
        data = stats(1)
        week = next(iter(data["weekly"].values()))
        for seconds, expected in ((20, "20 s"), (80, "1 min 20 s"), (120, "2 min")):
            week.update(seconds=seconds, minutes=seconds // 60)
            self.assertIn(expected, share.build_share_text(data, self.brand))
            card = share._content()["card"]["minutes"].format(**share._values(data))
            self.assertIn(expected, card)

    def setUp(self):
        self.brand = BrandProfile({"app_name": "Przerywnik", "brand_name": "eplecy.pl"})

    def test_share_content_uses_existing_ui_bundle_and_language_fallback(self):
        original = content_loader.read_content_json("ui.json")
        expected = share.build_share_text(stats(), self.brand)
        self.assertEqual(len(original["share"]["templates"]), 7)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pl").mkdir()
            (root / "de").mkdir()
            (root / "pl/ui.json").write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
            # An unsupported schema must use the valid packaged Polish source.
            (root / "de/ui.json").write_text(json.dumps({"schema_version": 0, "language": "de", "share": {}}), encoding="utf-8")
            with mock.patch.object(share, "read_content_json", side_effect=lambda filename:
                    content_loader.read_content_json(filename, "de", root)) as read:
                self.assertEqual(share.build_share_text(stats(), self.brand), expected)
                self.assertEqual(share.render_share_card(stats(), self.brand).width, 1080)
                self.assertTrue(all(call.args == ("ui.json",) for call in read.call_args_list))

    def test_invalid_ui_schema_or_missing_share_section_fails_clearly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pl").mkdir()
            for payload in ({"schema_version": 0, "language": "pl", "share": {}},
                            {"schema_version": 1, "language": "pl", "strings": {}},
                            {"schema_version": 1, "language": "pl", "share": []}):
                (root / "pl/ui.json").write_text(json.dumps(payload), encoding="utf-8")
                with mock.patch.object(share, "read_content_json", side_effect=lambda filename:
                        content_loader.read_content_json(filename, "pl", root)):
                    with self.assertRaisesRegex(ValueError, "sekcja share"):
                        share.build_share_text(stats(), self.brand)

    def test_polish_counts_in_card_and_all_posts(self):
        for count, noun, completed in [(0, "przerw", "ukończonych"), (1, "przerwa", "ukończona"),
                (2, "przerwy", "ukończone"), (5, "przerw", "ukończonych"),
                (12, "przerw", "ukończonych"), (13, "przerw", "ukończonych"),
                (14, "przerw", "ukończonych"), (21, "przerw", "ukończonych"),
                (22, "przerwy", "ukończone"), (82, "przerwy", "ukończone")]:
            with self.subTest(count=count):
                values = share._values(stats(count))
                self.assertEqual(values["weekly_breaks"], noun)
                self.assertEqual(values["completed_noun"], completed)
                self.assertEqual(values["days_noun"], "dzień" if count == 1 else "dni")
                for template in share.share_text_templates():
                    text = share.build_share_text(stats(count), self.brand, template["id"])
                    self.assertNotIn("{", text)
                    self.assertIn("eplecy.pl/przerywnik", text)

    def test_default_text_and_zero_text(self):
        expected = ("15 przerw w tym tygodniu (15 min bez gapienia się w monitor).\n\n"
                    "Zamiast kolejnego powiadomienia, które łatwo zignorować, mój komputer po prostu "
                    "wrzuca na chwilę przerwę na ekran i czeka, aż wrócę.\n\n"
                    "Darmowa apka na Windows (bez konta): eplecy.pl/przerywnik\n\nPolecam")
        self.assertEqual(share.build_share_text(stats(), self.brand), expected)
        expected_zero = ("Mam całkiem niezły sposób na oderwanie się od ekranu.\n\n"
                         "Zamiast kolejnego powiadomienia, które łatwo zignorować, mój komputer po prostu "
                         "wrzuca na chwilę przerwę na ekran i czeka, aż wrócę.\n\n"
                         "Darmowa apka na Windows (bez konta): eplecy.pl/przerywnik\n\nPolecam")
        self.assertEqual(share.build_share_text(stats(0), self.brand), expected_zero)
        for template in share.share_text_templates():
            for count in (0, 1, 22):
                text = share.build_share_text(stats(count), self.brand, template["id"])
                self.assertEqual(text.split("\n\n")[-1], "Polecam")
                if count == 0:
                    self.assertNotIn("{", text)


    def test_template_selection_never_immediately_repeats(self):
        templates = share.share_text_templates()
        self.assertEqual(len(templates), 7)
        for template in templates:
            self.assertNotEqual(share.next_share_template(template["id"]), template["id"])

    def test_pixel_wrap_preserves_large_unbroken_counters(self):
        draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
        font = share._font(36)
        text = str(10**200)
        lines = share._wrap_pixels(draw, text, font, 846)
        self.assertEqual("".join(lines), text)
        self.assertTrue(all(draw.textlength(line, font=font) <= 846 for line in lines))

    def test_all_ink_stays_in_blocks_and_preview_export_agree(self):
        original = share._paint
        for count in (0, 1, 82, 10**9, 10**200):
            rectangles = []
            def record(draw, block, xy, color):
                x, y = xy
                font, lines, heights, height, spacing = block
                self.assertGreaterEqual(x, 0)
                rectangles.append((y, y + height))
                for line in lines:
                    self.assertLessEqual(x + draw.textlength(line, font=font), 1004)
                original(draw, block, xy, color)
            with mock.patch.object(share, "_paint", side_effect=record):
                image = share.render_share_card(stats(count), self.brand)
            self.assertEqual(image.getpixel((0, 0)), (244, 248, 245))
            self.assertEqual(image.width, 1080)
            icon = share.create_app_icon(64)
            background = Image.new("RGB", (64, 64), image.getpixel((0, 0)))
            background.paste(icon, (0, 0), icon)
            self.assertEqual(image.crop((76, 60, 140, 124)).tobytes(), background.tobytes())
            self.assertTrue(all(end < next_start for (_, end), (next_start, _) in zip(rectangles, rectangles[1:])))
            self.assertLess(rectangles[-1][1], image.height)
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(share, "SHARE_DIR", Path(tmp)):
                path = share.export_share_card(stats(999), self.brand, "dark", image=image)
                with Image.open(path) as saved:
                    self.assertEqual(saved.tobytes(), image.tobytes())


if __name__ == "__main__":
    unittest.main()
