# Rochdale Daily: rules for every Claude session working in this repo

Several Claude sessions can work on this repo on the same day. On 30 Nov 2026 one session rewrote `_redirects`, `story_merges.json` and `story_blocklist.json` from a copy taken before another session's merge (#255) reached main. Three redirects vanished and their addresses answered 404.

## Shared data files
`_redirects`, `story_merges.json`, `story_blocklist.json`, `manual_events.json` and `manual_articles.json` are edited by more than one session.
- Fetch the latest main immediately before editing them, and again before pushing (rebase onto origin/main).
- Change only the entries your task needs. Never write the whole file from a copy you read earlier in the session.
- Never remove a redirect unless a page serves its address again. Re-pointing a redirect is fine.
- Run `python3 scraper/check_data_files.py` before every push. It now also fails when a redirect is lost (`scraper/check_redirects_kept.py`).
- After `merge_duplicates.py --apply`, run `python3 scraper/merge_duplicates.py --check`; it must report 0 problems.

## Pushing to main
- Every push to main restarts the roughly 10-minute publish run, so batch your changes into one push.

## Deploys (Cloudflare build watch paths, set 15 Dec 2026)
Every Cloudflare deploy briefly answers some requests with HTTP 500 while the new version goes live (Ahrefs logged four such 500s on 11 Dec, each 1-3 seconds after a deploy, on a day with 113 deploys). So pushes that change nothing readers see no longer deploy:
- Excluded: `scraper/*`, `.github/*`, `CLAUDE.md`, `AGENTS.md`, and the internal `reports/` files listed in the Pages project settings. Changes there go live with the next ordinary deploy.
- `reports/men_newsletter_coverage.json` and `reports/top_story_followups.json` are NOT excluded: `checked.html` reads them live.
- If you add a new internal file under `reports/` that no page reads, ask for it to be added to the excludes. If a page starts reading an excluded file, it must come off the list.
- Group an article and its follow-up edits into one push. Seven separate pushes for one story means seven deploys.

## Emails to news@ wait for the editor (rule set 15 Dec 2026)
Sarah: "I don't want to automatically use stories sent to news because a lot of them are getting free advertising now."
- Only Greater Manchester Police, Rochdale Borough Council, the NHS and the emergency services publish without her approval.
- Everything else from news@ or a press release (businesses, PR firms, charities, housing associations, utilities, individuals) is HELD. Write it with `"draft": true`, record the outcome in `reports/email_submission_state.json` as held for the editor, and tell her the headline and sender so she can decide.
- When she approves one, remove `draft` and add `"editor_approved": "YYYY-MM-DD"`.
- This is enforced in code (`scraper/email_hold.py`): the publisher and the express lane skip an unapproved story, and `check_data_files.py` lists it as HELD. A held story never fails a run, it just doesn't go live. Stories live before the rule are untouched.
