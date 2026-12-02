from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import urlsplit

from breakkeeper.brand_profile import BrandProfile, DEFAULT_BRAND
from breakkeeper.content_loader import load_ui_strings
from breakkeeper.quote_repository import QuoteRepository


APP = Path(__file__).resolve().parents[1]


class ChecklistMaterialsTests(unittest.TestCase):
    def test_missing_or_corrupt_catalog_keeps_return_and_material_controls_readable(self):
        bundled = load_ui_strings("pl")
        required = [key for key in bundled if key.startswith(("break_ready_", "checklist_panel_"))]
        self.assertEqual(len(required), 10)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for damaged in (False, True):
                if damaged:
                    (root / "pl").mkdir()
                    (root / "pl/ui.json").write_text("{bad json", encoding="utf-8")
                fallback = load_ui_strings("pl", root)
                with self.subTest(damaged=damaged):
                    self.assertEqual({key: fallback.get(key) for key in required},
                                     {key: bundled[key] for key in required})

    def test_current_link_preserves_campaign_without_redirect_alias(self):
        parts = urlsplit(BrandProfile({}).checklist_url)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "eplecy.pl", "/newsletter/"))
        self.assertIn("utm_campaign=checklista", parts.query)
        self.assertEqual(BrandProfile({}).checklist_url, DEFAULT_BRAND["checklist_url"])

    def test_cached_old_alias_keeps_the_exact_query(self):
        original = "https://eplecy.pl/checklista-zdrowego-biurka/?utm_source=przerywnik&utm_campaign=a%20b&x=1&x=2#material"
        actual = BrandProfile({"checklist_url": original}).checklist_url
        self.assertEqual(actual, original.replace("/checklista-zdrowego-biurka/", "/newsletter/"))

    def test_normalization_does_not_rewrite_other_destinations(self):
        for original in (
            "https://eplecy.pl/inny-material/?utm_campaign=x",
            "https://example.com/checklista-zdrowego-biurka/?utm_campaign=x",
            "http://eplecy.pl/checklista-zdrowego-biurka/",
        ):
            with self.subTest(original=original):
                self.assertEqual(BrandProfile({"checklist_url": original}).checklist_url, original)

    def test_material_identity_survives_repository_cleaning(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = QuoteRepository(state_file=Path(tmp) / "state.json")
            material = next(q for q in repo.all_quotes() if q["id"] == "materialy-eplecy-checklista-49")
            self.assertEqual(material["action_link_key"], "checklist_url")
            self.assertEqual(material["material_id"], "checklista-zdrowego-biurka")
            self.assertEqual(material["brand_nudge"]["action_link_key"], "checklist_url")
            self.assertTrue(material["brand_nudge"]["utm_campaign"])
            cleaned = repo._clean({"text": "Materiał", "action_text": "Odbierz", "action_link_key": "checklist_url", "material_id": "checklista-zdrowego-biurka"})
            self.assertEqual(cleaned["brand_nudge"]["min_breaks_started"], 13)

    def test_ordinary_advice_keeps_its_invitation_separate(self):
        catalog = json.loads((APP / "content/pl/break_quotes.json").read_text(encoding="utf-8"))
        for quote_id in ("biurko-monitor-01", "biurko-laptop-stanowisko-48"):
            quote = next(q for q in catalog["quotes"] if q["id"] == quote_id)
            self.assertNotIn("action_link", quote)
            self.assertNotIn("action_link_key", quote)
            self.assertEqual(quote["brand_nudge"]["action_link_key"], "checklist_url")
            self.assertEqual(quote["brand_nudge"]["min_breaks_started"], 13)


if __name__ == "__main__":
    unittest.main()
