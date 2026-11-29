// Crime leads the front page only for 14 hours (editor, 29 Nov 2026).
// Run: node --test scraper/test_crime_lead_window.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";

// The Pages Function exports only its handler, so lift the helper and the
// functions it uses out of the source and evaluate them on their own.
const here = path.dirname(new URL(import.meta.url).pathname);
const src = fs.readFileSync(path.join(here, "..", "functions", "articles", "frontpage.json.js"), "utf8");
const grab = (re) => { const m = src.match(re); assert.ok(m, "missing in frontpage.json.js: " + re); return m[0]; };
const isCrimeLead = new Function([
  grab(/const CRIME_LEAD_HOURS = \d+;/),
  grab(/function isCrimeLead\([\s\S]*?\n}\n/),
  grab(/function storyTime\([\s\S]*?\n}\n/),
  "return isCrimeLead;",
].join("\n"))();

test("crime leads only for 14 hours", () => {
const now = Date.parse("2026-11-29T18:57:00Z");
const hoursAgo = (h) => new Date(now - h * 3600e3).toISOString();

assert.equal(isCrimeLead({ category: "crime", published_at: hoursAgo(2) }, now), true, "2h-old crime leads");
assert.equal(isCrimeLead({ category: "Crime", published_at: hoursAgo(13.9) }, now), true, "13.9h-old crime leads");
// The 29 Nov case: "Oldham woman charged with theft", 26 hours old, led the paper.
assert.equal(isCrimeLead({ category: "crime", published_at: "2026-11-28T16:40:00Z" }, now), false, "26h-old crime does not lead");
assert.equal(isCrimeLead({ category: "crime", first_published_at: hoursAgo(20), published_at: hoursAgo(1) }, now), false, "a re-dated old story does not restart the clock");
assert.equal(isCrimeLead({ category: "crime", is_ongoing: true, first_published_at: hoursAgo(30), last_updated_at: hoursAgo(1) }, now), true, "a live crime story updated within 14h still leads");
assert.equal(isCrimeLead({ category: "crime", published_at: hoursAgo(-1) }, now), false, "future-stamped story does not lead");
assert.equal(isCrimeLead({ category: "crime", sponsored: true, published_at: hoursAgo(1) }, now), false);
assert.equal(isCrimeLead({ category: "community", published_at: hoursAgo(1) }, now), false);
});
