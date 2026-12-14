"""Regression: another outlet's copy of a published story joins that page.

Cases are the real pairs from the 14 Dec 2026 measurement (see same_event).
"""
import unittest

import same_event as se

LOCKDOWN_GMP = (
    "<p>Police have released a picture of the toy lightsaber that led two Heywood schools to lock down on "
    "Monday. Greater Manchester Police said officers were called to reports of a man carrying a weapon near "
    "Heywood Community High School and Siddal Moor Sports College. The man was found and the item was a "
    "children's toy lightsaber. No offences were committed, no one was hurt and no threats were made. The "
    "lockdown at both schools was lifted after officers confirmed the toy posed no danger.</p>"
)
LOCKDOWN_COPY = (
    "<p>A children's toy lightsaber caused a lockdown at two Heywood schools on Monday, police have said. "
    "Greater Manchester Police were called to reports of a man with a weapon near Heywood Community High "
    "School and Siddal Moor Sports College. Officers found the man and confirmed the item was a toy lightsaber. "
    "No one was hurt, no offences were committed and no threats were made, and the lockdown was lifted.</p>"
)
FILLER = [
    ("Rochdale Post Office Plus hub to launch before Christmas",
     "<p>A new Post Office Plus hub will open in Rochdale town centre offering bill advice and estate planning.</p>"),
    ("Healthwatch Rochdale to remain open after government reverses plan",
     "<p>Healthwatch Rochdale will keep running after ministers dropped plans to close local watchdogs.</p>"),
    ("Rochdale author plans book royalty fundraiser for children's football",
     "<p>Paul Hopkinson will give royalties from three Pennine adventure books to grassroots football.</p>"),
    ("£14m loan secured for new care home in Middleton",
     "<p>A £14m loan has been secured for a care home in Middleton expected to take 20 months to build.</p>"),
]


# A real run compares against ~1,000 stored articles; a corpus of a handful
# makes every shared word "too common". Pad with distinct stories.
TOPICS = ("allotment", "library", "canal", "bus", "market", "museum", "cricket", "choir", "bakery", "bridge",
          "pool", "hospice", "farm", "college", "orchestra", "brewery", "tram", "garden", "chapel", "mill")
FILLER += [(f"Rochdale {t} news number {i}",
            f"<p>The {t} in ward {i} opened a {t} scheme with volunteers number {i} this week.</p>")
           for i, t in enumerate(TOPICS)]


def record(slug, title, html, when="2026-12-11T12:00:00+00:00", **extra):
    return {"slug": slug, "title": title, "content_html": html, "first_published_at": when,
            "category": extra.pop("category", "crime"), "story_key": f"key-{slug}", **extra}


def corpus_with(*records):
    filler = [record(f"f{i}", t, h, category="news") for i, (t, h) in enumerate(FILLER)]
    return se.Corpus(filler + list(records)), filler


class FoldsCopies(unittest.TestCase):
    def test_another_outlets_copy_joins_the_editor_page(self):
        gmp = record("first-image-of-weapon-that-locked-down-heywood-schools",
                     "First image of 'weapon' that locked down Heywood schools", LOCKDOWN_GMP,
                     editorial_lock=True)
        copy = record("children-s-toy-prompts-lockdown-at-rochdale-schools",
                      "Children's toy prompts lockdown at Rochdale schools", LOCKDOWN_COPY,
                      when="2026-12-12T08:00:00+00:00", category="community")
        corpus, filler = corpus_with(gmp, copy)
        match = se.covering_article(copy, filler + [gmp], corpus)
        self.assertIsNotNone(match)
        self.assertEqual(match[0]["slug"], gmp["slug"])

    def test_fold_gives_the_copy_the_published_story_key(self):
        gmp = record("gmp", "First image of 'weapon' that locked down Heywood schools", LOCKDOWN_GMP)
        copy = record("copy", "Children's toy prompts lockdown at Heywood schools", LOCKDOWN_COPY,
                      when="2026-12-12T08:00:00+00:00")
        filler = [record(f"f{i}", t, h, category="news") for i, (t, h) in enumerate(FILLER)]
        existing = filler + [gmp]
        folds = se.fold_into_published([copy], existing, {a["story_key"]: a for a in existing})
        self.assertEqual(copy["story_key"], "key-gmp")
        self.assertEqual(folds[0]["into_slug"], "gmp")

    def test_outside_three_days_is_left_alone(self):
        gmp = record("gmp", "First image of 'weapon' that locked down Heywood schools", LOCKDOWN_GMP)
        copy = record("copy", "Children's toy prompts lockdown at Heywood schools", LOCKDOWN_COPY,
                      when="2026-12-16T08:00:00+00:00")
        corpus, filler = corpus_with(gmp, copy)
        self.assertIsNone(se.covering_article(copy, filler + [gmp], corpus))

    def test_briefings_and_whats_on_are_never_targets(self):
        briefing = record("morning-briefing-12-december-2026", "Morning Briefing", LOCKDOWN_GMP)
        listing = record("panto", "Toy lightsaber show", LOCKDOWN_GMP, category="events")
        copy = record("copy", "Children's toy prompts lockdown at Heywood schools", LOCKDOWN_COPY)
        corpus, filler = corpus_with(briefing, listing, copy)
        self.assertIsNone(se.covering_article(copy, filler + [briefing, listing], corpus))


class Guards(unittest.TestCase):
    def test_roadworks_on_different_streets(self):
        a = {"title": "Trafalgar Street, roadworks in Rochdale on 26 November 2026"}
        b = {"title": "Cartridge Street, roadworks in Heywood from 11 November 2026"}
        self.assertFalse(se.guards_allow(a, b))
        self.assertTrue(se.guards_allow(a, {"title": "Trafalgar Street, roadworks in Rochdale from 20 November 2026"}))

    def test_hygiene_and_insolvency_notices_for_different_businesses(self):
        self.assertFalse(se.guards_allow({"title": "UK Watan Bakery rated 1 out of 5 for food hygiene"},
                                         {"title": "Marios Plus Pizzeria rated 1 out of 5 for food hygiene"}))
        self.assertFalse(se.guards_allow({"title": "ACS Detailing Ltd enters liquidation in Newhey"},
                                         {"title": "Sanderson's Floor & Roof Truss Company Limited enters liquidation"}))

    def test_a_development_is_a_new_story(self):
        self.assertFalse(se.guards_allow(
            {"title": "Inquest opens into death of three-year-old Thiago Wall"},
            {"title": "Investigation launched after death of three-year-old boy"}))
        self.assertFalse(se.guards_allow(
            {"title": "Newport County edge Rochdale in five-goal FA Cup thriller"},
            {"title": "Rochdale to face Newport County in FA Cup second round"}))

    def test_same_stage_in_other_words_is_a_copy(self):
        self.assertTrue(se.guards_allow(
            {"title": "Five men convicted of grooming offences in Rochdale"},
            {"title": "Five Rochdale men found guilty of raping and abusing girls in Operation Lytton trial"}))

    def test_different_opponents_are_different_fixtures(self):
        self.assertFalse(se.guards_allow(
            {"title": "Rochdale AFC faces Cheltenham Town in League Two clash", "category": "sport"},
            {"title": "Rochdale AFC host Barnet in League Two clash", "category": "sport"}))


class IndexUrls(unittest.TestCase):
    def test_a_section_index_is_not_a_story_identity(self):
        from story_identity import is_specific_url
        for url in ("https://www.gmp.police.uk/", "https://www.facebook.com/", "https://www.rochdale.gov.uk/news"):
            self.assertFalse(is_specific_url(url), url)
        self.assertTrue(is_specific_url("https://www.rochdale.gov.uk/news/article/123/touchstones-final-phase"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
