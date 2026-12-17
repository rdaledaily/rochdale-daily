"""Checks for the article renderer and its category recommendations."""

from unittest.mock import patch

import category_latest
import generate_newspaper_pages as newsroom
import generate_pages as gp


def test_crime_guard_survives_a_news_category_and_preserves_ordinary_discussion():
    for story in [
        {"title": "Man injured after assault in Rochdale", "police_matter": False},
        {"title": "Witnesses sought", "police_matter": True},
        {"title": "Latest report", "comments_closed": True},
    ]:
        assert 'id="comments-root"' not in gp.comments_markup(story, "story", "news")
    assert 'id="comments-root"' not in gp.comments_markup({}, "story", "courts")
    for title in ["Charity assault course", "Murder mystery night", "Cardiac arrest awareness"]:
        assert 'id="comments-root"' in gp.comments_markup({"title": title}, "story", "community")


def test_archive_refresh_changes_only_a_legacy_signup_script():
    other = '<script>someOtherFunction()</script>'
    old = '<script>var modal = "rd-newsletter-modal", counter = "rd_visit_count";</script>'
    updated = gp.refresh_archived_newsletter(other + old)
    assert updated.startswith(other)
    assert "window.rdPersonalisationConsent() === true" in updated
    assert 'window.addEventListener("rd:consent", considerPrompt)' in updated
    assert gp.refresh_archived_newsletter(updated) == updated
    assert gp.refresh_archived_newsletter(other) == other


def test_original_image_dimensions_and_visible_file_photo_note():
    article = {"image_alt": "File photo: Heywood. Not a photograph of this event.",
               "image_status": "town-file-photo"}
    with patch("og_images.image_size", return_value=(640, 480)):
        hero = gp.hero_image_markup(article, "/assets/img/cards/heywood.jpg")
    assert 'width="640" height="480"' in hero and 'fetchpriority="high"' in hero
    assert "Not a photograph" in hero.split("<figcaption")[1]
    with patch("og_images.image_size", return_value=None):
        assert "width=" not in gp.hero_image_markup(article, "https://example.org/image.jpg")


def test_no_hidden_sponsored_or_crime_recommendations_on_ordinary_stories():
    story = {"slug": "cafe", "title": "Local cafe", "category": "community",
             "first_published_at": "2026-12-16T18:00:00Z", "area": "heywood"}
    match = dict(story, slug="pantry", title="Community pantry receives funding")
    blocked = [dict(story, slug=flag, **{flag: True}) for flag in
               ("requires_approval", "draft", "hidden", "noindex", "sponsored", "briefing_slot",
                "frontpage_source_quality_reason")]
    crime = dict(story, slug="case", title="Man convicted after trial")
    for renderer in (newsroom._newsroom_read_next_markup, newsroom._newsroom_related_stories_markup):
        markup = renderer(story, [story, match, *blocked, crime, match])
        assert markup.count('href="pantry.html"') == 1
        assert all(f'href="{item["slug"]}.html"' not in markup for item in [*blocked, crime, story])
    feed = category_latest.build([match, *blocked])
    assert [entry["slug"] for entry in feed["community"]] == ["pantry"]


def test_dale_links_use_real_hub_sections_and_stay_with_the_first_team():
    from datetime import datetime, timezone

    import generate_afc_hub as hub
    import inline_related

    story = {"category": "sport", "slug": "appointment", "title": "Rochdale appoints Ian Henderson as interim manager",
             "published_at": "2026-12-09T20:51:22Z"}
    team = dict(story, slug="update", title="Rochdale AFC team news")
    others = [
        dict(story, slug="rugby", title="Rochdale Hornets play at Crown Oil Arena"),
        dict(story, slug="youth", title="Rochdale AFC youth team wins"),
        dict(story, slug="darts", title="Darts trophy awarded"),
        dict(team, slug="closed", police_matter=True),
        dict(team, slug="crime", category="crime"),
        dict(team, slug="private", requires_approval=True),
        dict(team, slug="weak", frontpage_source_quality_reason="insufficient verification"),
    ]
    future = dict(team, slug="future", published_at="2999-12-01T12:00:00Z")
    articles = [story, team, future] + others
    assert hub.is_dale_story(story) and all(not hub.is_dale_story(row) for row in others)
    assert newsroom._read_next_pool(story, articles) == [team]
    body = "<p>First.</p><p>Second.</p><p>Third.</p>"
    linked = inline_related.insert(body, story, articles)
    assert linked.startswith("<p>First.</p><p>Second.</p>") and linked.endswith("<p>Third.</p>")
    assert inline_related.insert(linked, story, articles) == linked
    page = hub.render(articles, [], datetime(2026, 12, 10, tzinfo=timezone.utc))
    for anchor in ("afc-news", "afc-fixtures"):
        assert f'href="/rochdale-afc#{anchor}"' in linked and f'id="{anchor}"' in page
    assert "We have no confirmed fixture listed yet" in page
    assert "Match under way" not in page
    assert "/articles/update" in page and "/articles/rugby" not in page and "/articles/future" not in page


def test_new_holds_apply_before_frontpage_file_is_written():
    import json
    from pathlib import Path
    from tempfile import TemporaryDirectory

    lead = {"slug": "lead", "title": "Heywood police update", "category": "crime",
            "first_published_at": "2026-12-12T11:00:00Z", "area": "heywood"}
    weak = dict(lead, slug="unchecked", source_name="Id", source_url="https://example.co.id/item",
                core_fact_check={"status": "unchecked"})
    assert [a["slug"] for a in category_latest.build([lead, weak])["crime"]] == ["lead"]
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "articles.json"
        path.write_text(json.dumps([lead, weak]), encoding="utf-8")
        with patch.object(gp, "ARTICLES_JSON", path), patch.object(gp, "sanitise_article", lambda a: a):
            with patch.object(gp, "source_is_denied", return_value=False), patch.object(gp, "is_blocked_article", return_value=False):
                rendered = gp.load_articles(blocklist={})
        assert len(rendered) == 2
        assert rendered[1]["frontpage_source_quality_reason"]
        assert not newsroom._recirc_pool(rendered[0], rendered)
        assert json.loads(path.read_text(encoding="utf-8")) == [lead, weak]


def test_edition_indexes_once_and_keeps_recommendations_identical():
    def item(slug, title, **fields):
        return dict({"slug": slug, "title": title, "area": "heywood", "category": "community",
                     "first_published_at": "2026-12-12T11:00:00Z"}, **fields)

    rows = [item("lead", "Heywood library wins funding"), item("related", "Library grant secured"),
            item("crime", "Police appeal after assault", police_matter=True, category="crime"),
            item("sensitive", "New update", sensitive_story=True),
            item("hidden", "Library plans", hidden=True), item("related", "Duplicate")]
    def render(collection):
        return [(newsroom._newsroom_read_next_markup(row, collection),
                 newsroom._newsroom_related_stories_markup(row, collection)) for row in rows[:4]]

    with patch.object(newsroom.fp, "ward_for_item", return_value="Heywood") as ward:
        expected = render(rows)
        ward.reset_mock()
        edition = newsroom._Edition(rows)
        assert render(edition) == expected
        assert ward.call_count == 4
        assert 'href="crime.html"' not in expected[0][1]
        assert 'href="related.html"' in expected[0][1]
        assert 'href="sensitive.html"' in expected[2][1]
        ward.return_value = "Milnrow"
        assert newsroom._Edition(rows).features(rows[0])[1] == "milnrow"
