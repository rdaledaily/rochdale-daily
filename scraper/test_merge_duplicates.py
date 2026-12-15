"""Duplicate-page merges: every copy 301s to its survivor and stays dead.

Editor, 29 Nov 2026: merge the near-identical page groups with deletions so
one page can rank, and fold the two scraped cannabis copies into the
GMP-sourced editorial story.
"""
from __future__ import annotations

import json
import tempfile
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import merge_duplicates as md  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(('PASS ' if ok else 'FAIL ') + label)
    if not ok:
        FAILURES.append(label)


problems = md.check(ROOT)
for problem in problems[:20]:
    print('  ', problem)
check(not problems, 'every merged copy is blocklisted and 301s to a live survivor')

merges = json.loads((ROOT / 'story_merges.json').read_text(encoding='utf-8'))['merges']
cannabis = 'middleton-heywood-old-road-cannabis-shipment-six-arrested'
for dup in ('six-arrested-in-middleton-over-6-million-cannabis-importation-scheme',
            'six-arrested-in-5-9-million-cannabis-smuggling-operation'):
    check(merges.get(dup) == cannabis, f'{dup} merges into the editorial cannabis story')
check(merges.get('a-consert-of-remembrance-with-littleborough-brass-bands-association')
      == 'a-concert-of-remembrance-with-littleborough-brass-bands-association',
      'the misspelt copy merges into the correctly spelt page, not the other way round')
check(not set(merges) & md.manual_slugs(ROOT), 'no editorial page is merged away')
# 30 Nov 2026: the Town Hall URL shows the "haunted" article's text under the
# awards headline; the genuine awards page must be the one kept.
check(merges.get('rochdale-business-awards-2026-winners-announced-at-town-hall-ceremony')
      == 'rochdale-business-awards-2026-winners-announced-at-ceremony',
      'a corrupted page is never kept over the genuine copy')
check(md.healthy('is-rochdale-town-hall-haunted', 'Is Rochdale Town Hall haunted?',
                 '<div class="article-copy"><p>Short answer: no verified haunting has been established at Rochdale Town Hall.</p></div>'),
      'a page whose address, headline and opening agree is healthy')
check(not md.healthy('rochdale-business-awards-2026-winners-announced-at-town-hall-ceremony',
                     'Rochdale Business Awards 2026 winners announced at Town Hall ceremony',
                     '<div class="article-copy"><p>Short answer: no verified haunting has been established at Rochdale Town Hall.</p></div>'),
      'a page showing another story under its headline is not healthy')

# WhatsApp follow line: page furniture, never stored in a story (30 Nov 2026).
import generate_pages as _gp  # noqa: E402
_tmp = Path(tempfile.mkdtemp()) / 'a.json'
_tmp.write_text(json.dumps([{'slug': 's', 'content_html': '<p>Story.</p>' + '\n<p class="whatsapp-follow"><a href="x">Follow</a></p>' * 3}]))
_gp.scrub_stored_ad_slots(_tmp)
check('whatsapp-follow' not in json.loads(_tmp.read_text())[0]['content_html'], 'stored WhatsApp lines are scrubbed from story text')

rules = sum(1 for line in (ROOT / '_redirects').read_text(encoding='utf-8').splitlines()
            if line.strip() and not line.startswith('#'))
check(rules < 1900, f'_redirects stays under the Cloudflare Pages limit of 2,000 ({rules})')


def page(slug: str, title: str, day: int) -> dict:
    return {'slug': slug, 'title': title, 'words': 100, 'tokens': md._tokens(title),
            'when': datetime(2026, 9, day, tzinfo=timezone.utc)}


a = page('a', 'Rochdale AFC Signs Goalkeeper Nils Ramming on Loan', 1)
b = page('b', 'Rochdale AFC Signs Goalkeeper Nils Ramming On Loan Deal', 2)
check(md.same_story(a, b, len(a['tokens'] & b['tokens'])), 'a re-scraped copy two days later is the same story')
c = page('c', 'Rochdale AFC Signs Goalkeeper Nils Ramming on Loan', 30)
check(not md.same_story(a, c, len(a['tokens'] & c['tokens'])), 'beyond 14 days it is treated as a new story')
d = page('d', 'Rochdale AFC Secures 2-0 Victory Against Oldham Athletic', 1)
e = page('e', 'Rochdale AFC Secures 3-1 Victory Against Oldham Athletic', 3)
check(not md.same_story(d, e, len(d['tokens'] & e['tokens'])), 'different scores are never merged')

# Ahrefs, 30 Nov 2026: "3XX redirect in sitemap". A redirecting URL is never listed.
import os, tempfile  # noqa: E402
with tempfile.TemporaryDirectory() as tmp:
    os.environ['SITEMAP_PATH'] = str(Path(tmp) / 'sitemap.xml')
    cwd = os.getcwd()
    os.chdir(ROOT)
    try:
        import importlib
        import generate_pages  # noqa: E402
        importlib.reload(generate_pages)
        dup, keep = next(iter(merges.items()))
        generate_pages.write_sitemap([(dup, ''), (keep, '')])
        xml = (Path(tmp) / 'sitemap.xml').read_text(encoding='utf-8')
    finally:
        os.chdir(cwd)
        os.environ.pop('SITEMAP_PATH', None)
    check(f'/articles/{dup}.html<' not in xml, 'the sitemap never lists a merged (redirecting) copy')
    check(f'/articles/{keep}.html<' in xml, 'the survivor stays in the sitemap')

# Headlines that disagree with their own page are never merged on (30 Nov 2026:
# a Health and Wellbeing Board notice wearing the Atom Valley headline was
# merged into the Atom Valley page on headline alone).
from datetime import datetime as _dt, timezone as _tz
_when = _dt(2026, 9, 21, tzinfo=_tz.utc)
_title = 'Atom Valley Northern Gateway Mayoral Development Corporation Meeting Scheduled'
_good = {'slug': 'meeting-on-atom-valley', 'title': _title, 'when': _when, 'tokens': md._tokens(_title), 'healthy': True}
_bad = dict(_good, slug='health-and-wellbeing-board-development-session', healthy=False)
_shared = len(_good['tokens'])
check(not md.same_story(_good, _bad, _shared), 'a page whose headline disagrees with its own text is never merged')
check(md.same_story(_good, dict(_good, slug='copy'), _shared), 'two healthy identical headlines still merge')

# 15 Dec 2026: merged copies left in articles.json made the next
# normalise_public_theme --check fail CI; apply now drops them from the feed.
with tempfile.TemporaryDirectory() as _root:
    _r = Path(_root)
    (_r / 'story_merges.json').write_text(json.dumps({'merges': {'copy-a': 'keep-a'}}), encoding='utf-8')
    (_r / 'story_blocklist.json').write_text(json.dumps({'slugs': []}), encoding='utf-8')
    (_r / '_redirects').write_text('', encoding='utf-8')
    (_r / 'articles.json').write_text(json.dumps([{'slug': 'keep-a'}, {'slug': 'copy-a'}, {'slug': 'other'}]), encoding='utf-8')
    md.apply(_r)
    _left = [row['slug'] for row in json.loads((_r / 'articles.json').read_text(encoding='utf-8'))]
    check(_left == ['keep-a', 'other'], 'a merged copy leaves the story feed in the merge commit itself')

print()
if FAILURES:
    print(f'{len(FAILURES)} FAILED')
    sys.exit(1)
print('all merge checks passed')

