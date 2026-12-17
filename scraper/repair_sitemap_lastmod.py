"""Keep sitemap lastmod timestamps honest at the final deployment boundary.

Use the same rule as article JSON-LD for both clean and legacy URLs.
Preserve dated live desk updates folded into pages at render time.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

from generate_pages import archive_page_lastmod, last_modified_at, parse_iso

ARTICLES_JSON = Path("articles.json")
SITEMAP = Path("sitemap.xml")
NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
ET.register_namespace("", NS)


def meaningful_lastmod(article: dict) -> str:
    # Missing publication dates must not turn a scraper poll into an edit.
    if not (article.get("first_published_at") or article.get("published_at")):
        return ""
    value = last_modified_at(article)
    return value if parse_iso(value).year > 1970 else ""


def main() -> None:
    if not ARTICLES_JSON.exists() or not SITEMAP.exists():
        raise SystemExit("articles.json and sitemap.xml are required")
    payload = json.loads(ARTICLES_JSON.read_text(encoding="utf-8"))
    articles = payload if isinstance(payload, list) else payload.get("articles", [])
    by_slug = {str(a.get("slug")): a for a in articles if isinstance(a, dict) and a.get("slug")}

    tree = ET.parse(SITEMAP)
    root = tree.getroot()
    changed = 0
    for node in root.findall(f"{{{NS}}}url"):
        loc = node.find(f"{{{NS}}}loc")
        lastmod = node.find(f"{{{NS}}}lastmod")
        if loc is None or lastmod is None or not loc.text:
            continue
        match = re.search(r"/articles/([a-z0-9-]+)(?:\.html)?/?$", loc.text.strip())
        if not match:
            continue
        article = by_slug.get(match.group(1))
        if not article:
            continue
        honest = meaningful_lastmod(article)
        if article.get("live_story") or article.get("breaking_news") or article.get("is_ongoing"):
            # Live desk entries can be newer than the source file. Keep them
            # only when the generated page itself confirms that update.
            page = SITEMAP.parent / "articles" / f"{match.group(1)}.html"
            rendered = archive_page_lastmod(page)
            if parse_iso(rendered) > parse_iso(honest):
                honest = rendered
        if honest and lastmod.text != honest:
            lastmod.text = honest
            changed += 1

    tree.write(SITEMAP, encoding="utf-8", xml_declaration=True)
    # Reparse so malformed output can never be uploaded silently.
    ET.parse(SITEMAP)
    print(f"Sitemap lastmod audit complete: corrected {changed} article URL(s).")


if __name__ == "__main__":
    main()
