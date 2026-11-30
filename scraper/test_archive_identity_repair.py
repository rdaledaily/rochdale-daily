"""Retired URLs stay gone; canonicals never name a missing or unrelated story.

Run: python -m pytest -q scraper/test_archive_identity_repair.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import archive_identity_repair as R  # noqa: E402


def page(slug, h1, canonical=None):
    canonical = canonical or slug
    return (
        f'<html><head><link rel="canonical" href="https://rochdaledaily.co.uk/articles/{canonical}.html">'
        f'<meta property="og:url" content="https://rochdaledaily.co.uk/articles/{canonical}.html"></head>'
        f'<body><h1>{h1}</h1><div class="article-copy"><p>Body.</p></div></body></html>'
    )


def setup(pages, redirects):
    tmp = Path(tempfile.mkdtemp())
    (tmp / "articles").mkdir()
    for slug, h1, canonical in pages:
        (tmp / "articles" / f"{slug}.html").write_text(page(slug, h1, canonical), encoding="utf-8")
    (tmp / "_redirects").write_text(redirects, encoding="utf-8")
    return tmp


def canonical(tmp, slug):
    text = (tmp / "articles" / f"{slug}.html").read_text(encoding="utf-8")
    # Fixture pages are written with .html canonicals; repaired ones are tidy.
    return R._CANONICAL.search(text).group(1).removesuffix(".html")


REDIRECTS = """/rochdale / 301
# comment
/articles/old-bamford-mixup.html /news/crime 301
/articles/old-bamford-mixup /news/crime 301
/articles/shrewsbury-win-duplicate /articles/rochdale-beat-shrewsbury-3-0 301
/articles/still-live-story /news/ 301
/articles/:splat /x 301
"""


def test_retired_pages_removed_but_live_pages_kept():
    tmp = setup([
        ("old-bamford-mixup", "Man Arrested Following Thefts in Bamford Area", None),
        ("still-live-story", "Still live", None),
    ], REDIRECTS)
    stats = R.repair(tmp / "articles", tmp / "_redirects", {"still-live-story"})
    assert not (tmp / "articles" / "old-bamford-mixup.html").exists()
    assert (tmp / "articles" / "still-live-story.html").exists()
    assert stats["retired_pages_removed"] == 1 and stats["retired_but_live_released"] == 1
    # The live story's rule is gone from _redirects; the retired one stays.
    rules = (tmp / "_redirects").read_text(encoding="utf-8")
    assert "/articles/still-live-story " not in rules
    assert "/articles/old-bamford-mixup /news/crime 301" in rules


def test_canonical_to_removed_page_follows_redirect_when_same_story():
    tmp = setup([
        ("shrewsbury-win-duplicate", "Rochdale beat Shrewsbury 3-0", None),
        ("rochdale-beat-shrewsbury-3-0", "Rochdale beat Shrewsbury Town 3-0 for first league win", None),
        ("dale-first-league-win-shrewsbury", "Dale first league win: 3-0 over Shrewsbury", "shrewsbury-win-duplicate"),
    ], REDIRECTS)
    R.repair(tmp / "articles", tmp / "_redirects", set())
    assert canonical(tmp, "dale-first-league-win-shrewsbury").endswith("/rochdale-beat-shrewsbury-3-0")


def test_canonical_to_unrelated_story_points_to_self():
    tmp = setup([
        ("rochdale-secures-first-league-win-over-shrewsbury", "Rochdale secures first league win over Shrewsbury", "youth-team-loses-to-salford"),
        ("youth-team-loses-to-salford", "Youth team loses 4-3 to Salford City in PDL Cup", None),
    ], REDIRECTS)
    R.repair(tmp / "articles", tmp / "_redirects", set())
    slug = "rochdale-secures-first-league-win-over-shrewsbury"
    # Tidy address: /articles/x.html is a 308 on Pages, so never the canonical.
    assert canonical(tmp, slug).endswith(f"/{slug}")
    text = (tmp / "articles" / f"{slug}.html").read_text(encoding="utf-8")
    assert f'og:url" content="https://rochdaledaily.co.uk/articles/{slug}"' in text


def test_genuine_duplicate_canonical_untouched_and_idempotent():
    tmp = setup([
        ("tram-disruption-oldham-rochdale", "Tram services suspended between Oldham and Rochdale", "trams-suspended-oldham-rochdale"),
        ("trams-suspended-oldham-rochdale", "Trams suspended between Oldham and Rochdale", None),
    ], REDIRECTS)
    first = R.repair(tmp / "articles", tmp / "_redirects", set())
    second = R.repair(tmp / "articles", tmp / "_redirects", set())
    assert canonical(tmp, "tram-disruption-oldham-rochdale").endswith("/trams-suspended-oldham-rochdale")
    assert first["canonicals_to_self"] == second["canonicals_to_self"] == 0


def test_dynamic_rules_ignored():
    assert ":splat" not in R.retired_article_redirects(setup([], REDIRECTS) / "_redirects")


def test_generic_fixture_headlines_are_not_the_same_story():
    # Audit 12 Nov 2026: "Al Rayyan ..." pointed Google at "York City ..."
    # because the headlines shared only generic fixture words.
    tmp = setup([
        ("al-rayyan-to-face-rochdale", "Al Rayyan to Face Rochdale in Upcoming Match", "york-city-to-face-rochdale"),
        ("york-city-to-face-rochdale", "York City to Face Rochdale in Upcoming Match", None),
    ], REDIRECTS)
    R.repair(tmp / "articles", tmp / "_redirects", set())
    assert canonical(tmp, "al-rayyan-to-face-rochdale").endswith("/al-rayyan-to-face-rochdale")


def test_conflicting_scores_are_not_the_same_story():
    tmp = setup([
        ("accrington-thrash-rochdale-5-0", "Accrington Stanley thrash Rochdale 5-0", "rochdale-beat-oldham-2-0"),
        ("rochdale-beat-oldham-2-0", "Rochdale beat Oldham Athletic 2-0", None),
    ], REDIRECTS)
    R.repair(tmp / "articles", tmp / "_redirects", set())
    assert canonical(tmp, "accrington-thrash-rochdale-5-0").endswith("/accrington-thrash-rochdale-5-0")


def test_reworded_duplicate_keeps_its_canonical():
    tmp = setup([
        ("shisha-lounge-closed-over-carbon-monoxide", "Rochdale Shisha Lounge Closed Over Carbon Monoxide Levels",
         "shisha-lounge-closed-after-carbon-monoxide"),
        ("shisha-lounge-closed-after-carbon-monoxide", "Rochdale Shisha Lounge Closed After Carbon Monoxide Exposure", None),
    ], REDIRECTS)
    R.repair(tmp / "articles", tmp / "_redirects", set())
    assert canonical(tmp, "shisha-lounge-closed-over-carbon-monoxide").endswith(
        "/shisha-lounge-closed-after-carbon-monoxide")


def test_one_shared_word_is_not_the_same_story():
    # Ahrefs, 30 Nov 2026: these two named each other canonical over "hall".
    tmp = setup([
        ("is-rochdale-town-hall-haunted", "Is Rochdale Town Hall haunted?",
         "rochdale-business-awards-2026-winners-announced-at-town-hall-ceremony"),
        ("rochdale-business-awards-2026-winners-announced-at-town-hall-ceremony",
         "Rochdale Business Awards 2026 winners announced at Town Hall ceremony", "is-rochdale-town-hall-haunted"),
    ], REDIRECTS)
    R.repair(tmp / "articles", tmp / "_redirects", set())
    assert canonical(tmp, "is-rochdale-town-hall-haunted").endswith("/is-rochdale-town-hall-haunted")
    assert canonical(tmp, "rochdale-business-awards-2026-winners-announced-at-town-hall-ceremony").endswith(
        "/rochdale-business-awards-2026-winners-announced-at-town-hall-ceremony")
