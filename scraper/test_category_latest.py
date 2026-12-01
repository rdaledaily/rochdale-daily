"""articles/category-latest feeds: same category only, newest first, small.

Run: python -m pytest -q scraper/test_category_latest.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import category_latest as C  # noqa: E402


def test_feeds_hold_newest_of_one_category_with_light_fields():
    rows = [{"slug": f"s{n}", "title": f"Sport {n}", "category": "sport", "area": "rochdale",
             "first_published_at": f"2026-11-{n + 1:02d}T10:00:00Z", "content_html": "<p>x</p>"} for n in range(20)]
    rows += [{"slug": "haunted", "title": "Is the town hall haunted?", "category": "community",
              "first_published_at": "2026-12-01T10:00:00Z"},
             {"slug": "draft", "title": "Draft", "category": "sport", "status": "draft",
              "first_published_at": "2026-12-01T10:00:00Z"},
             {"slug": "fair", "title": "Fair", "category": "events", "first_published_at": "2026-12-01T10:00:00Z"}]
    root = Path(tempfile.mkdtemp())
    stale = root / "articles" / "category-latest"
    stale.mkdir(parents=True)
    (stale / "gone.json").write_text("{}", encoding="utf-8")
    C.write(root, rows, "2026-12-01T23:00:00Z")
    sport = json.loads((stale / "sport.json").read_text(encoding="utf-8"))["articles"]
    assert [r["slug"] for r in sport] == [f"s{n}" for n in range(19, 7, -1)]
    assert all("content_html" not in r for r in sport)
    assert not (stale / "events.json").exists() and not (stale / "gone.json").exists()
    assert [r["slug"] for r in json.loads((stale / "community.json").read_text())["articles"]] == ["haunted"]


def test_read_next_offers_same_category_only_and_never_crime_or_briefings():
    """1 Dec 2026: a Rochdale AFC sport story's Read next offered "Is Rochdale
    Town Hall haunted?" and a Buckley Hall police story."""
    import re
    import generate_newspaper_pages as G
    stamp = "2026-12-01T10:00:00Z"
    a = {"slug": "dale-doc", "title": "Dale documentary heads to Prime", "category": "sport", "area": "rochdale",
         "first_published_at": stamp}
    others = [
        {"slug": "haunted", "title": "Is the town hall haunted?", "category": "community", "area": "rochdale"},
        {"slug": "prison", "title": "Prison logged 101 intelligence reports", "category": "crime", "area": "rochdale", "police_matter": True},
        {"slug": "briefing", "title": "Morning briefing: 1 December 2026", "category": "sport", "area": "rochdale"},
        {"slug": "jailed-fan", "title": "Fan jailed after match", "category": "sport", "area": "rochdale"},
        {"slug": "flint", "title": "Defender named player of the month", "category": "sport", "area": "rochdale"},
        {"slug": "darts", "title": "Ladies darts team lift trophies", "category": "sport", "area": "heywood"},
    ]
    for o in others:
        o.setdefault("first_published_at", stamp)
    html = G._newsroom_read_next_markup(a, [a] + others)
    linked = set(re.findall(r'href="([a-z0-9-]+)\.html"', html))
    assert linked == {"flint", "darts"}, linked
    lonely = dict(a, slug="lonely", category="politics")
    assert G._newsroom_read_next_markup(lonely, [lonely] + others) == ""
