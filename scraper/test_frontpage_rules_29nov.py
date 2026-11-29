#!/usr/bin/env python3
"""Front-page rules set by the editor on 29 Nov 2026.

1. Crime leads for 14 hours only (functions/articles/frontpage.json.js,
   exercised by test_crime_lead_window.mjs).
2. Rochdale Times-sourced stories are not refused by the homepage script. The
   pipeline publishes them; index.html alone hid all of them from the top of
   the paper (68 live stories on 29 Nov, including fresh crime leads).
Run: PYTHONPATH=scraper python -m pytest scraper/test_frontpage_rules_29nov.py
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_crime_lead_window():
    done = subprocess.run(["node", "--test", str(ROOT / "scraper" / "test_crime_lead_window.mjs")],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


def test_homepage_does_not_refuse_rochdale_times():
    html = (ROOT / "index.html").read_text(encoding="utf-8")
    code = "\n".join(line for line in html.splitlines() if not line.strip().startswith("//"))
    assert not re.search(r'includes\("rochdale ?times"\)|includes\("rochdaletimes\.co\.uk"\)', code)
