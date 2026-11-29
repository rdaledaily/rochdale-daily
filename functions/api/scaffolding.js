/** Scaffolding Leaderboard: reader-reported scaffolding, reader votes.
 *
 * "Which building's scaffolding has been up longest?" Readers report a
 * building, the editor approves it, and readers vote. A vote means "I walked
 * past and it's still up", so each one also refreshes "last confirmed".
 *
 * Where things live
 * -----------------
 *   - Entries, the moderation queue and photographs: EVENTS_KV, the same
 *     pattern as Residents' Corner (functions/api/residents.js). These are
 *     low-volume writes: one per submission, one per moderation action.
 *   - Votes and "it's come down" reports: STORY_VIEWS_DB (the D1 database the
 *     paper already has). KV's free tier allows 1,000 writes a day across the
 *     whole site; a shareable vote button would exhaust it and take the
 *     newsletter, comments and Residents' Corner down with it. D1 allows
 *     100,000. If the D1 binding is missing, voting answers 503 with that
 *     reason rather than silently falling back to KV.
 *
 * What is stored about a voter: a salted SHA-256 of (IP, entry, day), cut to
 * 16 bytes, so one reader gets one vote per building per UK day. No IP, no
 * cookie, nothing written to the reader's browser.
 *
 * Nothing a reader submits is public until the editor approves it.
 * Bindings: EVENTS_KV, EVENTS_ADMIN_TOKEN, EVENTS_IP_SALT, STORY_VIEWS_DB.
 */
const PENDING_KEY = "scaffold:pending";
const LIVE_KEY = "scaffold:live";
const IMAGE_PREFIX = "scaffold:image:";
const RATE_PREFIX = "scaffold:rate:";
const MAX_PENDING = 100;
const MAX_LIVE = 150;
const MAX_SUBMISSIONS_PER_HOUR = 3;
const MAX_IMAGE_CHARS = 1900000;
const IMAGE_PATTERN = /^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/=\s]+$/;
const ID_PATTERN = /^scaffold-[a-z0-9-]{4,60}$/;
const DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

function json(body, status = 200, cache = "no-store") {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": cache },
  });
}
function isAdmin(request, env) {
  const token = request.headers.get("x-admin-token") || "";
  const expected = env.EVENTS_ADMIN_TOKEN || "";
  if (!expected || token.length !== expected.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i += 1) diff |= token.charCodeAt(i) ^ expected.charCodeAt(i);
  return diff === 0;
}
async function readList(kv, key) {
  const value = await kv.get(key, { type: "json" });
  return Array.isArray(value) ? value : [];
}
function clean(value, max = 500) {
  return String(value || "").replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, max);
}
function cleanImage(value) {
  const text = String(value || "").trim();
  if (!text || text.length > MAX_IMAGE_CHARS || !IMAGE_PATTERN.test(text)) return "";
  return text;
}
async function sha256Hex(text, take = 16) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].slice(0, take).map(b => b.toString(16).padStart(2, "0")).join("");
}
function londonDay(date = new Date()) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London", year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}
function clientIp(request) {
  return request.headers.get("cf-connecting-ip") || request.headers.get("x-forwarded-for") || "unknown";
}
/** "2026-03" or "2026-03-14" -> "2026-03-01" / "2026-03-14"; anything else "". */
function cleanSince(value) {
  const text = clean(value, 10);
  if (/^\d{4}-\d{2}$/.test(text)) return `${text}-01`;
  if (DATE_PATTERN.test(text)) return text;
  return "";
}
function sinceIsPlausible(since) {
  if (!since) return false;
  const when = Date.parse(`${since}T00:00:00Z`);
  if (!Number.isFinite(when)) return false;
  const earliest = Date.parse("2000-01-01T00:00:00Z");
  return when >= earliest && when <= Date.now() + 86400000;
}
function newId() {
  return `scaffold-${Date.now().toString(36)}-${crypto.randomUUID().slice(0, 8)}`;
}
function dataUrlToResponse(dataUrl) {
  const match = /^data:(image\/(?:jpeg|png|webp));base64,(.*)$/s.exec(dataUrl || "");
  if (!match) return new Response("Not found", { status: 404 });
  const binary = atob(match[2].replace(/\s+/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return new Response(bytes, {
    headers: { "Content-Type": match[1], "Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff" },
  });
}

/* ---- D1: votes and come-down reports ---------------------------------- */
async function ensureTables(db) {
  await db.batch([
    db.prepare("CREATE TABLE IF NOT EXISTS scaffold_votes (entry_id TEXT NOT NULL, voter TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY (entry_id, voter))"),
    db.prepare("CREATE TABLE IF NOT EXISTS scaffold_reports (entry_id TEXT NOT NULL, voter TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY (entry_id, voter))"),
  ]);
}
async function withTables(db, fn) {
  try {
    return await fn();
  } catch (error) {
    if (!/no such table/i.test(String(error && error.message))) throw error;
    await ensureTables(db);
    return fn();
  }
}
/** Vote totals and the latest vote day per entry; {} when D1 is absent. */
async function tallies(db) {
  if (!db) return { votes: {}, reports: {} };
  const [votes, reports] = await withTables(db, () => db.batch([
    db.prepare("SELECT entry_id, COUNT(*) AS votes, MAX(day) AS last_day FROM scaffold_votes GROUP BY entry_id"),
    db.prepare("SELECT entry_id, COUNT(*) AS reports FROM scaffold_reports GROUP BY entry_id"),
  ]));
  const v = {};
  for (const row of votes.results || []) v[row.entry_id] = { votes: row.votes, lastDay: row.last_day };
  const r = {};
  for (const row of reports.results || []) r[row.entry_id] = row.reports;
  return { votes: v, reports: r };
}

function daysUp(since, today = londonDay()) {
  const a = Date.parse(`${since}T00:00:00Z`);
  const b = Date.parse(`${today}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return 0;
  return Math.max(0, Math.round((b - a) / 86400000));
}
function publicEntry(item, t) {
  const { contact, name, submittedAt, ...rest } = item;
  const tally = t.votes[item.id] || {};
  return {
    ...rest,
    daysUp: daysUp(item.upSince),
    votes: tally.votes || 0,
    lastConfirmed: tally.lastDay || item.approvedAt?.slice(0, 10) || "",
  };
}
function ranked(entries) {
  return entries.sort((a, b) => (b.votes - a.votes) || (b.daysUp - a.daysUp));
}

export async function onRequestGet({ request, env }) {
  if (!env.EVENTS_KV) return json({ ok: false, error: "Not configured" }, 503);
  const url = new URL(request.url);
  const admin = isAdmin(request, env);

  const image = clean(url.searchParams.get("image"), 80);
  if (image) {
    if (!ID_PATTERN.test(image)) return new Response("Not found", { status: 404 });
    const live = await readList(env.EVENTS_KV, LIVE_KEY);
    const isLive = live.some(item => item.id === image && item.hasImage);
    if (!isLive && !admin) return new Response("Not found", { status: 404 });
    const stored = await env.EVENTS_KV.get(IMAGE_PREFIX + image);
    if (!stored) return new Response("Not found", { status: 404 });
    const response = dataUrlToResponse(stored);
    if (isLive) return response;
    /* An unreviewed photo is never cached anywhere. */
    return new Response(response.body, {
      status: response.status,
      headers: { "Content-Type": response.headers.get("Content-Type") || "image/jpeg", "Cache-Control": "no-store" },
    });
  }

  if (url.searchParams.get("queue") === "pending") {
    if (!admin) return json({ ok: false, error: "Unauthorised" }, 401);
    const pending = await readList(env.EVENTS_KV, PENDING_KEY);
    return json({ ok: true, pending, count: pending.length });
  }

  const live = await readList(env.EVENTS_KV, LIVE_KEY);
  let t = { votes: {}, reports: {} };
  let votingOn = Boolean(env.STORY_VIEWS_DB);
  try { t = await tallies(env.STORY_VIEWS_DB); } catch (_) { votingOn = false; }
  const entries = ranked(live.map(item => {
    const entry = publicEntry(item, t);
    if (admin) entry.comeDownReports = t.reports[item.id] || 0;
    return entry;
  }));
  const one = clean(url.searchParams.get("id"), 80);
  if (one) {
    const index = entries.findIndex(item => item.id === one);
    if (index < 0) return json({ ok: false, error: "Not found" }, 404);
    return json({ ok: true, entry: entries[index], rank: index + 1, total: entries.length, votingOn });
  }
  return json({ ok: true, entries, votingOn, today: londonDay() }, 200, admin ? "no-store" : "public, max-age=30");
}

export async function onRequestPost({ request, env }) {
  if (!env.EVENTS_KV) return json({ ok: false, error: "Not configured" }, 503);
  let payload;
  try { payload = await request.json(); } catch { return json({ ok: false, error: "Invalid JSON" }, 400); }
  if (!payload || typeof payload !== "object") return json({ ok: false, error: "Invalid request" }, 400);
  const action = clean(payload.action, 20).toLowerCase();

  /* ---- editor moderation ---- */
  if (isAdmin(request, env) && ["approve", "reject", "retire", "update"].includes(action)) {
    const targetId = clean(payload.id, 80);
    if (!ID_PATTERN.test(targetId)) return json({ ok: false, error: "Invalid id" }, 400);
    if (action === "approve" || action === "reject") {
      const pending = await readList(env.EVENTS_KV, PENDING_KEY);
      const index = pending.findIndex(item => item.id === targetId);
      if (index < 0) return json({ ok: false, error: "Submission not found" }, 404);
      const [item] = pending.splice(index, 1);
      await env.EVENTS_KV.put(PENDING_KEY, JSON.stringify(pending));
      if (action === "reject") {
        if (item.hasImage) await env.EVENTS_KV.delete(IMAGE_PREFIX + item.id);
        return json({ ok: true, action, id: targetId });
      }
      /* The editor may correct the date it went up (a reader's "about March"
         is often checkable against a planning notice or Street View). */
      const since = cleanSince(payload.upSince) || item.upSince;
      const live = await readList(env.EVENTS_KV, LIVE_KEY);
      live.unshift({ ...item, upSince: since, status: "live", approvedAt: new Date().toISOString() });
      const dropped = live.splice(MAX_LIVE);
      await env.EVENTS_KV.put(LIVE_KEY, JSON.stringify(live));
      for (const old of dropped) if (old && old.hasImage) await env.EVENTS_KV.delete(IMAGE_PREFIX + old.id);
      return json({ ok: true, action, id: targetId });
    }
    const live = await readList(env.EVENTS_KV, LIVE_KEY);
    const index = live.findIndex(item => item.id === targetId);
    if (index < 0) return json({ ok: false, error: "Entry not found" }, 404);
    if (action === "retire") {
      /* Scaffolding came down: the entry leaves the board for good. */
      const [item] = live.splice(index, 1);
      await env.EVENTS_KV.put(LIVE_KEY, JSON.stringify(live));
      if (item.hasImage) await env.EVENTS_KV.delete(IMAGE_PREFIX + item.id);
      return json({ ok: true, action, id: targetId });
    }
    const since = cleanSince(payload.upSince);
    if (since) live[index].upSince = since;
    for (const field of ["building", "street", "note"]) {
      if (typeof payload[field] === "string") live[index][field] = clean(payload[field], field === "note" ? 400 : 120);
    }
    await env.EVENTS_KV.put(LIVE_KEY, JSON.stringify(live));
    return json({ ok: true, action, id: targetId });
  }

  /* ---- reader vote / come-down report ---- */
  if (action === "vote" || action === "down") {
    const db = env.STORY_VIEWS_DB;
    if (!db) return json({ ok: false, error: "Voting is not switched on yet." }, 503);
    const targetId = clean(payload.id, 80);
    if (!ID_PATTERN.test(targetId)) return json({ ok: false, error: "Invalid entry" }, 400);
    const live = await readList(env.EVENTS_KV, LIVE_KEY);
    if (!live.some(item => item.id === targetId)) return json({ ok: false, error: "That entry is no longer on the board" }, 404);
    const day = londonDay();
    const salt = clean(env.EVENTS_IP_SALT, 200) || "rochdale-daily-scaffold";
    if (action === "vote") {
      /* One vote per reader per building per day: the hash includes the day,
         so the row key is new each day. */
      const voter = await sha256Hex(`${salt}|vote|${clientIp(request)}|${targetId}|${day}`);
      const result = await withTables(db, () => db.prepare(
        "INSERT OR IGNORE INTO scaffold_votes (entry_id, voter, day) VALUES (?1, ?2, ?3)"
      ).bind(targetId, voter, day).run());
      const counted = Boolean(result?.meta?.changes);
      const row = await db.prepare("SELECT COUNT(*) AS votes FROM scaffold_votes WHERE entry_id = ?1").bind(targetId).first();
      return json({
        ok: true, counted, votes: row?.votes || 0,
        message: counted ? "Vote counted. Thanks for checking it's still up." : "You've already voted for this one today. Come back tomorrow.",
      });
    }
    /* A come-down report is one per reader per building, ever. */
    const voter = await sha256Hex(`${salt}|down|${clientIp(request)}|${targetId}`);
    await withTables(db, () => db.prepare(
      "INSERT OR IGNORE INTO scaffold_reports (entry_id, voter, day) VALUES (?1, ?2, ?3)"
    ).bind(targetId, voter, day).run());
    return json({ ok: true, message: "Thanks. The newsdesk will check and take it off the board if it has come down." });
  }

  /* ---- reader submission ---- */
  if (clean(payload.website, 200)) return json({ ok: true, message: "Thank you." }, 201); // honeypot
  const building = clean(payload.building, 120);
  const street = clean(payload.street, 120);
  const area = clean(payload.area, 80);
  const upSince = cleanSince(payload.upSince);
  const note = clean(payload.note, 400);
  const name = clean(payload.name, 100);
  const contact = clean(payload.contact, 180);
  const photoCredit = clean(payload.photoCredit, 120);
  const image = cleanImage(payload.image);

  if (!building || !street || !area || !name || !contact) return json({ ok: false, error: "Complete all required fields" }, 400);
  if (!sinceIsPlausible(upSince)) return json({ ok: false, error: "Give the month the scaffolding went up, no later than this month" }, 400);
  if (payload.consent !== true) return json({ ok: false, error: "Confirm the details are accurate to the best of your knowledge" }, 400);
  if (payload.image && !image) return json({ ok: false, error: "That photo could not be read. Use a JPEG, PNG or WebP under about 1MB." }, 400);
  if (image && payload.photoConsent !== true) return json({ ok: false, error: "Confirm the photo is yours to share" }, 400);

  /* Three submissions an hour per connection: enough for a reader who knows
     three sites, not enough to flood the queue. */
  const salt = clean(env.EVENTS_IP_SALT, 200) || "rochdale-daily-scaffold";
  const rateKey = RATE_PREFIX + await sha256Hex(`${salt}|submit|${clientIp(request)}`);
  const recent = Number(await env.EVENTS_KV.get(rateKey)) || 0;
  if (recent >= MAX_SUBMISSIONS_PER_HOUR) return json({ ok: false, error: "Thanks — that's plenty for one hour. Try again later." }, 429);

  const pending = await readList(env.EVENTS_KV, PENDING_KEY);
  if (pending.length >= MAX_PENDING) return json({ ok: false, error: "The queue is full while the newsdesk catches up. Try again tomorrow." }, 429);

  const id = newId();
  if (image) await env.EVENTS_KV.put(IMAGE_PREFIX + id, image);
  pending.unshift({
    id, building, street, area, upSince, note, name, contact,
    hasImage: Boolean(image), photoCredit: image ? (photoCredit || "Rochdale Daily reader") : undefined,
    submittedAt: new Date().toISOString(), status: "pending",
  });
  await env.EVENTS_KV.put(PENDING_KEY, JSON.stringify(pending));
  await env.EVENTS_KV.put(rateKey, String(recent + 1), { expirationTtl: 3600 });
  return json({ ok: true, message: "Thanks. The newsdesk will check it and add it to the board." }, 201);
}
