"""Merge near-identical article pages into one page that can rank.

Why (measured 30 Nov 2026): 2,191 article pages included 113 groups of
near-identical pages (the same AFC preview, tram-lift notice or council item
scraped two or three times within a few days). Google splits impressions
across the copies, so none of them ranks. The editor asked for the copies to
be merged with deletions.

How a merge works, per duplicate slug:
  1. A 301 from /articles/<dup> (and .html) to the surviving page is written
     to _redirects FIRST, so record_redirect's "existing rule wins" keeps it
     ahead of the generic section-hub redirect a takedown would write.
  2. The slug is added to story_blocklist.json "slugs". The publish pipeline
     then drops the record, deletes the page and leaves it out of the sitemap
     (generate_pages / cleanup_stale_article_pages), and no re-scrape can bring
     it back.
Merges are recorded in story_merges.json so they can be audited and checked.

Which page survives in a group: an editorial (manual) page; else a healthy
page (address, headline and opening agree - see healthy()); else the page
with the most Search Console impressions; else the one still in the live
feed; else the longest; else the newest. Editorial pages are never deleted.

Grouping rules, deliberately strict so different stories are never merged:
  - headline word overlap (Jaccard, stop words removed) of at least 0.6 and
    at least three shared words;
  - published within 14 days of each other (a monthly figure or next
    season's fixture is a new story, not a copy);
  - the numbers in the headlines must match (a preview and its 3-0 result,
    or a 2-0 and a 3-1 result, are different stories);
  - series pages (Morning Briefing, weather, What's On) are left alone.

Usage:
  python scraper/merge_duplicates.py --detect [--gsc gsc.txt]  # report only
  python scraper/merge_duplicates.py --apply                    # apply story_merges.json
  python scraper/merge_duplicates.py --check                    # CI check
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retired_urls import record_redirect  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MERGES = 'story_merges.json'
BLOCKLIST = 'story_blocklist.json'
REDIRECTS = '_redirects'
REPORT = 'reports/duplicate_clusters.json'

STOP = set(
    "the a an of in to for and on at with from by is as after over its it be are was "
    "rochdale rochdale's s new news more says say will".split()
)
SERIES_PREFIXES = ('morning-briefing', 'weather', 'rochdale-weather', 'what-s-on', 'whats-on')
JACCARD = 0.6
MIN_SHARED = 3
WINDOW_DAYS = 14
COMMON_WORD_LIMIT = 60


def _tokens(title: str) -> set[str]:
    # "2-0" stays one token, and numbers of any length count, so scores,
    # ages and amounts take part in the numbers-must-match rule.
    words = re.findall(r"\d+(?:[-–]\d+)+|[a-z0-9£']+", title.lower())
    return {w for w in words if w not in STOP and (len(w) > 1 or w.isdigit())}


def _numbers(tokens: set[str]) -> set[str]:
    return {w for w in tokens if re.search(r'\d', w)}


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def manual_slugs(root: Path) -> set[str]:
    slugs = set()
    for path in (root / 'manual_articles.d').glob('*.json'):
        data = _read_json(path, [])
        for row in data if isinstance(data, list) else [data]:
            if isinstance(row, dict) and row.get('slug'):
                slugs.add(str(row['slug']))
    return slugs


def read_pages(root: Path, skip: set[str]) -> list[dict[str, Any]]:
    pages = []
    for path in sorted((root / 'articles').glob('*.html')):
        if path.stem.startswith(SERIES_PREFIXES) or path.stem in skip:
            continue
        text = path.read_text(encoding='utf-8', errors='ignore')
        if 'http-equiv="refresh"' in text[:3000]:
            continue
        match = re.search(r'<h1[^>]*>(.*?)</h1>', text, re.S) or re.search(r'<title>(.*?)</title>', text, re.S)
        title = html.unescape(re.sub('<[^>]+>', '', match.group(1))).strip() if match else path.stem
        stamp = re.search(r'"datePublished"\s*:\s*"([^"]+)"', text)
        try:
            when = datetime.fromisoformat(stamp.group(1).replace('Z', '+00:00')) if stamp else None
        except ValueError:
            when = None
        body = re.search(r'<article.*?</article>', text, re.S)
        words = len(re.sub('<[^>]+>', ' ', body.group(0) if body else text).split())
        pages.append({'slug': path.stem, 'title': title, 'when': when, 'words': words, 'tokens': _tokens(title),
                      'healthy': healthy(path.stem, title, text)})
    return pages


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 2}


def healthy(slug: str, title: str, text: str) -> bool:
    """A page whose address, headline and opening all tell the same story.

    An early pipeline bug left archived pages with one story's headline over
    another story's text (e.g. the Business Awards URL showing "Is Rochdale
    Town Hall haunted?"). On 30 Nov 2026 the first merge kept some of those
    as survivors and redirected the genuine copies into them. A survivor must
    now be healthy whenever any page in its group is.
    """
    head = _stems(title)
    if not head:
        return False
    by_slug = len(head & _stems(slug.replace('-', ' '))) / min(len(head), max(1, len(_stems(slug.replace('-', ' ')))))
    copy = re.search(r'class="article-copy"(.*?)(?:<section|<footer|</body>|$)', text, re.S)
    opening = ' '.join(html.unescape(re.sub('<[^>]+>', ' ', copy.group(1))).split()) if copy else ''
    opening = re.sub(r'^>?\s*(?:ONGOING STORY|LIVE)[^.]*\.\s*[^.]*\.\s*', '', opening)[:300]
    by_body = len(head & _stems(opening)) / len(head)
    return by_slug >= 0.5 and by_body >= 0.4


def same_story(a: dict[str, Any], b: dict[str, Any], shared: int) -> bool:
    union = len(a['tokens'] | b['tokens'])
    if not union or shared < MIN_SHARED or shared / union < JACCARD:
        return False
    if not (a['when'] and b['when']) or abs((a['when'] - b['when']).days) > WINDOW_DAYS:
        return False
    # A score, age, amount or date in one headline and not the other usually
    # means a different story (preview vs result), so numbers must match.
    if _numbers(a['tokens']) != _numbers(b['tokens']):
        return False
    # Both headlines must be trustworthy. Archived pages exist with one
    # story's headline over another story's text; on 30 Nov 2026 matching
    # those headlines merged a Health and Wellbeing Board notice into an
    # Atom Valley page and a Colchester result into a Crawley interview.
    # A page whose headline disagrees with its own address or opening is
    # reported for repair (--detect lists it), never merged on its headline.
    return a.get('healthy', True) and b.get('healthy', True)


def clusters(pages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    parent = list(range(len(pages)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    index: dict[str, list[int]] = defaultdict(list)
    for i, page in enumerate(pages):
        for word in page['tokens']:
            index[word].append(i)
    for i, page in enumerate(pages):
        shared: dict[int, int] = defaultdict(int)
        for word in page['tokens']:
            if len(index[word]) > COMMON_WORD_LIMIT:
                continue
            for j in index[word]:
                if j > i:
                    shared[j] += 1
        for j, count in shared.items():
            if same_story(page, pages[j], count):
                parent[find(i)] = find(j)
    groups: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for i, page in enumerate(pages):
        groups[find(i)].append(page)
    return [group for group in groups.values() if len(group) > 1]


def plan(root: Path, impressions: dict[str, int] | None = None) -> tuple[dict[str, str], list[list[dict[str, Any]]]]:
    impressions = impressions or {}
    editorial = manual_slugs(root)
    live = {str(a.get('slug')) for a in _read_json(root / 'articles.json', []) if isinstance(a, dict)}
    # Pages already merged stay in the picture, so --detect is repeatable.
    merged = set((_read_json(root / MERGES, {}).get('merges') or {}))
    blocked = set(_read_json(root / BLOCKLIST, {}).get('slugs') or []) - merged
    groups = clusters(read_pages(root, blocked))
    merges: dict[str, str] = {}
    for group in groups:
        group.sort(key=lambda p: (
            p['slug'] in editorial, p.get('healthy', True), impressions.get(p['slug'], 0), p['slug'] in live,
            p['words'], p['when'].timestamp() if p['when'] else 0,
        ), reverse=True)
        keep = group[0]['slug']
        for page in group[1:]:
            # Direct match with the survivor only: a chain of pairwise matches
            # once linked "AFC announces new signings" to "Hornets confirm new
            # signing" through intermediate pages (30 Nov 2026).
            if page['slug'] not in editorial and same_story(
                    page, group[0], len(page['tokens'] & group[0]['tokens'])):
                merges[page['slug']] = keep
    return merges, groups


def apply(root: Path) -> int:
    data = _read_json(root / MERGES, {})
    merges: dict[str, str] = data.get('merges') or {}
    blocklist = _read_json(root / BLOCKLIST, {})
    slugs = list(blocklist.get('slugs') or [])
    have = set(slugs)
    written = 0
    for dup, keep in sorted(merges.items()):
        if record_redirect(root / REDIRECTS, dup, f'/articles/{keep}'):
            written += 1
        if dup not in have:
            slugs.append(dup)
            have.add(dup)
    blocklist['slugs'] = slugs
    (root / BLOCKLIST).write_text(json.dumps(blocklist, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    # No redirect chains: an older rule that pointed at a page merged today
    # now points straight at the survivor (Google follows a few hops, but
    # each one loses a little; Ahrefs reports them).
    path = root / REDIRECTS
    lines = path.read_text(encoding='utf-8').splitlines()
    sources = {ln.split()[0]: ln.split()[1] for ln in lines
               if len(ln.split()) >= 2 and not ln.lstrip().startswith('#')}

    def final(dest: str) -> str:
        seen = set()
        while dest.removesuffix('.html') in sources and dest not in seen and len(seen) < 5:
            seen.add(dest)
            dest = sources[dest.removesuffix('.html')]
        return dest

    flat = []
    for ln in lines:
        parts = ln.split()
        if len(parts) >= 2 and not ln.lstrip().startswith('#'):
            target = final(parts[1])
            if target != parts[1]:
                parts[1] = target
                ln = ' '.join(parts)
        flat.append(ln)
    path.write_text('\n'.join(flat) + '\n', encoding='utf-8')
    # A merged copy also leaves the story feed. The scraper drops blocklisted
    # records on its next run, but until then the commit carrying the merge
    # is inconsistent: on 15 Dec 2026 eleven merged records left in
    # articles.json made the internal-link pass flip links on and off, so
    # normalise_public_theme --check failed CI on the merge commits.
    feed = root / 'articles.json'
    if feed.is_file() and merges:
        records = json.loads(feed.read_text(encoding='utf-8'))
        rows = records if isinstance(records, list) else records.get('articles', [])
        kept = [row for row in rows if not (isinstance(row, dict) and row.get('slug') in merges)]
        if len(kept) != len(rows):
            if isinstance(records, list):
                records = kept
            else:
                records['articles'] = kept
            feed.write_text(json.dumps(records, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            print(f'merge_duplicates: {len(rows) - len(kept)} merged copies removed from articles.json')

    # Take the copies out of the sitemaps in the same commit as their 301s, so
    # no deploy ever lists a redirecting URL (until 30 Nov 2026 the sitemap
    # only lost them at the next full rebuild).
    dropped = 0
    for name in ('sitemap.xml', 'news-sitemap.xml', 'image-sitemap.xml'):
        path = root / name
        if not path.exists():
            continue
        xml = path.read_text(encoding='utf-8')
        kept = xml
        for dup in merges:
            kept, n = re.subn(r'\s*<url>(?:(?!</url>).)*?/articles/' + re.escape(dup) + r'(?:\.html)?</loc>.*?</url>', '', kept, flags=re.S)
            dropped += n
        if kept != xml:
            path.write_text(kept, encoding='utf-8')
    print(f'merge_duplicates: {len(merges)} merges, {written} new redirects, {dropped} sitemap entries removed.')
    return 0


def check(root: Path) -> list[str]:
    problems = []
    merges: dict[str, str] = (_read_json(root / MERGES, {}).get('merges') or {})
    blocked = set(_read_json(root / BLOCKLIST, {}).get('slugs') or [])
    editorial = manual_slugs(root)
    rules: dict[str, str] = {}
    for line in (root / REDIRECTS).read_text(encoding='utf-8').splitlines():
        parts = line.split()
        if len(parts) >= 2 and not line.lstrip().startswith('#'):
            rules.setdefault(parts[0], parts[1])
    for dup, keep in merges.items():
        if dup in editorial:
            problems.append(f'{dup}: an editorial page must never be merged away')
        if keep in merges:
            problems.append(f'{dup}: survivor {keep} is itself merged (chain)')
        if keep in blocked:
            problems.append(f'{dup}: survivor {keep} is blocklisted')
        if dup not in blocked:
            problems.append(f'{dup}: not blocklisted, so the copy would stay live')
        for name in ('sitemap.xml', 'news-sitemap.xml', 'image-sitemap.xml'):
            path = root / name
            if path.exists() and re.search(r'/articles/' + re.escape(dup) + r'(?:\.html)?</loc>', path.read_text(encoding='utf-8')):
                problems.append(f'{dup}: still listed in {name} although it redirects')
        for source in (f'/articles/{dup}', f'/articles/{dup}.html'):
            if rules.get(source) != f'/articles/{keep}':
                problems.append(f'{source}: should 301 to /articles/{keep}, has {rules.get(source)}')
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--detect', action='store_true')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--gsc', help='Optional "slug impressions" lines from Search Console')
    args = parser.parse_args()
    if args.detect:
        impressions = {}
        if args.gsc:
            for line in Path(args.gsc).read_text(encoding='utf-8').splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1].isdigit():
                    impressions[parts[0]] = int(parts[1])
        merges, groups = plan(ROOT, impressions)
        report = [[{'slug': p['slug'], 'title': p['title'], 'published': p['when'].date().isoformat() if p['when'] else ''}
                   for p in group] for group in groups]
        (ROOT / REPORT).parent.mkdir(exist_ok=True)
        (ROOT / REPORT).write_text(json.dumps({'groups': len(groups), 'proposed_merges': merges, 'clusters': report},
                                              ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
        print(f'{len(groups)} groups, {len(merges)} copies would merge. Report: {REPORT}')
        return 0
    if args.apply:
        return apply(ROOT)
    if args.check:
        problems = check(ROOT)
        for problem in problems:
            print('FAIL', problem)
        print(f'merge check: {len(problems)} problem(s)')
        return 1 if problems else 0
    parser.print_help()
    return 2


if __name__ == '__main__':
    raise SystemExit(main())
