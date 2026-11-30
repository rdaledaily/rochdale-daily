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
