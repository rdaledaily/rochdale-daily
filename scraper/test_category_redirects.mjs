// /category filters 301 to their hubs (Ahrefs "Duplicate pages without
// canonical", 30 Nov 2026). Run: node --test scraper/test_category_redirects.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import { onRequest } from "../functions/category.js";

const ctx = (q) => ({
  request: new Request(`https://rochdaledaily.co.uk/category${q}`),
  next: async () => new Response("<html><head></head></html>", { headers: { "content-type": "text/plain" } }),
});

test("a section filter 301s to its section page", async () => {
  const r = await onRequest(ctx("?type=crime"));
  assert.equal(r.status, 301);
  assert.equal(r.headers.get("location"), "https://rochdaledaily.co.uk/news/crime");
});

test("a town filter 301s to the town page", async () => {
  const r = await onRequest(ctx("?area=heywood"));
  assert.equal(r.headers.get("location"), "https://rochdaledaily.co.uk/heywood");
});

test("an unknown filter is served, not redirected", async () => {
  const r = await onRequest(ctx("?type=crime&area=heywood"));
  assert.equal(r.status, 200);
});
