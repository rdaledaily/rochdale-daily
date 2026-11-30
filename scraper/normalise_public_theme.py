#!/usr/bin/env python3
"""Make the Rochdale Daily design contract explicit on every public HTML page.

The site has accumulated several generations of static HTML. Their content and
page-specific layouts are still useful, but no public page may choose its own
publication identity. This normaliser is run after page generation and stamps
all reader-facing HTML with the canonical token + editorial layers.

It is intentionally idempotent: running it repeatedly makes no further edits.
Internal newsroom/moderation tools are excluded because they are applications,
not reader-facing publication pages.
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

PUBLIC_ROOT_FILES = {
    "404.html",
    "about.html",
    "accessibility.html",
    "archive.html",
    "category.html",
    "contact.html",
    "corrections-and-complaints.html",
    "corrections-log.html",
    "editor.html",
    "editorial-standards.html",
    "feel-good-live.html",
    "food-banks.html",
    "heywood.html",
    "littleborough.html",
    "middleton.html",
    "index.html",
    "milnrow.html",
    "post.html",
    "privacy.html",
    "residents-corner.html",
    "rochdale.html",
    "search.html",
    "status.html",
    "terms.html",
}

PUBLIC_DIRS = ("articles", "news", "wards", "showbiz")

# These two rebuilt routes have their own token-driven first-class stylesheet.
# Forcing the much broader editorial-theme.css over it would create an
# unnecessary second cascade. Their dedicated stylesheet is part of the same
# design contract and is validated separately.
DEDICATED_ROUTE_FILES = {"category.html", "post.html"}

TOKEN_HREF = "/assets/css/rd-tokens.css"
TOKEN_VERSIONED_HREF = TOKEN_HREF + "?v=20261109-phone-menu"
EDITORIAL_HREF = "/assets/css/editorial-theme.css"
ROUTE_HREF = "/assets/css/legacy-routing-pages.css"
TOKEN_LINK = f'<link rel="stylesheet" href="{TOKEN_VERSIONED_HREF}" data-rd-universal="tokens">'
EDITORIAL_LINK = (
    f'<link rel="stylesheet" href="{EDITORIAL_HREF}" '
    'data-rd-universal="editorial">'
)
THEME_COLOUR = "#0d2137"

HTML_TAG_RE = re.compile(r"<html(?P<attrs>[^>]*)>", re.I)
THEME_META_RE = re.compile(
    r'<meta\s+name=["\']theme-color["\']\s+content=["\'][^"\']*["\']\s*/?>',
    re.I,
)


import sys as _sys  # noqa: E402
_sys.path.insert(0, str(Path(__file__).resolve().parent))
from clean_urls import clean_sitemaps, clean_text, redirect_targets, resolve_canonical  # noqa: E402
from archive_integrity import run as archive_integrity  # noqa: E402
from publisher_markup import enrich_text  # noqa: E402
from archive_pages import build as build_archive_pages  # noqa: E402
from internal_links import build as build_internal_links  # noqa: E402
import dead_links  # noqa: E402
import seo_link_hygiene  # noqa: E402
from takedown_sweep import public_files  # noqa: E402

FEEDS = ("rss.xml",)


def public_pages(root: Path = ROOT) -> list[Path]:
    pages: set[Path] = set()
    for filename in PUBLIC_ROOT_FILES:
        path = root / filename
        if path.exists():
            pages.add(path)
    for dirname in PUBLIC_DIRS:
        folder = root / dirname
        if folder.exists():
            pages.update(path for path in folder.rglob("*.html") if path.is_file())
    return sorted(pages)


_CANONICAL_RE = re.compile(r'<link rel="canonical"', re.I)


def address_only_pages(root: Path = ROOT) -> list[Path]:
    """Indexable pages outside the themed set that still need clean addresses.

    The theme contract (PUBLIC_ROOT_FILES / PUBLIC_DIRS) is a deliberate list,
    but URL cleaning is not a theme choice: every page that declares a
    canonical must declare the address that answers 200. On 26 Nov 2026
    Ahrefs found 13 pages added after the list was written (advertise,
    advertising-media-pack, my-rochdale, news-alerts, roadworks, whats-on,
    weather/*, guides/*) still declaring their 308-redirecting .html address
    as canonical, which also made their sitemap entries "non-canonical".
    """
    themed = set(public_pages(root))
    pages = []
    for path in public_files(root):
        if path.suffix != ".html" or path in themed:
            continue
        head = path.read_text(encoding="utf-8", errors="ignore").split("</head>", 1)[0]
        if _CANONICAL_RE.search(head):
            pages.append(path)
    return pages


def _stamp_html_tag(text: str) -> str:
    match = HTML_TAG_RE.search(text)
    if not match:
        return text
    attrs = match.group("attrs")
    if "data-rd-theme=" in attrs:
        return text
    replacement = f'<html{attrs} data-rd-theme="newspaper">'
    return text[: match.start()] + replacement + text[match.end() :]


def _normalise_theme_colour(text: str) -> str:
    if not THEME_META_RE.search(text):
        return text
    return THEME_META_RE.sub(
        f'<meta name="theme-color" content="{THEME_COLOUR}">', text, count=1
    )


def _has_stylesheet(text: str, href: str) -> bool:
    return href in text


def normalise_text(path: Path, text: str) -> str:
    if "</head>" not in text.lower():
        return text

    # Internal links and canonicals use the address that answers 200, not the
    # .html address Cloudflare redirects (see clean_urls.py).
    result = enrich_text(clean_text(text))
    result = _stamp_html_tag(result)
    result = _normalise_theme_colour(result)
    # Refresh existing links as well as new ones: returning readers may hold
    # the malformed token stylesheet in their browser cache for four hours.
    result = re.sub(
        r'(?P<prefix>href=["\'])/assets/css/rd-tokens\.css(?:\?[^"\']*)?(?P<quote>["\'])',
        lambda match: match.group("prefix") + TOKEN_VERSIONED_HREF + match.group("quote"),
        result,
    )

    # Rebuilt route pages already consume the canonical tokens through their
    # dedicated stylesheet. Merely stamp the HTML contract; do not add a second
    # broad component layer over them.
    if path.name in DEDICATED_ROUTE_FILES and _has_stylesheet(result, ROUTE_HREF):
        if not _has_stylesheet(result, TOKEN_HREF):
            result = result.replace("</head>", f"  {TOKEN_LINK}\n</head>", 1)
        return result

    links: list[str] = []
    if not _has_stylesheet(result, TOKEN_HREF):
        links.append(TOKEN_LINK)
    if not _has_stylesheet(result, EDITORIAL_HREF):
        links.append(EDITORIAL_LINK)

    if links:
        insertion = "  <!-- Universal Rochdale Daily newspaper theme -->\n  " + "\n  ".join(links) + "\n"
        result = result.replace("</head>", insertion + "</head>", 1)
    return result


def normalise(root: Path = ROOT, *, check: bool = False) -> tuple[int, list[str]]:
    changed: list[str] = []
    targets = redirect_targets(root)
    for path in public_pages(root):
        original = path.read_text(encoding="utf-8")
        updated = resolve_canonical(normalise_text(path, original), targets)
        if updated == original:
            continue
        changed.append(path.relative_to(root).as_posix())
        if not check:
            path.write_text(updated, encoding="utf-8")
    # Duplicated and mislabelled archive pages leave the index before the
    # sitemaps are cleaned, so the sitemaps list only what may be indexed.
    for page in archive_integrity(root, check=check):
        if page not in changed:
            changed.append(page)
    if not check:
        # Repair stories before deriving month, topic and ward indexes so the
        # final newspaper uses one consistent set of titles and classifications.
        # A story naming a full postcode takes that postcode's ward, so the
        # lookups must be on file before the tags are stamped. Only for the
        # real site (not a test's temporary copy), and never a reason to stop
        # publishing: without an answer the story simply stays untagged.
        if root.resolve() == ROOT.resolve():
            try:
                from ward_postcode_evidence import refresh as refresh_ward_postcodes
                refresh_ward_postcodes(root)
            except Exception as error:  # noqa: BLE001
                print(f"::warning title=Ward postcodes::Lookup skipped ({type(error).__name__}: {error})")
        from archive_quality import apply as apply_archive_quality
        apply_archive_quality(root, images=True, network_images=False)
        # archive_quality rewrites every <title> through title_tag(), which
        # shortens long headlines to 70 characters. Two different stories can
        # shorten to the same title, and that also strips the publication date
        # archive_integrity added above to tell shared titles apart. Without
        # this second pass the --check run that follows always finds those
        # pages "needing normalisation" again and fails the publish.
        for page in archive_integrity(root, check=False):
            if page not in changed:
                changed.append(page)
        # archive_quality rewrites titles and descriptions from stored records,
        # undoing the link/canonical/social/description rules of
        # seo_link_hygiene (Ahrefs, 30 Nov 2026). Re-applied here, after it.
        hygiene = seo_link_hygiene.sweep(root)
        for page in hygiene.get("changed", []):
            if page not in changed:
                changed.append(page)
    # The month-by-month archive lists only what is indexable, so it is built
    # after the archive sweep, and themed like every other public page.
    pages, stale = build_archive_pages(root)
    # Story text links to place and topic hubs, and the hubs list every story.
    link_pages, link_stale = build_internal_links(root)
    pages.update(link_pages)
    stale += link_stale
    site = seo_link_hygiene.Site(root)
    for path, html in pages.items():
        html = seo_link_hygiene.fix_page(path.relative_to(root).as_posix(), normalise_text(path, html), site)
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if html == current:
            continue
        rel = path.relative_to(root).as_posix()
        if rel not in changed:
            changed.append(rel)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(html, encoding="utf-8")
    for path in stale:
        changed.append(path.relative_to(root).as_posix())
        if not check:
            path.unlink()
    for path in address_only_pages(root):
        original = path.read_text(encoding="utf-8")
        updated = resolve_canonical(clean_text(original), targets)
        if updated == original:
            continue
        rel = path.relative_to(root).as_posix()
        if rel not in changed:
            changed.append(rel)
        if not check:
            path.write_text(updated, encoding="utf-8")
    # Last of the page passes, on the finished site: no page may link to a
    # story page that is not there (see dead_links.py).
    for rel in dead_links.sweep(root, check=check):
        if rel not in changed:
            changed.append(rel)
    # A briefing can qualify for a topic hub only because it links to another
    # story about that topic.  The dead-link sweep above can remove that last
    # qualifying entry, so rebuild the topic/place hubs from the finished
    # article pages.  Without this pass the immediately following --check run
    # sees stale hub counts and fails publication even though the sweep made
    # the correct repair.
    refreshed_pages, refreshed_stale = build_internal_links(root)
    site = seo_link_hygiene.Site(root)
    for path, html in refreshed_pages.items():
        html = seo_link_hygiene.fix_page(path.relative_to(root).as_posix(), normalise_text(path, html), site)
        current = path.read_text(encoding="utf-8") if path.is_file() else None
        if html == current:
            continue
        rel = path.relative_to(root).as_posix()
        if rel not in changed:
            changed.append(rel)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(html, encoding="utf-8")
    for path in refreshed_stale:
        rel = path.relative_to(root).as_posix()
        if rel not in changed:
            changed.append(rel)
        if not check:
            path.unlink()
    # The refreshed hubs are derived only from live article pages, but keep
    # the no-dead-links invariant explicit at the final page boundary.
    for rel in dead_links.sweep(root, check=check):
        if rel not in changed:
            changed.append(rel)
    changed += clean_sitemaps(root, check=check)
    if not check:
        # Share-image crops nothing points at any more. Last, once every page
        # is in its final form. Cloudflare Pages refuses a deployment of more
        # than 20,000 files; unpruned, this folder alone passed that.
        from og_images import prune_unreferenced
        pruned = prune_unreferenced(root)
        if pruned["removed"]:
            print(f"Share images: removed {pruned['removed']} unused crops, kept {pruned['kept']}.")
    for name in FEEDS:
        feed = root / name
        if feed.is_file():
            original = feed.read_text(encoding="utf-8")
            updated = clean_text(original)
            if updated != original:
                changed.append(name)
                if not check:
                    feed.write_text(updated, encoding="utf-8")
    return len(changed), changed


def validate(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    for path in public_pages(root):
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(root).as_posix()
        if 'data-rd-theme="newspaper"' not in text:
            errors.append(f"{rel}: missing data-rd-theme newspaper stamp")
        if path.name in DEDICATED_ROUTE_FILES and ROUTE_HREF in text:
            if TOKEN_HREF not in text:
                errors.append(f"{rel}: dedicated route is missing rd-tokens.css")
            continue
        if TOKEN_HREF not in text:
            errors.append(f"{rel}: missing direct rd-tokens.css link")
        if EDITORIAL_HREF not in text:
            errors.append(f"{rel}: missing editorial-theme.css link")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if any page needs normalising")
    args = parser.parse_args()

    if args.check:
        changed_count, changed = normalise(check=True)
        errors = validate()
        if changed_count or errors:
            if changed:
                print("Public theme normalisation required:")
                for path in changed[:80]:
                    print(f"  {path}")
                if len(changed) > 80:
                    print(f"  ... and {len(changed) - 80} more")
            for error in errors[:80]:
                print(f"ERROR: {error}")
            return 1
        print(f"Universal theme contract passed for {len(public_pages())} public pages.")
        return 0

    count, changed = normalise()
    print(f"Normalised universal theme on {count} public pages.")
    for path in changed[:30]:
        print(f"  {path}")
    if len(changed) > 30:
        print(f"  ... and {len(changed) - 30} more")
    errors = validate()
    if errors:
        for error in errors:
            print(f"ERROR: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
