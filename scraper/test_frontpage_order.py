"""The static homepage follows the live front-page order (30 Nov 2026).

AI search crawlers do not run JavaScript, so the static HTML must lead with
the same story readers see. frontpage_order runs the Function's own code.
"""
from __future__ import annotations

import json
import shutil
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
lead = json.loads((ROOT / 'editor_lead.json').read_text(encoding='utf-8')) if (ROOT / 'editor_lead.json').exists() else {}
if order and lead.get('slug') and lead.get('until', '') > '2026-11-30':
    at = '2026-11-30T09:00:00Z'
    pinned = frontpage_order.live_order(ROOT, at)
    check(bool(pinned) and pinned[0] == lead['slug'], 'an active editor lead is first in the static order too')
src = (ROOT / 'scraper' / 'sync_homepage_top_story.py').read_text(encoding='utf-8')
check('live_order' in src, 'the crawler-facing lead uses the live order')
src = (ROOT / 'scraper' / 'update_homepage_static_latest.py').read_text(encoding='utf-8')
check('live_order' in src, 'the static Latest block uses the live order')

if FAILURES:
    sys.exit(1)
print('all front-page order checks passed')
