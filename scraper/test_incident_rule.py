"""Incident card allowlist and archive/publishing regression tests."""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
ROOT = HERE.parent

import incident_rule as ir  # noqa: E402

MIDDLETON = {
    "slug": "emergency-services-respond-to-incident-in-middleton-town-centre",
    "title": "Emergency services respond to crash in Middleton town centre",
    "category": "business",
    "image_url": "assets/img/cards/8eb23c6532c8bbda-town-photo.jpg",
    "image_alt": "File photo: Middleton. Not a photograph of this event.",
    "image_status": "town-file-photo",
    "content_html": "<p>Emergency services responded to an incident in Middleton town centre.</p>",
}


def test_card_exists_and_is_a_real_image():
    card = ROOT / ir.INCIDENT_CARD
    assert card.is_file() and card.stat().st_size > 4096


def test_word_forms():
    assert not ir.is_incident_title("Emergency services called")
    assert not ir.is_incident_title("Council handles two EMERGENCIES")
    assert not ir.is_incident_title("Emergent plans for the market")


def test_not_incidents_keep_their_own_section_and_photo():
    # Editor, 9 Nov 2026: these use the word without anything happening.
    for title in (
        "Full house for National Emergency Briefing screening in Falinge",
        "Rochdale Council Portfolio Holders Attend National Emergency Briefing Screening",
        "Bamford Screening of National Emergency Briefing Attracts Full Attendance",
        "Urgent Action Needed to Address Climate Emergency in Rochdale",
        "Labour Considers Emergency Law to Deport Rochdale Rape Gang Leader",
        "Middleton Residents Can Access Local and Emergency Plumbing Services",
        "Emergencies \u2013 Rochdale Borough Council",
        "Rochdale Council Provides Emergency Update Information",
    ):
        assert not ir.is_incident_title(title), title
    for title in (
        "Emergency services respond to crash in Middleton town centre",
        "Woman dies at Tesco in Rochdale after emergency services called",
    ):
        assert ir.is_incident_title(title), title
    import frontpage_pipeline as fp
    assert fp.headline_category_rule("Labour considers emergency law to deport rape gang leader") == "crime"


def test_live_feed_category_and_card_beat_editor_lock():
    import frontpage_pipeline as fp
    assert fp.headline_category_rule(MIDDLETON["title"]) == "community"
    record = fp.apply_category_rules(dict(MIDDLETON, editorial_lock=True, police_matter=True))
    assert record["category"] == "community"
    assert record["image_url"] == ir.INCIDENT_CARD
    assert record["police_matter"] is False


def test_archive_category():
    from editorial_contract import category_for
    assert category_for(dict(MIDDLETON)) == "community"


def test_image_lanes_and_police_photo():
    import ensure_article_images as e
    import image_hierarchy as ih
    import source_presentation as sp
    crime = dict(MIDDLETON, title="Man charged with offence after emergency services called", category="crime",
                 content_html="<p>A man was charged with an offence.</p>")
    assert e.enforce_article(dict(MIDDLETON), ROOT) == "incident-card"
    assert ih.choose_image(dict(MIDDLETON), ROOT, allow_network=False) == "incident"
    # A charge headline is crime even when it says "emergency" (12 Nov 2026):
    # no Incident card, so the police photo rule applies as for any crime.
    assert sp.enforce_police_image(dict(crime))["image_url"] != ir.INCIDENT_CARD


def test_charge_headline_with_emergency_is_crime():
    import frontpage_pipeline as fp
    title = "Middleton man charged with assaulting emergency worker after Lodge Street stop"
    assert not ir.is_incident_title(title)
    assert fp.headline_category_rule(title) == "crime"
    record = fp.apply_category_rules({"title": title, "category": "community",
                                      "content_html": "<p>He was charged by police.</p>", "source_kind": "article"})
    assert record["category"] == "crime"
    assert record["police_matter"] is True
    # Incidents with nothing criminal in the headline keep the rule.
    assert ir.is_incident_title("Emergency services respond to crash in Middleton town centre")


def test_page_render():
    import generate_pages as gp
    page = gp.render_article_page(dict(MIDDLETON, published_at="2026-07-22T16:39:00Z"), [])
    assert '/news/community.html">Community</a>' in page
    assert "incident-card.jpg" in page
    assert "town-photo" not in page


def test_backfill_is_idempotent(tmp_path):
    import apply_incident_rule as backfill
    (tmp_path / "articles").mkdir()
    page = ('<meta property="og:image" content="https://rochdaledaily.co.uk/assets/img/cards/x-town-photo.jpg">'
            '<meta property="article:section" content="Business">'
            '<nav class="article-breadcrumb" aria-label="Breadcrumb"><a href="../">Home</a>'
            '<span aria-hidden="true">›</span><a href="../#business">Business</a></nav>'
            '<h1>' + MIDDLETON["title"] + '</h1><figure class="article-hero-image"><img src="/x.jpg" alt="">'
            '<figcaption>File photo</figcaption></figure><div class="article-copy"><p>x</p></div>')
    (tmp_path / "articles" / "a.html").write_text(page, encoding="utf-8")
    (tmp_path / "articles" / "archive.json").write_text(json.dumps({"articles": [dict(MIDDLETON)]}), encoding="utf-8")
    first = backfill.main(tmp_path)
    assert first == {"records": 1, "index_records": 0, "pages": 1}
    fixed = (tmp_path / "articles" / "a.html").read_text(encoding="utf-8")
    assert '/news/community.html">Community</a>' in fixed and "incident-card.jpg" in fixed
    assert "town-photo" not in fixed and 'content="Community"' in fixed
    assert backfill.main(tmp_path) == {"records": 0, "index_records": 0, "pages": 0}


def test_crashes_and_health_emergencies_get_the_card_in_their_own_section():
    # Editor, 9 Nov 2026: health emergencies, crashes and collisions get the
    # card; they keep their section, and crime crashes keep Crime + police photo.
    import frontpage_pipeline as fp
    crash = {"title": "Two men injured in Heywood crash on Moss Hall Road", "category": "traffic",
             "content_html": "<p>Two men were injured in a crash on Moss Hall Road.</p>",
             "image_url": "assets/img/cards/x-town-photo.jpg"}
    record = fp.apply_category_rules(dict(crash))
    assert record["category"] == "traffic"
    assert record["image_url"] == ir.INCIDENT_CARD
    assert not ir.wants_incident_card({"title": "Man collapsed at bus station", "category": "health"})
    assert not ir.wants_incident_card({"title": "Man arrested following two-vehicle collision near Norden",
                                       "category": "crime"})
    assert ir.wants_incident_card({"title": "Driver crashes into wall", "category": "crime"})
    assert not ir.wants_incident_card({"title": "Traffic incident at Caliber Collision in Middleton",
                                       "category": "traffic"})
    # A stale police flag on an archived traffic record does not block the card.
    assert ir.wants_incident_card({"title": "Appeal after collision in Heywood", "category": "traffic",
                                   "police_matter": True})


def test_crash_page_keeps_its_section(tmp_path):
    import apply_incident_rule as backfill
    (tmp_path / "articles").mkdir()
    page = ('"articleSection": "traffic"<meta property="article:section" content="Traffic">'
            '<nav class="article-breadcrumb" aria-label="Breadcrumb"><a href="../">Home</a>'
            '<span aria-hidden="true">/</span><a href="/news/traffic.html">Traffic</a></nav>'
            '<h1>Crash closes Heywood Old Road</h1><figure class="article-hero-image"><img src="/x.jpg" alt="">'
            '</figure><div class="article-copy"><p>x</p></div>')
    (tmp_path / "articles" / "b.html").write_text(page, encoding="utf-8")
    assert backfill.main(tmp_path)["pages"] == 1
    fixed = (tmp_path / "articles" / "b.html").read_text(encoding="utf-8")
    assert "incident-card.jpg" in fixed and ">Traffic</a>" in fixed and 'content="Traffic"' in fixed


def test_preparing_for_emergencies_is_not_an_incident():
    # Editor, 6 Dec 2026: "This isn't an incident" - the Be Ready winter
    # campaign story got the red card and posted to Facebook as an incident.
    for title in (
        "Rochdale residents urged to prepare for emergencies ahead of winter",
        "Rochdale residents prepare for winter emergencies with Be Ready campaign",
        "Is your home ready for an emergency? Council launches Be Ready",
        "What to keep in case of an emergency this winter",
        "Heywood pub receives emergency bleed control kit from local scaffolders",
        "Families told to plan for power cut emergencies",
    ):
        assert not ir.is_incident_title(title), title
        assert not ir.wants_incident_card({"title": title, "category": "community"}), title
    # Real incidents keep the card.
    for title in (
        "Emergency services respond to crash in Middleton town centre",
        "Woman dies at Tesco in Rochdale after emergency services called",
        "Emergency services called as residents evacuated from Heywood fire",
    ):
        assert ir.is_incident_title(title), title


def test_stale_incident_card_is_replaced_once_rule_stops_matching():
    # A record already carrying the card (from before the rule was narrowed)
    # must not keep it - including a manual article, which would otherwise be
    # relabelled editorial-photo and protected for ever.
    import ensure_article_images as e
    for manual in (False, True):
        record = {"title": "Rochdale residents urged to prepare for emergencies ahead of winter",
                  "slug": "rochdale-residents-urged-to-prepare-for-emergencies-ahead-of-winter",
                  "category": "community", "status": "published",
                  "content_html": "<p>The Be Ready campaign asks households to keep supplies.</p>",
                  "manual_article": manual, "editorial_lock": manual}
        record.update(image_url=ir.INCIDENT_CARD, img=ir.INCIDENT_CARD, image_status=ir.INCIDENT_STATUS)
        assert not e.existing_meaningful_image(record, ROOT)
        result = e.enforce_article(record, ROOT)
        assert result != "incident-card", (manual, result)
        assert record["image_url"] != ir.INCIDENT_CARD, (manual, record["image_url"])


# --- Editor, 7 Dec 2026: a tribute for a July 2024 crash is not an incident.
# "Tributes paid to Will Place, 23, killed in Heywood pub crash" got the red
# Incident card, an immediate Facebook post as a traffic incident and the
# Traffic section. Fresh crashes must still get all three (aftermath.py).
import unittest  # noqa: E402

import affects_today  # noqa: E402
import aftermath  # noqa: E402
from frontpage_pipeline import headline_category_rule  # noqa: E402
incident_rule = ir

WILL_PLACE = {
    "title": "Tributes paid to Will Place, 23, killed in Heywood pub crash",
    "category": "traffic",
    "published_at": "2026-12-07T13:01:35Z",
    "content_html": "<p>Will Place, 23, tragically died in a car crash at the White Lion pub in "
                    "Heywood on 1 July 2024.</p><p>His mother has organised tributes.</p>",
}


class AftermathNotIncident(unittest.TestCase):
    def test_will_place_tribute_gets_no_card(self):
        self.assertFalse(incident_rule.wants_incident_card(dict(WILL_PLACE)))

    def test_will_place_tribute_is_not_posted_as_today(self):
        self.assertEqual(affects_today.today_kind(dict(WILL_PLACE)), "")

    def test_will_place_tribute_is_community(self):
        self.assertEqual(headline_category_rule(WILL_PLACE["title"]), "community")

    def test_old_crash_without_tribute_words_gets_no_card(self):
        story = dict(WILL_PLACE, title="Mum donates son's clothes to refugee charity after Heywood pub crash")
        self.assertTrue(aftermath.event_is_past(story))
        self.assertFalse(incident_rule.wants_incident_card(story))

    def test_inquest_into_crash_gets_no_card(self):
        self.assertFalse(incident_rule.wants_incident_card(
            {"title": "Inquest reveals details of fatal crash into Heywood pub after police chase", "category": "news"}))

    def test_fresh_crash_still_gets_card_and_today(self):
        story = {"title": "Two men injured in Heywood crash on Moss Hall Road", "category": "traffic",
                 "published_at": "2026-12-07T09:00:00Z",
                 "content_html": "<p>Two men were injured in a crash on 7 December 2026.</p>"}
        self.assertTrue(incident_rule.wants_incident_card(story))
        self.assertEqual(affects_today.today_kind(story), "traffic-incident")

    def test_fresh_emergency_still_gets_card(self):
        story = {"title": "Woman dies at Tesco in Rochdale after emergency services called",
                 "published_at": "2026-11-08T12:00:00Z", "content_html": "<p>On 8 November 2026 ...</p>"}
        self.assertTrue(incident_rule.wants_incident_card(story))

    def test_editor_can_still_ask_for_card(self):
        self.assertFalse(incident_rule.wants_incident_card(dict(WILL_PLACE, incident_card=True)))

    def test_crime_tribute_stays_crime(self):
        self.assertEqual(headline_category_rule("Tributes paid to man stabbed in Rochdale"), "crime")

    def test_bare_year_is_not_old(self):
        story = {"published_at": "2026-12-07T09:00:00Z",
                 "content_html": "<p>The crash, the third on the road since 2024, happened this morning.</p>"}
        self.assertFalse(aftermath.event_is_past(story))


def test_strict_allowlist():
    for title in (
        "Car crashes into garden wall", "M62 closed near Milnrow",
        "Woman dies at Tesco", "Police cordon in town centre",
        "Residents evacuated after fire", "Bomb threat at town hall",
        "School placed in lockdown", "Nursery locked down",
    ):
        assert ir.wants_incident_card({"title": title}), title
    for title in (
        "Rochdale Christmas health guide: emergency dentists, pharmacies open, flu jabs and where to get NHS help",
        "Emergency services called to town centre",
        "Emergency NHS winter opening hours",
        "Wildfire emergency alert: an overreaction, or a sign of things to come?",
        "Rochdale man rushed to hospital", "Man collapsed at bus station",
        "Council declares critical incident",
        "Power cut in Rochdale", "Missing person appeal",
        "School closes for Christmas", "Council emergency budget",
        "Road closure guide: planned roadworks this weekend",
        "Tributes paid to man killed in crash",
    ):
        assert not ir.wants_incident_card({"title": title, "incident_card": True}), title

def test_confirmation_in_lead():
    article = {"title": "Emergency services called to town centre",
               "excerpt": "Police confirmed residents were evacuated."}
    assert ir.wants_incident_card(article)
    assert not ir.wants_incident_card(dict(article, excerpt="Paramedics treated a patient."))
    assert not ir.wants_incident_card(dict(article, incident_card=False))

def test_stale_health_guide_backfill(tmp_path):
    import apply_incident_rule as backfill
    (tmp_path / "articles").mkdir()
    article = {"slug": "health-guide", "title": "Rochdale Christmas health guide: emergency dentists and NHS help",
               "category": "health", "image_url": ir.INCIDENT_CARD, "img": ir.INCIDENT_CARD,
               "image_status": ir.INCIDENT_STATUS}
    path = tmp_path / "articles" / "archive.json"
    path.write_text(json.dumps([article]))
    assert backfill.fix_store(path, root=tmp_path) == 1
    fixed = json.loads(path.read_text())[0]
    assert fixed["image_url"] == "assets/img/cards/health-card.jpg"
    assert fixed["category"] == "health"
    assert backfill.fix_store(path, root=tmp_path) == 0


def test_planned_and_political_road_closures_and_old_deaths_get_no_card():
    """Editor, 15 Dec 2026: measured against the archive, these got the card."""
    for title in (
        "Road Closure on Baillie Street East Scheduled for 1 October 2026",
        "Temporary road closure on West Crescent in Middleton on 5 January 2027",
        "Meeting Requested to Discuss Hopwood Triangle Road Closure",
        "Heywood councillors vote to end Hopwood Triangle road closure trial",
        "Edenfield Road reopens early after resurfacing work completed ahead of schedule",
        "Sudden junction lanes reopen on Friday, but permanent traffic lights not live until February",
        "Investigation into Neglect of Baby Who Nearly Died in Hospital",
        "Rochdale veteran seeks answers on son’s death after 60 years",
    ):
        assert not ir.wants_incident_card({"title": title}), title
    for title in (
        "Rochdale Road East Reopens After Crash Outside Heywood Cemetery",
        "M62 closed near Milnrow after lorry hits central reservation",
        "Bridge Street in Heywood closed over building safety concerns",
        "St Cuthbert’s RC High School closes following bomb threat",
    ):
        assert ir.wants_incident_card({"title": title}), title
