#!/usr/bin/env python3
"""No redirect may be dropped while its address has no page.

Measured 30 Nov 2026: two Claude sessions edited _redirects the same afternoon.
One rewrote the whole file from a copy taken before the other's merge (#255)
was on main, and the three 301s that merge added disappeared. Their pages had
already been deleted, so the addresses answered 404 until the next audit.

A redirect may be re-pointed freely. It may only be REMOVED when the address
it covered is served by a real page again (a restored story). Anything else is
a lost redirect, and this check fails.

    python scraper/check_redirects_kept.py              # working tree vs HEAD
    python scraper/check_redirects_kept.py --base SHA   # HEAD vs an earlier commit
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sources(text: str) -> set[str]:
    found = set()
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and not parts[0].startswith("#"):
            found.add(parts[0])
    return found


def served_by_page(path: str, root: Path) -> bool:
    rel = path.lstrip("/")
    if rel.endswith(".html"):
        return (root / rel).is_file()
    return (root / f"{rel}.html").is_file() or (root / rel / "index.html").is_file()


def git_show(ref: str) -> str | None:
    result = subprocess.run(["git", "show", f"{ref}:_redirects"], cwd=ROOT,
                            capture_output=True, text=True)
    return result.stdout if result.returncode == 0 else None


def lost(before: str, after: str, root: Path = ROOT) -> list[str]:
    return sorted(p for p in sources(before) - sources(after) if not served_by_page(p, root))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", help="compare HEAD against this commit instead of the working tree against HEAD")
    args = parser.parse_args()
    if args.base:
        before, after = git_show(args.base), git_show("HEAD")
    else:
        before, after = git_show("HEAD"), (ROOT / "_redirects").read_text(encoding="utf-8")
    if before is None or after is None:
        print("check_redirects_kept: no git history to compare; skipped.")
        return 0
    missing = lost(before, after)
    if missing:
        print(f"{len(missing)} redirect(s) removed while their address has no page:", file=sys.stderr)
        for path in missing[:50]:
            print(f"  {path}", file=sys.stderr)
        print("Fetch the latest main and re-apply your change on top of it; never rewrite _redirects "
              "from an older copy.", file=sys.stderr)
        return 1
    print("check_redirects_kept: no redirect lost.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
