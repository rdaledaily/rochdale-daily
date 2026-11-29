/** Spotted: new business — first-day photos of new shops and businesses.
 *
 * Owners, staff or customers send a first-day photo and a short write-up.
 * Nothing is public until the editor approves it (the usual moderation, the
 * same queue pattern as Residents' Corner). Each approved business gets its
 * own shareable page at /community/new-businesses/<id>, rendered by
 * functions/community/new-businesses/[id].js with its photo as the preview
 * image, so the owner can post it to their own Facebook or WhatsApp.
 *
 * A photo is required: the feature is the first-day picture.
 * Bindings: EVENTS_KV, EVENTS_ADMIN_TOKEN, EVENTS_IP_SALT.
 */
const PENDING_KEY = "spotted:pending";
const LIVE_KEY = "spotted:live";
const IMAGE_PREFIX = "spotted:image:";
const RATE_PREFIX = "spotted:rate:";
const MAX_PENDING = 100;
const MAX_LIVE = 120;
const MAX_SUBMISSIONS_PER_HOUR = 3;
const MAX_IMAGE_CHARS = 1900000;
const IMAGE_PATTERN = /^data:image\/(jpeg|png|webp);base64,[A-Za-z0-9+/=\s]+$/;
const ID_PATTERN = /^spotted-[a-z0-9-]{4,80}$/;
const KINDS = new Set(["shop", "food", "cafe", "beauty", "service", "trade", "fitness", "other"]);
const ROLES = new Set(["owner", "staff", "customer"]);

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
/** Only an https link to a public web page; anything else is dropped. */
function cleanLink(value) {
  const text = clean(value, 300);
  if (!text) return "";
  try {
    const url = new URL(/^https?:\/\//i.test(text) ? text : `https://${text}`);
    if (url.protocol !== "https:" && url.protocol !== "http:") return "";
    if (!/\./.test(url.hostname)) return "";
    url.protocol = "https:";
    return url.toString().slice(0, 300);
  } catch (_) {
    return "";
  }
}
function cleanDate(value) {
  const text = clean(value, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(text)) return "";
  const when = Date.parse(`${text}T00:00:00Z`);
  if (!Number.isFinite(when)) return "";
  /* Opened in the last six months, or opening within the next month. */
  if (when < Date.now() - 183 * 86400000 || when > Date.now() + 31 * 86400000) return "";
  return text;
}
async function sha256Hex(text, take = 16) {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].slice(0, take).map(b => b.toString(16).padStart(2, "0")).join("");
}
function slugify(value) {
  return String(value || "").toLowerCase().replace(/['‘’]/g, "").replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 50);
}
function newId(name) {
  const base = slugify(name) || "business";
  return `spotted-${base}-${crypto.randomUUID().slice(0, 6)}`;
}
function clientIp(request) {
  return request.headers.get("cf-connecting-ip") || request.headers.get("x-forwarded-for") || "unknown";
}
function dataUrlToResponse(dataUrl, cache) {
  const match = /^data:(image\/(?:jpeg|png|webp));base64,(.*)$/s.exec(dataUrl || "");
  if (!match) return new Response("Not found", { status: 404 });
  const binary = atob(match[2].replace(/\s+/g, ""));
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) bytes[i] = binary.charCodeAt(i);
  return new Response(bytes, {
    headers: { "Content-Type": match[1], "Cache-Control": cache, "X-Content-Type-Options": "nosniff" },
  });
}
function publicItem(item) {
  const { contact, submitterName, ...rest } = item;
  return rest;
}

export async function onRequestGet({ request, env }) {
  if (!env.EVENTS_KV) return json({ ok: false, error: "Not configured" }, 503);
  const url = new URL(request.url);
  const admin = isAdmin(request, env);

  const image = clean(url.searchParams.get("image"), 100);
  if (image) {
    if (!ID_PATTERN.test(image)) return new Response("Not found", { status: 404 });
    const live = await readList(env.EVENTS_KV, LIVE_KEY);
    const isLive = live.some(item => item.id === image);
    if (!isLive && !admin) return new Response("Not found", { status: 404 });
    const stored = await env.EVENTS_KV.get(IMAGE_PREFIX + image);
    if (!stored) return new Response("Not found", { status: 404 });
    return dataUrlToResponse(stored, isLive ? "public, max-age=86400" : "no-store");
  }

  if (url.searchParams.get("queue") === "pending") {
    if (!admin) return json({ ok: false, error: "Unauthorised" }, 401);
    const pending = await readList(env.EVENTS_KV, PENDING_KEY);
    return json({ ok: true, pending, count: pending.length });
  }

  const live = await readList(env.EVENTS_KV, LIVE_KEY);
  const one = clean(url.searchParams.get("id"), 100);
  if (one) {
    const item = live.find(entry => entry.id === one);
    if (!item) return json({ ok: false, error: "Not found" }, 404);
    return json({ ok: true, item: admin ? item : publicItem(item) });
  }
  return json({ ok: true, items: live.map(item => (admin ? item : publicItem(item))) }, 200, admin ? "no-store" : "public, max-age=60");
}

export async function onRequestPost({ request, env }) {
  if (!env.EVENTS_KV) return json({ ok: false, error: "Not configured" }, 503);
  let payload;
  try { payload = await request.json(); } catch { return json({ ok: false, error: "Invalid JSON" }, 400); }
  if (!payload || typeof payload !== "object") return json({ ok: false, error: "Invalid request" }, 400);
  const action = clean(payload.action, 20).toLowerCase();

  /* ---- editor moderation ---- */
  if (action) {
    if (!isAdmin(request, env)) return json({ ok: false, error: "Unauthorised" }, 401);
    if (!["approve", "reject", "remove", "update"].includes(action)) return json({ ok: false, error: "Unknown action" }, 400);
    const targetId = clean(payload.id, 100);
    if (!ID_PATTERN.test(targetId)) return json({ ok: false, error: "Invalid id" }, 400);
    if (action === "approve" || action === "reject") {
      const pending = await readList(env.EVENTS_KV, PENDING_KEY);
      const index = pending.findIndex(item => item.id === targetId);
      if (index < 0) return json({ ok: false, error: "Submission not found" }, 404);
      const [item] = pending.splice(index, 1);
      await env.EVENTS_KV.put(PENDING_KEY, JSON.stringify(pending));
      if (action === "reject") {
        await env.EVENTS_KV.delete(IMAGE_PREFIX + item.id);
        return json({ ok: true, action, id: targetId });
      }
      /* The editor's tidy of the write-up, if any, replaces the reader's. */
      const writeUp = typeof payload.writeUp === "string" ? clean(payload.writeUp, 700) : item.writeUp;
      const live = await readList(env.EVENTS_KV, LIVE_KEY);
      live.unshift({ ...item, writeUp, status: "live", approvedAt: new Date().toISOString() });
      const dropped = live.splice(MAX_LIVE);
      await env.EVENTS_KV.put(LIVE_KEY, JSON.stringify(live));
      for (const old of dropped) if (old) await env.EVENTS_KV.delete(IMAGE_PREFIX + old.id);
      return json({ ok: true, action, id: targetId });
    }
    const live = await readList(env.EVENTS_KV, LIVE_KEY);
    const index = live.findIndex(item => item.id === targetId);
    if (index < 0) return json({ ok: false, error: "Entry not found" }, 404);
    if (action === "remove") {
      const [item] = live.splice(index, 1);
      await env.EVENTS_KV.put(LIVE_KEY, JSON.stringify(live));
      await env.EVENTS_KV.delete(IMAGE_PREFIX + item.id);
      return json({ ok: true, action, id: targetId });
    }
    for (const [field, max] of [["businessName", 100], ["street", 120], ["writeUp", 700]]) {
      if (typeof payload[field] === "string") live[index][field] = clean(payload[field], max);
    }
    await env.EVENTS_KV.put(LIVE_KEY, JSON.stringify(live));
    return json({ ok: true, action, id: targetId });
  }

  /* ---- reader submission ---- */
  if (clean(payload.website, 200)) return json({ ok: true, message: "Thank you." }, 201); // honeypot
  const businessName = clean(payload.businessName, 100);
  const street = clean(payload.street, 120);
  const area = clean(payload.area, 80);
  const kind = clean(payload.kind, 20).toLowerCase();
  const openedOn = cleanDate(payload.openedOn);
  const writeUp = clean(payload.writeUp, 700);
  const link = cleanLink(payload.link);
  const role = clean(payload.role, 20).toLowerCase();
  const submitterName = clean(payload.name, 100);
  const contact = clean(payload.contact, 180);
  const photoCredit = clean(payload.photoCredit, 120);
  const image = cleanImage(payload.image);

  if (!businessName || !street || !area || !writeUp || !submitterName || !contact) {
    return json({ ok: false, error: "Complete all required fields" }, 400);
  }
  if (!KINDS.has(kind)) return json({ ok: false, error: "Choose what kind of business it is" }, 400);
  if (!ROLES.has(role)) return json({ ok: false, error: "Tell us how you know the business" }, 400);
  if (!openedOn) return json({ ok: false, error: "Give the opening date: within the last six months or the next month" }, 400);
  if (writeUp.length < 40) return json({ ok: false, error: "Write a sentence or two about the business (at least 40 characters)" }, 400);
  if (!image) return json({ ok: false, error: "Add a first-day photo: JPEG, PNG or WebP under about 1MB" }, 400);
  if (payload.photoConsent !== true) return json({ ok: false, error: "Confirm the photo is yours to share and anyone in it is happy to be published" }, 400);
  if (payload.consent !== true) return json({ ok: false, error: "Permission to review and publish is required" }, 400);

  const salt = clean(env.EVENTS_IP_SALT, 200) || "rochdale-daily-spotted";
  const rateKey = RATE_PREFIX + await sha256Hex(`${salt}|submit|${clientIp(request)}`);
  const recent = Number(await env.EVENTS_KV.get(rateKey)) || 0;
  if (recent >= MAX_SUBMISSIONS_PER_HOUR) return json({ ok: false, error: "Thanks — that's plenty for one hour. Try again later." }, 429);

  const pending = await readList(env.EVENTS_KV, PENDING_KEY);
  if (pending.length >= MAX_PENDING) return json({ ok: false, error: "The queue is full while the newsdesk catches up. Try again tomorrow." }, 429);
  const duplicate = pending.some(item => item.businessName.toLowerCase() === businessName.toLowerCase() && item.street.toLowerCase() === street.toLowerCase());
  if (duplicate) return json({ ok: false, error: "We already have this business waiting for review." }, 409);

  const id = newId(businessName);
  await env.EVENTS_KV.put(IMAGE_PREFIX + id, image);
  pending.unshift({
    id, businessName, street, area, kind, openedOn, writeUp, link, role,
    submitterName, contact, photoCredit: photoCredit || businessName,
    submittedAt: new Date().toISOString(), status: "pending",
  });
  await env.EVENTS_KV.put(PENDING_KEY, JSON.stringify(pending));
  await env.EVENTS_KV.put(rateKey, String(recent + 1), { expirationTtl: 3600 });
  return json({ ok: true, message: "Thank you. The newsdesk will check it and publish it — usually within a day." }, 201);
}
