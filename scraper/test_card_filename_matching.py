#!/usr/bin/env python3
import unittest
from pathlib import Path

from ensure_article_images import filename_match_score


class CardFilenameMatchingTests(unittest.TestCase):
    def score(self, title: str, filename: str, **extra) -> int:
        article = {"title": title, "slug": title, **extra}
        return filename_match_score(article, Path(filename))

    def test_single_distinctive_word_matches_headline(self):
        self.assertGreater(
            self.score("Woman poisoned in Rochdale incident", "poisoned.jpeg"),
            0,
        )

    def test_multiword_filename_matches_phrase_with_underscores(self):
        self.assertGreater(
            self.score("2 men taken to hospital after crash", "taken_to_hospital.jpeg"),
            0,
        )

    def test_leading_the_is_ignored(self):
        self.assertGreater(
            self.score("Resilient Roach Project launches new scheme", "the_resilient_roach.jpg"),
            0,
        )

    def test_multiword_specific_match_beats_broad_single_word(self):
        article = {"title": "2 men taken to hospital after crash", "slug": "2-men-taken-to-hospital-after-crash"}
        specific = filename_match_score(article, Path("taken_to_hospital.jpeg"))
        broad = filename_match_score(article, Path("hospital.jpeg"))
        self.assertGreater(specific, broad)

    def test_excerpt_and_body_never_choose_a_photo(self):
        # Live failures: murder.jpg on a folklore piece, weather.png on a rugby result.
        article = {
            "title": "Littleborough defeat Trafford MV in ADM Lancs/Cheshire 2 clash",
            "slug": "littleborough-defeat-trafford-mv",
            "excerpt": "The weather held for a hard-fought win.",
            "content": "Folklore says the hall saw a murder centuries ago.",
        }
        self.assertLess(filename_match_score(article, Path("weather.png")), 0)
        self.assertLess(filename_match_score(article, Path("murder.jpg")), 0)

    def test_generic_town_filename_is_not_used_alone(self):
        self.assertLess(
            self.score("Council announces new Rochdale scheme", "rochdale.jpg"),
            0,
        )

    def test_slug_photo_ending_in_year_matches_its_story(self):
        # 4 Dec 2026: "-2026" was stripped as a variant number, so a photo
        # named after a "...-2026" slug never reached its story.
        import tempfile
        from story_image import find_library_photo
        slug = "andrew-o-donnell-named-springhill-hospice-man-of-rochdale-2026"
        with tempfile.TemporaryDirectory() as tmp:
            cards = Path(tmp)
            (cards / "springhill_hospice.png").write_bytes(b"x")
            (cards / f"{slug}.jpg").write_bytes(b"x")
            (cards / "manchester_road-02.jpg").write_bytes(b"x")
            chosen = find_library_photo("Andrew O'Donnell named Springhill Hospice Man of Rochdale 2026", slug, "community", cards)
            self.assertEqual(chosen.name, f"{slug}.jpg")
            # Numbered variants still pool under their base name.
            road = find_library_photo("Delays on Manchester Road", "delays-on-manchester-road", "traffic", cards)
            self.assertEqual(road.name, "manchester_road-02.jpg")


if __name__ == "__main__":
    unittest.main()