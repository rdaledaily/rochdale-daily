#!/usr/bin/env python3
"""Every scraper/test_*.py file must be run by the CI workflow, and run for real.

24 Oct 2026: 34 of 124 test files were never run by CI, and five of them had
been failing unseen (a broken push-recovery path, a taken-down story back in
the feed, robots wildcard rules ignored on the runners' Python). A test that
CI does not run protects nothing.

15 Dec 2026: naming a file is not enough. test_story_updates.py was run as
`python scraper/test_story_updates.py`; it only defines test_* functions and
has no __main__ block, so CI imported it, ran no assertion and passed. A file
CI runs directly must call its own tests; otherwise CI must run it with pytest.
Run: python scraper/test_every_test_runs_in_ci.py
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
tests = sorted((ROOT / "scraper").glob("test_*.py"))

missing = sorted(p.name for p in tests if p.name not in ci)
if missing:
    raise SystemExit("Test files not run by .github/workflows/ci.yml: " + ", ".join(missing))

DIRECT = re.compile(r"python3?\s+(?:-\S+\s+)*scraper/(test_\w+\.py)")
TESTS = re.compile(r"^(?:async\s+)?def test_\w+|unittest\.TestCase", re.M)
# A file calls its own tests from a __main__ block, a module-level test_x()
# call, or a loop over globals() (test_image_hierarchy.py does this).
CALLS = re.compile(r"__main__|^test_\w+\(|^for\b.*\bglobals\(\)", re.M)
direct = set()
for line in ci.splitlines():
    if "pytest" in line or "unittest" in line:
        continue
    direct.update(DIRECT.findall(line))

silent = []
for name in sorted(direct):
    text = (ROOT / "scraper" / name).read_text(encoding="utf-8")
    if TESTS.search(text) and not CALLS.search(text):
        silent.append(name)
if silent:
    raise SystemExit("Run directly by ci.yml but never call their own tests (use python -m pytest): "
                     + ", ".join(silent))
print(f"All {len(tests)} test files run in CI; {len(direct)} run directly all call their tests.")
