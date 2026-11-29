// Crime on the front page (editor, 29 Nov 2026): crime leads for 14 hours;
// serious crime (tiers 4-5) stays eligible for 96 hours; the crime block is
// ordered by seriousness; the editor's own version beats a scraped repeat.
// Run: node --test scraper/test_crime_lead_window.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { test } from "node:test";

// The Pages Function exports only its handler, so lift the crime helpers out
// of the source and evaluate them on their own.
const here = path.dirname(new URL(import.meta.url).pathname);
const src = fs.readFileSync(path.join(here, "..", "functions", "articles", "frontpage.json.js"), "utf8");
const start = src.indexOf("// Crime on the front page (editor, 29 Nov 2026).");
const end = src.indexOf("/** Crime stories from the crime section feed");
const orderStart = src.indexOf("/** Orders the crime block");
const storyTime = src.match(/function storyTime\([\s\S]*?\n}\n/);
assert.ok(start > 0 && end > start && orderStart > end && storyTime, "crime helpers missing from frontpage.json.js");
const orderBlock = src.slice(orderStart).match(/function orderCrimeBlock\([\s\S]*?\n}\n/)[0];
const api = new Function(src.slice(start, end) + orderBlock + storyTime[0]
  + "return { isCrimeLead, crimeSeriousness, orderCrimeBlock };")();

const now = Date.parse("2026-11-29T23:10:00Z");
const hoursAgo = (h) => new Date(now - h * 3600e3).toISOString();
const crime = (title, h, extra = {}) => ({ category: "crime", title, slug: title.toLowerCase().replace(/\W+/g, "-"), published_at: hoursAgo(h), ...extra });

test("ordinary crime leads for 14 hours only", () => {
  assert.equal(api.isCrimeLead(crime("Man charged with theft", 2), now), true);
  assert.equal(api.isCrimeLead(crime("Man charged with theft", 13.9), now), true);
  // The 29 Nov case: a 26-hour-old theft charge led the paper.
  assert.equal(api.isCrimeLead(crime("Oldham woman charged with theft from a person", 26), now), false);
  assert.equal(api.isCrimeLead(crime("Man charged with theft", -1), now), false, "future stamp");
  assert.equal(api.isCrimeLead(crime("Man charged with theft", 1, { sponsored: true }), now), false);
  assert.equal(api.isCrimeLead({ category: "community", title: "Fair", published_at: hoursAgo(1) }, now), false);
});

test("serious crime stays eligible for four days", () => {
  assert.equal(api.isCrimeLead(crime("Alan Thomson extradited from Dubai to face organised crime charges", 54), now), true);
  assert.equal(api.isCrimeLead(crime("Six arrested after £5.9m cannabis shipment tracked to Middleton address", 77), now), true);
  assert.equal(api.isCrimeLead(crime("Six arrested after £5.9m cannabis shipment", 100), now), false);
  // An editor's content update restarts the clock; a re-save does not.
  assert.equal(api.isCrimeLead(crime("Boy, 3, died after nursery incident", 600, { content_updated_at: hoursAgo(1) }), now), true);
  assert.equal(api.isCrimeLead(crime("Boy, 3, died after nursery incident", 600, { last_updated_at: hoursAgo(1) }), now), false);
});

test("the crime block is ordered by seriousness, editor version wins", () => {
  const theft = crime("Oldham woman charged with theft from a person", 26);
  const dubai = crime("Alan Thomson extradited from Dubai to face organised crime charges", 54);
  const death = crime("Rochdale mother sentenced for child cruelty after baby's death", 89);
  const editor = crime("Six arrested after £5.9m cannabis shipment tracked to Middleton address", 77, { manual_article: true });
  const repeat = crime("Six arrests made in Middleton over £6 million cannabis importation scheme", 64);
  const news = { category: "community", title: "Fair", slug: "fair", published_at: hoursAgo(1) };
  const { block, rest } = api.orderCrimeBlock([news, theft, dubai, repeat, editor, death], now);
  assert.deepEqual(block.map(a => a.slug), [death.slug, dubai.slug, editor.slug]);
  assert.ok(!rest.includes(repeat), "scraped repeat of the editor's story is dropped");
  assert.deepEqual(rest.map(a => a.slug), [news.slug, theft.slug]);
  assert.equal(api.crimeSeriousness(theft), 2);
});
