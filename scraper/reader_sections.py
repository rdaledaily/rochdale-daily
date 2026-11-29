"""Reader sections that cut across categories (editor, 29 Nov 2026).

A category says what a story is about (community, events, health ...). A
reader section says who it is for. "Older Rochdale" collects stories and
What's On listings for older residents, whatever their category, at
/news/older-rochdale.html.

An editor tags a manual article or a manual event with
    "sections": ["older-rochdale"]
Unknown slugs are dropped, so a typo cannot create a stray page.
"""
from __future__ import annotations

from typing import Any

SECTIONS: dict[str, dict[str, str]] = {
    "older-rochdale": {
        "label": "Older Rochdale",
        "description": "Stories, activities and events for older residents across the Rochdale borough: walking groups, lunch clubs, talks, support and services.",
    },
}


def clean_sections(value: Any) -> list[str]:
    """The known section slugs in an entry's "sections" value, in order."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        slug = str(item or "").strip().lower().replace(" ", "-")
        if slug in SECTIONS and slug not in out:
            out.append(slug)
    return out


def sections_of(article: dict) -> list[str]:
    return clean_sections(article.get("sections"))
