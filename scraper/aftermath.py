"""Stories about something that happened in the past are not incidents.

Editor, 7 Dec 2026: "Tributes paid to Will Place, 23, killed in Heywood pub
crash" (Rochdale Times, a mother's tribute and charity donations for a crash
on 1 July 2024) got the red Incident card, went to Facebook immediately as a
traffic incident affecting readers today, and was filed under Traffic. "This
is not an incident."

The word "crash" in the headline fired all three rules. A tribute, memorial,
anniversary, funeral, vigil or inquest is aftermath, and so is any story whose
opening paragraph dates the event more than a month before publication.

One module so incident_rule, affects_today and frontpage_pipeline give the
same answer for the same story.
"""
from __future__ import annotations

import html
import re
from datetime import date, datetime, timezone
from typing import Any

MEMORIAL_RE = re.compile(
    r"\b(?:tributes?|paid tribute|memorials?|in (?:loving )?memory|in (?:his|her|their) memory|"
    r"remembered|remembering|anniversary|years? (?:on|after|since|ago)|a year on|"
    r"funerals?|vigils?|inquests?|"
    r"honou?r(?:s|ed|ing)? (?:the )?(?:memory|late|her|his|their)\b)",
    re.IGNORECASE,
)

PAST_EVENT_DAYS = 30

_MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), start=1)}
_MONTH = r"(January|February|March|April|May|June|July|August|September|October|November|December)"
_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)? " + _MONTH + r",? (20\d\d)\b", re.IGNORECASE)
_MDY = re.compile(r"\b" + _MONTH + r" (\d{1,2})(?:st|nd|rd|th)?,? (20\d\d)\b", re.IGNORECASE)


def _plain(value: Any) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def is_memorial_title(title: Any) -> bool:
    return bool(MEMORIAL_RE.search(_plain(title)))


def _first_paragraph(article: dict[str, Any]) -> str:
    body = str(article.get("content_html") or article.get("content") or article.get("body") or "")
    match = re.search(r"<p\b[^>]*>(.*?)</p>", body, re.IGNORECASE | re.DOTALL)
    return _plain(match.group(1) if match else body[:600])


def _event_date(text: str) -> date | None:
    """The first full date in the text (day, month and year), else None.
    A bare year is not enough to call an event old."""
    found: list[tuple[int, date]] = []
    for m in _DMY.finditer(text):
        try:
            found.append((m.start(), date(int(m.group(3)), _MONTHS[m.group(2).lower()], int(m.group(1)))))
        except ValueError:
            pass
    for m in _MDY.finditer(text):
        try:
            found.append((m.start(), date(int(m.group(3)), _MONTHS[m.group(1).lower()], int(m.group(2)))))
        except ValueError:
            pass
    return min(found)[1] if found else None


def _published(article: dict[str, Any]) -> date | None:
    for key in ("first_published_at", "published_at", "date"):
        raw = str(article.get(key) or "").strip()
        if not raw:
            continue
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc).date()
        except ValueError:
            continue
    return None


def event_is_past(article: Any, days: int = PAST_EVENT_DAYS) -> bool:
    """True when the opening paragraph dates the event at least `days` days
    before the story was published."""
    if not isinstance(article, dict):
        return False
    published = _published(article)
    event = _event_date(_first_paragraph(article))
    return bool(published and event and (published - event).days >= days)


def is_aftermath(article: Any) -> bool:
    if not isinstance(article, dict):
        return False
    return is_memorial_title(article.get("title")) or event_is_past(article)
