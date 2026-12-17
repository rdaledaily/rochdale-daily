#!/usr/bin/env python3
"""Site-wide link and head hygiene, run as the last page pass of every lane.

Ahrefs Site Audit, 30 Nov 2026, still flagged these after the article
generator itself was fixed, because they are properties of the whole site
(every generator, the archive and the hand-written pages), not of one
template:

* "Page has links to redirect" (260): internal links to URLs that _redirects
  sends elsewhere -- merged duplicates, retired stories, old slugs. Each link
  now points straight at the page the redirect chain ends on.
* "Canonical points to redirect" (9): a canonical naming a redirected URL,
  or naming the page's own .html address (Pages answers that with 308).
  Canonicals and og:url now name the final, tidy address.
* "Open Graph tags missing" (75) / "X (Twitter) card missing" (76): ward,
  section, archive, trust and utility pages had none. Pages without them get
  the standard set built from the page's own title, description and canonical.
* "Meta description too short" (115): article pages whose excerpt is one
  short line (Morning Briefings, match reports). The description is lengthened
  from the story's own opening paragraphs, never invented, and capped at 155.
* "Title too long" (5): section and topic hubs. Same 70-character rule as
  article pages (headline_style.shorten_title).

Only rewrites when the destination is a page that exists, so a link is never
pointed at a 404. Idempotent: a page already within the rules is untouched.
"""
from __future__ import annotations

import html
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[1]
SITE = "https://rochdaledaily.co.uk"
HOST = "rochdaledaily.co.uk"
DEFAULT_IMAGE = f"{SITE}/assets/img/logo.png"

# Directories that are not public pages (editor tools are noindex and
# unlinked; scraper/ and docs/ hold sources and fixtures).
SKIP_DIRS = {".git", ".github", "node_modules", "scraper", "docs", "editor", "functions", "reports", "tests"}

DESC_MIN = 110
DESC_MAX = 155
# Listing hubs (sections, topics, wards, towns, monthly archives) describe
# themselves in one short line. Where that line is under 110 characters it is
# completed with this sentence -- true of every hub, and the paper's target
# search phrase (editor, 14 Nov 2026: "Rochdale local news").
HUB_SUFFIX = "The latest Rochdale news from Rochdale Daily, updated through the day."
HUB_SUFFIX_SHORT = "Rochdale news from Rochdale Daily."
# Editor, 15 Dec 2026: "Rochdale local news" and "Rochdale news paper" dropped as
# targets (Ahrefs: 0 UK searches a month each; "Rochdale news" 5,000). Pages
# that already carry the old wording are moved to the new one.
OLD_HUB_SUFFIXES = (
    ("The latest Rochdale local news from Rochdale Daily, updated through the day.", HUB_SUFFIX),
    ("Rochdale local news from Rochdale Daily.", HUB_SUFFIX_SHORT),
)
HUB_DIRS = {"news", "wards", "guides", "notices", "groups", "weather"}
HUB_PAGES = {"heywood.html", "middleton.html", "milnrow.html", "littleborough.html", "archive.html", "whats-on.html", "roadworks.html"}

_A_HREF = re.compile(r'(<a\b[^>]*?\bhref=")([^"]+)(")', re.I)
_CANONICAL = re.compile(r'(<link rel="canonical" href=")([^"]+)(")', re.I)
_OG_URL = re.compile(r'(<meta property="og:url" content=")([^"]+)(")', re.I)
_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_DESC = re.compile(r'<meta name="description" content="([^"]*)"', re.I)
_DESC_TAGS = re.compile(
    r'(<meta (?:name="description"|property="og:description"|name="twitter:description") content=")([^"]*)(")',
    re.I,
)
_TAG = re.compile(r"<[^>]+>")
_ROBOTS_NOINDEX = re.compile(r'<meta[^>]+name="robots"[^>]+content="[^"]*noindex', re.I)
# The story copy itself (after headline, hero, standfirst and byline).
_ARTICLE_BODY = re.compile(r'<div class="article-copy"[^>]*>', re.I)
_PARA = re.compile(r"<p\b[^>]*>(.*?)</p>", re.S | re.I)
# A listing page (Morning Briefing) names its stories as <li><a><strong>.
_LIST_HEADLINE = re.compile(r"<li>\s*<a\b[^>]*>\s*<strong>(.*?)</strong>", re.S | re.I)


# --------------------------------------------------------------- the site map

def public_pages(root: Path) -> list[Path]:
    pages = []
    for path in root.rglob("*.html"):
        rel = path.relative_to(root)
        if rel.parts and rel.parts[0] in SKIP_DIRS:
            continue
        pages.append(path)
    return pages


def load_redirects(root: Path) -> dict[str, str]:
    """Exact internal redirect sources -> destination path (first rule wins,
    as on Cloudflare Pages). Splats, placeholders and off-site targets are
    left out: they are not page moves."""
    rules: dict[str, str] = {}
    try:
        lines = (root / "_redirects").read_text(encoding="utf-8").splitlines()
    except OSError:
        return rules
    for line in lines:
        parts = line.split()
        if len(parts) < 2 or line.lstrip().startswith("#"):
            continue
        source, target = parts[0], parts[1]
        if "*" in source or ":" in source or not source.startswith("/"):
            continue
        status = parts[2] if len(parts) > 2 else "302"
        if status not in {"301", "302", "303", "307", "308"}:
            continue  # 200 rewrites are proxies, not moves
        split = urlsplit(target)
        if split.netloc and HOST not in split.netloc:
            continue
        rules.setdefault(source, (split.path or "/") + (("#" + split.fragment) if split.fragment else ""))
    return rules


class Site:
    def __init__(self, root: Path):
        self.root = root
        self.redirects = load_redirects(root)
        self.files = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and ".git" not in p.parts}

    def serves(self, path: str) -> bool:
        """True when Pages answers this path with a page (200), not a redirect or 404."""
        if path in self.redirects:
            return False
        rel = path.lstrip("/")
        if path.endswith("/"):
            return (rel + "index.html") in self.files
        if rel.endswith(".html"):
            return False  # Pages 308s /x.html to /x
        return rel in self.files or (rel + ".html") in self.files

    def tidy(self, path: str) -> str:
        """The address Pages serves a file at: /x.html -> /x, /d/index.html -> /d/."""
        if path.endswith("/index.html"):
            return path[: -len("index.html")]
        if path.endswith(".html") and path.lstrip("/") in self.files:
            return path[: -len(".html")]
        return path

    def final(self, path: str) -> str | None:
        """Where a path ends up after redirects, if that is a different, real page."""
        seen = set()
        current = path
        while current in self.redirects and current not in seen:
            seen.add(current)
            current = self.redirects[current].split("#", 1)[0] or "/"
        current = self.tidy(current)
        if current == path or not self.serves(current):
            return None
        return current


# ---------------------------------------------------------------- rewriting

def _internal_path(href: str, base: str = "/") -> tuple[str, str, str] | None:
    """(prefix, path, suffix) for an internal page href, else None.

    prefix is SITE for absolute links, "" for root-relative ones, and the
    page's own directory for relative ones (read-next cards on article pages
    link as href="other-slug")."""
    raw = html.unescape(href)
    if raw.startswith(("#", "mailto:", "tel:", "javascript:", "data:", "sms:")) or "${" in raw or "{{" in raw:
        return None
    split = urlsplit(raw)
    if split.scheme and split.scheme not in {"http", "https"}:
        return None
    if split.netloc:
        if split.netloc not in {HOST, "www." + HOST}:
            return None
        prefix = f"{SITE}"
    elif raw.startswith("/") and not raw.startswith("//"):
        prefix = ""
    elif split.path and not raw.startswith("//") and "/" not in split.path and not split.path.startswith("."):
        prefix = "rel:"
        path = base + unquote(split.path)
        suffix = ("?" + split.query if split.query else "") + ("#" + split.fragment if split.fragment else "")
        return prefix, path, suffix
    else:
        return None
    suffix = ("?" + split.query if split.query else "") + ("#" + split.fragment if split.fragment else "")
    return prefix, unquote(split.path) or "/", suffix


def rewrite_links(page: str, site: Site, base: str = "/") -> tuple[str, int]:
    count = 0

    def _fix(match: re.Match) -> str:
        nonlocal count
        parsed = _internal_path(match.group(2), base)
        if not parsed:
            return match.group(0)
        prefix, path, suffix = parsed
        if path not in site.redirects:
            return match.group(0)  # .html tidying is done at the edge already
        final = site.final(path)
        if not final:
            return match.group(0)
        count += 1
        if prefix == "rel:":
            # Stay relative when the destination is in the same directory.
            new = final[len(base):] if final.startswith(base) and "/" not in final[len(base):] else final
        else:
            new = prefix + final
        return match.group(1) + html.escape(new + suffix, quote=True) + match.group(3)

    return _A_HREF.sub(_fix, page), count


def rewrite_self_urls(page: str, site: Site) -> tuple[str, int]:
    """Canonical and og:url name the page's final, tidy address."""
    count = 0

    def _fix(match: re.Match) -> str:
        nonlocal count
        parsed = _internal_path(match.group(2))
        if not parsed:
            return match.group(0)
        _, path, _ = parsed
        final = site.final(path)
        if not final:
            return match.group(0)
        count += 1
        return match.group(1) + SITE + final + match.group(3)

    page = _CANONICAL.sub(_fix, page, count=1)
    page = _OG_URL.sub(_fix, page, count=1)
    return page, count


def _text(fragment: str) -> str:
    return " ".join(html.unescape(_TAG.sub(" ", fragment)).split())


def description_text(value: object) -> str:
    """Plain text for search, social and NewsArticle descriptions.

    Some older excerpts include a second paragraph complete with a class
    attribute. Strip markup before shortening the excerpt or quoting a tag.
    Keep comparisons such as "under 5 < 10" intact.
    """
    text = str(value or "")
    if "<" in text or "&lt;" in text:
        text = html.unescape(text)
        # Prefer a complete opening sentence to a clipped second paragraph.
        first, separator, rest = text.partition('<p class="first">')
        if separator and first.rstrip().endswith((".", "!", "?")) and rest.rstrip().endswith(("...", "…")):
            text = first
        text = re.sub(r"</?[a-zA-Z][\w:.-]*\b[^<>]*>", " ", text)
    return " ".join(text.split())


def _attr(value: str) -> str:
    return html.escape(value, quote=True)


def add_social_tags(page: str) -> bool | str:
    """Standard Open Graph + X card for a page that carries none."""
    if 'property="og:title"' in page or "</head>" not in page:
        return False
    title_match = _TITLE.search(page)
    if not title_match:
        return False
    title = _text(title_match.group(1))
    desc_match = _DESC.search(page)
    description = html.unescape(desc_match.group(1)) if desc_match else ""
    canonical = _CANONICAL.search(page)
    tags = [
        '<meta property="og:type" content="website">',
        '<meta property="og:site_name" content="Rochdale Daily">',
        f'<meta property="og:title" content="{_attr(title)}">',
    ]
    if description:
        tags.append(f'<meta property="og:description" content="{_attr(description)}">')
    if canonical and 'property="og:url"' not in page:
        tags.append(f'<meta property="og:url" content="{canonical.group(2)}">')
    if 'property="og:image"' not in page:
        tags.append(f'<meta property="og:image" content="{DEFAULT_IMAGE}">')
    if 'name="twitter:card"' not in page:
        tags.append('<meta name="twitter:card" content="summary">')
        tags.append(f'<meta name="twitter:title" content="{_attr(title)}">')
        if description:
            tags.append(f'<meta name="twitter:description" content="{_attr(description)}">')
    return page.replace("</head>", "\n".join(tags) + "\n</head>", 1)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'‘“£])", text) if s.strip()]


def lengthen_description(page: str) -> str | None:
    """An article description under 110 characters grows from the story's own
    opening paragraphs, whole sentences only, up to 155 characters."""
    match = _DESC.search(page)
    if not match:
        return None
    current = " ".join(html.unescape(match.group(1)).split())
    if len(current) >= DESC_MIN:
        return None
    body = _ARTICLE_BODY.search(page)
    if not body:
        return None
    # The body holds nested blocks (ad slots, figures), so read paragraphs from
    # its opening rather than matching to a closing </div>.
    opening = page[body.end(): body.end() + 20000]
    # Sentences come only from the story's opening, before its first section
    # heading: later paragraphs are weather lines, listings and the
    # "published every day at 9am" foot, which say nothing about the story.
    lede = re.split(r"<h[2-6]\b|<ul\b|<ol\b|<aside\b|<figure\b", opening, maxsplit=1, flags=re.I)[0]
    sentences: list[str] = []
    for para in _PARA.findall(lede):
        sentences.extend(_sentences(_text(para)))
        if sum(len(s) + 1 for s in sentences) > DESC_MAX * 2:
            break
    built = current
    for sentence in sentences:
        if sentence.rstrip(".") in built or sentence in current:
            continue
        candidate = f"{built.rstrip()} {sentence}".strip() if built else sentence
        if len(candidate) > DESC_MAX:
            break
        built = candidate
    if len(built) < DESC_MIN:
        # A listing page: add the stories it lists, whole headlines only.
        named: list[str] = []
        for headline in (_text(h) for h in _LIST_HEADLINE.findall(opening)):
            if not headline:
                continue
            candidate = f"{built} Including: {'; '.join(named + [headline])}."
            if len(candidate) > DESC_MAX:
                continue  # a long headline is skipped, a shorter one may fit
            named.append(headline)
        if named:
            built = f"{built} Including: {'; '.join(named)}."
    if len(built) <= len(current) or len(built) < DESC_MIN:
        return None  # nothing whole-sentence long enough to add; leave as written
    escaped = _attr(built)
    return _DESC_TAGS.sub(lambda m: m.group(1) + escaped + m.group(3), page)


def complete_hub_description(page: str) -> str | None:
    match = _DESC.search(page)
    if not match:
        return None
    current = " ".join(html.unescape(match.group(1)).split())
    if any(old in current for old, _ in OLD_HUB_SUFFIXES):
        for old, replacement in OLD_HUB_SUFFIXES:
            current = current.replace(old, replacement)
        escaped = _attr(current)
        return _DESC_TAGS.sub(lambda m: m.group(1) + escaped + m.group(3), page)
    if len(current) >= DESC_MIN or HUB_SUFFIX_SHORT in current or HUB_SUFFIX in current:
        return None
    if current and current[-1] not in ".!?":
        current += "."
    built = ""
    for suffix in (HUB_SUFFIX, HUB_SUFFIX_SHORT):
        candidate = f"{current} {suffix}".strip()
        if DESC_MIN <= len(candidate) <= DESC_MAX:
            built = candidate
            break
    if not built:
        return None
    escaped = _attr(built)
    return _DESC_TAGS.sub(lambda m: m.group(1) + escaped + m.group(3), page)


def cap_description(page: str) -> str | None:
    """Any page: a description over 160 characters is cut at a word to 155."""
    def _cap(match: re.Match) -> str:
        value = " ".join(html.unescape(match.group(2)).split())
        if len(value) <= 160:
            return match.group(0)
        short = value[:DESC_MAX - 3].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
        return match.group(1) + _attr(short) + match.group(3)
    fixed = _DESC_TAGS.sub(_cap, page)
    return fixed if fixed != page else None


def shorten_title(page: str) -> str | None:
    try:
        from seo_page_sweep import fix_title
    except Exception:
        return None
    fixed = fix_title(page)
    return fixed if fixed != page else None


# ------------------------------------------------------------------- driver

def fix_page(rel: str, original: str, site: Site, stats: dict[str, int] | None = None) -> str:
    """Every rule above applied to one page's HTML. rel is its path from the
    site root (articles/x.html, news/sport.html, about.html)."""
    stats = stats if stats is not None else {}

    def bump(key: str, by: int = 1) -> None:
        stats[key] = stats.get(key, 0) + by

    base = "/" + (rel.rsplit("/", 1)[0] + "/" if "/" in rel else "")
    page, links = rewrite_links(original, site, base)
    bump("links_unredirected", links)
    page, selves = rewrite_self_urls(page, site)
    bump("self_urls_fixed", selves)
    if not _ROBOTS_NOINDEX.search(page):
        social = add_social_tags(page)
        if social:
            page = social
            bump("social_tags_added")
        top = rel.split("/", 1)[0] if "/" in rel else ""
        if top == "articles" and rel.count("/") == 1:
            longer = lengthen_description(page)
        elif top in HUB_DIRS or rel in HUB_PAGES:
            longer = complete_hub_description(page)
        else:
            longer = None
        if longer:
            page = longer
            bump("descriptions_lengthened")
        capped = cap_description(page)
        if capped:
            page = capped
            bump("descriptions_capped")
        shorter = shorten_title(page)
        if shorter:
            page = shorter
            bump("titles_shortened")
    return page


def sweep(root: Path = ROOT, *, check: bool = False) -> dict[str, int]:
    site = Site(root)
    stats = {"pages_scanned": 0, "pages_changed": 0, "links_unredirected": 0,
             "self_urls_fixed": 0, "social_tags_added": 0,
             "descriptions_lengthened": 0, "titles_shortened": 0}
    changed: list[str] = []
    for path in public_pages(root):
        try:
            original = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        stats["pages_scanned"] += 1
        rel = path.relative_to(root).as_posix()
        page = fix_page(rel, original, site, stats)
        if page != original:
            changed.append(rel)
            stats["pages_changed"] += 1
            if not check:
                path.write_text(page, encoding="utf-8")
    stats["changed"] = changed  # type: ignore[assignment]
    return stats


if __name__ == "__main__":
    result = sweep(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT)
    result.pop("changed", None)
    print(result)
