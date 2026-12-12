"""Clip a summary to whole sentences instead of a fixed number of characters.

Why (12 Dec 2026): excerpts were cut with text[:360], so event blurbs in the
Morning Briefing newsletter stopped mid-word ("...Santa hats over helmets.
Hors", "...or a Sant"). Every place that shortens an excerpt now keeps the
complete sentences that fit and drops the fragment, and the newsletter runs
existing records through the same rule so older, already-cut excerpts are
repaired on display.
"""
from __future__ import annotations

import re

_END = ".!?…\"'”’)"
_SENTENCE = re.compile(r".+?[.!?](?:[\"'”’)]+)?(?=\s+[A-Z0-9“\"'£(]|$)", re.S)


def clip(text: str, limit: int = 360) -> str:
    """Complete sentences that fit within `limit` characters.

    Text already within the limit is returned as it is. A trailing fragment (text cut part-way through a
    sentence) is dropped when a complete sentence comes before it. When the
    first sentence alone is too long, it is cut at a word with an ellipsis.
    """
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return ""
    if len(text) <= limit:
        # Nothing needs cutting. A trailing phrase with no full stop (a venue
        # address) is kept; dropping fragments left by older cuts is repair()'s job.
        return text
    sentences = _SENTENCE.findall(text)
    kept = ""
    for sentence in sentences:
        sentence = sentence.strip()
        if len(kept) + len(sentence) + (1 if kept else 0) > limit:
            break
        kept = f"{kept} {sentence}".strip()
    if kept:
        return kept
    return text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"


def repair(text: str) -> str:
    """Drop the dangling fragment from an excerpt that was cut at a fixed
    length by older code. Text that ends cleanly is left alone, and so is
    short text, which was never long enough to have been cut."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text or text[-1] in _END or len(text) < 300:
        return text
    return clip(text, len(text) - 1)
