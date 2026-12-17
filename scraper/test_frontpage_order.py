"""The static homepage follows the live front-page order (30 Nov 2026).

AI search crawlers do not run JavaScript, so the static HTML must lead with
the same story readers see. frontpage_order runs the Function's own code.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import frontpage_order  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FAILURES = []


def check(ok, label):
    print(('PASS ' if ok else 'FAIL ') + label)
    if not ok:
        FAILURES.append(label)


if not shutil.which('node'):
    print('SKIP node not installed')
    sys.exit(0)

order = frontpage_order.live_order(ROOT)
check(bool(order), 'the live order is computed from the Function')
# Use a fixed edition. The old check selected a real editor lead published
# at 20:05 and expected it to be visible at 09:00 on the same day.
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    func = Path('functions/articles/frontpage.json.js')
    (root / func.parent).mkdir(parents=True)
    shutil.copy2(ROOT / func, root / func)
    (root / 'articles/categories').mkdir(parents=True)
    def story(slug, clock, **extra):
        return dict(slug=slug, title=slug, category='community',
                    published_at=f'2026-11-30T{clock}:00Z', **extra)
    latest = [story('morning', '08:30'), story('evening', '20:30'),
              story('draft', '20:40', status='draft'), story('removed', '20:45')]
    (root / 'articles/frontpage.json').write_text(json.dumps({'articles': latest}))
    (root / 'story_blocklist.json').write_text(json.dumps({'slugs': ['removed']}))
    (root / 'articles/categories/community.json').write_text(json.dumps([story('chosen', '20:05')]))
    (root / 'editor_lead.json').write_text(json.dumps({'slug': 'chosen', 'until': '2026-12-02T20:30:00Z'}))
    check(frontpage_order.live_order(root, '2026-11-30T09:00:00Z') == ['morning'],
          'a pin never publishes a future story early')
    check(frontpage_order.live_order(root, '2026-11-30T21:00:00Z') == ['chosen', 'evening', 'morning'],
          'a published editor lead beats newer stories but draft and removed rows stay out')
    check(frontpage_order.live_order(root, '2026-12-02T21:00:00Z') == ['evening', 'morning'],
          'an expired pin does not bring a story back')
src = (ROOT / 'scraper' / 'sync_homepage_top_story.py').read_text(encoding='utf-8')
check('live_order' in src, 'the crawler-facing lead uses the live order')
src = (ROOT / 'scraper' / 'update_homepage_static_latest.py').read_text(encoding='utf-8')
check('live_order' in src, 'the static Latest block uses the live order')

if FAILURES:
    sys.exit(1)
print('all front-page order checks passed')
