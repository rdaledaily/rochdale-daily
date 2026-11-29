"""Apply the NHS image rule (nhs_image_rule.py) to everything already published.

New and live stories get the rule from the pipeline; this pass brings the
stored archive records and every already-built article page into line, so no
old NHS page keeps a place card or a wrong photo. Runs inside
generate_pages.main (every lane). Idempotent: a page or record already in
line is left byte-for-byte alone.
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

import nhs_image_rule as nr

ROOT = Path(__file__).resolve().parents[1]

SECTION_RE = re.compile(r'"articleSection"\s*:\s*"([^"]*)"')
H1_RE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.S | re.I)
HERO_RE = re.compile(r'<figure\b[^>]*class=["\']article-hero-image["\'][^>]*>.*?</figure>', re.S)
HERO_SRC_RE = re.compile(r'<figure\b[^>]*class=["\']article-hero-image["\'][^>]*>.*?<img\b[^>]*\bsrc=["\']([^"\']+)', re.S)


def _hero() -> str:
    return ('<figure class="article-hero-image"><img src="/' + nr.INFIRMARY_PHOTO + '" alt="'
            + html.escape(nr.INFIRMARY_ALT) + '" loading="eager"><figcaption>Rochdale Daily</figcaption></figure>')


def fix_page(page: str) -> str:
    from og_images import rewrite_page_image
    page = rewrite_page_image(page, nr.INFIRMARY_PHOTO, nr.INFIRMARY_ALT)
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


def fix_store(path: Path) -> int:
    if not path.is_file():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    changed = 0
    for row in _rows(data):
        if not nr.wants_infirmary_photo(row):
            continue
        before = json.dumps(row, sort_keys=True)
        nr.apply_infirmary_photo(row)
        changed += json.dumps(row, sort_keys=True) != before
    if changed:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return changed


def main(root: Path = ROOT) -> dict[str, int]:
    stats = {"records": fix_store(root / "articles" / "archive.json"), "pages": 0}
    for page_path in sorted((root / "articles").glob("*.html")):
        page = page_path.read_text(encoding="utf-8")
        h1 = H1_RE.search(page)
        if not h1:
            continue
        section = SECTION_RE.search(page)
        hero = HERO_SRC_RE.search(page)
        probe = {"title": html.unescape(re.sub(r"<[^>]+>", "", h1.group(1))),
                 "category": section.group(1).casefold() if section else "",
                 "image_url": hero.group(1) if hero else ""}
        if not nr.wants_infirmary_photo(probe):
            continue
        fixed = fix_page(page)
        if fixed != page:
            page_path.write_text(fixed, encoding="utf-8")
            stats["pages"] += 1
    print(f"NHS image rule backfill: {stats}")
    return stats


if __name__ == "__main__":
    main()
