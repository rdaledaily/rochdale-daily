"""Reapply the strict red-card allowlist to archived records and built pages.

Remove stale red cards as well as adding eligible ones. Runs in every publish lane.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

import incident_rule as ir

ROOT = Path(__file__).resolve().parents[1]
SITE = "https://rochdaledaily.co.uk"
LABEL = "Community"

SECTION_RE = re.compile(r'"articleSection"\s*:\s*"([^"]*)"')
H1_RE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.S | re.I)
HERO_RE = re.compile(r'<figure\b[^>]*class=["\']article-hero-image["\'][^>]*>.*?</figure>', re.S)
BREADCRUMB_RE = re.compile(r'(<nav class="article-breadcrumb"[^>]*>.*?<span aria-hidden="true">[^<]*</span>)'
                           r'<a\b[^>]*>[^<]*</a>', re.S)


def _hero(image=ir.INCIDENT_CARD, alt=ir.INCIDENT_ALT) -> str:
    return ('<figure class="article-hero-image"><img src="/' + html.escape(image) + '" alt="'
            + html.escape(alt) + '" loading="eager"><figcaption>Rochdale Daily</figcaption></figure>')


def fix_page(page: str, recategorise: bool = True) -> str:
    """Point the page at the Incident card; with recategorise (the "emergency"
    rule) also file it under Community. Crashes keep their own section."""
    absolute = SITE + "/" + ir.INCIDENT_CARD
    if recategorise:
        page = BREADCRUMB_RE.sub(lambda m: m.group(1) + '<a href="/news/' + ir.INCIDENT_CATEGORY + '.html">'
                                 + LABEL + '</a>', page, count=1)
        page = re.sub(r'("articleSection"\s*:\s*)"[^"]*"', lambda m: m.group(1) + json.dumps(LABEL.lower()), page)
        page = re.sub(r'(<meta property="article:section" content=")[^"]*(")', r'\g<1>' + LABEL + r'\2', page)
    # The whole image set (crops, sizes, alt, twitter, schema) in one place,
    # never a URL swap that leaves the old sizes behind (og_images.py).
    from og_images import rewrite_page_image
    page = rewrite_page_image(page, ir.INCIDENT_CARD, ir.INCIDENT_ALT)
    if HERO_RE.search(page):
        page = HERO_RE.sub(lambda _: _hero(), page, count=1)
    elif '<div class="article-copy">' in page:
        page = page.replace('<div class="article-copy">', _hero() + '<div class="article-copy">', 1)
    return page


def _rows(data: Any) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("articles", "stories", "items"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def fix_store(path: Path, image: bool = True, root: Path = ROOT, probes=None) -> int:
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    changed = 0
    for row in _rows(data):
        if not isinstance(row, dict):
            continue
        if probes is not None and row.get("slug"):
            probes.setdefault(str(row["slug"]), dict(row))
        before = json.dumps(row, sort_keys=True)
        if ir.is_incident(row):
            had_types = "types" in row
            ir.apply_incident_category(row)
            if not had_types:
                row.pop("types", None)
        if image and ir.wants_incident_card(row):
            ir.apply_incident_card(row)
        elif image:
            ir.replace_stale_card(row, root)
        changed += json.dumps(row, sort_keys=True) != before
    if changed:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return changed


def main(root: Path = ROOT) -> dict[str, int]:
    stats = {"records": 0, "index_records": 0, "pages": 0}
    probes = {}
    stats["records"] += fix_store(root / "articles" / "archive.json", root=root, probes=probes)
    for feed in (root / "articles.json", root / "articles" / "frontpage.json"):
        stats["records"] += fix_store(feed, root=root, probes=probes)
    stats["index_records"] += fix_store(root / "archive-index.json", image=False, root=root)
    for page_path in sorted((root / "articles").glob("*.html")):
        page = page_path.read_text(encoding="utf-8")
        h1 = H1_RE.search(page)
        if not h1:
            continue
        section = SECTION_RE.search(page)
        hero = HERO_RE.search(page)
        src = re.search(r'<img\b[^>]*\bsrc=["\']([^"\']+)', hero.group(0), re.I) if hero else None
        description = re.search(r'<meta\s+name="description"\s+content="([^"]*)"', page, re.I)
        probe = dict(probes.get(page_path.stem, {}))
        probe.setdefault("title", html.unescape(re.sub(r"<[^>]+>", "", h1.group(1))))
        probe.setdefault("category", section.group(1).casefold() if section else "")
        probe.setdefault("excerpt", html.unescape(description.group(1)) if description else "")
        probe["image_url"] = src.group(1) if src else probe.get("image_url", "")
        if ir.wants_incident_card(probe):
            fixed = fix_page(page, recategorise=ir.is_incident(probe))
        elif hero and ir.has_incident_card(probe):
            if not ir.replace_stale_card(probe, root):
                continue
            from og_images import rewrite_page_image
            fixed = rewrite_page_image(page, probe["image_url"], probe["image_alt"], root)
            fixed = HERO_RE.sub(lambda _: _hero(probe["image_url"], probe["image_alt"]), fixed, count=1)
        else:
            continue
        if fixed != page:
            page_path.write_text(fixed, encoding="utf-8")
            stats["pages"] += 1
    print(f"Incident rule backfill: {stats}")
    return stats


if __name__ == "__main__":
    main()
