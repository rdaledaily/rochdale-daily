"""Editor's rule, 15 Dec 2026: emails to news@ are not used automatically.

"I don't want to automatically use stories sent to news because a lot of them
are getting free advertising now."

A story written from an email to news@ or from a press release is HELD (not
published anywhere: not the publish run, not the express lane) until the
editor approves it with "editor_approved": "YYYY-MM-DD" -- unless it comes
from one of the public bodies she chose to keep automatic: Greater Manchester
Police, Rochdale Borough Council, the NHS and the emergency services.
Stories already live before the rule (first published before HOLD_FROM) are
left alone; an update to one of them is not held.

A story counts as email/press-release sourced when
reports/email_submission_state.json names its slug, its id starts
"manual-email-", or it carries a press_office.

Holding never fails a run: a held story is simply not published, and
check_data_files.py lists it so the session can tell the editor.
Standard library only (build_express.py runs it at Cloudflare deploy time).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

HOLD_FROM = "2026-12-15T16:20:00Z"
AUTO_SOURCES = re.compile(
    r"greater manchester police|\bgmp\b|gmp\.police\.uk|gmp-newsroom|"
    r"rochdale borough council|rochdale council|rochdale\.gov\.uk|"
    r"\bnhs\b|\.nhs\.uk|\.nhs\.net|"
    r"fire and rescue|manchesterfire\.gov\.uk|\bambulance\b|nwas\.nhs\.uk",
    re.IGNORECASE,
)
APPROVED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
STATE_FILE = Path("reports") / "email_submission_state.json"


def email_sourced_slugs(root: Path | None = None) -> set[str]:
    path = (root or Path(".")) / STATE_FILE
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    slugs: set[str] = set()
    if isinstance(state, dict):
        for key in ("submissions", "entries"):
            for row in state.get(key) or []:
                if isinstance(row, dict) and row.get("canonical_article_slug"):
                    slugs.add(str(row["canonical_article_slug"]))
    return slugs


def is_held(entry: dict, email_slugs: set[str]) -> bool:
    """True when this is an email/press-release story the editor has not yet
    approved and that is not from an automatic public source."""
    if not isinstance(entry, dict):
        return False
    sourced = (str(entry.get("slug") or "") in email_slugs
               or str(entry.get("id") or "").startswith("manual-email-")
               or bool(str(entry.get("press_office") or "").strip()))
    if not sourced:
        return False
    first = str(entry.get("first_published_at") or entry.get("published_at") or "").strip()
    if first and first < HOLD_FROM:
        return False
    source = " ".join(str(entry.get(k) or "") for k in ("source_name", "press_office", "source_url"))
    source += " " + " ".join(str(x) for x in (entry.get("source_names") or []))
    if AUTO_SOURCES.search(source):
        return False
    return not APPROVED_RE.match(str(entry.get("editor_approved") or "").strip())
