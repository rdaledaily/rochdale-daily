#!/usr/bin/env python3
"""Point every internal link, canonical and sitemap entry at the URL that answers 200.

Cloudflare Pages serves page.html at /page and answers /page.html with a 308
redirect to it. The site was written with .html addresses throughout, so on
19 October 2026 the live search audit (seo_live_audit.py) found:

  * all 36 section, ward and archive pages listed in sitemap.xml at their .html
    address and declaring that address canonical, which is a redirect. Google
    is told the authoritative page is one that does not exist.
  * 20,535 internal links across 1,783 pages pointing at .html addresses, so
    almost every link a crawler follows costs it an extra request.
  * two sitemap entries for stories that had been taken down, answering 404.

This module rewrites those references to the clean address and drops sitemap
entries whose page no longer exists. It is applied by normalise_public_theme.py,
which every publishing lane runs last, so new pages are cleaned as they are
written and the theme check in CI fails if any are missed.
"""
from __future__ import annotations

import re
from pathlib import Path

SITE = "https://rochdaledaily.co.uk"

# Absolute internal URLs ending .html, wherever they appear (href, canonical,
# og:url, JSON-LD "url"/"item"/"@id"). Assets never end .html.
_ABSOLUTE_RE = re.compile(r"(https://rochdaledaily\.co\.uk(?:/[^\"'\s<>#?]*)?)\.html(?=[\"'#?\s<]|$)")
# Relative or root-relative hrefs ending .html. Excludes anything with a scheme.
_HREF_RE = re.compile(r'(?P<attr>\bhref=")(?P<path>(?![a-z][a-z0-9+.-]*:)(?!//)[^"#?]*?)\.html(?P<tail>[#?][^"]*)?"', re.I)


def _strip_index(path: str) -> str:
    """'/news/index' -> '/news/', 'index' -> './', '/index' -> '/'."""
    if path == "index":
        return "./"
    if path.endswith("/index"):
        return path[: -len("index")]
    return path


# Paid links all go through the advertising click tracker. Google requires paid
# links to say so (rel="sponsored"); a paid link that passes ranking credit can
# bring a manual penalty on the whole site.
# The tracker answers at go.rochdaledaily.co.uk (since 19 Dec 2026) and at its
# older rd-ads.*.workers.dev address; both count as paid links.
_TRACKER_A_RE = re.compile(
    r'<a\b[^>]*\bhref="https://(?:rd-ads\.[^"/]+|go\.rochdaledaily\.co\.uk)/go/[^"]*"[^>]*>', re.I
)
_REL_RE = re.compile(r'\srel="([^"]*)"', re.I)
PAID_REL = ("sponsored", "nofollow", "noopener", "noreferrer")


def mark_paid_links(text: str) -> str:
    def fix(match: re.Match[str]) -> str:
        tag = match.group(0)
        rel = _REL_RE.search(tag)
        have = rel.group(1).split() if rel else []
        wanted = list(PAID_REL) + [r for r in have if r not in PAID_REL]
        if all(r in have for r in PAID_REL):
            return tag
        value = f' rel="{" ".join(wanted)}"'
        return _REL_RE.sub(value, tag, count=1) if rel else tag[:-1] + value + ">"
    return _TRACKER_A_RE.sub(fix, text)


try:
    from locality_rules import SOURCE_DENY_DOMAINS as DENIED_HOSTS
except Exception:  # pragma: no cover - the rules module is always shipped
    DENIED_HOSTS = set()

# A link to a denied host (spam, hijacked or piracy pages) must not appear on
# any page, whatever wrote it: such links tell Google the site vouches for a
# bad neighbourhood. A source-list item is removed; inline, the words stay.
_DENIED_ITEM_RE = re.compile(r'<li>\s*<a\b[^>]*\bhref="https?://([^"/:]+)[^"]*"[^>]*>.*?</a>\s*</li>', re.S | re.I)
_DENIED_A_RE = re.compile(r'<a\b[^>]*\bhref="https?://([^"/:]+)[^"]*"[^>]*>(.*?)</a>', re.S | re.I)


def _denied(host: str) -> bool:
    host = host.lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in DENIED_HOSTS)


def strip_denied_links(text: str) -> str:
    if not DENIED_HOSTS or not any(d in text for d in DENIED_HOSTS):
        return text
    text = _DENIED_ITEM_RE.sub(lambda m: "" if _denied(m.group(1)) else m.group(0), text)
    return _DENIED_A_RE.sub(lambda m: m.group(2) if _denied(m.group(1)) else m.group(0), text)


def clean_text(text: str) -> str:
    def absolute(match: re.Match[str]) -> str:
        return _strip_index(match.group(1)) if match.group(1) != SITE else SITE + "/"

    def href(match: re.Match[str]) -> str:
        path = _strip_index(match.group("path"))
        return f'{match.group("attr")}{path}{match.group("tail") or ""}"'

    text = _ABSOLUTE_RE.sub(absolute, text)
    return strip_denied_links(mark_paid_links(_HREF_RE.sub(href, text)))


def file_for_url(url: str, root: Path) -> Path | None:
    """The file Cloudflare Pages would serve for an internal URL, or None."""
    if not url.startswith(SITE):
        return None
    path = url[len(SITE):].split("#", 1)[0].split("?", 1)[0].lstrip("/")
    candidates = []
    if path == "" or path.endswith("/"):
        candidates.append(root / path / "index.html")
    elif path.endswith(".html"):
        candidates.append(root / path)
    else:
        candidates += [root / f"{path}.html", root / path / "index.html", root / path]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


_HEAD_CANON_RE = re.compile(r'<link rel="canonical" href="([^"]+)"')
_HEAD_ROBOTS_RE = re.compile(r'<meta name="robots" content="([^"]+)"')


def indexable_as(page: Path, url: str) -> bool:
    """A sitemap may only list a page Google may index, at its own canonical address."""
    if page.suffix != ".html":
        return True
    head = page.read_text(encoding="utf-8", errors="ignore").split("</head>", 1)[0]
    robots = _HEAD_ROBOTS_RE.search(head)
    if robots and "noindex" in robots.group(1).lower():
        return False
    canonical = _HEAD_CANON_RE.search(head)
    if canonical and clean_text(canonical.group(1)).rstrip("/") != url.rstrip("/"):
        return False
    return True


def article_sitemap_slug(row: object) -> str:
    """A published feed record may still be editorially held or hidden."""
    if not isinstance(row, dict):
        return ""
    if str(row.get("status") or "published").strip().lower() != "published":
        return ""
    if any(row.get(flag) is True for flag in ("draft", "requires_approval", "hidden", "noindex")):
        return ""
    slug = str(row.get("slug") or "").strip().strip("/")
    return slug if re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug) else ""


def article_sitemap_page(slug: str, root: Path, redirects: set[str]) -> bool:
    """Apply the same checks before deduplication in the news and image feeds."""
    url = f"{SITE}/articles/{slug}"
    if not slug or is_redirected(url, redirects):
        return False
    page = file_for_url(url, root)
    return page is not None and page.suffix == ".html" and indexable_as(page, url)


def redirect_sources(root: Path) -> set[str]:
    """Paths _redirects sends elsewhere, without .html ('/articles/old-slug').

    Cloudflare Pages applies _redirects BEFORE static files, so a page file can
    still exist on disk while its address answers 301. On 26 Nov 2026 Ahrefs
    found two such addresses listed in sitemap.xml and image-sitemap.xml.
    """
    sources: set[str] = set()
    try:
        lines = (root / "_redirects").read_text(encoding="utf-8").splitlines()
    except OSError:
        return sources
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and not parts[0].startswith("#"):
            sources.add(parts[0].removesuffix(".html").rstrip("/") or "/")
    return sources


def redirect_targets(root: Path) -> dict[str, str]:
    """_redirects as {source path: destination path}, both without .html.

    The first rule for a source wins, as on Cloudflare Pages.
    """
    targets: dict[str, str] = {}
    try:
        lines = (root / "_redirects").read_text(encoding="utf-8").splitlines()
    except OSError:
        return targets
    for line in lines:
        parts = line.split()
        if len(parts) >= 2 and not parts[0].startswith("#"):
            source = parts[0].removesuffix(".html").rstrip("/") or "/"
            dest = parts[1].split("#", 1)[0]
            if dest.startswith(SITE):
                dest = dest[len(SITE):]
            if not dest.startswith("/"):
                continue  # external destination: leave the canonical alone
            targets.setdefault(source, dest.removesuffix(".html").rstrip("/") or "/")
    return targets


_CANONICAL_TAG_RE = re.compile(r'(<link rel="canonical" href=")(https://rochdaledaily\.co\.uk[^"]*)(")')
_OG_URL_TAG_RE = re.compile(r'(<meta property="og:url" content=")(https://rochdaledaily\.co\.uk[^"]*)(")')


def resolve_canonical(text: str, targets: dict[str, str]) -> str:
    """Point a canonical (and og:url) that names a redirecting address at the
    page the redirect ends on.

    On 30 Nov 2026 Ahrefs reported nine "Canonical points to redirect" errors.
    Two were pages that kept naming a duplicate as canonical after
    merge_duplicates.py turned that duplicate into a 301 back to them, so
    Google was told the authoritative copy is an address that redirects.
    Following the chain (at most five hops, loops stop) gives the address
    that actually answers 200, which for those pages is the page itself.
    """
    if not targets:
        return text

    def resolve(match: re.Match[str]) -> str:
        url = match.group(2)
        path = url[len(SITE):].split("#", 1)[0].split("?", 1)[0]
        key = path.removesuffix(".html").rstrip("/") or "/"
        seen = set()
        while key in targets and key not in seen and len(seen) < 5:
            seen.add(key)
            key = targets[key]
        if not seen:
            return match.group(0)
        return f"{match.group(1)}{SITE}{key if key != '/' else '/'}{match.group(3)}"

    head, sep, body = text.partition("</head>")
    if not sep:
        return text
    head = _CANONICAL_TAG_RE.sub(resolve, head, count=1)
    head = _OG_URL_TAG_RE.sub(resolve, head, count=1)
    return head + sep + body


def is_redirected(url: str, sources: set[str]) -> bool:
    if not url.startswith(SITE):
        return False
    path = url[len(SITE):].split("#", 1)[0].split("?", 1)[0]
    return (path.removesuffix(".html").rstrip("/") or "/") in sources


_URL_BLOCK_RE = re.compile(r"\s*<url>.*?</url>", re.S)
_LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>")


def clean_sitemap_text(text: str, root: Path) -> tuple[str, int]:
    """Clean every address, and drop <url> entries whose page does not exist
    or whose address _redirects sends elsewhere."""
    dropped = 0
    redirected = redirect_sources(root)

    def block(match: re.Match[str]) -> str:
        nonlocal dropped
        loc = _LOC_RE.search(match.group(0))
        if loc and not re.search(r"\.(?:jpe?g|png|webp|gif|svg)$", loc.group(1), re.I):
            page = file_for_url(loc.group(1), root)
            if (page is None or is_redirected(loc.group(1), redirected)
                    or not indexable_as(page, clean_text(loc.group(1)))):
                dropped += 1
                return ""
        return match.group(0)

    return clean_text(_URL_BLOCK_RE.sub(block, text)), dropped


SITEMAPS = ("sitemap.xml", "news-sitemap.xml", "image-sitemap.xml")


def clean_sitemaps(root: Path, *, check: bool = False) -> list[str]:
    changed = []
    for name in SITEMAPS:
        path = root / name
        if not path.is_file():
            continue
        original = path.read_text(encoding="utf-8")
        updated, _ = clean_sitemap_text(original, root)
        if updated != original:
            changed.append(name)
            if not check:
                path.write_text(updated, encoding="utf-8")
    return changed
