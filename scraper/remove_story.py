"""Editorial takedown: permanently remove stories from Rochdale Daily.

Run by the "Remove story" workflow (workflow_dispatch). Steps, in order:

  1. Add the given slugs / title patterns / source URLs to
     story_blocklist.json FIRST, so any run already in flight cannot
     resurrect the story through the push-race merge.
  2. Scrub every matching record from articles.json.
  3. Delete the matching article pages from articles/.
  4. Rebuild the article pages, frontpage.json and sitemap.xml via
     generate_pages so the published site no longer references the story.

Usage:
  python scraper/remove_story.py \
      --slugs "slug-one,slug-two" \
      --title-patterns "henry nowak" \
      --source-urls "https://example.com/story"

At least one selector is required. Matching is identical to the pipeline's
blocklist semantics: slugs exact, title patterns lowercase substring,
source URLs canonicalised exact (checked against every merged source URL).
"""
from __future__ import annotations

import argparse
import shutil
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from retired_urls import hub_for_page, record_redirect, retire_page  # noqa: E402
from story_blocklist import (  # noqa: E402
    canonical_url,
    is_blocked_article,
    load_blocklist,
    save_blocklist,
)

ARTICLES_JSON = Path("articles.json")
ARTICLE_PAGES_DIR = Path("articles")
REDIRECTS = Path("_redirects")


def rebuild_listings() -> None:
    """Rebuild every listing page that can still show a removed story."""
    steps = (
        ("generate_archive", "main", "archive index, archive and search pages"),
        ("generate_ward_pages", "main", "ward and place pages"),
        # rss.xml lists the latest stories for feed readers and aggregators.
        # It was never rebuilt here, so on 6 Nov 2026 a local dry run of a
        # takedown left the removed story in the feed and the sweep failed.
        ("generate_rss", "main", "RSS feed"),
    )
    for module_name, func, description in steps:
        try:
            getattr(__import__(module_name), func)()
            print(f"Rebuilt the {description}.")
        except Exception as exc:  # noqa: BLE001 - never block a takedown
            print(
                f"WARNING: could not rebuild the {description}: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
    # Month archive and topic hubs: built from archive-index.json plus the
    # pages on disk, so they drop the story once the page is gone.
    try:
        from archive_pages import build as build_archive_pages
        from internal_links import build as build_internal_links

        root = Path(".")
        pages, stale = build_archive_pages(root)
        link_pages, link_stale = build_internal_links(root)
        pages.update(link_pages)
        stale += link_stale
        try:
            from normalise_public_theme import normalise_text
        except Exception:  # noqa: BLE001 - theme pass is cosmetic
            normalise_text = None
        for path, html in pages.items():
            # internal_links.build also returns every article page with topic
            # links woven into the body. Those never point at the removed
            # story, and rewriting ~230 article pages is not a takedown's job,
            # so only the hub and month pages under news/ are written here.
            if path.parts[:1] != ("news",):
                continue
            if normalise_text is not None:
                html = normalise_text(path, html)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(html, encoding="utf-8")
        for path in stale:
            path.unlink(missing_ok=True)
        print("Rebuilt the month archive and topic hubs.")
    except Exception as exc:  # noqa: BLE001 - never block a takedown
        print(
            f"WARNING: could not rebuild the month archive and topic hubs: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )


def split_arg(value: str) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slugs", default="", help="Comma-separated page slugs")
    parser.add_argument(
        "--title-patterns", default="",
        help="Comma-separated lowercase title substrings",
    )
    parser.add_argument("--source-urls", default="", help="Comma-separated source URLs")
    parser.add_argument(
        "--skip-regenerate", action="store_true",
        help="Skip rebuilding pages/frontpage (for tests only)",
    )
    args = parser.parse_args()

    slugs = [slug.lower() for slug in split_arg(args.slugs)]
    patterns = [pattern.lower() for pattern in split_arg(args.title_patterns)]
    urls = [canonical_url(url) for url in split_arg(args.source_urls)]

    if not (slugs or patterns or urls):
        print("ERROR: provide at least one of --slugs / --title-patterns / --source-urls")
        return 2

    # 1. Blocklist first: from this moment no merge or re-scrape can
    #    reintroduce the story, even if steps below race another run.
    blocklist = load_blocklist()
    blocklist["slugs"] = list(blocklist["slugs"]) + slugs
    blocklist["title_patterns"] = list(blocklist["title_patterns"]) + patterns
    blocklist["source_urls"] = list(blocklist["source_urls"]) + urls
    save_blocklist(blocklist)
    blocklist = load_blocklist()
    print(
        f"Blocklist updated: {len(blocklist['slugs'])} slugs, "
        f"{len(blocklist['title_patterns'])} title patterns, "
        f"{len(blocklist['source_urls'])} source URLs."
    )

    # 2. Scrub the feed.
    try:
        feed = json.loads(ARTICLES_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: could not read articles.json ({exc})")
        return 1
    if not isinstance(feed, list):
        print("ERROR: articles.json is not a JSON list")
        return 1

    removed_records = [
        article for article in feed
        if isinstance(article, dict) and is_blocked_article(article, blocklist)
    ]
    kept = [article for article in feed if article not in removed_records]
    ARTICLES_JSON.write_text(
        json.dumps(kept, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    for article in removed_records:
        print(f"Removed from feed: {article.get('slug')} — {article.get('title')}")
    print(f"articles.json: {len(feed)} -> {len(kept)} records.")

    # 3. Ensure every removed record's slug is blocklisted too, so
    #    cleanup_stale_article_pages keeps the page dead on future runs,
    #    then delete the pages now.
    removed_slugs = {
        str(article.get("slug") or "").lower()
        for article in removed_records
        if article.get("slug")
    }
    extra_slugs = removed_slugs - set(blocklist["slugs"])
    if extra_slugs:
        blocklist["slugs"] = list(blocklist["slugs"]) + sorted(extra_slugs)
        save_blocklist(blocklist)
        blocklist = load_blocklist()

    deleted_pages = 0
    for slug in set(blocklist["slugs"]):
        page = ARTICLE_PAGES_DIR / f"{slug}.html"
        if page.exists():
            # Leave a 301 to the story's section hub, never a 404.
            destination = retire_page(page, REDIRECTS)
            deleted_pages += 1
            print(f"Deleted page: {page} (now redirects to {destination})")
        # Some pages are written as articles/<slug>/index.html. On 5 Nov 2026
        # a rewritten page landed at that path under an already-removed slug
        # and survived, because only <slug>.html was ever checked.
        folder_page = ARTICLE_PAGES_DIR / slug / "index.html"
        if folder_page.exists():
            page_html = folder_page.read_text(encoding="utf-8", errors="ignore")
            destination = hub_for_page(page_html)
            record_redirect(REDIRECTS, slug, destination)
            shutil.rmtree(folder_page.parent)
            deleted_pages += 1
            print(f"Deleted page: {folder_page} (now redirects to {destination})")
    print(f"Article pages deleted: {deleted_pages}.")

    # 4. Rebuild pages, frontpage.json and sitemap.xml from the scrubbed feed.
    if not args.skip_regenerate:
        from generate_pages import main as regenerate
        regenerate()
        print("Regenerated article pages, frontpage.json and sitemap.xml.")

        # generate_pages rebuilds the article pages, the frontpage feed and the
        # sitemap. It does not touch index.html — and three modules write article
        # headlines, summaries and links straight into the homepage as static
        # HTML. Without this, a story removed on legal advice stayed visible in
        # the homepage's static blocks (to crawlers, link previews and readers
        # with JavaScript off) until an unrelated scrape run happened to rebuild
        # them, which can be hours. An emergency takedown that leaves the story
        # on the front page is not a takedown.
        for module_name, description in (
            ("update_homepage_static_latest", "static Latest block"),
            ("update_homepage_weekly_news", "weekly news block"),
            ("sync_homepage_top_story", "crawler-facing lead story"),
            ("homepage_discovery_metadata", "homepage ItemList structured data"),
        ):
            try:
                module = __import__(module_name)
                module.main()
                print(f"Refreshed the homepage {description}.")
            except Exception as exc:  # noqa: BLE001 - never block a takedown
                print(
                    f"WARNING: could not refresh the homepage {description}: "
                    f"{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )

        # 5. Listing pages built by other lanes. On 5 Nov 2026 a takedown left
        #    the story's headline and excerpt on the archive, search, ward,
        #    section-hub, topic-hub and month-archive pages, because none of
        #    them is rebuilt by generate_pages. archive-index.json is read by
        #    the topic hubs and month archive, so it is refreshed first.
        rebuild_listings()

    # 6. Final sweep: cut any remaining card, list item, sitemap entry or
    #    JSON-LD item that still links to a removed slug, wherever it lives
    #    (e.g. a "More from <area>" list inside another article).
    from takedown_sweep import sweep
    for rel, count in sweep(Path("."), sorted(set(blocklist["slugs"]))).items():
        print(f"Swept {count} listing(s) from {rel}")

    # 7. The same last pass every other publishing lane runs. generate_pages
    #    writes .html canonicals and sitemap entries; normalise_public_theme
    #    turns them into the addresses that answer 200 and drops sitemap
    #    entries that redirect. Without it, the takedown commit on 29 Nov 2026
    #    (19:45) deployed 67 .html sitemap entries and .html canonicals on the
    #    guides, my-rochdale, news-alerts and media-pack pages for 33 minutes,
    #    which Ahrefs reported as "Canonical points to redirect".
    if not args.skip_regenerate:
        try:
            from normalise_public_theme import normalise
            count, _ = normalise(Path("."))
            print(f"Final URL and theme pass: {count} file(s) normalised.")
        except Exception as exc:  # noqa: BLE001 - never block a takedown
            print(
                f"::warning title=Takedown final pass::normalise_public_theme "
                f"failed ({type(exc).__name__}: {exc}); the next publishing "
                f"lane will clean the addresses.",
                file=sys.stderr,
            )

    if not removed_records and not deleted_pages:
        print(
            "NOTE: no live records or pages matched. The blocklist entries were "
            "still saved, so the story cannot be (re)published in future."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
