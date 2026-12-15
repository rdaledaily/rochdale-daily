"""A pipeline rewrite of a follow-up police release leaves the feed when the
editor already runs the incident (editor, 15 Dec 2026: "Duplicates again").

Fixtures are the real live records of 15 Dec 2026: the editor's two Heywood
lockdown stories, the pipeline's rewrite of GMP's 9 Dec update, and the
nearest unrelated pairs the measurement found (pantomimes, Hurstead roadworks,
two Tandoori stories, two Cranmer Education Trust stories).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import story_identity as si  # noqa: E402
from editorial_twins import split_editorial_twins  # noqa: E402

FIX = json.loads((HERE / "fixtures_follow_up_twins.json").read_text(encoding="utf-8"))
BOT = FIX["heywood-police-investigate-reports-of-suspicious-male-carrying-sword"]
ED_7 = FIX["armed-police-heywood-civic-centre"]
ED_11 = FIX["first-image-of-weapon-that-locked-down-heywood-schools"]
OTHERS = [record for slug, record in FIX.items() if slug not in {BOT["slug"], ED_7["slug"], ED_11["slug"]}]
COUNTS = si.story_word_counts(FIX.values())


def _shift(record, days):
    when = datetime.fromisoformat(record["published_at"].replace("Z", "+00:00")) + timedelta(days=days)
    return {**record, "published_at": when.isoformat().replace("+00:00", "Z")}


def test_the_older_rules_miss_it():
    # 0.16 similarity and 54 hours apart: why it ran on the site.
    assert not si.editorial_twin(ED_7, BOT)
    assert not si.same_story(ED_7, BOT)


def test_follow_up_release_is_a_twin_of_either_editor_story():
    assert si.follow_up_twin(ED_7, BOT, COUNTS)
    assert si.follow_up_twin(ED_11, BOT, COUNTS)


def test_direction_window_and_source_host():
    assert not si.follow_up_twin(BOT, ED_7, COUNTS)
    assert not si.follow_up_twin(ED_7, {**BOT, "manual_article": True}, COUNTS)
    assert not si.follow_up_twin(ED_7, _shift(BOT, 8), COUNTS)
    assert not si.follow_up_twin(ED_7, {**BOT, "source_url": "https://aboutmanchester.co.uk/x"}, COUNTS)


def test_a_common_word_is_not_enough():
    common = {word: 50 for word in COUNTS}
    assert not si.follow_up_twin(ED_7, BOT, common)


def test_nearest_unrelated_pairs_stay_apart():
    for editor in [ED_7, ED_11, *OTHERS]:
        for other in OTHERS:
            if other is editor:
                continue
            editor_record = {**editor, "manual_article": True}
            assert not si.follow_up_twin(editor_record, {**other, "manual_article": False, "editorial_lock": False}, COUNTS), (
                editor["slug"], other["slug"],
            )


def test_split_retires_only_the_pipeline_copy():
    feed = [ED_7, BOT, ED_11, *OTHERS]
    kept, twins = split_editorial_twins(feed)
    assert [t["slug"] for t, _ in twins] == [BOT["slug"]]
    assert ED_7 in kept and ED_11 in kept and BOT not in kept
