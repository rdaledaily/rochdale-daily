"""The live front-page order, for the homepage's static (no-JavaScript) HTML.

AI search crawlers do not run JavaScript, so the static homepage is all they
see. live_order() runs the front-page Function's own code (frontpage_order.mjs)
so the static lead and Latest block match what readers see. If Node is not
available it returns None and callers keep their previous behaviour, saying so.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(__file__).resolve().parent / 'frontpage_order.mjs'


def live_order(root: Path = ROOT, at: str | None = None) -> list[str] | None:
    node = shutil.which('node')
    if not node:
        print('frontpage_order: node not found; static homepage keeps feed order', file=sys.stderr)
        return None
    cmd = [node, str(SCRIPT), str(root)] + ([at] if at else [])
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True)
        slugs = json.loads(result.stdout)
    except (subprocess.SubprocessError, ValueError) as exc:
        print(f'frontpage_order: could not compute live order ({type(exc).__name__}); keeping feed order',
              file=sys.stderr)
        return None
    return [str(s) for s in slugs if s] if isinstance(slugs, list) else None


def rank_map(order: list[str] | None) -> dict[str, int]:
    return {slug: i for i, slug in enumerate(order or [])}
