"""NHS stories show Rochdale Infirmary; older monthly stories point at the newest."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import apply_monthly_latest as ml  # noqa: E402
import nhs_image_rule as nr  # noqa: E402


def story(title, category="health", **kw):
    return {"title": title, "category": category, "image_url": "assets/img/cards/x-place-generated-card.jpg", **kw}


def test_nhs_headlines_get_the_infirmary():
    for title in ("Rochdale hospital trust sees 71.9% of A&E patients within four hours in October",
                  "Rochdale Infirmary dementia care scheme cuts hospital stays by up to eight days",
                  "Every GP practice in Rochdale ranked by patients in the 2026 survey",
                  "Six dental practices listed as taking new NHS adult patients",
                  "Is this how the NHS treats its own? 81-year-old man left outside Rochdale Infirmary"):
        row = nr.apply_if_wanted(story(title, "news" if "treats" in title else "health"))
        assert row["image_url"] == nr.INFIRMARY_PHOTO, title
        assert row["image_status"] == nr.INFIRMARY_STATUS


def test_rule_leaves_other_stories_alone():
    cases = [
        story("New Starbucks with drive-through opens near Rochdale Infirmary", "business"),
        story("Man charged after assault at Rochdale Infirmary", "crime"),
        story("Man taken to hospital after crash on Moss Hall Road", "traffic"),
        story("Man rescued from house fire in Castleton taken to hospital", "health"),  # Incident card
        story("Salaried GP - Littleborough, Rochdale - jobs24", "health"),
        story("Free health checks identify 1,000 undiagnosed conditions"),
        story("New Starbucks with Drive-Through Opens Near Rochdale Infirmary", "health"),
        story("NHS opens new clinic in Heywood", image_url="assets/img/cards/new-clinic-supplied.jpg"),
    ]
    for row in cases:
        before = row["image_url"]
        nr.apply_if_wanted(row)
        assert row["image_url"] in (before, "assets/img/cards/incident-card.jpg"), row["title"]
        assert row["image_url"] != nr.INFIRMARY_PHOTO, row["title"]


def test_backfill_page_is_idempotent(tmp_path):
    import apply_nhs_image_rule as anr
    page = ('<html><head><meta property="og:url" content="x"></head><body><h1>NHS waiting list grows</h1>'
            '<script type="application/ld+json">{"articleSection": "health"}</script>'
            '<figure class="article-hero-image"><img src="/assets/img/cards/old.jpg" alt="old"></figure>'
            '<div class="article-copy"><p>Text</p></div></body></html>')
    (tmp_path / "articles").mkdir()
    (tmp_path / "articles" / "a.html").write_text(page)
    assert anr.main(tmp_path)["pages"] == 1
    once = (tmp_path / "articles" / "a.html").read_text()
    assert nr.INFIRMARY_PHOTO in once and "old.jpg" not in once
    assert anr.main(tmp_path)["pages"] == 0


def test_older_months_point_at_the_newest(tmp_path):
    (tmp_path / "articles").mkdir()
    copy = '<html><body><div class="article-copy"><p>Figures</p></div></body></html>'
    for slug in ("ae-sep", "ae-oct", "ae-nov"):
        (tmp_path / "articles" / f"{slug}.html").write_text(copy)
    records = [{"slug": s, "monthly_report": "nhs-ae-four-hour", "status": "published", "published_at": d}
               for s, d in (("ae-sep", "2026-10-14T10:00:00Z"), ("ae-oct", "2026-11-29T19:05:00Z"),
                            ("ae-nov", "2026-12-14T10:30:00Z"))]
    ml.main(tmp_path, records)
    for slug in ("ae-sep", "ae-oct"):
        text = (tmp_path / "articles" / f"{slug}.html").read_text()
        assert text.count("See the latest figures here") == 1
        assert 'href="/articles/ae-nov.html"' in text
    assert "rd-latest-figures" not in (tmp_path / "articles" / "ae-nov.html").read_text()
    # A newer month moves every older link on, never duplicating the line.
    (tmp_path / "articles" / "ae-dec.html").write_text(copy)
    records.append({"slug": "ae-dec", "monthly_report": "nhs-ae-four-hour", "status": "published",
                    "published_at": "2027-01-14T10:30:00Z"})
    ml.main(tmp_path, records)
    for slug in ("ae-sep", "ae-oct", "ae-nov"):
        text = (tmp_path / "articles" / f"{slug}.html").read_text()
        assert text.count("See the latest figures here") == 1 and "ae-dec.html" in text
    assert ml.main(tmp_path, records)["pages"] == 0
