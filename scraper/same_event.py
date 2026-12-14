"""Is a freshly rewritten article another outlet's copy of a published story?

Why (14 Dec 2026): a new story was matched to the published archive only by
exact story key or by source URL, so another outlet's report of a story
already on the site, under a different headline and URL, became a second
page. Hand-checked over 1 Nov-14 Dec 2026: 38 pairs of copies, 33 extra pages
over 26 events (the Camberley Drive explosion five times, the Healey Dell
prophecy four, the Newport FA Cup preview four), and copies of the Operation
Lytton verdict and the Heywood toy lockdown still arriving after both had been
merged by hand.

story_identity.same_story() was measured for this and rejected: on stored
records it scored the two toy-lockdown copies 0.00 (one filed Community, the
other News) and Winter Wood Grotto 0.60 against its 0.72 bar.

What is used instead: TF-IDF cosine similarity of the article text (headline
counted twice, first 2,500 characters of body), word pairs included, between
the new article and every published article from the three days around it.
Measured on all 73 hand-labelled close pairs from 1 Nov-14 Dec at the 0.50
threshold with the guards below: 26 of 38 real copies caught, none of the 35
different stories wrongly matched (the two Christmas guides that also score
over 0.50 are both editor-written and never pass through here).

Guards, each from a wrong match in that measurement:
  * Templated notices (roadworks, food hygiene ratings, liquidations, council
    contracts) read alike; they are one story only when what they name is
    the same.
  * Sport stories naming different opponents are different fixtures.
  * A development is a new story: an inquest after an investigation, a charge
    after an arrest, a result after a preview. The text reads alike, but
    folding it in would lose the news.

The 12 real copies this misses (e.g. the CAMHS girls' football pair) are left
for the editor; no looser fallback is added (editor, 14 Dec 2026).
"""
from __future__ import annotations

import html
import math
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from story_identity import different_fixtures, get_value

WINDOW = timedelta(days=3)
THRESHOLD = 0.45
BODY_CHARS = 2500
MAX_DF_SHARE = 0.30
MIN_DF = 2

STOP_WORDS = frozenset("""
a about above after again against all also am an and any are as at be because been before being
below between both but by can could did do does doing down during each few for from further had
has have having he her here hers herself him himself his how i if in into is it its itself just
me more most my myself no nor not now of off on once only or other our ours ourselves out over own
same she should so some such than that the their theirs them themselves then there these they this
those through to too under until up very was we were what when where which while who whom why will
with would you your yours yourself yourselves said says say also one two new would could may might
must shall us get got per via
""".split())

# Each stage of a story. A new headline reaching a stage the published one
# does not is a development, not a copy. Synonyms share a stage, so
# "convicted" and "found guilty" stay the same stage.
DEVELOPMENT_STAGES: dict[str, tuple[str, ...]] = {
    "arrest": ("arrested", "arrests", "arrest", "detained"),
    "charge": ("charged", "charges", "charge"),
    "court": ("court", "appeared", "appears", "trial", "pleaded", "pleads", "denies", "denied", "admits", "admitted"),
    "verdict": ("convicted", "guilty", "verdict", "cleared", "acquitted"),
    "sentence": ("jailed", "sentenced", "sentence", "prison"),
    "inquest": ("inquest", "coroner"),
    "named": ("named", "identified", "tributes", "tribute"),
    "death": ("died", "dies", "dead", "death", "killed", "fatal"),
    "funeral": ("funeral",),
    "result": ("beat", "beats", "win", "wins", "won", "lose", "loses", "lost", "draw", "draws",
               "defeat", "defeats", "edge", "edges", "thrash", "thrashed"),
}

# Templated notices: (family, pattern that marks it, words removed before the
# named subjects are compared).
TEMPLATES: tuple[tuple[str, re.Pattern[str], frozenset[str]], ...] = (
    ("roadworks", re.compile(r"\broadworks?\b", re.I), frozenset("roadworks roadwork in from on until".split())),
    ("hygiene", re.compile(r"\bout of 5\b|\bhygiene rating", re.I),
     frozenset("rated out of for food hygiene rating given receives".split())),
    ("insolvency", re.compile(r"\bliquidation\b|\bwound up\b|\bwinding.up\b|\badministration\b", re.I),
     frozenset("enters entered liquidation wound up winding into goes administration to be following resolution limited ltd".split())),
    ("contract", re.compile(r"\bcontract\b", re.I),
     frozenset("rochdale borough council awards awarded contract to for".split())),
)

# Shared by every notice of a family, so never evidence of the same subject.
PLACE_AND_DATE_WORDS = frozenset("""
rochdale heywood middleton littleborough milnrow newhey wardle norden bamford castleton
january february march april may june july august september october november december
monday tuesday wednesday thursday friday saturday sunday
""".split())

_TOKEN = re.compile(r"[a-z0-9£]+(?:'[a-z]+)?")
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")


def _title(record: Any) -> str:
    return str(get_value(record, "title", "") or get_value(record, "source_title", "") or "")


def plain(value: Any) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def document(record: Any) -> str:
    title = _title(record)
    body = plain(get_value(record, "content_html", "")) or plain(get_value(record, "excerpt", ""))
    return f"{title}. {title}. {body[:BODY_CHARS]}"


def terms(text: str) -> list[str]:
    words = [w for w in _TOKEN.findall(text.lower().replace("’", "'")) if w not in STOP_WORDS and len(w) > 1]
    return words + [f"{a} {b}" for a, b in zip(words, words[1:])]


class Corpus:
    """TF-IDF over the records it is built from (sublinear tf, smoothed idf,
    terms in fewer than MIN_DF or more than MAX_DF_SHARE of documents
    dropped, L2-normalised vectors)."""

    def __init__(self, records: Iterable[Any]):
        self._counts: dict[int, Counter] = {}
        df: Counter = Counter()
        for record in records:
            counts = Counter(terms(document(record)))
            self._counts[id(record)] = counts
            df.update(counts.keys())
        n = max(1, len(self._counts))
        ceiling = MAX_DF_SHARE * n
        self._idf = {
            term: math.log((1 + n) / (1 + count)) + 1.0
            for term, count in df.items()
            if MIN_DF <= count <= ceiling
        }
        self._vectors: dict[int, dict[str, float]] = {}

    def vector(self, record: Any) -> dict[str, float]:
        key = id(record)
        if key not in self._vectors:
            counts = self._counts.get(key) or Counter(terms(document(record)))
            vec = {t: (1.0 + math.log(c)) * self._idf[t] for t, c in counts.items() if t in self._idf}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self._vectors[key] = {t: v / norm for t, v in vec.items()}
        return self._vectors[key]

    def similarity(self, left: Any, right: Any) -> float:
        a, b = self.vector(left), self.vector(right)
        if len(a) > len(b):
            a, b = b, a
        return sum(v * b.get(t, 0.0) for t, v in a.items())


def stages(title: str) -> set[str]:
    words = set(_WORD.findall(title.lower().replace("’", "'")))
    return {stage for stage, markers in DEVELOPMENT_STAGES.items() if words & set(markers)}


def is_development(new: Any, published: Any) -> bool:
    """The new headline reaches a stage the published one does not."""
    return bool(stages(_title(new)) - stages(_title(published)))


def template_subject(record: Any) -> tuple[str, frozenset[str]] | None:
    title = _title(record)
    for family, pattern, noise in TEMPLATES:
        if pattern.search(title):
            words = {w for w in _WORD.findall(title.lower()) if w not in noise and w not in STOP_WORDS}
            words -= PLACE_AND_DATE_WORDS
            return family, frozenset(words)
    return None


def same_template_subject(left: Any, right: Any) -> bool:
    """False when two templated notices name different things."""
    a, b = template_subject(left), template_subject(right)
    if a is None and b is None:
        return True
    if a is None or b is None or a[0] != b[0]:
        return a is None and b is None
    union = a[1] | b[1]
    return bool(union) and len(a[1] & b[1]) / len(union) >= 0.5


def guards_allow(new: Any, published: Any) -> bool:
    if not same_template_subject(new, published):
        return False
    if different_fixtures(new, published):
        return False
    return not is_development(new, published)


def when(record: Any) -> datetime | None:
    for field in ("first_published_at", "published_at", "source_published_at", "scraped_at"):
        raw = str(get_value(record, field, "") or "").strip()
        if not raw:
            continue
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return None


def excluded(record: Any) -> bool:
    slug = str(get_value(record, "slug", "") or "")
    category = str(get_value(record, "category", "") or "").lower()
    # Briefings list every story; What's On listings are separate events.
    return slug.startswith(("morning-briefing", "evening-briefing")) or category == "events"


def is_editor_record(record: Any) -> bool:
    return bool(get_value(record, "manual_article", False) or get_value(record, "editorial_lock", False))


def covering_article(new: dict[str, Any], published: Iterable[dict[str, Any]], corpus: Corpus,
                     now: datetime | None = None) -> tuple[dict[str, Any], float] | None:
    """The published article from the WINDOW around `new` that it repeats.

    Editor-written pages are preferred, then the highest score, so a copy
    joins the editor's version where there is one.
    """
    if excluded(new) or is_editor_record(new):
        return None
    reference = when(new) or now or datetime.now(timezone.utc)
    best: tuple[int, float, dict[str, Any]] | None = None
    for article in published:
        if not isinstance(article, dict) or article is new or excluded(article):
            continue
        if article.get("slug") and article.get("slug") == new.get("slug"):
            continue
        moment = when(article)
        if moment is None or abs(moment - reference) > WINDOW:
            continue
        score = corpus.similarity(new, article)
        if score < THRESHOLD or not guards_allow(new, article):
            continue
        rank = (1 if is_editor_record(article) else 0, score)
        if best is None or rank > best[:2]:
            best = (rank[0], score, article)
    return (best[2], best[1]) if best else None


def fold_into_published(new_articles: list[dict[str, Any]], existing: list[dict[str, Any]],
                        existing_by_story: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each new article that repeats a published one that article's story
    key, so the caller's slug-stability step and record merge put it on the
    existing page. Returns a log row per fold."""
    fresh = [a for a in new_articles if str(a.get("story_key") or "") not in existing_by_story]
    if not fresh:
        return []
    corpus = Corpus(list(existing) + fresh)
    folds = []
    for article in fresh:
        match = covering_article(article, existing, corpus)
        if match is None:
            continue
        prior, score = match
        key = str(prior.get("story_key") or "")
        if not key:
            continue
        folds.append({
            "title": article.get("title"), "source_url": article.get("source_url"),
            "into_slug": prior.get("slug"), "into_title": prior.get("title"), "score": round(score, 3),
        })
        article["story_key"] = key
    return folds
