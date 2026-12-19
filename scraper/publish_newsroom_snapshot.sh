#!/usr/bin/env bash
set -euo pipefail

branch="${GITHUB_REF_NAME:-main}"
message="${COMMIT_MESSAGE:-Update Rochdale Daily newsroom}"

mark_published() {
  if [ -n "${GITHUB_OUTPUT:-}" ]; then
    echo "published=true" >> "${GITHUB_OUTPUT}"
  fi
}

git_push() {
  timeout --signal=TERM 90s git push origin "HEAD:${branch}"
}

git_fetch() {
  timeout --signal=TERM 60s git fetch origin "${branch}"
}

stage_newsroom() {
  # Only paths that exist. One missing path (roadworks.json before the council
  # listing is first saved) made this single `git add` stage nothing at all:
  # from 24 Oct 2026 13:08 articles.json, the sitemaps, RSS and every new
  # story page stopped being committed while edited pages still went out.
  local paths=(articles.json manual_articles.json manual_articles.d slow_domains.json scraper_status.json scraper_health.json event_dates.json
    newsroom_candidates.json rewrite_ledger.json _redirects google_news_resolution_report.json google_news_resolutions.json live_source_state.json
    image_coverage_report.json image_repair_report.json commons_image_repair_report.json cards_image_policy_report.json assets/img/cards assets/img/og author
    articles sitemap.xml news-sitemap.xml image-sitemap.xml wards/ ward_areas.json ward_postcode_evidence.json ward_street_evidence.json council_votes.json councillor_photos.json weather.json
    archive.html search.html archive-index.json rss.xml index.html checks.json
    news/ corrections-log.html heywood.html milnrow.html middleton.html littleborough.html rochdale-afc.html whats-on.html roadworks.html roadworks.json morning-briefing.html
    weather/ weather_towns.json guides/ groups/ notices/)
  # Images with no recorded source never go back in (image_provenance.py).
  python scraper/image_provenance.py --purge
  local present=()
  for path in "${paths[@]}"; do [ -e "${path}" ] && present+=("${path}"); done
  git add -- "${present[@]}"
  # State files that exist only once their collector has run. They are added on
  # their own: one missing path makes a single `git add` stage nothing at all.
  # Without them every fresh checkout forgets which official records it has
  # already offered (register_state.json was never committed until now).
  for state_file in reports/primary_data_state.json reports/food_hygiene_state.json reports/register_state.json reports/men_newsletter_coverage.json reports/core_fact_holds.json; do
    if [ -f "${state_file}" ]; then
      git add -- "${state_file}" 2>/dev/null || true
    fi
  done
  # The theme normaliser can touch legacy pages outside the generated routes.
  # Only when .html files are tracked: an unmatched pathspec is a fatal error
  # under set -e (the push-recovery test's minimal repo has none).
  if [ -n "$(git ls-files -- '*.html' | head -n 1)" ]; then
    git add -u -- '*.html'
  fi
}

finalise_cards_policy() {
  # The calling workflows already generated and validated the whole site.
  # Rebuilding it here spent half the push-recovery budget before the push.
  python -m json.tool articles.json > /dev/null
  python scraper/content_hygiene.py --fix
  # Apply the policy before checking it. The check tolerates image paths
  # already on main (--baseline-ref HEAD), so an off-policy path that reached
  # main any other way - a takedown rebuild did on 3 Nov 2026 - was never
  # repaired and kept main's CI red. Idempotent: valid records are untouched.
  python scraper/enforce_cards_only_images.py --articles articles.json
  python scraper/enforce_cards_only_images.py --articles articles.json --check --baseline-ref HEAD
  python scraper/verify_manual_publication.py
  python scraper/content_hygiene.py
  python scraper/normalise_public_theme.py
  python scraper/normalise_public_theme.py --check
  python scraper/audit_published_news.py
}

# Stack-first race recovery. Most commits that beat this run to main touch
# nothing the news build reads or writes: intake records, reports, code (2 Nov
# 2026: 23 of 74 commits). For those, rebuilding the whole site (~12 minutes,
# during which main usually moves again) is pointless: put this run's commit
# on top and push in seconds. Anything else on main -> the full rebuild below.
#
# manual_articles.d/ (9 Nov 2026): a new or edited manual article is published
# by its OWN run - any push under manual_articles.d/ starts publish.yml, which
# builds from main - and every scrape lane injects all manual articles each
# run. Stacking on top of it loses nothing. Rebuilding for it did: a comment
# piece landing at 12:49 forced a 13-minute rebuild, during which that
# article's own publish landed (13:06), so the rebuild lost again and the
# whole scrape - with the new Geograph photos - was thrown away at 13:26.
# A file this run also changed is still unsafe ("both changed" below).
STACK_SAFE_PREFIXES="reports/ inbox/ docs/ .github/ scraper/ workers/ functions/ tests/ manual_articles.d/"

stack_is_safe() {
  # $1 = the commit this run built on. Safe only when every file main gained
  # since then is under a prefix the build never reads, and none of them is a
  # file this run's own commit changed.
  local base="$1" path prefix ok
  local ours theirs
  ours="$(git diff --name-only "${base}" HEAD)"
  theirs="$(git diff --name-only "${base}" "origin/${branch}")"
  [ -n "${theirs}" ] || return 1
  while IFS= read -r path; do
    [ -n "${path}" ] || continue
    if printf '%s\n' "${ours}" | grep -qxF -- "${path}"; then
      echo "  stacking unsafe: both changed ${path}"
      return 1
    fi
    ok=1
    for prefix in ${STACK_SAFE_PREFIXES}; do
      case "${path}" in "${prefix}"*) ok=0; break ;; esac
    done
    if [ "${ok}" -ne 0 ]; then
      echo "  stacking unsafe: main changed build file ${path}"
      return 1
    fi
  done <<< "${theirs}"
  return 0
}

try_stack_on_main() {
  local attempt base
  for attempt in 1 2 3 4 5; do
    git_fetch || return 1
    base="$(git merge-base HEAD "origin/${branch}")"
    stack_is_safe "${base}" || return 1
    echo "main moved with files the build does not use; stacking this commit on top (attempt ${attempt}/5)."
    # The build leaves edits in tracked files it never stages; git refuses to
    # rebase over them ("cannot rebase: You have unstaged changes", first live
    # run 2 Nov 2026). They are not part of the published commit: set aside.
    git stash push -q 2>/dev/null || true
    if ! git rebase -q "origin/${branch}"; then
      git rebase --abort 2>/dev/null || true
      return 1
    fi
    if git_push; then
      return 0
    fi
  done
  return 1
}

# Race recovery must be local and bounded. The expensive network image-repair
# passes already ran before the first commit; repeating them after every push
# race is what allowed one writer to occupy the queue for tens of minutes.
# Restore the first build's card assets, merge with latest main, inject any
# manual stories added while this run was working, and regenerate derived pages.
rebuild_from_merged_feed() {
  python -m json.tool articles.json > /dev/null
  python scraper/frontpage_manual_publish.py
  # Review only drafts with no verdict yet: this run reviewed the rest minutes
  # ago, and re-asking the model about all of them (~10 min) let main move
  # again before every retry could push (fast lane frozen 2 Nov 14:45-17:05).
  RD_EVIDENCE_RECOVERY=1 PYTHONPATH=scraper python scraper/prepare_publication_evidence.py
  python scraper/article_gate.py articles.json
  python scraper/content_hygiene.py --fix
  # frontpage_manual_publish.py has just re-injected manual records with their
  # raw manual_articles.json image links (remote URLs, /assets/article-images/).
  # Until 14 Oct 2026 this step repaired them into assets/img/cards/; when it
  # became check-only, every push-race recovery failed here (0 of 31 runs
  # succeeded that afternoon, 73 of 73 failed on 17 Oct) and the paper froze.
  # Repair first, as before, then run the same strict check.
  python scraper/enforce_cards_only_images.py --articles articles.json
  python scraper/enforce_cards_only_images.py --articles articles.json --check --baseline-ref HEAD
  python scraper/compact_live_updates.py --articles articles.json
  python scraper/repair_merged_bodies.py
  python scraper/councillor_photos.py
  python scraper/patch_democracy_portraits.py
  python scraper/generate_ward_pages.py
  python scraper/generate_weather_pages.py
  PYTHONPATH=scraper python scraper/generate_guides.py
  PYTHONPATH=scraper python scraper/generate_groups.py
  PYTHONPATH=scraper python scraper/generate_notices.py
  PYTHONPATH=scraper python -c "import frontpage_manual_publish as mp; mp.render_main()"
  python scraper/enforce_frontpage_freshness.py
  python scraper/frontpage_source_quality.py
  PYTHONPATH=scraper python scraper/test_frontpage_source_quality.py
  python scraper/enforce_live_homepage_window.py
  python scraper/ensure_manual_frontpage.py
  python scraper/generate_news_sitemap.py
  python scraper/generate_archive.py
  cp archive.html search.html
  python scraper/update_homepage_static_latest.py
  python scraper/update_homepage_weekly_news.py
  python scraper/sync_homepage_top_story.py
  python scraper/homepage_discovery_metadata.py
  python scraper/generate_rss.py
  python scraper/generate_image_sitemap.py
  python scraper/content_hygiene.py --fix
  python scraper/content_hygiene.py
  python scraper/enforce_cards_only_images.py --articles articles.json --check --baseline-ref HEAD
  python scraper/normalise_public_theme.py
  python scraper/normalise_public_theme.py --check
  python scraper/verify_manual_publication.py
  python scraper/audit_published_news.py
  python scraper/check_scraper_health.py
}

git config user.name "github-actions[bot]"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"

finalise_cards_policy
stage_newsroom
if git diff --cached --quiet; then
  echo "Pipeline completed with no file changes."
  exit 0
fi

git commit -m "${message}"
local_snapshot_commit="$(git rev-parse HEAD)"
if git_push; then
  mark_published
  exit 0
fi
if try_stack_on_main; then
  mark_published
  exit 0
fi
# A failed stack attempt may have rebased; rebuild from the original snapshot.
git reset -q --hard "${local_snapshot_commit}"

recovery_dir="$(mktemp -d)"
trap 'rm -rf "${recovery_dir}"' EXIT

git show "${local_snapshot_commit}:articles.json" > "${recovery_dir}/local_articles.json"
for optional in weather.json weather_towns.json event_dates.json scraper_status.json newsroom_candidates.json rewrite_ledger.json live_source_state.json google_news_resolutions.json; do
  if git cat-file -e "${local_snapshot_commit}:${optional}" 2>/dev/null; then
    git show "${local_snapshot_commit}:${optional}" > "${recovery_dir}/${optional}"
  fi
done

# Recovery budget. Two rebuilds always. A lane can allow more by setting
# PUSH_RECOVERY_BUDGET_SECONDS: further rebuilds start while that much time has
# not yet passed since recovery began. Manual publishing comes in bursts, and
# on 30 Nov 2026 two fast-lane runs went red after losing two ~7-minute rebuilds
# to canonical publishes; a third would have won both. A run that still cannot
# publish when the budget is spent fails loudly as before.
recovery_budget="${PUSH_RECOVERY_BUDGET_SECONDS:-0}"
recovery_started="$(date +%s)"
attempt=0
while :; do
  attempt=$((attempt + 1))
  elapsed=$(( $(date +%s) - recovery_started ))
  if [ "${attempt}" -gt 2 ] && [ "${elapsed}" -ge "${recovery_budget}" ]; then
    break
  fi
  echo "main moved during newsroom run; rebuilding on latest main (recovery ${attempt}, ${elapsed}s elapsed, budget ${recovery_budget}s)."
  if ! git_fetch; then
    echo "Timed out or failed fetching latest main during recovery ${attempt}." >&2
    sleep 10
    continue
  fi
  git reset --hard "origin/${branch}"
  git clean -fd

  # Bring forward cards produced by the first completed build. Latest main keeps
  # its own cards too; checkout overlays only paths that existed in this run.
  git checkout "${local_snapshot_commit}" -- assets/img/cards 2>/dev/null || true

  cp articles.json "${recovery_dir}/remote_articles.json"
  python scraper/merge_feeds.py "${recovery_dir}/remote_articles.json" "${recovery_dir}/local_articles.json" articles.json
  for optional in weather.json weather_towns.json event_dates.json scraper_status.json newsroom_candidates.json rewrite_ledger.json live_source_state.json google_news_resolutions.json; do
    if [ -f "${recovery_dir}/${optional}" ]; then
      cp "${recovery_dir}/${optional}" "${optional}"
    fi
  done

  rebuild_from_merged_feed
  stage_newsroom
  if git diff --cached --quiet; then
    echo "Latest main already contains the recovered newsroom state."
    exit 0
  fi
  git commit -m "${message} (race-safe rebuild)"
  local_snapshot_commit="$(git rev-parse HEAD)"
  if git_push; then
    mark_published
    exit 0
  fi
  if try_stack_on_main; then
    mark_published
    exit 0
  fi
  git reset -q --hard "${local_snapshot_commit}"

  git show "${local_snapshot_commit}:articles.json" > "${recovery_dir}/local_articles.json"
done

echo "Could not publish after $((attempt - 1)) race-safe rebuild attempt(s) in $(( $(date +%s) - recovery_started ))s (budget ${recovery_budget}s)." >&2
exit 1
