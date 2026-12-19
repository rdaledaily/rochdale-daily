"""Generate static, crawlable pages for Rochdale Daily articles.

This runs after ``scraper.py`` on each scheduled run. It first rebuilds the
homepage and derived archive feeds through ``frontpage_pipeline.py``, then
reads the permanent ``articles.json`` archive and writes one HTML file per
published article to ``articles/<slug>.html``.

Live article pages are regenerated so corrections and meaningful updates are
visible. Older pages that are no longer represented in legacy feed data are
retained to preserve published URLs. Explicit editorial takedowns are the
exception: blocklisted pages are deleted and omitted from the sitemap.
"""
from __future__ import annotations
from feature_policy import is_reserve_feature, normalise_feature
from source_presentation import generic_sources_markup, sanitise_article
from story_blocklist import is_blocked_article, load_blocklist
from publisher_markup import place as borough_place, publisher as full_publisher
import html
import json
import os
import re
import ad_slots as _ad_slots
from headline_style import title_tag as _title_tag
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from reader_copy import clean_social_headline, tidy_content_html, tidy_editor_html
import live_format
import story_checks
from pathlib import Path
from typing import Any

# One permanent address for the Morning Briefing (editor, 19 Dec 2026).
# Search Console 5-18 Dec 2026: "rochdale news" impressions were split across
# a dozen dated briefings (200-800 each, 1-3% click rate), each ranking for a
# few days before the next replaced it. /morning-briefing carries the latest
# briefing every day and every dated briefing names it as canonical, so the
# ranking builds on one URL. Dated briefings stay live as an archive.
MORNING_BRIEFING_PATH = Path(os.getenv('MORNING_BRIEFING_PATH', 'morning-briefing.html'))
MORNING_BRIEFING_TITLE = 'Rochdale News Today: Morning Briefing'


def is_morning_briefing(article: dict[str, Any]) -> bool:
    return (str(article.get('briefing_slot') or '').lower() == 'morning'
            or str(article.get('slug') or '').startswith('morning-briefing-'))
SITE_BASE_URL = os.getenv('SITE_BASE_URL', 'https://rochdaledaily.co.uk').rstrip('/')
ARTICLES_JSON = Path(os.getenv('ARTICLES_JSON', 'articles.json'))
OUTPUT_DIR = Path(os.getenv('ARTICLE_PAGES_DIR', 'articles'))
SITEMAP_PATH = Path(os.getenv('SITEMAP_PATH', 'sitemap.xml'))
CSS_SOURCE_PATH = Path(os.getenv('CSS_SOURCE_PATH', 'assets/css/site.css'))
BLOCKLIST_JSON = Path(os.getenv('STORY_BLOCKLIST_JSON', 'story_blocklist.json'))

LEGACY_COMMENT_MARKUP = [
    re.compile(r'<section class="comments-section".*?</section>\s*', re.S),
    re.compile(r'<div id="fb-root"></div>\s*', re.S),
    re.compile(r'<script[^>]*src="https://connect\.facebook\.net/[^"]*"[^>]*>\s*</script>\s*', re.S),
    re.compile(r'if \(window\.FB && window\.FB\.XFBML\) \{[^}]*\}\s*', re.S),
    # Dead CSS rules for the retired comments block, embedded in each
    # archived page's inline stylesheet.
    re.compile(r'\.comments-section[^{]*\{[^}]*\}\s*'),
    re.compile(r'\.comments-fallback[^{]*\{[^}]*\}\s*'),
    re.compile(r'\.comment-signup-box[^{]*\{[^}]*\}\s*'),
    re.compile(r'\.comment-eyebrow[^{]*\{[^}]*\}\s*'),
    re.compile(r'\.comment-rules[^{]*\{[^}]*\}\s*'),
]


# Story links on archived pages: the "Related stories" sidebar and the
# "Read next" block (lead card and list items) at the foot of the article.
RELATED_STORY_LINK = re.compile(
    r'<a\b[^>]*\bclass="(?:related-story|rn-card|rn-item)"[^>]*\bhref="(?P<href>[^"]+)"[^>]*>.*?</a>\s*', re.S
)
# A Read next column whose every link was removed: drop the empty heading too.
EMPTY_READ_NEXT_COLUMN = re.compile(
    r'<div class="rn-col"><h3 class="rn-heading">(?:(?!</h3>).)*</h3></div>', re.S
)


def prune_dead_related_links(pages_dir: Path, skip: set[str]) -> tuple[int, int]:
    """Remove related-story and Read next links that point at a missing page.

    Archived pages are never rewritten, so when a story is taken down or its
    page is otherwise removed, every archived page that listed it under
    "related" keeps a card for it: a headline and thumbnail that lead to a
    404. Measured 9 October 2026: 44 such cards on 42 archived pages, twelve
    missing targets. The Read next block (added 10 Sep) was not covered: on
    28 October it held 34 dead links on archived pages. Only same-folder
    links to a missing .html file are removed; every other link is left
    exactly as it is.

    Returns (pages changed, cards removed).
    """
    if not pages_dir.exists():
        return 0, 0
    existing = {path.name for path in pages_dir.glob('*.html')}
    changed = 0
    removed = 0

    for path in pages_dir.glob('*.html'):
        if path.stem in skip:
            continue
        original = path.read_text(encoding='utf-8')
        if not any(marker in original for marker in ('class="related-story"', 'class="rn-card"', 'class="rn-item"')):
            continue
        dropped = 0

        def keep_or_drop(match: re.Match[str]) -> str:
            nonlocal dropped
            target = match.group('href').split('#', 1)[0].split('?', 1)[0]
            if '/' in target or not re.fullmatch(r'[a-z0-9-]+(?:\.html)?', target):
                return match.group(0)
            filename = target if target.endswith('.html') else target + '.html'
            if filename in existing:
                return match.group(0)
            dropped += 1
            return ''

        cleaned = RELATED_STORY_LINK.sub(keep_or_drop, original)
        if dropped:
            cleaned = EMPTY_READ_NEXT_COLUMN.sub('', cleaned)
            path.write_text(cleaned, encoding='utf-8')
            changed += 1
            removed += dropped
    return changed, removed


def scrub_legacy_comment_markup(pages_dir: Path, skip: set[str]) -> int:
    """Strip the retired Facebook comments block from archived pages.

    Meta discontinued the Comments plugin on 10 February 2026; it renders
    as an invisible 0x0 element, leaving an empty "Have your say" box on
    every page that still embeds it. Live pages are fully regenerated each
    run, but archived pages (stories no longer in articles.json) are never
    rewritten, so their embedded markup is scrubbed in place here instead.
    """
    scrubbed = 0
    if not pages_dir.exists():
        return scrubbed
    for path in pages_dir.glob('*.html'):
        if path.stem in skip:
            continue
        original = path.read_text(encoding='utf-8')
        cleaned = original
        for pattern in LEGACY_COMMENT_MARKUP:
            cleaned = pattern.sub('', cleaned)
        cleaned = refresh_archived_newsletter(cleaned)
        if cleaned != original:
            path.write_text(cleaned, encoding='utf-8')
            scrubbed += 1
    return scrubbed


# Masthead modernisation for archived pages. Live pages are fully
# regenerated each run, but archived pages (stories no longer in
# articles.json) keep whatever masthead they were generated with: a bare
# text wordmark and the retired "Send us a story" button. Rewrite them in
# place to the current masthead -- the logo image with a hidden text
# fallback -- matching index.html and the live-page template above.
ARCHIVED_MASTHEAD_OLD = (
    '<a class="brand" href="../index.html" aria-label="Rochdale Daily home">\n'
    '        <span class="brand-text-fallback">ROCHDALE DAILY</span>\n'
    '      </a>'
)
ARCHIVED_MASTHEAD_NEW = (
    '<a class="brand" href="../index.html" aria-label="Rochdale Daily home">\n'
    '        <img class="brand-logo" src="/assets/img/logo.png" width="1292" height="706" '
    'alt="Rochdale Daily — independent local news" loading="eager" decoding="sync" '
    'onerror="this.hidden=true;document.getElementById(\'brand-text-fallback\').hidden=false">'
    '<span id="brand-text-fallback" class="brand-text-fallback" hidden>ROCHDALE DAILY</span>\n'
    '      </a>'
)
SEND_US_A_STORY_MARKUP = re.compile(
    r'\s*<a class="header-button solid" href="mailto:news@rochdaledaily\.co\.uk[^"]*">Send us a story</a>'
)


# Archived pages open with the masthead and nothing above or below it, so a
# reader arriving from a search result has the wordmark and no way into the
# rest of the paper. There are 1,130 of them and they are never regenerated,
# so the navigation is injected in place, the same way the wordmark itself was.
ARCHIVED_MASTHEAD_ANCHOR = '<header class="masthead">'
ARCHIVED_SHELL_MARKER = 'data-rd-archived-shell'


def legacy_redirect_rule(slug: str, target: str, redirects_path: Path = Path('_redirects')) -> bool:
    """Add /articles/<slug> (and its .html form) -> /articles/<target> 301; True if added."""
    try:
        current = redirects_path.read_text(encoding='utf-8')
    except OSError:
        current = ''
    sources = {line.split()[0] for line in current.splitlines() if line.strip() and not line.lstrip().startswith('#')}
    wanted = [f'/articles/{slug} /articles/{target} 301', f'/articles/{slug}.html /articles/{target} 301']
    missing = [rule for rule in wanted if rule.split()[0] not in sources]
    if not missing:
        return False
    redirects_path.write_text(current.rstrip('\n') + '\n' + '\n'.join(missing) + '\n', encoding='utf-8')
    return True


def modernise_archived_masthead(pages_dir: Path, skip: set[str]) -> int:
    """Bring archived pages' mastheads in line with the current template.

    Applies three rewrites to pages absent from the current archive: swap the
    text-only wordmark for the logo image with hidden fallback, remove the
    retired "Send us a story" button, and put the utility bar and edition bar
    above the masthead so the page is navigable. All three are exact/no-op
    safe, so already-modernised pages are left untouched on later runs -- the
    shell injection is guarded on its own marker attribute rather than on the
    markup, so a future change to the nav does not duplicate it.
    """
    updated = 0
    if not pages_dir.exists():
        return updated
    shell = archived_shell_markup()
    for path in pages_dir.glob('*.html'):
        if path.stem in skip:
            continue
        original = path.read_text(encoding='utf-8')
        redirect_target = LEGACY_CANONICAL_REDIRECTS.get(path.stem)
        if redirect_target:
            # A real 301, not a meta-refresh page: Ahrefs (30 Nov 2026) counted
            # these stubs as "Meta refresh redirect" + "Noindex page" while 50
            # internal links still pointed at them. The rule lands in
            # _redirects and the stub is deleted; seo_link_hygiene then points
            # every internal link straight at the story.
            if legacy_redirect_rule(path.stem, redirect_target):
                updated += 1
            path.unlink()
            continue
        cleaned = original.replace(ARCHIVED_MASTHEAD_OLD, ARCHIVED_MASTHEAD_NEW)
        cleaned = SEND_US_A_STORY_MARKUP.sub('', cleaned)
        # Utility bar above the masthead, edition bar below it -- the canvas
        # order. Both halves go in together or neither does, and only where the
        # page has a masthead and a </header> to hang them on.
        if (ARCHIVED_SHELL_MARKER not in cleaned
                and ARCHIVED_MASTHEAD_ANCHOR in cleaned
                and '</header>' in cleaned):
            cleaned = cleaned.replace(
                ARCHIVED_MASTHEAD_ANCHOR, shell[0] + '\n\n  ' + ARCHIVED_MASTHEAD_ANCHOR, 1
            )
            cleaned = cleaned.replace('</header>', '</header>\n\n  ' + shell[1], 1)
        if cleaned != original:
            path.write_text(cleaned, encoding='utf-8')
            updated += 1
    return updated


def archived_shell_markup() -> tuple[str, str]:
    """The utility bar and the edition bar, as two pieces for injection either
    side of an archived page's existing masthead.

    Deliberately NOT the same string as site_shell_markup(): that one carries
    the masthead, which an archived page already has, and a date, which would
    freeze at whatever day the page was last rewritten. This one states no
    date at all rather than a stale one.
    """
    utility = f'''<div class="utility" {ARCHIVED_SHELL_MARKER}>
    <div class="wrap utility-row">
      <div class="utility-left"><span class="date-stamp">Rochdale Daily &mdash; archive</span></div>
      <div class="utility-links">
        <a class="utility-tip" href="mailto:news@rochdaledaily.co.uk?subject=News%20tip">Send a news tip</a>
        <a href="/#newsletter">Newsletter</a>
      </div>
    </div>
  </div>'''
    edition = '''<nav class="primary-nav archived-nav" aria-label="Main navigation">
    <div class="wrap nav-row">
      <ul class="nav-list">
        <li><a href="/">News</a></li>
        <li><a href="/wards/">Your area</a></li>
        <li><a href="/#whats-on">What&rsquo;s On</a></li>
        <li><a href="/#democracy">Democracy</a></li>
        <li><a href="/#support">Community support</a></li>
        <li><a href="/#advertise">Local services</a></li>
        <li><a href="/write-a-column">Write a column</a></li>
        <li><a href="/contact.html">Contact</a></li>
      </ul>
      <a class="menu-search" href="/search.html" aria-label="Search Rochdale Daily"><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><circle cx="11" cy="11" r="7"/><line x1="16.5" y1="16.5" x2="21" y2="21"/></svg><span>Search</span></a>
    </div>
  </nav>'''
    return utility, edition


# Any leading @import in the inlined stylesheet, in any quoting style.
LEADING_IMPORT_PATTERN = re.compile(
    r'^\s*(?:/\*.*?\*/\s*)*@import\s+url\(\s*[\'"]?(/?assets/css/[a-z0-9_-]+\.css)[\'"]?\s*\)\s*;\s*',
    re.I | re.S,
)
# Linked directly rather than injected by cookie-consent.js, so article pages
# never paint without the editorial layer and never depend on a cached script.
# It goes AFTER the inline <style>: on equal specificity the later sheet wins,
# and this layer is meant to win. data-rd-asset tells addStyle() to skip it.
EDITORIAL_STYLESHEET_LINK = ('<link rel="stylesheet" href="/assets/css/editorial-theme.css" '
                            'data-rd-asset="/assets/css/editorial-theme.css">')


def load_site_css() -> tuple[str, str]:
    """The stylesheet inlined into every generated page, plus the <link> tags
    for anything it imported.

    In production CSS_SOURCE_PATH is assets/css/article-inline.css, which
    begins with @import url('/assets/css/site.css'); site.css in turn begins
    with @import of rd-tokens.css. Inside an inline <style> those imports are
    invisible to the browser's preload scanner -- each is only discovered once
    the previous sheet has been parsed -- so an article page blocked on TWO
    serial round trips before it had a colour or a font. The imports are lifted
    out here and emitted as <link> tags ahead of the <style>, in the same
    order, so the cascade is unchanged and the browser fetches everything in
    its first pass over the HTML. rd-tokens.css is always linked first because
    every other sheet depends on it.
    """
    if not CSS_SOURCE_PATH.exists():
        print(f'WARNING: {CSS_SOURCE_PATH} not found; generated pages will be unstyled.')
        return '', '<link rel="stylesheet" href="/assets/css/rd-tokens.css">'
    css = CSS_SOURCE_PATH.read_text(encoding='utf-8')
    hrefs: list[str] = []
    while True:
        match = LEADING_IMPORT_PATTERN.match(css)
        if not match:
            break
        href = '/' + match.group(1).lstrip('/')
        if href not in hrefs:
            hrefs.append(href)
        css = css[match.end():]
    if '/assets/css/rd-tokens.css' in hrefs:
        hrefs.remove('/assets/css/rd-tokens.css')
    hrefs.insert(0, '/assets/css/rd-tokens.css')
    if '@import' in css:
        print('WARNING: an @import remains inline in the article stylesheet; check its formatting.')
    links = '\n  '.join(f'<link rel="stylesheet" href="{href}">' for href in hrefs)
    return css, links


SITE_CSS, TOKEN_STYLESHEET_LINK = load_site_css()
SOURCE_DENY_DOMAINS = {'rochdaleonline.co.uk', 'pressreader.com', 'rochdaleobserver.co.uk', 'uklfi.com'}
SOURCE_DENY_NAMES = {'rochdale online', 'rochdale observer', 'pressreader', 'uk lawyers for israel', 'uklfi'}
CATEGORY_LABELS = {'crime': 'Crime', 'traffic': 'Traffic', 'transport': 'Transport', 'politics': 'Politics', 'education': 'Education', 'sport': 'Sport', 'events': 'Events', 'business': 'Business', 'community': 'Community', 'health': 'Health', 'showbiz': 'Showbiz', 'environment': 'Environment', 'news': 'News'}
CATEGORY_HUB_SLUGS = {'whats-on': 'events', 'whatson': 'events'}
LEGACY_CANONICAL_REDIRECTS = {
    'rochdale-businesses-urged-to-back-denehurst-house-in-30-a-month-veterans-challen': 'rochdale-100-businesses-challenge-denehurst-house-veterans',
    'partial-solar-eclipse-rochdale-12-august-2026': 'rochdale-partial-solar-eclipse-12-august-2026',
    'who-or-what-is-the-healey-dwarf': 'who-or-what-is-the-healey-dwarf-tracing-the-legend-from-roby-to-the-heritage-cen',
    'why-does-rochdale-say-cruckle': 'why-rochdale-says-cruckle',
}

def category_url(category: str) -> str:
    slug = str(category or 'news').lower().strip()
    slug = CATEGORY_HUB_SLUGS.get(slug, slug)
    return f"{SITE_BASE_URL}/news/{slug}.html"

def parse_iso(value: object) -> datetime:
    """Parse a pipeline timestamp, returning an aware minimum on failure."""
    text = str(value or "").strip()
    if not text:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def first_published_at(article: dict[str, Any]) -> str:
    """Return the permanent original publication timestamp."""
    return str(
        article.get("first_published_at")
        or article.get("published_at")
        or article.get("scraped_at")
        or ""
    )


def last_modified_at(article: dict[str, Any]) -> str:
    """When the story itself last changed: JSON-LD dateModified,
    article:modified_time, the sitemap lastmod and the "Updated" stamp.

    A routine re-scrape is not a modification. Until 12 Nov 2026 this returned
    last_updated_at for every story, and the pipeline moves that field on every
    scrape: in 60 builds it changed 683 times, 603 of them with no change to the
    text, so Google was told untouched stories had just been updated, while the
    visible page (add_article_time_metadata.py) correctly said they had not.
    This is now the same rule as that page and repair_sitemap_lastmod.py:

      * newsdesk stories: their own last_updated_at (the newsdesk sets it);
      * every story: the date of each published correction;
      * live, breaking and ongoing stories: their timestamped updates;
      * any story: content_updated_at, set only when its text really changed.

    datePublished is never moved; this never returns a date before it.
    """
    published = first_published_at(article)
    candidates = [str(published or "")]
    editorial = bool(
        article.get("manual_article") is True
        or article.get("editorial_lock") is True
        or str(article.get("source_kind") or "").lower() == "editorial"
    )
    if editorial:
        candidates.append(str(article.get("last_updated_at") or ""))
    candidates.extend(item["date"] for item in article_corrections(article) if item["date"])
    if article.get("live_story") or article.get("breaking_news") or article.get("is_ongoing"):
        updates = article.get("live_updates")
        timestamps = [
            str(item.get("timestamp") or item.get("updated_at") or item.get("published_at") or "")
            for item in (updates if isinstance(updates, list) else [])
            if isinstance(item, dict)
        ]
        timestamps = [t for t in timestamps if t]
        if timestamps:
            candidates.extend(timestamps)
        elif article.get("is_ongoing"):
            # A merged ongoing story with no timeline: its merge date is the update.
            candidates.append(str(article.get("last_updated_at") or ""))
    candidates.append(str(article.get("content_updated_at") or ""))
    valid = [value for value in candidates if value and parse_iso(value).year > 1970]
    if not valid:
        return str(published or article.get("last_updated_at") or "")
    return max(valid, key=parse_iso)

def article_corrections(article: dict[str, Any]) -> list[dict[str, str]]:
    """Return the article's published corrections as [{date, note}], newest first.

    Tolerant of hand-edited shapes: a bare string becomes an undated note, and
    "text" is accepted as an alias for "note". Entries without any note text
    are dropped rather than rendered empty.
    """
    raw = article.get("corrections")
    if not isinstance(raw, list):
        return []
    cleaned: list[dict[str, str]] = []
    for item in raw:
        if isinstance(item, str):
            text = item.strip()
            if text:
                cleaned.append({"date": "", "note": text})
        elif isinstance(item, dict):
            text = str(item.get("note") or item.get("text") or "").strip()
            if text:
                cleaned.append({"date": str(item.get("date") or "").strip(), "note": text})
    cleaned.sort(key=lambda item: parse_iso(item["date"]), reverse=True)
    return cleaned


def format_correction_date(value: str) -> str:
    """Render a correction date as '7 August 2026'; empty stays empty."""
    parsed = parse_iso(value)
    if parsed == datetime.min.replace(tzinfo=timezone.utc):
        return ""
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    local = parsed.astimezone(LONDON)
    return f"{local.day} {local.strftime('%B %Y')}"


def corrections_markup(article: dict[str, Any]) -> str:
    """Foot-of-article corrections block, in the style of a printed paper's
    corrections column: each amendment dated and stated plainly. Rendered only
    when the record carries corrections, so ordinary articles are untouched."""
    corrections = article_corrections(article)
    if not corrections:
        return ""
    items = []
    for item in corrections:
        date_label = format_correction_date(item["date"])
        prefix = (
            f"<strong>This article was amended on {esc(date_label)}.</strong> "
            if date_label
            else "<strong>This article has been amended.</strong> "
        )
        items.append(f"<p>{prefix}{esc(item['note'])}</p>")
    # The gold (#f5c400, #e5d089, #fdf6dc) came from a palette retired two
    # rounds ago and was written straight into the markup, so this box stayed
    # yellow on a page that had gone brick and cream around it. Styling moved
    # to newspaper-global.css, which also reaches the archived pages that
    # already carry this class and are never regenerated.
    return (
        '<section class="article-corrections">'
        '<h3>Corrections and clarifications</h3>'
        + "".join(items)
        + '<p class="corrections-footnote">'
        'All significant corrections are recorded in our '
        '<a href="/corrections-log.html">public corrections log</a>. '
        'Spotted an error? See '
        '<a href="/corrections-and-complaints.html">how to request a correction</a>.'
        "</p></section>"
    )


def explicit_blocked_slugs(path: Path = BLOCKLIST_JSON) -> set[str]:
    """Extract explicit slug/id takedowns from the JSON blocklist.

    The project has used more than one blocklist schema over time, so this
    walks nested dictionaries and lists and recognises common slug/id fields
    without treating keyword rules as page names.
    """
    if not path.exists():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()

    blocked: set[str] = set()
    slug_keys = {"slug", "story_slug", "article_slug", "id", "story_id", "article_id"}
    list_keys = {"slugs", "blocked_slugs", "story_slugs", "ids", "blocked_ids"}

    def visit(value: Any, parent_key: str = "") -> None:
        key = parent_key.lower()
        if isinstance(value, dict):
            for child_key, child_value in value.items():
                child_key_lower = str(child_key).lower()
                if child_key_lower in slug_keys and isinstance(child_value, (str, int)):
                    text = str(child_value).strip()
                    if text:
                        blocked.add(text)
                else:
                    visit(child_value, child_key_lower)
        elif isinstance(value, list):
            if key in list_keys:
                for item in value:
                    if isinstance(item, (str, int)) and str(item).strip():
                        blocked.add(str(item).strip())
                    else:
                        visit(item, key)
            else:
                for item in value:
                    visit(item, key)

    visit(payload)
    return blocked


def esc(value: Any) -> str:
    return html.escape(str(value or ''), quote=True)

def article_should_noindex(article: dict[str, Any]) -> bool:
    """Keep explicit noindex and stale/non-original listing material out of Search."""
    if article.get("noindex") is True:
        return True
    source_kind = str(article.get("source_kind") or "").strip().lower()
    if source_is_denied(str(article.get("source_name") or ""), str(article.get("source_url") or "")):
        return True
    return False


def source_is_denied(source_name: str, source_url: str) -> bool:
    name = str(source_name or '').strip().lower()
    domain = re.sub('^www\\.', '', (re.findall('://([^/]+)', str(source_url or '')) or [''])[0]).lower()
    return domain in SOURCE_DENY_DOMAINS or any((denied in name for denied in SOURCE_DENY_NAMES))

def absolute_url(path_or_url: str) -> str:
    value = str(path_or_url or '').strip()
    if not value:
        # No image. Previously returned assets/img/stock_news.jpg, which was part
        # of the retired category artwork and no longer exists. Every published
        # article gets a composed story card, so this is only reached by records
        # that have not been through ensure_article_images yet; an empty value
        # is better than a URL that 404s in a social preview.
        return ''
    if value.startswith('http://') or value.startswith('https://'):
        return value
    return f"{SITE_BASE_URL}/{value.lstrip('/')}"

def meta_description(article: dict[str, Any]) -> str:
    # A hand-written meta_description wins (editor's request, 12 Nov 2026).
    from seo_link_hygiene import description_text
    text = description_text(article.get('meta_description') or article.get('excerpt') or article.get('summary'))
    if len(text) > 155:
        text = text[:152].rsplit(' ', 1)[0] + '...'
    return text

_DESCRIPTION_TAGS = re.compile(
    r'(<meta (?:name="description"|property="og:description"|name="twitter:description") content=")([^"]*)(")'
)


def cap_archived_meta_descriptions(pages_dir: Path) -> int:
    """Shorten over-long meta descriptions on archived pages.

    Live pages get meta_description()'s 155-character cap, but pages written
    before that cap kept descriptions up to ~300 characters (Ahrefs, 30 Nov
    2026: 438 article pages "Meta description too long"). Google cuts them
    mid-sentence in results. Same rule as live pages; idempotent.
    """
    changed = 0
    for path in pages_dir.glob('*.html'):
        text = path.read_text(encoding='utf-8', errors='ignore')

        def _cap(match: re.Match) -> str:
            value = html.unescape(match.group(2))
            if len(value) <= 160:
                return match.group(0)
            short = re.sub(r'\s+', ' ', value)[:152].rsplit(' ', 1)[0].rstrip(' ,;:-') + '...'
            return match.group(1) + esc(short) + match.group(3)

        fixed = _DESCRIPTION_TAGS.sub(_cap, text)
        if fixed != text:
            path.write_text(fixed, encoding='utf-8')
            changed += 1
    return changed


def category_label(category: str) -> str:
    return CATEGORY_LABELS.get(str(category or 'news').lower(), 'News')

def insert_incontent_ad(content_html: str) -> str:
    """Exactly one advert slot after the third paragraph (or at the end of a
    shorter story). Delegates to ad_slots so the render is idempotent: any
    slot already in the stored body is removed first, never stacked."""
    return _ad_slots.insert_incontent_ad(content_html)

def edition_date() -> str:
    """Today's date, as the utility bar prints it. Written at generation time
    rather than by script: article pages do not load the homepage bundle, so
    the id="current-date" span it fills was simply blank on all of them."""
    # UK date, not UTC: between midnight and 1am in summer the UTC date is
    # still yesterday's.
    now = datetime.now(ZoneInfo('Europe/London'))
    return f"{now.strftime('%A')} {now.day} {now.strftime('%B %Y')}"


def site_shell_markup(home_href: str = '/') -> str:
    """The utility bar, masthead and edition bar that head every page.

    Article pages used to carry a masthead of their own -- the wordmark and an
    "All stories" button, and nothing else. That is the last survivor of the
    five-mastheads problem: a reader who opened a story from the front page
    lost the navigation entirely and had one link back. The canvas draws the
    same shell above every artboard, so it is emitted here once and shared by
    every generated page type.

    The breaking ticker is deliberately NOT included. It is fed by JavaScript
    that only the homepage runs, and an empty brick chip on 1,250 article
    pages would be furniture that never says anything.
    """
    return f'''<div class="utility">
    <div class="wrap utility-row">
      <div class="utility-left">
        <span class="date-stamp">{esc(edition_date())}</span>
      </div>
      <div class="utility-links">
        <a class="utility-tip" href="mailto:news@rochdaledaily.co.uk?subject=News%20tip">Send a news tip</a>
        <a href="{esc(home_href)}#newsletter">Newsletter</a>
      </div>
    </div>
  </div>

  <header class="masthead">
    <div class="wrap masthead-row">
      <a class="brand" href="{esc(home_href)}" aria-label="Rochdale Daily home">
        <img class="brand-logo" src="/assets/img/logo.png" width="1292" height="706" alt="Rochdale Daily &mdash; independent local news" loading="eager" decoding="sync" onerror="this.hidden=true;document.getElementById('brand-text-fallback').hidden=false"><span id="brand-text-fallback" class="brand-text-fallback" hidden>ROCHDALE DAILY</span>
      </a>
      <p class="masthead-tagline"><span class="masthead-tagline-rule" aria-hidden="true"></span><span>Rochdale news: the independent local newspaper for Rochdale borough</span><span class="masthead-tagline-rule" aria-hidden="true"></span></p>
    </div>
  </header>

  <nav class="primary-nav" aria-label="Main navigation">
    <div class="wrap nav-row">
      <ul class="nav-list">
        <li><a href="{esc(home_href)}">News</a></li>
        <li><a href="/whats-on">What&rsquo;s On</a></li>
        <li><a href="/news/politics.html">Politics</a></li>
        <li><a href="/news/sport.html">Sport</a></li>
        <li><a href="/news/community.html">Community</a></li>
        <li><a href="{esc(home_href)}#democracy">Democracy</a></li>
        <li><a href="/write-a-column">Write a column</a></li>
        <li><a href="/advertise">Advertise</a></li>
        <li><a href="/contact.html">Contact us</a></li>
      </ul>
      <a class="menu-search" href="/search.html" aria-label="Search Rochdale Daily"><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><circle cx="11" cy="11" r="7"/><line x1="16.5" y1="16.5" x2="21" y2="21"/></svg><span>Search</span></a>
    </div>
  </nav>'''


def newsletter_box_markup(form_id: str = 'article-newsletter') -> str:
    """The rail newsletter box, as the canvas draws it on every page that has
    a sidebar. Posts to the same /api/newsletter as the homepage band, so
    there is one list. The consent notice sits beside the button because the
    canvas has no tick box here; the act of submitting is the consent and the
    reader is told what they are consenting to before they do it."""
    fid = esc(form_id)
    return f'''<section class="rail-newsletter" aria-labelledby="{fid}-title">
            <div class="rail-newsletter-kicker">Newsletter</div>
            <h3 id="{fid}-title">The borough in your inbox</h3>
            <p>Local reporting and practical updates in a morning briefing. <a href="/start-here#briefing">Read an example and check delivery status</a>.</p>
            <form id="{fid}-form" novalidate>
              <label class="visually-hidden" for="{fid}-email">Email address</label>
              <input id="{fid}-email" name="email" type="email" inputmode="email" autocomplete="email" placeholder="Email address" required>
              <button type="submit">Sign up</button>
              <p class="rail-newsletter-status">By signing up you agree to our <a href="/privacy.html">privacy policy</a>. Unsubscribe any time.</p>
              <p class="rail-newsletter-status" id="{fid}-status" role="status" aria-live="polite"></p>
            </form>
            <nav class="reader-follow-links" aria-label="Follow Rochdale Daily"><a href="https://whatsapp.com/channel/0029VbEPhzKHQbS01ZCio506" target="_blank" rel="noopener">Follow Rochdale Daily on WhatsApp</a><a href="https://www.google.com/preferences/source?q=rochdaledaily.co.uk">Add Rochdale Daily as a preferred source on Google</a><a href="/rss.xml">Follow the RSS feed</a></nav>
          </section>'''


def report_box_markup() -> str:
    """Report what you know, as the canvas sets it: an ink-bordered box with
    the channels as chips rather than a list of rows. The rows belong in a
    310px rail; in the 600px body column they left most of the line empty."""
    return '<section class="report-box article-report" style="margin-top:28px">\n        <h2 class="report-title">Report what you know</h2>\n        <p>This article is marked as a police matter. Send information directly through an official reporting channel, not to Rochdale Daily.</p>\n        <div class="report-chips">\n          <a class="report-chip primary" href="tel:999">Emergency &middot; 999</a>\n          <a class="report-chip" href="https://crimestoppers-uk.org/give-information/forms/give-information-anonymously" target="_blank" rel="noopener">Crimestoppers &middot; 0800 555 111</a>\n          <a class="report-chip" href="https://www.gmp.police.uk/ro/report/" target="_blank" rel="noopener">Report to GMP</a>\n        </div>\n      </section>'

NO_COMMENT_CATEGORIES = {"crime", "court", "courts", "police"}
# Mirror the server-side check (functions/api/comments.js) on stories that
# still carry their original section after a police update.
CRIME_HEADLINE = re.compile(
    r"\b(?:assault(?:ed|s)?(?![ -]+courses?\b)|arrest(?:ed|s)|stabb(?:ed|ings?)|murder(?!\s+mystery)|manslaughter|rape|sexual abuse|jailed|sentenced|convicted|charged with|pleads? (?:not )?guilty|crown court|magistrates[’']? court)\b",
    re.I,
)


def comments_markup(article: dict[str, Any], slug: str, category: str) -> str:
    """Reader comments, except where they would be a liability.

    Crime coverage is excluded outright. Comments under an arrest or a charge
    invite people to name suspects and victims, speculate on guilt and post
    material that is contempt of court, and the publisher carries that risk.
    Every other section is open: participation is the point, crime is the
    exception.
    """
    if (str(category or "").strip().lower() in NO_COMMENT_CATEGORIES
            or article.get("police_matter") or article.get("comments_disabled")
            or article.get("comments_closed") or CRIME_HEADLINE.search(str(article.get("title") or ""))):
        return (
            '<section class="comments-closed">'
            "<p>Comments are closed on crime and court reporting. "
            "If you have information about this story, "
            '<a href="/contact.html">contact the newsdesk</a>.</p>'
            "</section>"
        )
    return (
        f'<section class="comments-section" id="comments-root" '
        f'data-slug="{esc(slug)}" data-category="{esc(category)}"></section>'
    )


def prepare_recommendations(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hook for edition-wide indexing in generate_newspaper_pages."""
    return articles


def read_next_markup(article: dict[str, Any], all_articles: list[dict[str, Any]]) -> str:
    """End-of-story recirculation. Overridden by generate_newspaper_pages."""
    return ""


def related_stories_markup(article: dict[str, Any], all_articles: list[dict[str, Any]]) -> str:
    category = str(article.get('category') or 'news').lower()
    slug = article.get('slug')
    area = str(article.get('area') or '').lower().strip()
    candidates = [a for a in all_articles if a.get('slug') != slug and not a.get('frontpage_source_quality_reason') and not article_should_noindex(a)]
    related = [a for a in candidates if str(a.get('category') or 'news').lower() == category and str(a.get('area') or '').lower().strip() == area]
    if len(related) < 3:
        related += [a for a in candidates if a not in related and str(a.get('category') or 'news').lower() == category]
    if len(related) < 3:
        related += [a for a in candidates if a not in related and str(a.get('area') or '').lower().strip() == area]
    related.sort(key=lambda item: parse_iso(first_published_at(item)), reverse=True)
    related = related[:3]
    if not related:
        return ''
    items = []
    for item in related:
        title = esc(item.get('title') or 'Local news update')
        item_slug = esc(item.get('slug') or item.get('id') or '')
        raw_image = absolute_url(item.get('image_url') or '')
        image = esc(raw_image)
        alt = esc(image_alt_text(item, raw_image))
        items.append(f'<a class="related-story" href="{item_slug}.html"><img src="{image}" alt="{alt}" loading="lazy"><span class="related-title">{title}</span></a>')
    return f'<div class="sidebar-box"><h3 class="rail-title">More on this</h3>' + ''.join(items) + '</div>'


def visible_word_count(article: dict[str, Any]) -> int:
    body = re.sub(r"<[^>]+>", " ", str(article.get("content_html") or ""))
    body = html.unescape(body)
    return len(re.findall(r"\b[\w’'-]+\b", body))


def seo_keywords(article: dict[str, Any]) -> str:
    # Editor SEO keywords first (e.g. "Christmas events Rochdale"), then the
    # place, section and paper defaults.
    extra = article.get("tags") if isinstance(article.get("tags"), list) else []
    values = [str(item).strip() for item in extra if str(item).strip()] + [
        str(article.get("area") or "Rochdale").replace("_", " ").title(),
        category_label(str(article.get("category") or "news")),
        "Rochdale",
        "local news",
    ]
    return ", ".join(dict.fromkeys(value for value in values if value))


def seo_tag_list(article: dict[str, Any]) -> list[str]:
    """Distinct tags in display form: ward, area, category, plus any editor tags."""
    values: list[str] = []
    for raw in (article.get("ward"), article.get("area")):
        if raw:
            values.append(str(raw).replace("_", " ").title())
    values.append(category_label(str(article.get("category") or "news")))
    extra = article.get("tags")
    if isinstance(extra, list):
        values.extend(str(item).strip() for item in extra if str(item).strip())
    return list(dict.fromkeys(value for value in values if value))[:12]


def article_tag_markup(article: dict[str, Any]) -> str:
    return "".join(
        f'  <meta property="article:tag" content="{esc(tag)}">\n' for tag in seo_tag_list(article)
    )


def share_icons_markup(canonical_url: str, title: str) -> str:
    """Share buttons.

    The brand marks are the official paths from Simple Icons
    (https://simpleicons.org), released under CC0 1.0, so they are the real
    logos rather than approximations. The trademarks remain the property of
    their owners; using a brand mark on a share button to indicate where the
    link goes is the use those brands publish share endpoints for.

    Each is drawn at the brand's own 24x24 viewBox and inherits currentColor,
    so a button picks up its brand colour from CSS on hover and stays neutral
    otherwise. Copy-link has no brand and keeps a plain glyph.
    """
    # Copy link: a chain link, the usual mark for "copy this link" (7 Nov
    # 2026: the overlapping-pages glyph read as "duplicate", not "link").
    copy_icon = (
        '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"'
        ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/>'
        '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>'
    )
    facebook_icon = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M9.101 23.691v-7.98H6.627v-3.667h2.474v-1.58c0-4.085 1.848-5.978 5.858-5.978.401 0 .955.042 1.468.103a8.68 8.68 0 0 1 1.141.195v3.325a8.623 8.623 0 0 0-.653-.036 26.805 26.805 0 0 0-.733-.009c-.707 0-1.259.096-1.675.309a1.686 1.686 0 0 0-.679.622c-.258.42-.374.995-.374 1.752v1.297h3.919l-.386 2.103-.287 1.564h-3.246v8.245C19.396 23.238 24 18.179 24 12.044c0-6.627-5.373-12-12-12s-12 5.373-12 12c0 5.628 3.874 10.35 9.101 11.647Z"/></svg>'
    whatsapp_icon = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M17.472 14.382c-.297-.149-1.758-.867-2.03-.967-.273-.099-.471-.148-.67.15-.197.297-.767.966-.94 1.164-.173.199-.347.223-.644.075-.297-.15-1.255-.463-2.39-1.475-.883-.788-1.48-1.761-1.653-2.059-.173-.297-.018-.458.13-.606.134-.133.298-.347.446-.52.149-.174.198-.298.298-.497.099-.198.05-.371-.025-.52-.075-.149-.669-1.612-.916-2.207-.242-.579-.487-.5-.669-.51-.173-.008-.371-.01-.57-.01-.198 0-.52.074-.792.372-.272.297-1.04 1.016-1.04 2.479 0 1.462 1.065 2.875 1.213 3.074.149.198 2.096 3.2 5.077 4.487.709.306 1.262.489 1.694.625.712.227 1.36.195 1.871.118.571-.085 1.758-.719 2.006-1.413.248-.694.248-1.289.173-1.413-.074-.124-.272-.198-.57-.347m-5.421 7.403h-.004a9.87 9.87 0 01-5.031-1.378l-.361-.214-3.741.982.998-3.648-.235-.374a9.86 9.86 0 01-1.51-5.26c.001-5.45 4.436-9.884 9.888-9.884 2.64 0 5.122 1.03 6.988 2.898a9.825 9.825 0 012.893 6.994c-.003 5.45-4.437 9.884-9.885 9.884m8.413-18.297A11.815 11.815 0 0012.05 0C5.495 0 .16 5.335.157 11.892c0 2.096.547 4.142 1.588 5.945L.057 24l6.305-1.654a11.882 11.882 0 005.683 1.448h.005c6.554 0 11.89-5.335 11.893-11.893a11.821 11.821 0 00-3.48-8.413Z"/></svg>'
    x_icon = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M14.234 10.162 22.977 0h-2.072l-7.591 8.824L7.251 0H.258l9.168 13.343L.258 24H2.33l8.016-9.318L16.749 24h6.993zm-2.837 3.299-.929-1.329L3.076 1.56h3.182l5.965 8.532.929 1.329 7.754 11.09h-3.182z"/></svg>'
    bluesky_icon = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="currentColor"><path d="M5.202 2.857C7.954 4.922 10.913 9.11 12 11.358c1.087-2.247 4.046-6.436 6.798-8.501C20.783 1.366 24 .213 24 3.883c0 .732-.42 6.156-.667 7.037-.856 3.061-3.978 3.842-6.755 3.37 4.854.826 6.089 3.562 3.422 6.299-5.065 5.196-7.28-1.304-7.847-2.97-.104-.305-.152-.448-.153-.327 0-.121-.05.022-.153.327-.568 1.666-2.782 8.166-7.847 2.97-2.667-2.737-1.432-5.473 3.422-6.3-2.777.473-5.899-.308-6.755-3.369C.42 10.04 0 4.615 0 3.883c0-3.67 3.217-2.517 5.202-1.026"/></svg>'
    email_icon = (
        '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor"'
        ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m2 7 10 6 10-6"/></svg>'
    )

    url = esc(canonical_url)
    headline = esc(title)
    return (
        '<div class="article-share" aria-label="Share this article">'
        f'<button class="share-icon-button brand-copy" type="button" data-share="copy" data-url="{url}" aria-label="Copy article link">{copy_icon}<span class="visually-hidden">Copy link</span></button>'
        f'<button class="share-icon-button brand-facebook" type="button" data-share="facebook" data-url="{url}" aria-label="Share on Facebook">{facebook_icon}<span class="visually-hidden">Facebook</span></button>'
        f'<button class="share-icon-button brand-whatsapp" type="button" data-share="whatsapp" data-url="{url}" data-title="{headline}" aria-label="Share on WhatsApp">{whatsapp_icon}<span class="visually-hidden">WhatsApp</span></button>'
        f'<button class="share-icon-button brand-x" type="button" data-share="x" data-url="{url}" data-title="{headline}" aria-label="Share on X">{x_icon}<span class="visually-hidden">X</span></button>'
        f'<button class="share-icon-button brand-bluesky" type="button" data-share="bluesky" data-url="{url}" data-title="{headline}" aria-label="Share on Bluesky">{bluesky_icon}<span class="visually-hidden">Bluesky</span></button>'
        f'<button class="share-icon-button brand-email" type="button" data-share="email" data-url="{url}" data-title="{headline}" aria-label="Share by email">{email_icon}<span class="visually-hidden">Email</span></button>'
        '</div>'
    )


SITE_AUTHOR_JSON = Path("site_author.json")
DEFAULT_BYLINE = "Rochdale Daily Newsdesk"


def site_author() -> dict[str, str]:
    """The named author for newsdesk stories, from site_author.json.

    Placeholders for the editor to fill in:
      {"name": "", "slug": "", "job_title": "Local Reporter", "bio": ""}
    While "name" is empty, newsdesk stories stay credited to Rochdale Daily
    Newsdesk (the paper is edited anonymously), so no placeholder text ever
    reaches a page or Google.
    """
    try:
        data = json.loads(SITE_AUTHOR_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    author = {k: str(data.get(k) or "").strip() for k in ("name", "slug", "job_title", "bio")}
    if author["name"] and not author["slug"]:
        author["slug"] = re.sub(r"[^a-z0-9]+", "-", author["name"].lower()).strip("-")
    author["job_title"] = author["job_title"] or "Local Reporter"
    return author


def author_url(author: dict[str, str]) -> str:
    return f"{SITE_BASE_URL}/author/{author['slug']}"


def display_byline(article: dict[str, Any]) -> str:
    """The visible byline; the configured author replaces the default newsdesk byline."""
    byline = str(article.get("byline") or DEFAULT_BYLINE).strip()
    author = site_author()
    if author.get("name") and byline == DEFAULT_BYLINE:
        return author["name"]
    return byline


def author_schema(article: dict[str, Any]) -> list[dict[str, Any]]:
    author = site_author()
    byline = str(article.get("byline") or DEFAULT_BYLINE).strip()
    if author.get("name") and byline == DEFAULT_BYLINE:
        return [{
            "@type": "Person",
            "name": author["name"],
            "url": author_url(author),
            "jobTitle": author["job_title"],
            **({"description": author["bio"]} if author.get("bio") else {}),
            "worksFor": {"@type": "NewsMediaOrganization", "name": "Rochdale Daily", "url": f"{SITE_BASE_URL}/"},
        }]
    return [{"@type": "Organization", "name": DEFAULT_BYLINE, "url": f"{SITE_BASE_URL}/about.html"}]


def write_author_page(root: Path = Path(".")) -> str:
    """author/<slug>.html for the configured author, so the schema URL resolves."""
    author = site_author()
    if not author.get("name"):
        return ""
    data = {"@context": "https://schema.org", "@type": "ProfilePage", "mainEntity": {
        "@type": "Person", "name": author["name"], "url": author_url(author), "jobTitle": author["job_title"],
        **({"description": author["bio"]} if author.get("bio") else {}),
        "worksFor": {"@type": "NewsMediaOrganization", "name": "Rochdale Daily", "url": f"{SITE_BASE_URL}/"}}}
    page = (
        '<!DOCTYPE html>\n<html lang="en-GB">\n<head>\n  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'  <title>{esc(author["name"])}, {esc(author["job_title"])} | Rochdale Daily</title>\n'
        f'  <meta name="description" content="{esc(author["bio"] or author["name"] + ", " + author["job_title"] + " at Rochdale Daily")}">\n'
        f'  <link rel="canonical" href="{esc(author_url(author))}">\n'
        f'  {TOKEN_STYLESHEET_LINK}\n  <style>{SITE_CSS}</style>\n  {EDITORIAL_STYLESHEET_LINK}\n'
        f'  <script type="application/ld+json">{json.dumps(data, ensure_ascii=False)}</script>\n'
        '</head>\n<body>\n'
        f'  {site_shell_markup("../index.html")}\n'
        '  <main class="page-shell"><div class="wrap article-body">\n'
        f'    <h1>{esc(author["name"])}</h1>\n    <p class="article-standfirst">{esc(author["job_title"])}, Rochdale Daily</p>\n'
        + (f'    <p>{esc(author["bio"])}</p>\n' if author.get("bio") else "")
        + '  </div></main>\n  <script defer src="/assets/js/menu.js"></script>\n</body>\n</html>\n'
    )
    path = root / "author" / f"{author['slug']}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page, encoding="utf-8")
    return str(path)


def schema_images(article: dict[str, Any], image_url: str) -> list[dict[str, Any]]:
    """16:9, 4:3 and 1:1 at 1200px wide when the picture is big enough, else the
    original at its true size (see og_images.py)."""
    from og_images import image_size, variants

    caption = image_alt_text(article, image_url)
    credit = {"creditText": str(article.get("image_credit"))} if article.get("image_credit") else {}
    crops = variants(str(article.get("image_url") or ""))
    if crops:
        return [
            {"@type": "ImageObject", "url": absolute_url(c["url"]), "width": c["width"], "height": c["height"],
             "caption": caption, **credit}
            for c in crops
        ]
    size = image_size(str(article.get("image_url") or ""))
    return [{"@type": "ImageObject", "url": image_url, "caption": caption, **credit,
             **({"width": size[0], "height": size[1]} if size else {})}]


def og_image_tags(article: dict[str, Any], image_url: str) -> str:
    """og:image tags with true dimensions; the 16:9 crop leads (the shape social
    previews use), then 4:3 and 1:1."""
    from og_images import image_size, variants

    alt = esc(image_alt_text(article, image_url))
    crops = variants(str(article.get("image_url") or ""))
    if crops:
        images = [(absolute_url(c["url"]), c["width"], c["height"]) for c in crops]
    elif image_url:
        size = image_size(str(article.get("image_url") or ""))
        images = [(image_url, size[0] if size else None, size[1] if size else None)]
    else:
        return ""
    lines = []
    for url, width, height in images:
        lines.append(f'  <meta property="og:image" content="{esc(url)}">')
        if width and height:
            lines.append(f'  <meta property="og:image:width" content="{width}">')
            lines.append(f'  <meta property="og:image:height" content="{height}">')
        lines.append(f'  <meta property="og:image:alt" content="{alt}">')
    return "\n".join(lines) + "\n"


def twitter_image(article: dict[str, Any], image_url: str) -> str:
    from og_images import variants

    crops = variants(str(article.get("image_url") or ""))
    return absolute_url(crops[0]["url"]) if crops else image_url


def json_ld(article: dict[str, Any], canonical_url: str, image_url: str) -> str:
    published = article.get("first_published_at") or article.get("published_at") or article.get("scraped_at") or ""
    modified = last_modified_at(article) or article.get("scraped_at") or published
    area = str(article.get("area") or "rochdale").replace("_", " ").title()
    category = str(article.get("category") or "news").lower()
    graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "NewsArticle",
                "@id": canonical_url + "#article",
                "headline": str(article.get("title") or "")[:110],
                "description": meta_description(article),
                "image": schema_images(article, image_url),
                "datePublished": published,
                "dateModified": modified,
                "inLanguage": "en-GB",
                "isAccessibleForFree": True,
                "articleSection": category_label(category),
                "wordCount": visible_word_count(article),
                "keywords": seo_keywords(article),
                "author": author_schema(article),
                "publisher": full_publisher(),
                "mainEntityOfPage": {"@type": "WebPage", "@id": canonical_url},
                "contentLocation": borough_place(area),
                **(
                    {
                        "correction": [
                            {
                                "@type": "CorrectionComment",
                                "text": item["note"],
                                **({"datePublished": item["date"]} if item["date"] else {}),
                            }
                            for item in article_corrections(article)
                        ]
                    }
                    if article_corrections(article)
                    else {}
                ),
            },
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "Rochdale News", "item": SITE_BASE_URL + "/"},
                    {"@type": "ListItem", "position": 2, "name": category_label(category), "item": category_url(category)},
                    {"@type": "ListItem", "position": 3, "name": str(article.get("title") or "")[:110], "item": canonical_url},
                ],
            },
        ],
    }
    return json.dumps(graph, ensure_ascii=False)


def sources_markup(article: dict[str, Any]) -> str:
    return generic_sources_markup(article)

def image_alt_text(article: dict[str, Any], image_url: str = "") -> str:
    """Alt text for the story image.

    An editor-supplied ``image_alt`` wins. Otherwise a generated headline card
    is described as what it is, and a real photograph falls back to the
    headline, which is the most accurate single sentence the pipeline has
    about the picture. Never empty: every article hero was shipping alt=""
    before this, which hid the image from screen readers and Google Images.
    """
    supplied = str(article.get("image_alt") or "").strip()
    if supplied:
        return supplied[:200]
    title = str(article.get("title") or "").strip()
    low = str(image_url or "").lower()
    if any(token in low for token in ("generated-card", "area-category-card", "placeholder")):
        return f"Rochdale Daily headline card: {title}"[:200] if title else "Rochdale Daily headline card"
    return title[:200] or "Rochdale Daily story image"


def hero_image_markup(article: dict[str, Any], image_url: str) -> str:
    credit = str(article.get("image_credit") or "").strip()
    credit_url = str(article.get("image_credit_url") or "").strip()
    # Our own cards are credited in plain text, never linked to the homepage
    # (self_credit_links.py, 18 Dec 2026).
    from self_credit_links import is_own_site_url
    if is_own_site_url(credit_url):
        credit_url = ""

    if not image_url:
        return ""
    alt = image_alt_text(article, image_url)
    license_url = str(article.get("image_license_url") or "").strip()
    if not license_url.startswith(("https://creativecommons.org/", "http://creativecommons.org/")):
        license_url = ""

    caption = ""
    from image_hierarchy import visible_image_note
    note = visible_image_note(article)
    note_html = ('<span class="article-image-note">' + esc(note) + '</span> ') if note else ''
    if credit and credit != "Rochdale Daily category image":
        if credit_url:
            caption = (
                '<figcaption class="article-image-credit">' + note_html +
                'Image: <a href="' + esc(credit_url) + '" target="_blank" '
                'rel="noopener noreferrer">' + esc(credit) + '</a>'
                + (' · <a href="' + esc(license_url) + '" target="_blank" '
                   'rel="noopener noreferrer">Image licence</a>' if license_url else '')
                + '</figcaption>'
            )
        else:
            caption = (
                '<figcaption class="article-image-credit">' + note_html +
                'Image: ' + esc(credit) +
                '</figcaption>'
            )

    if not caption and note_html:
        caption = '<figcaption class="article-image-credit">' + note_html + '</figcaption>'
    # Reserve space for the original photograph, never a social-preview crop.
    from og_images import image_size
    size = image_size(image_url)
    dimensions = f' width="{size[0]}" height="{size[1]}"' if size else ''
    return (
        '<figure class="article-hero-image">'
        '<img src="' + esc(image_url) + '" alt="' + esc(alt) + '" loading="eager" '
        'fetchpriority="high"' + dimensions + '>'
        + caption +
        '</figure>'
    )


LONDON = ZoneInfo("Europe/London")


def uk_stamp(dt: datetime) -> str:
    """'28 Oct 2026 · 11:03 GMT' in the reader's own clock. The byline said UTC,
    which is an hour behind every summer."""
    local = dt.astimezone(LONDON)
    zone = "BST" if local.utcoffset() == timedelta(hours=1) else "GMT"
    return f"{local.day} {local.strftime('%b %Y')} · {local.strftime('%H:%M')} {zone}"


def updated_stamp(article: dict[str, Any], published: datetime) -> str:
    """'Updated 14:20 GMT' when the story changed more than ten minutes after
    it was first published; nothing otherwise.

    Same rule as add_article_time_metadata.py: a routine re-scrape of an
    automated story is not an editorial update, so only the newsdesk's own
    articles, corrected stories and live or ongoing stories carry the stamp."""
    editorial = bool(
        article.get("manual_article") or article.get("corrections")
        or article.get("is_ongoing") or article.get("live_story") or article.get("live_updates")
    )
    if not editorial:
        return ""
    modified = parse_iso(last_modified_at(article))
    if modified.year <= 1970 or published.year <= 1970:
        return ""
    if modified - published < timedelta(minutes=10):
        return ""
    local = modified.astimezone(LONDON)
    zone = "BST" if local.utcoffset() == timedelta(hours=1) else "GMT"
    same_day = local.date() == published.astimezone(LONDON).date()
    when = local.strftime('%H:%M') + f" {zone}" if same_day else f"{local.day} {local.strftime('%b')} {local.strftime('%H:%M')} {zone}"
    return f"Updated {when}"


def share_title(article: dict[str, Any]) -> str:
    """The Facebook and X preview title: the editor's or rewrite's social
    headline when it passes reader_copy's rules, else the headline."""
    title = str(article.get("title") or "")
    return clean_social_headline(article.get("social_headline"), title) or title


# 6 Nov 2026 (editor's rule): the "developing story" label goes only on a
# story that itself says it is incomplete or waiting for information. The
# previous rule guessed from incident words in the headline, so a finished
# fire report carried the label while a story openly waiting on a press
# office did not. Each phrase below is the story saying so in its own words;
# incidental gaps ("the cost was not disclosed") do not count.
STATES_INCOMPLETE_RE = re.compile(
    "|".join((
        # Not the old machine banner "ONGOING STORY — Updated <date>", which
        # an earlier pipeline baked into bodies whenever it re-rewrote a source.
        r"\b(?:developing|ongoing) story\b(?!\s*[\u2014\u2013-]+\s*updated)",
        r"\b(?:this|the) (?:report|story|article|page|appeal) will be updated\b",
        r"\bwill update (?:this|the) (?:report|story|article|appeal|page)\b(?![^.]{0,80}\bany (?:further )?changes?\b)",
        r"\bwill update readers\b",
        r"\bmore (?:details|information) (?:to follow|will follow|as they emerge|as it emerges|are expected)\b",
        r"\bfurther (?:details|information|updates) (?:to follow|will follow|are expected|are awaited|when available)\b",
        r"\bawaiting (?:further )?(?:details|information|confirmation|a response|a reply|comment|an update)\b",
        r"\b(?:has|have) been (?:contacted|approached|asked) for (?:a )?(?:comment|response)\b",
        r"\bno further (?:details|information) (?:has|have) (?:yet )?been (?:released|given|provided)\b",
        r"\bat the time of (?:publication|writing)\b[^.]{0,120}\b(?:not|no|yet|unclear|unknown)\b",
    )),
    re.I,
)


def text_states_incomplete(text: str) -> bool:
    plain = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    return bool(STATES_INCOMPLETE_RE.search(plain))


def is_crime_story(article: dict[str, Any]) -> bool:
    """Crime, court or police story: the only kind that is ever labelled
    developing or ongoing (editor, 7 Nov 2026). Measured that day: 45 stories
    showed "This is a developing story", 5 of them crime; 14 showed ONGOING,
    5 of them crime."""
    return (str(article.get('category') or '').lower() in {'crime', 'courts'}
            or bool(article.get('police_matter')))


def is_developing_story(article: dict[str, Any]) -> bool:
    """True only when the story's own copy says it is incomplete or waiting
    for information. Word count, headline words, age and the pipeline's
    is_ongoing flag no longer decide it (measured 6 Nov 2026: is_ongoing is set
    automatically and sat on a finished fire report). An update that removes
    the waiting line removes the label with it. A live story shows its own
    timeline instead of this note."""
    if is_reserve_feature(article) or not is_crime_story(article):
        return False
    body = live_format.strip_baked_timeline(str(article.get('content_html') or ''))
    return text_states_incomplete(body)


# The pipeline's ongoing labels, ONGOING and LIVE in any case (7 Nov 2026
# review: a Politics page kept <span class="kicker-chip">LIVE</span>).
ONGOING_CHIP_RE = re.compile(r'<span class="kicker-chip">\s*(?:ongoing|live)\b[^<]{0,30}</span>', re.I)
DEVELOPING_NOTE_RE = re.compile(r'<p class="developing-note"[^>]*>.*?</p>\s*', re.S)


def scrub_stale_developing_notes(pages_dir: Path, skip: set[str]) -> int:
    """Archived pages are never re-rendered, so they kept whichever label rule
    was in force when they were last written (measured 6 Nov 2026: 614
    archived pages). Apply the same rule to them in place: the note stays only
    where the page's own copy still says it is waiting for information."""
    changed = 0
    if not pages_dir.exists():
        return changed
    for path in pages_dir.glob('*.html'):
        if path.stem in skip:
            continue
        original = path.read_text(encoding='utf-8')
        crime_page = bool(re.search(r'<meta property="article:section" content="(?:Crime|Courts)"', original)
                          or 'class="report-box' in original)
        body = original
        if not crime_page:
            # Crime and police stories only (editor, 7 Nov 2026): the
            # ONGOING chip comes off every other archived page too.
            body = ONGOING_CHIP_RE.sub('', body)
        if 'class="developing-note"' in body:
            stripped = DEVELOPING_NOTE_RE.sub('', body)
            # Only the story's own copy counts, not the legal note or sidebar.
            copy = re.search(r'class="article-copy">(.*?)(?:<section class="editorial-legal-note"|$)', stripped, re.S)
            if not crime_page or not text_states_incomplete(copy.group(1) if copy else ''):
                body = stripped
        if body != original:
            path.write_text(body, encoding='utf-8')
            changed += 1
    return changed


def is_generated_card(image_url: str) -> bool:
    name = str(image_url or '').split('?')[0].rsplit('/', 1)[-1].lower()
    return (not name or 'generated' in name or 'placeholder' in name
            or 'area-category-card' in name or name.endswith('.svg'))


# Newsletter prompt (editor's spec, 12 Nov 2026). On the reader's second article
# page in a browser session, after 5 seconds, a modal asks them to subscribe.
# It appears at most once per session and never to someone who has subscribed
# from any of the site's newsletter forms (localStorage "rd_subscribed").
# Vanilla JS; every storage call is guarded, because private windows and
# blocked site data make sessionStorage/localStorage throw, and the page must
# work without them. Minimal positioning only inline; the look lives in
# assets/css/editorial-theme.css under .rd-newsletter-modal, which every
# article page already loads, so a restyle reaches pages built before it.
NEWSLETTER_MODAL = """  <div id="rd-newsletter-modal" class="rd-newsletter-modal" role="dialog" aria-modal="true" aria-labelledby="rd-newsletter-modal-title" hidden style="position:fixed;inset:0;z-index:1000;align-items:center;justify-content:center;background:rgba(0,0,0,.45);padding:16px">
    <div class="rd-newsletter-modal__panel" style="background:#fff;max-width:420px;width:100%;padding:24px;position:relative">
      <button type="button" class="rd-newsletter-modal__close" data-modal-close aria-label="Close" style="position:absolute;top:8px;right:8px">&times;</button>
      <h2 id="rd-newsletter-modal-title" class="rd-newsletter-modal__title">Get Rochdale's news every morning</h2>
      <p class="rd-newsletter-modal__text">The day's local stories in one free email. Unsubscribe at any time.</p>
      <form id="rd-newsletter-modal-form" class="rd-newsletter-modal__form" novalidate>
        <label for="rd-newsletter-modal-email">Email address</label>
        <input id="rd-newsletter-modal-email" type="email" autocomplete="email" required>
        <input type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true" style="position:absolute;left:-9999px">
        <button type="submit">Subscribe</button>
        <p id="rd-newsletter-modal-status" class="rd-newsletter-modal__status" role="status" aria-live="polite"></p>
      </form>
      <p class="rd-newsletter-modal__small"><a href="/privacy.html#newsletter">How we use your email</a></p>
    </div>
  </div>
  <script>
    (function () {
      function get(store, key) { try { return window[store].getItem(key); } catch (e) { return null; } }
      function set(store, key, value) { try { window[store].setItem(key, value); return true; } catch (e) { return false; } }
      var modal = document.getElementById("rd-newsletter-modal");
      if (!modal || !document.body.classList.contains("single-article")) return;
      // Inline markup runs before deferred cookie-consent.js. Start only
      // once the choice is known, including a later opt-in on this page.
      function allowed() {
        return typeof window.rdPersonalisationConsent === "function"
          && window.rdPersonalisationConsent() === true;
      }
      var counted = false;
      function considerPrompt() {
        if (!allowed()) {
          if (!modal.hidden) close();
          return;
        }
        if (counted) return;
        counted = true;
        var count = parseInt(get("sessionStorage", "rd_visit_count") || "0", 10) + 1;
        // Without session storage there is no count to trust: never prompt.
        if (!set("sessionStorage", "rd_visit_count", String(count))) return;
        if (count < 2 || get("sessionStorage", "rd_newsletter_prompted") || subscribed()) return;
        setTimeout(window.showNewsletterModal, 5000);
      }
      // rd_newsletter_done is the site-wide subscriber marker (menu.js, article-signup.js,
      // retention.js); rd_subscribed is honoured for anyone who signed up here first.
      function subscribed() { return get("localStorage", "rd_newsletter_done") || get("localStorage", "rd_subscribed"); }
      var lastFocus = null;
      function close() {
        modal.hidden = true;
        modal.style.display = "none";
        document.removeEventListener("keydown", onKey);
        if (lastFocus && lastFocus.focus) lastFocus.focus();
      }
      function onKey(event) { if (event.key === "Escape") close(); }
      window.showNewsletterModal = function () {
        if (!allowed() || !counted || get("sessionStorage", "rd_newsletter_prompted") || subscribed()) return;
        if (!set("sessionStorage", "rd_newsletter_prompted", "1")) return;
        lastFocus = document.activeElement;
        modal.hidden = false;
        modal.style.display = "flex";
        document.addEventListener("keydown", onKey);
        var input = document.getElementById("rd-newsletter-modal-email");
        if (input) input.focus();
      };
      modal.style.display = "none";
      // A signup through any form on the page (sidebar, in-article box) counts.
      document.addEventListener("rd:newsletter-saved", function () {
        set("localStorage", "rd_newsletter_done", "1");
        if (!modal.hidden) close();
      });
      modal.addEventListener("click", function (event) {
        if (event.target === modal || event.target.closest("[data-modal-close]")) close();
      });
      var form = document.getElementById("rd-newsletter-modal-form");
      var status = document.getElementById("rd-newsletter-modal-status");
      if (!form || !status || !document.getElementById("rd-newsletter-modal-email")) return;
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var email = (document.getElementById("rd-newsletter-modal-email").value || "").trim();
        var trap = (form.querySelector('input[name="website"]') || {}).value || "";
        if (!/^[^\\s@]+@[^\\s@]+\\.[^\\s@]{2,}$/.test(email)) { status.textContent = "Please enter a valid email address."; return; }
        status.textContent = "Signing you up\\u2026";
        fetch("/api/newsletter", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: email, consent: true, website: trap, source: "article-modal" }) })
          .then(function (res) { return res.json().catch(function () { return {}; }); })
          .then(function (data) {
            if (data && data.ok) {
              status.textContent = data.message || "Thanks. You're on the list.";
              set("localStorage", "rd_newsletter_done", "1");
              try { document.dispatchEvent(new CustomEvent("rd:newsletter-saved")); } catch (e) {}
              setTimeout(close, 2000);
            } else { status.textContent = (data && data.error) || "Something went wrong. Please try again."; }
          })
          .catch(function () { status.textContent = "Something went wrong. Please try again."; });
      });
      window.addEventListener("rd:consent", considerPrompt);
      if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", considerPrompt);
      else considerPrompt();
    })();
  </script>"""


def refresh_archived_newsletter(page: str) -> str:
    """Older articles retain inline scripts even after a full publication run."""
    if "rd_visit_count" not in page:
        return page
    current = NEWSLETTER_MODAL[NEWSLETTER_MODAL.index("<script>"):]

    def upgrade(match: re.Match) -> str:
        script = match.group(0)
        if ("rd_visit_count" in script and "rd-newsletter-modal" in script
                and "rdPersonalisationConsent" not in script):
            return current
        return script

    return re.sub(r"<script>.*?</script>", upgrade, page, flags=re.S)


SEO_OVERRIDES_JSON = Path(os.getenv('SEO_OVERRIDES_JSON', 'seo_overrides.json'))
_SEO_OVERRIDES: dict[str, dict[str, str]] | None = None


def seo_overrides() -> dict[str, dict[str, str]]:
    """Search titles and descriptions set for particular stories, by slug.

    Search Console (2 Dec 2026) showed stories seen hundreds of times in Google
    and clicked under 2% of the time. Their search title and snippet can be
    rewritten here without touching the headline or the stored record, and
    without a scrape run putting the old ones back. Only seo_title (<= 60
    characters) and meta_description (<= 155) are honoured.
    """
    global _SEO_OVERRIDES
    if _SEO_OVERRIDES is None:
        try:
            data = json.loads(SEO_OVERRIDES_JSON.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            data = {}
        rows = data.get('overrides', {}) if isinstance(data, dict) else {}
        _SEO_OVERRIDES = {
            str(slug): {k: str(v).strip() for k, v in row.items() if k in ('seo_title', 'meta_description') and str(v).strip()}
            for slug, row in rows.items() if isinstance(row, dict)
        }
    return _SEO_OVERRIDES


def apply_seo_override(article: dict[str, Any]) -> dict[str, Any]:
    override = seo_overrides().get(str(article.get('slug') or ''))
    return {**article, **override} if override else article


def render_article_page(article: dict[str, Any], all_articles: list[dict[str, Any]], evergreen: bool = False) -> str:
    article = normalise_feature(article)
    article = apply_seo_override(article)
    # Blanket rule (editor, 9 Nov 2026): section and picture of an
    # "emergency" headline, whatever the stored record says.
    import incident_rule
    if incident_rule.is_incident(article):
        article = incident_rule.apply_incident_card(incident_rule.apply_incident_category(dict(article)))
    elif incident_rule.wants_incident_card(article):
        article = incident_rule.apply_incident_card(dict(article))
    else:
        article = dict(article)
        incident_rule.replace_stale_card(article)
        # Editor, 29 Nov 2026: NHS stories show Rochdale Infirmary.
        import nhs_image_rule
        if nhs_image_rule.wants_infirmary_photo(article):
            article = nhs_image_rule.apply_infirmary_photo(dict(article))
    slug = article.get('slug')
    title = str(article.get('title') or 'Local news update')
    canonical_url = f'{SITE_BASE_URL}/articles/{slug}.html'
    if is_morning_briefing(article):
        canonical_url = f'{SITE_BASE_URL}/morning-briefing'
        if evergreen:
            article = dict(article, seo_title=MORNING_BRIEFING_TITLE)
    image_url = absolute_url(article.get('image_url') or '')
    description = meta_description(article)
    category = str(article.get('category') or 'news').lower()
    published = first_published_at(article)
    byline = esc(display_byline(article))
    police_matter = bool(article.get('police_matter'))
    # The page renders its own live timeline (live_format.py); a timeline an
    # older run baked into the body would otherwise show twice.
    raw_content = live_format.strip_baked_timeline(str(article.get('content_html') or ''))
    live_block = live_format.render_block(article)
    live_ld = live_format.json_ld(article, canonical_url.replace('.html', ''), full_publisher())
    if not (article.get('manual_article') or article.get('editorial_lock')):
        # Phone-length paragraphs for automated copy (reader_copy.py).
        raw_content = tidy_content_html(raw_content)
    else:
        # The editor's own article keeps its paragraphing; UK date order and
        # no filler ending, right of reply untouched (reader_copy.py).
        raw_content = tidy_editor_html(raw_content)
    # Banned links (gambling, betting, piracy, denied outlets) never reach a
    # rendered page, whatever lane renders it (link_ban.py). Fails closed.
    import link_ban
    raw_content = link_ban.strip_html(raw_content)
    content = insert_incontent_ad(raw_content)
    # In-text "Read more" links to genuinely related stories (inline_related.py).
    try:
        import inline_related
        content = inline_related.insert(content, article, all_articles)
    except Exception as exc:  # never let a link pass block a page
        print(f'Inline related skipped for {article.get("slug")}: {type(exc).__name__}: {exc}')
    # Background box for short stories, from checked facts only (story_background.py).
    try:
        import story_background
        content = story_background.insert(content, article)
    except Exception as exc:  # never let background block a page
        print(f'Background skipped for {article.get("slug")}: {type(exc).__name__}: {exc}')
    # Series line last: "Enjoyed this article? We think you'll find ..." for
    # stories on one running topic such as Christmas (story_series.py).
    try:
        import story_series
        content = story_series.insert(content, article, all_articles)
    except Exception as exc:  # never let a link pass block a page
        print(f'Series links skipped for {article.get("slug")}: {type(exc).__name__}: {exc}')
    comments = comments_markup(article, slug, category)
    comment_script = '<script defer src="/assets/js/article-comments.js"></script>' if 'id="comments-root"' in comments else ''
    hero = hero_image_markup(article, image_url)
    # A photograph of the story goes straight under the headline, so it is on
    # the first screen of a phone (measured 6 Nov 2026: it started at 957px on
    # a 390px-wide screen, below masthead, advert, standfirst and byline). A
    # generated place card stays where it was: it shows no story, and moving
    # it up would push the words down for nothing.
    hero_first = bool(hero) and not is_generated_card(image_url)
    # The developing label is the story's own statement that it is waiting
    # for information (is_developing_story), never a guess from word count,
    # headline or age.
    developing_note = ''
    if is_developing_story(article):
        # The colours moved out of the markup. #b3001b and #fbeaec were the old
        # red palette, hardcoded here, so this note stayed red on a page that
        # had gone brick and cream around it.
        developing_note = (
            '<p class="developing-note">'
            "This is a developing story. We'll publish more details as they emerge."
            '</p>'
        )

    # The canvas marks an ongoing incident with a brick chip on the breadcrumb
    # row. It is drawn only where the record actually says so: under the
    # one-live-story-per-incident rule an ongoing story is updated in place, so
    # the chip reports a fact rather than decorating the page.
    ongoing_chip = '<span class="kicker-chip">Feature</span>' if is_reserve_feature(article) else ''
    if article.get('kicker') and not ongoing_chip:
        # An editor's label, e.g. "Opinion" on a guest column, so a reader
        # never mistakes a columnist's view for the paper's reporting.
        ongoing_chip = f'<span class="kicker-chip">{esc(str(article.get("kicker"))[:40])}</span>'
    if article.get('is_ongoing') and is_crime_story(article):
        # Crime and police stories only (editor, 7 Nov 2026).
        # ongoing_label is the pipeline's own wording for this incident where
        # it has one (15 of the 153 live records carry both fields).
        ongoing_chip = f'<span class="kicker-chip">{esc(article.get("ongoing_label") or "Ongoing")}</span>'

    # Published date on the byline rule, as the canvas sets it. Falls back to
    # the raw stamp rather than inventing one if it will not parse.
    # parse_iso returns datetime.min on failure, which would print "1 Jan 1"
    # on the byline of every story with a malformed stamp. Year 1970 is the
    # guard: below it there is no real timestamp, so print nothing rather than
    # a date the paper cannot stand behind.
    byline_dt = parse_iso(published)
    byline_date = ''
    if byline_dt.year > 1970:
        byline_date = uk_stamp(byline_dt)
    byline_date_span = (
        f'<span><time datetime="{esc(published)}">{esc(byline_date)}</time></span>' if byline_date else ''
    )
    updated_text = updated_stamp(article, byline_dt)
    if updated_text:
        byline_date_span += (
            f'<span class="article-updated"><time datetime="{esc(last_modified_at(article))}">'
            f'{esc(updated_text)}</time></span>'
        )
    # Shown only when the editor has recorded a check (story_checks.py): the
    # pipeline never sets checked_at, so the line is always true. It links to
    # the standards page, which says what a check is.
    checked_text = story_checks.checked_label(str(article.get('checked_at') or ''), byline_dt) if article.get('checked_at') else ''
    if checked_text:
        byline_date_span += (
            f'<span class="article-checked"><a href="/editorial-standards#checking" style="color:inherit;text-decoration:none">'
            f'<span aria-hidden="true" style="color:#137a45">&#10003;</span> '
            f'<time datetime="{esc(str(article.get("checked_at")))}">{esc(checked_text)}</time></a></span>'
        )
    social_title = share_title(article)
    live_ld_tag = (
        '  <script type="application/ld+json">' + json.dumps(live_ld, ensure_ascii=False).replace('</', '<\\/') + '</script>\n'
        if live_ld else ''
    )
    robots = 'noindex,follow,max-image-preview:large' if article_should_noindex(article) else 'index,follow,max-image-preview:large'
    return f'''<!DOCTYPE html>\n<html lang="en-GB">\n<head>\n  <meta charset="utf-8">\n  <meta name="viewport" content="width=device-width, initial-scale=1">\n  <meta name="robots" content="{robots}">\n  <link rel="alternate" type="application/rss+xml" title="Rochdale Daily stories" href="/rss.xml">\n  <title>{esc(_title_tag(str(article.get('seo_title') or '').strip() or title))}</title>\n  <meta name="description" content="{esc(description)}">\n  <link rel="canonical" href="{esc(canonical_url)}">\n  <link rel="preconnect" href="https://fonts.googleapis.com">\n  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>\n  {TOKEN_STYLESHEET_LINK}\n  <style>{SITE_CSS}</style>\n  {EDITORIAL_STYLESHEET_LINK}\n\n  <meta property="og:type" content="article">\n  <meta property="og:site_name" content="Rochdale Daily">\n  <meta name="author" content="{byline}">\n  <meta name="keywords" content="{esc(seo_keywords(article))}">\n  <meta property="og:title" content="{esc(social_title)}">\n  <meta property="og:description" content="{esc(description)}">\n{og_image_tags(article, image_url)}  <meta property="og:url" content="{esc(canonical_url)}">\n  <meta property="article:published_time" content="{esc(published)}">\n  <meta property="article:modified_time" content="{esc(last_modified_at(article) or published)}">\n  <meta property="article:section" content="{esc(category_label(category))}">\n  <meta name="twitter:card" content="summary_large_image">\n  <meta name="twitter:title" content="{esc(social_title)}">\n  <meta name="twitter:description" content="{esc(description)}">\n  <meta name="twitter:image" content="{esc(twitter_image(article, image_url))}">\n  <meta name="twitter:image:alt" content="{esc(image_alt_text(article, image_url))}">\n  <meta name="news_keywords" content="{esc(seo_keywords(article))}">\n{article_tag_markup(article)}\n  <script type="application/ld+json">{json_ld(article, canonical_url, image_url)}</script>\n{live_ld_tag}</head>\n<body class="single-article">\n  {site_shell_markup("../index.html")}\n\n  <div class="page-shell">\n    <div class="wrap article-body">\n      <div class="ad-slot ad-slot-leaderboard" data-ad-slot="article-leaderboard" role="presentation" aria-hidden="true"></div>\n      <div class="article-layout">\n        <div class="article-main" data-live-slug="{esc(slug)}">\n          <nav class="article-breadcrumb" aria-label="Breadcrumb"><a href="../index.html">Rochdale News</a><span aria-hidden="true">/</span><a href="/news/{esc(category)}.html">{esc(category_label(category))}</a>{ongoing_chip}</nav>\n          <h1>{esc(title)}</h1>\n          {hero if hero_first else ''}\n          <p class="article-standfirst">{esc(article.get('excerpt') or article.get('summary') or '')}</p>\n          <div class="article-byline">\n            <span>By {byline}</span>\n            {byline_date_span}\n            {share_icons_markup(canonical_url, title)}\n          </div>\n          {live_block if live_block else developing_note}\n          {'' if hero_first else hero}\n          <div class="article-copy">{content}\n          {sources_markup(article)}</div>
          <section class="editorial-legal-note">\n            <h3>Legal and editorial note</h3>\n            <p>{esc(article.get('legal_disclaimer') or ('No finding of guilt should be inferred from an arrest, allegation or charge. Anyone accused is presumed innocent unless and until convicted.' if article.get('sensitive_story') else 'This article may be updated as more information becomes available.'))}</p>\n            <p><strong>Right to reply:</strong> {esc(article.get('right_to_reply') or 'Anyone directly affected may request a correction or right of reply by emailing news@rochdaledaily.co.uk.')}</p>\n            <p class="legal-links"><a href="/editorial-standards.html">Editorial standards</a> &middot; <a href="/corrections-log.html">Corrections</a> &middot; <a href="/privacy.html">Privacy</a> &middot; <a href="/terms.html">Terms</a> &middot; <a href="/accessibility.html">Accessibility</a> &middot; <a href="#" data-cookie-settings>Cookie settings</a></p>\n          </section>\n          {corrections_markup(article)}\n          {comments}\n          {read_next_markup(article, all_articles)}\n          {(report_box_markup() if police_matter else '')}\n        </div>\n        <aside class="article-sidebar">\n          {related_stories_markup(article, all_articles)}\n          {newsletter_box_markup("article-newsletter")}\n          <div class="ad-slot ad-slot-mrec" data-ad-slot="article-mrec" data-ad-optional hidden aria-hidden="true"></div>\n        </aside>\n      </div>\n    </div>\n  </div>\n\n  <script>\n    document.addEventListener("click", function(event) {{\n      var trigger = event.target.closest("[data-share]");\n      if (!trigger) return;\n      var action = trigger.dataset.share;\n      var url = trigger.dataset.url;\n      if (action === "copy") {{\n        navigator.clipboard.writeText(url).catch(function() {{}});\n      }}\n      if (action === "facebook") {{\n        window.open("https://www.facebook.com/sharer/sharer.php?u=" + encodeURIComponent(url), "_blank", "noopener,noreferrer");\n      }}\n      if (action === "whatsapp") {{\n        window.open("https://wa.me/?text=" + encodeURIComponent((trigger.dataset.title || "") + " " + url), "_blank", "noopener,noreferrer");\n      }}\n      if (action === "x") {{\n        window.open("https://twitter.com/intent/tweet?text=" + encodeURIComponent(trigger.dataset.title || "") + "&url=" + encodeURIComponent(url), "_blank", "noopener,noreferrer");\n      }}\n      if (action === "bluesky") {{\n        window.open("https://bsky.app/intent/compose?text=" + encodeURIComponent((trigger.dataset.title || "") + " " + url), "_blank", "noopener,noreferrer");\n      }}\n      if (action === "email") {{\n        window.location.href = "mailto:?subject=" + encodeURIComponent(trigger.dataset.title || "") + "&body=" + encodeURIComponent(url);\n      }}\n    }});\n\n    // The sidebar newsletter box. Same endpoint and same payload shape as the\n    // homepage, so there is one subscriber list; source says which box it came\n    // from. Guarded on the element so a page rendered without the box is fine.\n    (function () {{\n      var form = document.getElementById("article-newsletter-form");\n      if (!form) return;\n      var status = document.getElementById("article-newsletter-status");\n      form.addEventListener("submit", function (event) {{\n        event.preventDefault();\n        var email = (document.getElementById("article-newsletter-email").value || "").trim();\n        if (!email || !/^[^\\s@]+@[^\\s@]+\\.[^\\s@]{{2,}}$/.test(email)) {{ status.textContent = "Please enter a valid email address."; return; }}\n        status.textContent = "Signing you up\\u2026";\n        fetch("/api/newsletter", {{ method: "POST", headers: {{ "Content-Type": "application/json" }}, body: JSON.stringify({{ email: email, consent: true, website: "", source: "article" }}) }})\n          .then(function (res) {{ return res.json().catch(function () {{ return {{}}; }}); }})\n          .then(function (data) {{\n            if (data && data.ok) {{ status.textContent = data.message || "Thanks. You're on the list."; form.reset(); try {{ localStorage.setItem("rd_newsletter_done", "1"); }} catch (e) {{}} try {{ document.dispatchEvent(new CustomEvent("rd:newsletter-saved")); }} catch (e) {{}} }}\n            else {{ status.textContent = (data && data.error) || "Something went wrong. Please try again."; }}\n          }})\n          .catch(function () {{ status.textContent = "Something went wrong. Please try again."; }});\n      }});\n    }})();\n      </script>\n{NEWSLETTER_MODAL}\n  <script defer src="/assets/js/menu.js"></script>
  <script defer src="/assets/js/new-story-alerts.js"></script>\n  {comment_script}\n  <script defer src="/assets/js/read-next.js"></script>\n  <script defer src="/assets/js/live-blog.js"></script>\n  <script defer src="/assets/js/article-checked.js"></script>\n  <script defer src="/assets/js/cookie-consent.js"></script>\n  <script defer src="/assets/ads.js"></script>\n</body>\n</html>\n'''

def load_articles(blocklist: Any | None = None) -> list[dict[str, Any]]:
    if not ARTICLES_JSON.exists():
        raise SystemExit(f'Could not find {ARTICLES_JSON}')
    payload = json.loads(ARTICLES_JSON.read_text(encoding='utf-8'))
    articles = payload if isinstance(payload, list) else payload.get('articles', [])
    active_blocklist = blocklist if blocklist is not None else load_blocklist()
    from frontpage_source_quality import exclusion_reason
    published = []
    for article in articles:
        if not isinstance(article, dict):
            continue
        status = article.get('status')
        if status and status != 'published':
            continue
        if source_is_denied(article.get('source_name', ''), article.get('source_url', '')):
            continue
        if not article.get('slug'):
            continue
        if is_blocked_article(article, active_blocklist):
            continue
        # The persisted quality pass may run *after* page generation. Evaluate
        # once per article here, before any sidebar or read-next pool is built.
        hold = exclusion_reason(article)
        article = sanitise_article(article)
        if hold:
            article["frontpage_source_quality_reason"] = hold
        # UK date order ("8 November 2026", never "November 8, 2026") on
        # every headline the site shows (story, lists, read-next, homepage),
        # the editor's own included; quoted words are left as spoken.
        import reader_copy
        for field in ('title', 'excerpt', 'social_headline'):
            if isinstance(article.get(field), str):
                article[field] = reader_copy.uk_dates_outside_quotes(article[field])
        published.append(article)
    return published

CORRECTIONS_LOG_PATH = Path(os.getenv('CORRECTIONS_LOG_PATH', 'corrections-log.html'))


def write_corrections_log(articles: list[dict[str, Any]]) -> int:
    """Generate the public corrections log at /corrections-log.html.

    One entry per published correction across the live archive, newest first,
    each linking back to the corrected article. Regenerated every run, so a
    correction added to a manual article appears here on the next publish with
    no separate step. Styled to match the hand-built trust pages. The page is
    written even when there are no corrections, so the URL never 404s.

    Scope note: the log covers records present in articles.json. Corrections
    on pages that have since aged out of the JSON archive remain visible on
    the article pages themselves.
    """
    entries: list[tuple[str, str, str, str]] = []  # (sort_date, date_label, note, slug/title html bits)
    rows: list[tuple[Any, str]] = []
    for article in articles:
        title = str(article.get("title") or "Local news update")
        slug = str(article.get("slug") or "")
        for item in article_corrections(article):
            date_label = format_correction_date(item["date"])
            row_html = (
                '<li class="log-entry">'
                + (f'<span class="log-date">{esc(date_label)}</span>' if date_label else '<span class="log-date">Date not recorded</span>')
                + f'<a class="log-title" href="/articles/{esc(slug)}.html">{esc(title)}</a>'
                + f'<p class="log-note">{esc(item["note"])}</p>'
                + "</li>"
            )
            rows.append((parse_iso(item["date"]), row_html))
    rows.sort(key=lambda pair: pair[0], reverse=True)
    if rows:
        body = '<ol class="log-list">' + "".join(html_row for _, html_row in rows) + "</ol>"
    else:
        body = "<p><em>No corrections are currently recorded against articles in the live archive.</em></p>"
    count = len(rows)
    page = f'''<!DOCTYPE html>
<html lang="en-GB">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="index,follow">
  <title>Corrections log | Rochdale Daily</title>
  <meta name="description" content="Every significant published correction to Rochdale Daily articles, dated and stated in full, most recent first.">
  <link rel="canonical" href="{esc(SITE_BASE_URL)}/corrections-log.html">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=Libre+Franklin:wght@600;700;800&display=swap" rel="stylesheet">
  {TOKEN_STYLESHEET_LINK}\n  <link rel="stylesheet" href="/assets/css/site.css">
  <style>
    .trust-wrap{{max-width:760px;margin:0 auto;padding:36px 20px 64px}}
    .trust-kicker{{font-family:var(--font-display);font-size:13px;font-weight:800;
      letter-spacing:.14em;text-transform:uppercase;color:var(--accent);border-bottom:4px solid var(--accent);
      display:inline-block;padding-bottom:6px;margin-bottom:14px}}
    .trust-wrap h1{{font-family:var(--font-display);font-size:clamp(30px,5vw,44px);
      line-height:1.05;letter-spacing:-.01em;margin:0 0 10px}}
    .trust-standfirst{{font-size:19px;line-height:1.55;color:#333;margin:0 0 26px}}
    .trust-wrap p{{font-size:16px;line-height:1.65;color:#1c1c1c}}
    .log-list{{list-style:none;margin:26px 0 0;padding:0}}
    .log-entry{{border-top:3px solid var(--ink);padding:18px 0 22px}}
    .log-date{{display:block;font-family:var(--font-display);font-size:13px;font-weight:800;
      letter-spacing:.1em;text-transform:uppercase;color:var(--accent);margin-bottom:6px}}
    .log-title{{font-family:var(--font-display);font-size:20px;font-weight:700;color:#111;
      text-decoration:none;line-height:1.25}}
    .log-title:hover{{text-decoration:underline}}
    .log-note{{margin:8px 0 0;font-size:16px;line-height:1.6;color:#1c1c1c}}
    .trust-meta{{font-size:13px;color:#666;border-top:1px solid #ddd;padding-top:14px;margin-top:40px}}
    
  </style>
</head>
<body>
  <header class="masthead">
    <div class="wrap masthead-row">
      <a class="brand" href="/index.html" aria-label="Rochdale Daily home">
        <img class="brand-logo" src="/assets/img/logo.png" width="1292" height="706" alt="Rochdale Daily — independent local news" loading="eager" decoding="sync" onerror="this.hidden=true;document.getElementById('brand-text-fallback').hidden=false"><span id="brand-text-fallback" class="brand-text-fallback" hidden>ROCHDALE DAILY</span>
      </a>
      <div class="masthead-actions">
        <a class="header-button" href="/index.html">All stories</a>
      </div>
    </div>
  </header>
  <main class="trust-wrap">
    <span class="trust-kicker">Accountability</span>
    <h1>Corrections log</h1>
    <p class="trust-standfirst">When we amend a published article to correct an error, the correction is dated, stated in full on the article itself, and recorded here — most recent first. Publishing our mistakes is part of earning your trust.</p>
    <p>To request a correction, see <a href="/corrections-and-complaints.html">corrections &amp; complaints</a>.</p>
    {body}
    <p class="trust-meta">This page is regenerated automatically each publishing run and currently records {count} correction(s). It covers articles in the live archive; older corrected articles keep their correction notices on the article page itself.</p>
  </main>
  <footer style="background:var(--brand-navy);color:#dfe6ee;padding:26px 20px;font-size:13px">
    <div style="max-width:760px;margin:0 auto">
      <p style="margin:0 0 8px"><strong style="color:#fff">Rochdale Daily</strong> — Rochdale news from the borough&#x27;s independent newspaper.</p>
      <p style="margin:0">
        <a href="/about.html">About</a> &nbsp;·&nbsp;
        <a href="/editorial-standards.html">Editorial standards</a> &nbsp;·&nbsp;
        <a href="/corrections-and-complaints.html">Corrections &amp; complaints</a> &nbsp;·&nbsp;
        <a href="/contact.html">Contact</a> &nbsp;&middot;&nbsp;
        <a href="/privacy.html">Privacy</a>
      </p>
    </div>
  </footer>
  <script defer src="/assets/js/cookie-consent.js"></script>
</body>
</html>
'''
    CORRECTIONS_LOG_PATH.write_text(page, encoding='utf-8')
    return count


def category_page_slugs_for_sitemap() -> list[str]:
    """Category hub pages written by generate_category_pages.py, if that step ran."""
    try:
        from generate_category_pages import category_page_slugs
        from reader_sections import SECTIONS
        return [slug for slug in [*category_page_slugs(), *SECTIONS] if (Path('news') / f'{slug}.html').is_file()]
    except Exception:
        return []


def locally_indexable_hub_urls(root: Path = Path(".")) -> list[str]:
    """Existing useful local hubs, only when their canonical URL matches.

    Ward pages and established town sections serve locality searches. Do not
    promote noindex pages, old preview duplicates or URLs that are not built.
    Sitemap inclusion is a crawl hint, not a ranking guarantee.
    """
    pages = [root / "wards" / "index.html"]
    if (root / "wards").is_dir():
        pages.extend(sorted((root / "wards").glob("*.html")))
    pages.extend([root / "heywood.html", root / "milnrow.html", root / "middleton.html", root / "littleborough.html",
                  root / "start-here.html", root / "whats-on.html", root / "roadworks.html", root / "rochdale-afc.html"])
    # Let readers find the publisher, how to challenge a story and local services.
    # Each page must pass the same on-disk canonical and noindex checks as a ward.
    pages.extend(root / name for name in (
        "about.html", "editorial-standards.html", "corrections-and-complaints.html",
        "contact.html", "food-banks.html", "news-alerts.html",
    ))
    # Evergreen guides (18 Nov 2026), written by generate_guides.py.
    if (root / "guides").is_dir():
        pages.append(root / "guides" / "index.html")
        pages.extend(sorted(p for p in (root / "guides").glob("*.html") if p.name != "index.html"))
    # Death notices (18 Nov 2026), written by generate_notices.py.
    if (root / "notices" / "index.html").exists():
        pages.append(root / "notices" / "index.html")
        pages.extend(sorted(p for p in (root / "notices").glob("*.html") if p.name != "index.html"))
    # Community directory (18 Nov 2026), written by generate_groups.py.
    if (root / "groups" / "index.html").exists():
        pages.append(root / "groups" / "index.html")
    # Township weather pages (18 Nov 2026), written by generate_weather_pages.py.
    if (root / "weather").is_dir():
        pages.append(root / "weather" / "index.html")
        pages.extend(sorted(p for p in (root / "weather").glob("*.html") if p.name != "index.html"))
    # Topic hubs and the month archive are built by the normaliser.
    for folder in ("news/topics", "news/archive"):
        if (root / folder).is_dir():
            pages.extend(sorted((root / folder).glob("*.html")))
    urls: list[str] = []
    seen: set[str] = set()
    for path in pages:
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        public_path = ("wards/" if relative == "wards/index.html" else "weather/" if relative == "weather/index.html"
                       else "guides/" if relative == "guides/index.html"
                       else "groups/" if relative == "groups/index.html"
                       else "notices/" if relative == "notices/index.html"
                       else "start-here" if relative == "start-here.html" else relative)
        expected = f"{SITE_BASE_URL}/{public_path}"
        try:
            content = path.read_text(encoding="utf-8", errors="ignore")[:10000]
        except OSError:
            continue
        if re.search(
            r'<meta[^>]+name="robots"[^>]+content="[^"]*noindex',
            content, re.I,
        ):
            continue
        canonical = re.search(
            r'<link rel="canonical" href="([^"]+)"',
            content, re.I,
        )
        # The normaliser rewrites canonicals to the clean address Cloudflare
        # serves (no .html, no index), so compare clean forms.
        def _clean(url: str) -> str:
            return re.sub(r"(?:/index)?\.html$", "", url).rstrip("/")
        if relative.endswith("/index.html") and relative != "wards/index.html":
            expected = f"{SITE_BASE_URL}/{relative[:-len('index.html')]}"
        if not canonical or _clean(canonical.group(1)) != _clean(expected) or expected in seen:
            continue
        seen.add(expected)
        urls.append(canonical.group(1))
    return urls


def write_sitemap(slugs_with_dates: list[tuple[str, str]]) -> None:
    # A rebuild does not establish when a hub's content changed. Omit lastmod
    # where there is no dated collection, rather than sending the polling time.
    entries = [f'  <url><loc>{esc(SITE_BASE_URL)}/</loc><changefreq>hourly</changefreq></url>',
               f'  <url><loc>{esc(SITE_BASE_URL)}/corrections-log</loc><changefreq>daily</changefreq></url>',
               f'  <url><loc>{esc(SITE_BASE_URL)}/news/</loc><changefreq>hourly</changefreq></url>',
               f'  <url><loc>{esc(SITE_BASE_URL)}/archive</loc><changefreq>daily</changefreq></url>']
    if MORNING_BRIEFING_PATH.exists():
        entries.append(f'  <url><loc>{esc(SITE_BASE_URL)}/morning-briefing</loc><changefreq>daily</changefreq></url>')
    for category_slug in category_page_slugs_for_sitemap():
        path = Path("news") / f"{category_slug}.html"
        try:
            head = path.read_text(encoding="utf-8", errors="ignore").partition("</head>")[0]
        except OSError:
            continue
        # Match the CollectionPage JSON-LD written by generate_category_pages.
        modified = DATE_MODIFIED_RE.search(head)
        lastmod_xml = ""
        if modified and parse_iso(modified.group(1)).year > 1970:
            lastmod_xml = f"<lastmod>{esc(modified.group(1))}</lastmod>"
        entries.append(f'  <url><loc>{esc(SITE_BASE_URL)}/news/{esc(category_slug)}</loc>{lastmod_xml}<changefreq>hourly</changefreq></url>')
    # Useful township and ward search landing pages were previously omitted.
    for hub_url in locally_indexable_hub_urls():
        entries.append(f'  <url><loc>{esc(hub_url)}</loc><changefreq>daily</changefreq></url>')
    # A URL that 301s must never be listed (Ahrefs "3XX redirect in sitemap",
    # 30 Nov 2026: two merged duplicates were still listed after their 301s
    # went live). _redirects is the single record of retired article URLs.
    try:
        from retired_urls import _rule_sources
        redirected = _rule_sources(Path('_redirects'))
    except Exception:  # noqa: BLE001 - never block the sitemap
        redirected = set()
    for slug, lastmod in slugs_with_dates:
        if f'/articles/{slug}' in redirected or f'/articles/{slug}.html' in redirected:
            continue
        loc = f'<loc>{esc(SITE_BASE_URL)}/articles/{esc(slug)}.html</loc>'
        if lastmod:
            entries.append(f'  <url>{loc}<lastmod>{esc(lastmod)}</lastmod><changefreq>daily</changefreq></url>')
        else:
            entries.append(f'  <url>{loc}<changefreq>daily</changefreq></url>')
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + '\n'.join(entries) + '\n</urlset>\n'
    SITEMAP_PATH.write_text(xml, encoding='utf-8')

DATE_PUBLISHED_RE = re.compile(r'"datePublished"\s*:\s*"([^"]+)"')
DATE_MODIFIED_RE = re.compile(r'"dateModified"\s*:\s*"([^"]+)"')

def archive_page_lastmod(path: Path) -> str:
    """Read datePublished from an archived page's own JSON-LD.

    File mtimes are useless on CI (every checkout resets them), so the
    page's embedded NewsArticle schema is the stable record of when the
    story was published. Returns '' when unavailable; the sitemap entry is
    then written without a lastmod, which is valid.
    """
    # A modified page (a correction, an update) reports dateModified; the
    # sitemap must carry the newer date or search engines never recrawl it.
    # Until 12 Nov 2026 only datePublished was read, so an archived page that
    # had been corrected still told Google it was unchanged since publication.
    try:
        text = path.read_text(encoding='utf-8', errors='ignore')
    except OSError:
        return ''
    dates = [m.group(1) for m in (DATE_PUBLISHED_RE.search(text), DATE_MODIFIED_RE.search(text)) if m]
    if not dates:
        return ''
    try:
        return max(dates, key=parse_iso)
    except (TypeError, ValueError):
        return dates[0]

_WHATSAPP_P = re.compile(r'\s*<p\b[^>]*class="whatsapp-follow"[^>]*>.*?</p>', re.S)


def scrub_stored_ad_slots(path: Path = ARTICLES_JSON) -> int:
    """Remove advert slots from stored story bodies. Slots are render-time
    furniture; a stored one is a leak (see ad_slots.py). Runs first in every
    lane so the feed, the homepage modal and the next render all start clean.
    Rewrites the file only when something was removed. Returns slots removed."""
    try:
        records = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0
    if not isinstance(records, list):
        return 0
    removed = 0
    for record in records:
        if not isinstance(record, dict):
            continue
        body = record.get('content_html')
        if isinstance(body, str) and 'ad-slot-incontent' in body:
            removed += _ad_slots.count_ad_slots(body)
            record['content_html'] = _ad_slots.strip_ad_slots(body)
        # The WhatsApp follow line is page furniture too; stored copies were
        # multiplying one per run (47 on seven stories, 30 Nov 2026).
        body = record.get('content_html')
        if isinstance(body, str) and 'whatsapp-follow' in body:
            cleaned = _WHATSAPP_P.sub('', body).rstrip()
            removed += body.count('whatsapp-follow')
            record['content_html'] = cleaned
    if removed:
        path.write_text(json.dumps(records, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(f'Removed {removed} stored advert slot(s) and WhatsApp line(s) from {path}')
    return removed


def latest_morning_briefing(articles: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The newest live Morning Briefing, by first publication time."""
    candidates = [a for a in articles if is_morning_briefing(a) and not a.get('draft')
                  and not article_should_noindex(a)]
    if not candidates:
        return None
    return max(candidates, key=lambda a: parse_iso(first_published_at(a)))


_RELATIVE_HREF = re.compile(r'((?:href|src)=")(?!/|#|[a-z][a-z0-9+.-]*:)([^"]*)(")', re.I)


def _rebase_to_root(page: str) -> str:
    """The page is written from /articles/; at the site root, a bare
    href="story-slug" must become /articles/story-slug and ../x becomes /x."""
    def fix(m: re.Match[str]) -> str:
        target = m.group(2)
        if target.startswith('../'):
            target = '/' + target[3:]
        elif target == '..':
            target = '/'
        elif target:
            target = '/articles/' + target
        return m.group(1) + target + m.group(3)
    return _RELATIVE_HREF.sub(fix, page)


def write_morning_briefing_page(articles: list[dict[str, Any]], edition: list[dict[str, Any]]) -> str:
    latest = latest_morning_briefing(articles)
    if latest is None:
        return ''
    page = _rebase_to_root(render_article_page(latest, edition, evergreen=True))
    MORNING_BRIEFING_PATH.write_text(page, encoding='utf-8')
    point_frontpage_at_morning_briefing(str(latest.get('slug')))
    return str(latest.get('slug'))


def point_frontpage_at_morning_briefing(slug: str, index_path: Path = Path('index.html')) -> int:
    """The front page's link to today's briefing names the permanent address."""
    try:
        page = index_path.read_text(encoding='utf-8')
    except OSError:
        return 0
    pattern = re.compile(r'href="(?:https://rochdaledaily\.co\.uk)?/articles/' + re.escape(slug) + r'(?:\.html)?"')
    updated, count = pattern.subn('href="/morning-briefing"', page)
    if count:
        index_path.write_text(updated, encoding='utf-8')
    return count


def main() -> None:
    scrub_stored_ad_slots()
    author_page = write_author_page()
    if author_page:
        print(f"Author page written: {author_page}")
    try:
        from headline_style import restyle_feed
        restyled = restyle_feed(ARTICLES_JSON)
        if restyled:
            print(f'Headline style: {restyled} automated headline(s) set in sentence case')
    except Exception as exc:  # never let a style pass block the paper
        print(f'Headline style skipped: {type(exc).__name__}: {exc}')
    from frontpage_pipeline import main as build_frontpage
    build_frontpage()
    blocklist = load_blocklist()
    articles = load_articles(blocklist)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    updated_existing = 0
    slugs_with_dates: list[tuple[str, str]] = []
    # Live desk updates (KV) folded into the static pages, so search engines
    # read them too. Any network trouble returns {} and pages render as before.
    desk = live_format.fetch_desk_updates() if os.environ.get('RD_SKIP_LIVE_DESK') != '1' else {}
    if desk:
        articles = [live_format.fold_desk(a, desk.get(str(a.get('slug')))) for a in articles]
        print(f'Live desk: folded updates into {sum(1 for a in articles if a.get("live_desk"))} live page(s).')
    # Newsdesk checks (the editor's own taps on /checked.html). A failed read
    # falls back to the committed snapshot, never to an invented check.
    if os.environ.get('RD_SKIP_CHECKS') != '1':
        checks, origin = story_checks.load_checks()
        articles = [dict(a, checked_at=checks[str(a.get('slug'))]) if str(a.get('slug')) in checks else a for a in articles]
        print(f'Newsdesk checks: {sum(1 for a in articles if a.get("checked_at"))} published page(s) carry a check (from {origin}).')
    edition = prepare_recommendations(articles)
    for article in articles:
        slug = str(article['slug'])
        out_path = OUTPUT_DIR / f'{slug}.html'
        lastmod = last_modified_at(article)
        if not article_should_noindex(article) and not is_morning_briefing(article):
            slugs_with_dates.append((slug, lastmod))
        if out_path.exists():
            updated_existing += 1
        page_html = render_article_page(article, edition)
        out_path.write_text(page_html, encoding='utf-8')
        written += 1
    try:
        evergreen_slug = write_morning_briefing_page(articles, edition)
        if evergreen_slug:
            print(f'Morning briefing: /morning-briefing now carries {evergreen_slug}')
    except Exception as exc:  # never let it block the paper
        print(f'Morning briefing page skipped: {type(exc).__name__}: {exc}')

    # Enforce explicit editorial takedowns against already-generated pages.
    # Ordinary archived pages remain available; only named slug/id removals
    # are deleted here. Feed records have already passed is_blocked_article().
    # Each deleted page leaves a 301 to its section hub (retired_urls), so an
    # old Facebook post or search result never lands on "Page not found".
    from retired_urls import backfill as backfill_retired, retire_page
    blocked_slugs = explicit_blocked_slugs()
    deleted_takedowns = 0
    for blocked_slug in sorted(blocked_slugs):
        blocked_path = OUTPUT_DIR / f"{blocked_slug}.html"
        if blocked_path.exists():
            retire_page(blocked_path, Path('_redirects'))
            deleted_takedowns += 1
    backfilled = backfill_retired(Path('_redirects'), OUTPUT_DIR, blocked_slugs)
    if backfilled:
        print(f'Takedown redirects backfilled: {len(backfilled)}')

    # Archived URLs remain reachable for readers, but they are not automatically
    # promoted in the XML sitemap. The sitemap is an editorial crawl hint, not
    # an inventory of every historical page ever published.
    live_slugs = {slug for slug, _ in slugs_with_dates}
    # Retired URLs (in _redirects) lose their page; canonicals that name a
    # missing or unrelated story are corrected. See archive_identity_repair.
    try:
        from archive_identity_repair import repair as repair_archive_identity
        repair_stats = repair_archive_identity(
            OUTPUT_DIR, Path('_redirects'), {str(a.get('slug')) for a in articles}
        )
        print(f'Archive identity repair: {repair_stats}')
    except Exception as exc:  # never let the repair block the paper
        print(f'Archive identity repair skipped: {type(exc).__name__}: {exc}')
    scrubbed = scrub_legacy_comment_markup(OUTPUT_DIR, live_slugs)
    stale_developing = scrub_stale_developing_notes(OUTPUT_DIR, live_slugs)
    if stale_developing:
        print(f'Developing label removed from {stale_developing} archived page(s) that no longer say they are waiting for information')
    remastheaded = modernise_archived_masthead(OUTPUT_DIR, live_slugs)
    capped = cap_archived_meta_descriptions(OUTPUT_DIR)
    if capped:
        print(f'Meta descriptions shortened to 155 characters on {capped} archived page(s)')
    related_pages, related_removed = prune_dead_related_links(OUTPUT_DIR, live_slugs)
    corrections_logged = write_corrections_log(articles)
    archived = sum(1 for path in OUTPUT_DIR.glob('*.html') if path.stem not in live_slugs)
    # Blanket incident rule on archived pages and stored records (editor,
    # 9 Nov 2026): runs before the hubs so they file these under Community.
    try:
        from apply_incident_rule import main as apply_incident_rule
        apply_incident_rule()
    except Exception as exc:  # never let the backfill block the paper
        print(f'Incident rule backfill skipped: {type(exc).__name__}: {exc}')
    try:
        from apply_nhs_image_rule import main as apply_nhs_image_rule
        apply_nhs_image_rule()
    except Exception as exc:  # never let the backfill block the paper
        print(f'NHS image rule backfill skipped: {type(exc).__name__}: {exc}')
    try:
        from apply_monthly_latest import main as apply_monthly_latest
        apply_monthly_latest()
    except Exception as exc:  # never let the backfill block the paper
        print(f'Monthly latest-figures links skipped: {type(exc).__name__}: {exc}')
    try:
        from apply_story_updates import main as apply_story_updates
        apply_story_updates()
    except Exception as exc:  # never let the backfill block the paper
        print(f'Story update links skipped: {type(exc).__name__}: {exc}')
    # Category hub pages are rebuilt here, inside the step every lane already
    # runs, so no workflow file needs to change and the sitemap below sees them.
    try:
        from generate_category_pages import main as build_category_pages
        build_category_pages()
    except Exception as exc:  # never let a hub page failure block the paper
        print(f'Category pages skipped: {type(exc).__name__}: {exc}')
    # 9 Nov 2026 (editor): every story ends on its last fact. Removes comment
    # invitations, reader questions and moralising closers from every page in
    # articles/ (live and archived) and every feed record. Idempotent.
    try:
        from closing_filler_sweep import sweep as sweep_closing_filler
        filler = sweep_closing_filler(pages_dir=OUTPUT_DIR, feed_path=ARTICLES_JSON)
        print(f"Closing filler removed: {filler['pages_cleaned']} of {filler['pages_scanned']} pages, "
              f"{filler['records_cleaned']} feed records")
    except Exception as exc:  # never let the sweep block the paper
        print(f'Closing filler sweep skipped: {type(exc).__name__}: {exc}')
    # 14 Nov 2026 (Bing Site Scan): <title> no longer than 70 characters and
    # no alt="" on story-link thumbnails, on archived pages too. Idempotent.
    try:
        from seo_page_sweep import sweep as seo_page_sweep
        seo = seo_page_sweep(pages_dir=OUTPUT_DIR)
        print(f"SEO page sweep: {seo['titles_shortened']} title(s) shortened, "
              f"{seo['alts_filled']} image alt(s) filled on {seo['pages_fixed']} of {seo['pages_scanned']} pages")
    except Exception as exc:  # never let the sweep block the paper
        print(f'SEO page sweep skipped: {type(exc).__name__}: {exc}')
    # Evergreen guides (18 Nov 2026): standalone pages, never articles, so they
    # never reach the front page, newsletter or RSS. Built here so every lane
    # rebuilds them and the sitemap below lists them.
    try:
        from generate_guides import main as build_guides
        build_guides()
    except Exception as exc:  # never let a guide failure block the paper
        print(f'Guides skipped: {type(exc).__name__}: {exc}')
    try:
        from generate_notices import main as build_notices
        build_notices()
    except Exception as exc:  # never let notices block the paper
        print(f'Notices skipped: {type(exc).__name__}: {exc}')
    try:
        from generate_groups import main as build_groups
        build_groups()
    except Exception as exc:  # never let the directory block the paper
        print(f'Community directory skipped: {type(exc).__name__}: {exc}')
    try:
        from generate_afc_hub import main as build_afc_hub
        build_afc_hub()
    except Exception as exc:  # never let a hub page failure block the paper
        print(f'Rochdale AFC hub skipped: {type(exc).__name__}: {exc}')
    try:
        from generate_whats_on_page import main as build_whats_on_page
        build_whats_on_page()
    except Exception as exc:  # never let a hub page failure block the paper
        print(f"What's On page skipped: {type(exc).__name__}: {exc}")
    try:
        from generate_roadworks_page import main as build_roadworks_page
        build_roadworks_page()
    except Exception as exc:  # never let a hub page failure block the paper
        print(f"Roadworks page skipped: {type(exc).__name__}: {exc}")

    # Last page pass (30 Nov 2026 Ahrefs audit): every public page's internal
    # links, canonical and og:url name the final page rather than a redirect;
    # pages missing Open Graph / X card tags get them; one-line article
    # descriptions grow from the story's own opening; long hub titles shorten.
    # Runs after every generator above so it sees the finished site.
    try:
        from seo_link_hygiene import sweep as seo_link_hygiene
        hygiene = seo_link_hygiene(Path('.').resolve())
        hygiene.pop('changed', None)
        print(f'SEO link hygiene: {hygiene}')
    except Exception as exc:  # never let the sweep block the paper
        print(f'SEO link hygiene skipped: {type(exc).__name__}: {exc}')

    # Keep the full historical article archive discoverable. The normal XML
    # sitemap is not the Google News sitemap: older stories should remain in
    # Search as long as their pages are live and indexable. Only explicit
    # noindex pages (including legacy canonical redirects) are excluded.
    sitemap_by_slug = {slug: lastmod for slug, lastmod in slugs_with_dates}
    for path in OUTPUT_DIR.glob('*.html'):
        slug = path.stem
        if slug in sitemap_by_slug:
            continue
        try:
            html = path.read_text(encoding='utf-8', errors='ignore')
        except OSError:
            continue
        if re.search(r'<meta[^>]*name="robots"[^>]*content="[^"]*noindex', html, re.I):
            continue
        # A page whose canonical names another story is a duplicate: listing
        # it is Ahrefs' "Non-canonical page in sitemap" (13 on 30 Nov 2026).
        canonical = re.search(r'<link rel="canonical" href="([^"]+)"', html)
        if canonical and canonical.group(1).rstrip('/').rsplit('/', 1)[-1].removesuffix('.html') != slug:
            continue
        lastmod = archive_page_lastmod(path)
        sitemap_by_slug[slug] = lastmod
    sitemap_articles = sorted(sitemap_by_slug.items())
    write_sitemap(sitemap_articles)
    from normalise_article_urls import normalise_snapshot
    normalise_snapshot()
    print(
        f"Generated {written} live article page(s) "
        f"({updated_existing} existing pages refreshed), "
        f"{archived} archived page(s) retained in sitemap, "
        f"{deleted_takedowns} blocklisted page(s) deleted, "
        f"{scrubbed} archived page(s) scrubbed of legacy comment markup; "
        f"{remastheaded} archived page(s) updated to the current masthead; "
        f"{related_removed} dead related-story link(s) removed from {related_pages} archived page(s); "
        f"corrections log has {corrections_logged} entrie(s); "
        f"sitemap includes {len(sitemap_articles)} article URL(s), "
        "the available category and locality hubs."
    )
if __name__ == '__main__':
    main()

