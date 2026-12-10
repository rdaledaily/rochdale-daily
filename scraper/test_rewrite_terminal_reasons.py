"""Every None from request_article must carry its terminal reason to on_skip,
exactly once, so scraper_status.json can tell an OpenAI outage from a correct
editorial-gate rejection from a quality gate the model could not satisfy."""
import json
import logging
import unittest
from types import SimpleNamespace
from unittest import mock

import editorial_upgrade as eu


class FakeClient:
    def __init__(self, behaviour):
        self.behaviour = behaviour  # callable(attempt) -> dict draft or raises
        self.calls = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        attempt = self.calls
        self.calls += 1
        draft = self.behaviour(attempt)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(draft)))])


BODY = " ".join(f"fact{i}" for i in range(40))


def run(client, issues_by_attempt):
    """Drive request_article with quality_issues stubbed per attempt."""
    skips = []
    calls = {"n": 0}

    def fake_quality(draft, source_text, source_kind=""):
        i = min(calls["n"], len(issues_by_attempt) - 1)
        calls["n"] += 1
        return list(issues_by_attempt[i])

    with mock.patch.object(eu, "quality_issues", fake_quality), \
         mock.patch.object(eu, "normalise_draft", lambda d: d):
        result = eu.request_article(
            client=client, model="test", schema={}, candidate=SimpleNamespace(source_url="u", source_name="s", source_title="t", source_kind="article",
                                       source_summary="", source_body_excerpt=BODY),
            source_records=[], social_context=[], source_text="x " * 200, sensitive=False,
            right_to_reply_email="n@x", logger=logging.getLogger("t"), on_skip=skips.append,
        )
    return result, skips


DRAFT = {"title": "t", "excerpt": "e", "paragraphs": ["p"]}


class RewriteSkipReasons(unittest.TestCase):
    def test_all_api_attempts_fail(self):
        client = FakeClient(lambda a: (_ for _ in ()).throw(TimeoutError("slow")))
        result, skips = run(client, [[]])
        self.assertIsNone(result)
        self.assertEqual(client.calls, 4)
        self.assertEqual(skips, ["OpenAI: all 4 attempts failed (TimeoutError)"])

    def test_editorial_gate_rejection_is_terminal_and_named(self):
        client = FakeClient(lambda a: DRAFT)
        result, skips = run(client, [["REJECTED_LISTING: this is a directory page"]])
        self.assertIsNone(result)
        self.assertEqual(client.calls, 1)
        self.assertEqual(skips, ["editorial gate: REJECTED_LISTING"])

    def test_integrity_issue_after_four_repairs(self):
        client = FakeClient(lambda a: DRAFT)
        issue = "Ground the report more clearly in the sources"
        result, skips = run(client, [[issue]] * 4)
        self.assertIsNone(result)
        self.assertEqual(client.calls, 4)
        self.assertEqual(len(skips), 1)
        self.assertTrue(skips[0].startswith("quality gate after 4 repairs: Ground the report"))

    def test_style_only_issues_still_publish_without_skip(self):
        client = FakeClient(lambda a: DRAFT)
        result, skips = run(client, [["Tighten the report to fewer than 110 body words."]] * 4)
        self.assertIsNotNone(result)
        self.assertEqual(skips, [])

    def test_clean_draft_first_time(self):
        client = FakeClient(lambda a: DRAFT)
        result, skips = run(client, [[]])
        self.assertEqual(result, DRAFT)
        self.assertEqual(skips, [])

    def test_no_callback_is_safe(self):
        client = FakeClient(lambda a: (_ for _ in ()).throw(RuntimeError("x")))
        with mock.patch.object(eu, "quality_issues", lambda *a, **k: []), mock.patch.object(eu, "normalise_draft", lambda d: d):
            result = eu.request_article(
                client=client, model="test", schema={}, candidate=SimpleNamespace(source_url="u"),
                source_records=[], social_context=[], source_text="x", sensitive=False,
                right_to_reply_email="n@x", logger=logging.getLogger("t"),
            )
        self.assertIsNone(result)



# --- Headline-only gate (10 Dec 2026, Blue Peter guitarist with no name) ---
from types import SimpleNamespace as N
import article_gate
import scraper as core


def _cand(**kw):
    base = dict(source_title="Blue Peter recognition for young guitar virtuoso - Rochdale Times",
                source_name="Rochdale Times", source_url="https://www.rochdaletimes.co.uk/x/",
                source_summary="Blue Peter recognition for young guitar virtuoso Rochdale Times",
                source_body_excerpt="Blue Peter recognition for young guitar virtuoso Rochdale Times",
                source_kind="article")
    base.update(kw)
    return N(**base)


class ExplodingClient:
    def __getattr__(self, name):
        raise AssertionError("the model must not be called for a headline-only source")


def test_headline_echo_counts_zero_new_words():
    assert eu.source_words_beyond_headlines(_cand(), []) == 0


def test_headline_only_article_waits_without_model_call():
    reasons = []
    out = eu.request_article(client=ExplodingClient(), model="m", schema={}, candidate=_cand(),
                             source_records=[{"title": "Blue Peter recognition for young guitar virtuoso",
                                              "summary": "Blue Peter recognition for young guitar virtuoso",
                                              "body_excerpt": ""}],
                             social_context=[], source_text="x", sensitive=False,
                             right_to_reply_email="news@rochdaledaily.co.uk", logger=None,
                             on_skip=reasons.append)
    assert out is None
    assert reasons and reasons[0].startswith("waiting for source text")
    assert core.rewrite_outcome_for_reason(reasons[0]) == "failed"  # retried every run


def test_real_report_passes_the_count():
    body = ("Nine-year-old Adrian Abraham from Middleton played on the programme on Thursday and was "
            "awarded a badge after presenters heard him perform a piece he had practised for months at home")
    assert eu.source_words_beyond_headlines(_cand(source_body_excerpt=body), []) >= 20


def test_another_outlets_report_in_records_counts():
    recs = [{"title": "Blue Peter recognition for young guitar virtuoso", "summary": "", "body_excerpt": ""},
            {"title": "Middleton boy on Blue Peter", "summary": "",
             "body_excerpt": "Adrian Abraham, nine, from Middleton, received a Blue Peter badge after performing "
                             "live in the studio, his family said, ahead of his talent final in London in March"}]
    assert eu.source_words_beyond_headlines(_cand(), recs) >= 20


def test_structured_register_is_not_gated():
    reasons = []
    cand = _cand(source_kind="primary_data", source_title="Road closure in Wardle on 24 December",
                 source_summary="Road closure in Wardle on 24 December", source_body_excerpt="")
    try:
        eu.request_article(client=ExplodingClient(), model="m", schema={}, candidate=cand,
                           source_records=[], social_context=[], source_text="x", sensitive=False,
                           right_to_reply_email="e", logger=core.log, on_skip=reasons.append)
    except Exception:
        pass  # reached the model: the gate let it through, as intended
    assert not any(r.startswith("waiting for source text") for r in reasons)


def test_only_crime_is_ever_ongoing():
    for cat in ("news", "health", "community", "traffic", "events", "business"):
        art = {"is_ongoing": True, "ongoing_label": "ONGOING", "category": cat,
               "last_updated_at": "2099-01-01T00:00:00Z"}
        assert article_gate.expire_ongoing(art) and not art["is_ongoing"], cat
    crime = {"is_ongoing": True, "ongoing_label": "ONGOING", "category": "crime", "title": "Man arrested",
             "content_html": "", "last_updated_at": "2099-01-01T00:00:00Z"}
    article_gate.expire_ongoing(crime)
    assert crime["is_ongoing"]


class HeadlineOnlyGate(unittest.TestCase):
    def test_headline_echo_counts_zero_new_words(self):
        test_headline_echo_counts_zero_new_words()

    def test_headline_only_article_waits_without_model_call(self):
        test_headline_only_article_waits_without_model_call()

    def test_real_report_passes_the_count(self):
        test_real_report_passes_the_count()

    def test_another_outlets_report_in_records_counts(self):
        test_another_outlets_report_in_records_counts()

    def test_structured_register_is_not_gated(self):
        test_structured_register_is_not_gated()

    def test_only_crime_is_ever_ongoing(self):
        test_only_crime_is_ever_ongoing()


if __name__ == "__main__":
    unittest.main()
