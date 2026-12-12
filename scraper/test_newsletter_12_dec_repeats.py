"""Regression: the 12 Dec 2026 Morning Briefing newsletter.

The email gave three of its twelve places to one verdict (X post, GMP release,
MEN report) and printed event blurbs cut mid-word ("...over helmets. Hors").
"""
import unittest

import daily_briefing as d
from excerpt_clip import clip, repair

HOPWOOD = (
    "Riders are invited to a festive Christmas ride round Hopwood Woods on Saturday 12 December, "
    "setting off at 10.30am. Riders meet on the Hopwood Hall College driveway near the football "
    "pitches. This year's theme is hi-vis with a Christmas twist, and organisers are encouraging "
    "riders to decorate their hi-vis with tinsel, lights and Santa hats over helmets. Hors"
)


def story(slug, title, category="community"):
    return {"slug": slug, "title": title, "category": category}


class OneStoryPerEvent(unittest.TestCase):
    def test_three_copies_of_one_verdict_take_one_place(self):
        ranked = [
            story("a", "Rochdale grooming gang members convicted of 39 offences against girls", "crime"),
            story("b", "Five men convicted of grooming girls for sexual exploitation in Rochdale", "crime"),
            story("c", "Six men convicted in Rochdale grooming trial face long sentences", "crime"),
            story("d", "Rochdale author plans book royalty fundraiser for children's football"),
        ]
        picked = [s["slug"] for s in d.pick_for_briefing(ranked)]
        self.assertEqual(picked, ["a", "d"])

    def test_copies_do_not_refill_a_quiet_day(self):
        ranked = [
            story("a", "Six men convicted in Rochdale grooming trial face long sentences", "crime"),
            story("b", "Five men convicted of grooming girls for sexual exploitation in Rochdale", "crime"),
        ]
        self.assertEqual([s["slug"] for s in d.pick_for_briefing(ranked, limit=12)], ["a"])

    def test_retitled_page_and_another_outlets_copy_are_one_event(self):
        ranked = [
            story("a", "Man says he carried toy lightsaber that locked down Heywood schools"),
            story("b", "Man spotted with sword in Heywood carrying toy lightsaber home"),
        ]
        self.assertEqual([s["slug"] for s in d.pick_for_briefing(ranked)], ["a"])

    def test_stories_sharing_one_word_are_different_events(self):
        ranked = [
            story("a", "Children's toy sparks lockdown at Rochdale schools"),
            story("b", "Toy library opens at Heywood children's centre"),
        ]
        self.assertEqual(len(d.pick_for_briefing(ranked)), 2)


    def test_whats_on_listings_are_never_treated_as_copies(self):
        ranked = [
            story("a", "RGC Christmas Markets at Rochdale Golf Club", "events"),
            story("b", "Santa Dash with Christmas markets at Mayfield Rugby Club", "events"),
        ]
        self.assertEqual(len(d.pick_for_briefing(ranked)), 2)


class WholeSentences(unittest.TestCase):
    def test_cut_excerpt_loses_its_fragment(self):
        fixed = repair(HOPWOOD)
        self.assertTrue(fixed.endswith("Santa hats over helmets."))
        self.assertNotIn("Hors", fixed)

    def test_briefing_summary_never_ends_in_a_fragment(self):
        self.assertFalse(d.whole_sentences(HOPWOOD, 360).endswith("Hors."))

    def test_clean_and_short_text_is_untouched(self):
        address = "Great music and a licensed bar! St Andrews Church, Arm Rd, Littleborough OL15 8NJ, UK"
        self.assertEqual(repair(address), address)
        self.assertEqual(clip("One sentence."), "One sentence.")
        self.assertEqual(clip(address, 260), address)

    def test_clip_keeps_whole_sentences_within_limit(self):
        out = clip(HOPWOOD, 200)
        self.assertLessEqual(len(out), 200)
        self.assertTrue(out.endswith("."))


if __name__ == "__main__":
    unittest.main(verbosity=2)
