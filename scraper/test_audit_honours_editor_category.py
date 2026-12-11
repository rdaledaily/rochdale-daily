"""The story-integrity audit must not move an editor's chosen section.

Editor, 11 Dec 2026: the Heywood toy lightsaber story, saved as Crime with
editorial_lock, showed under Education because the audit re-scored the
"school lockdown" headline after every fast-news run.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import story_integrity_audit as sa
from editorial_contract import category_for

HEADLINE = "Heywood school lockdown: police confirm reported 'sword' was toy lightsaber"


def run():
    failures = []

    locked = {"title": HEADLINE, "category": "crime", "editorial_lock": True, "status": "published"}
    sa.apply_category(locked, [])
    if locked["category"] != "crime":
        failures.append(f"locked crime story moved to {locked['category']}")
    if category_for(dict(locked)) != "crime":
        failures.append("category_for ignored the editor's lock")

    # The unlocked path still re-scores headlines (behaviour unchanged).
    unlocked = {"title": HEADLINE, "category": "crime", "status": "published"}
    if sa.headline_category(unlocked) is not None:
        sa.apply_category(unlocked, [])
        if unlocked["category"] == "crime":
            failures.append("unlocked story was not re-scored")

    # A locked generic "news" is a default, not a section choice.
    generic = {"title": HEADLINE, "category": "news", "editorial_lock": True, "status": "published"}
    if sa.editor_category_locked(generic):
        failures.append("locked 'news' treated as a section decision")

    if failures:
        print("FAILED:")
        for f in failures:
            print(" -", f)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
