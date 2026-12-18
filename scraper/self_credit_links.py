#!/usr/bin/env python3
"""Image credits never link to our own homepage.

Traced 18 Dec 2026: our own generated cards (police card, place card,
headline card) carry image_credit "Rochdale Daily" and image_credit_url
"https://rochdaledaily.co.uk/". archive_quality.py rendered that as
'Rochdale Daily <a href="https://rochdaledaily.co.uk/">Image source</a>',
so 1,141 of 2,134 article pages linked the homepage with the anchor text
"Image source". That is a wasted internal link with meaningless anchor text
on the page we want ranking for "Rochdale news".

Rule: a credit for our own image is plain text. is_own_site_url() is the one
test used by both renderers (generate_pages.hero_image_markup and
archive_quality.apply), and this sweep removes any such link left in a
public page. content_hygiene.py runs the fix in every publishing lane and
check_data_files.py fails CI if one is left.

Only links INSIDE <figcaption> pointing at the homepage are touched. Links
to our own articles elsewhere (related stories, navigation) are untouched.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Iterable
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
OWN_HOSTS = frozenset({"rochdaledaily.co.uk", "www.rochdaledaily.co.uk"})
SKIP_DIRS = {".git", "node_modules", "scraper", "tests", "tools", "workers", "functions", "editor", "inbox"}

FIGCAPTION_RE = re.compile(r"(<figcaption\b[^>]*>)(.*?)(</figcaption>)", re.S | re.I)
LINK_RE = re.compile(r"\s*<a\b[^>]*\bhref=([\"'])(?P<href>[^\"']*)\1[^>]*>(?P<text>.*?)</a>", re.S | re.I)


def is_own_site_url(url: object) -> bool:
    """True for a link to our own homepage (absolute, protocol-relative or '/')."""
    raw = str(url or "").strip()
    if not raw:
        return False
    if raw in ("/", "./"):
        return True
    try:
        parsed = urlparse(raw if "://" in raw or raw.startswith("//") else "https://" + raw)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host in OWN_HOSTS and parsed.path in ("", "/") and not parsed.query and not parsed.fragment


def _clean_caption(inner: str) -> tuple[str, int]:
    removed = 0

    def repl(match: re.Match) -> str:
        nonlocal removed
        if not is_own_site_url(match.group("href")):
            return match.group(0)
        removed += 1
        text = re.sub(r"<[^>]+>", "", match.group("text")).strip()
        if text.casefold() == "image source":
            return ""  # the credit text before it already says "Rochdale Daily"
        lead = match.group(0)[: len(match.group(0)) - len(match.group(0).lstrip())]
        return lead + match.group("text")  # keep the words, drop the link

    return LINK_RE.sub(repl, inner), removed


def clean_html(text: str) -> tuple[str, int]:
    total = 0

    def repl(match: re.Match) -> str:
        nonlocal total
        inner, removed = _clean_caption(match.group(2))
        total += removed
        return match.group(1) + inner + match.group(3)

    return FIGCAPTION_RE.sub(repl, text), total


def public_html(root: Path) -> Iterable[Path]:
    for path in root.rglob("*.html"):
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] in SKIP_DIRS:
            continue
        yield path


def sweep(root: Path = ROOT, fix: bool = False) -> dict[str, int]:
    """{relative path: links found}. With fix=True the links are removed."""
    results: dict[str, int] = {}
    for path in public_html(root):
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "<figcaption" not in raw.lower():
            continue
        cleaned, count = clean_html(raw)
        if count:
            results[str(path.relative_to(root))] = count
            if fix:
                path.write_text(cleaned, encoding="utf-8")
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--fix", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    found = sweep(args.root, fix=args.fix)
    left = sweep(args.root, fix=False) if args.fix else found
    print(json.dumps({"files": len(found), "links": sum(found.values()),
                      "fixed": bool(args.fix), "left": sum(left.values())}))
    return 1 if left else 0


if __name__ == "__main__":
    sys.exit(main())
