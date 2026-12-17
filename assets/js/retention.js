/* Optional return-visit highlights, plus a public Rochdale AFC fixture.
 * Visit data stays in this browser. Never infer a signup from a submit attempt.
 */
(function () {
  "use strict";
  var GAP_MS = 30 * 60 * 1000;
  var KEY_LAST = "rd_last_visit";
  var KEY_PREV = "rd_prev_visit";
  var KEY_DAYS = "rd_visit_days";
  var KEY_SUB = "rd_newsletter_done";
  var line = document.getElementById("since-last");
  var active = false, prev = 0, days = [], signature = "";
  var feed = [];

  function allowed() {
    return typeof window.rdPersonalisationConsent === "function" && window.rdPersonalisationConsent() === true;
  }
  function get(key) { try { return localStorage.getItem(key); } catch (e) { return null; } }
  function set(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* private mode */ } }

  function sync() {
    var enable = allowed();
    if (active === enable) return;
    active = enable;
    if (!active) {
      prev = 0;
      days = [];
      signature = "";
      if (line) { line.textContent = ""; line.hidden = true; }
      markNew(new Set());
      return;
    }
    var now = Date.now();
    var last = Number(get(KEY_LAST));
    if (last > 0 && last <= now) {
      prev = now - last > GAP_MS ? last : Number(get(KEY_PREV));
      if (!(prev > 0 && prev <= last)) prev = 0;
    }
    set(KEY_PREV, String(prev));
    set(KEY_LAST, String(now));
    var today = new Date(now).toISOString().slice(0, 10);
    try { days = JSON.parse(get(KEY_DAYS) || "[]"); } catch (e) { days = []; }
    if (!Array.isArray(days)) days = [];
    days = days.filter(function (d) { return typeof d === "string" && Date.parse(d) > now - 14 * 864e5 && d <= today; });
    if (days.indexOf(today) === -1) days.push(today);
    set(KEY_DAYS, JSON.stringify(days.slice(-14)));
    render();
  }

  function clock(ms) {
    return new Intl.DateTimeFormat("en-GB", {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Europe/London"
    }).format(new Date(ms));
  }

  function render() {
    if (!line || !active || !prev) return;
    var now = Date.now(), seen = new Set(), items = [];
    feed.forEach(function (story) {
      if (!story || !/^[a-z0-9][a-z0-9-]*$/.test(story.slug || "") || seen.has(story.slug)) return;
      // Rounding minutesAgo can count updates as new or hide a story posted
      // seconds after the previous visit. Only use real publication times.
      var published = Date.parse(story.first_published_at || story.published_at || "");
      if (!(published > prev && published <= now) || !story.title) return;
      seen.add(story.slug);
      items.push({ slug: story.slug, title: story.title, published: published });
    });
    markNew(seen);
    items.sort(function (a, b) { return b.published - a.published; });
    var top = items.slice(0, 5);
    var invite = days.length >= 3 && !get(KEY_SUB);
    var next = JSON.stringify([items.length, top, invite]);
    if (signature === next) return;
    signature = next;
    if (!items.length) { line.textContent = ""; line.hidden = true; return; }

    // Retain keyboard focus and the reader's open/closed choice on refresh.
    var details = line.querySelector("details");
    if (!details) {
      details = document.createElement("details");
      details.style.cssText = "padding:10px 0;border-bottom:1px solid var(--line,#d6e0e4);font:15px/1.5 var(--font-ui,Arial,sans-serif)";
      var summary = document.createElement("summary");
      summary.style.cssText = "font-weight:700;cursor:pointer";
      details.appendChild(summary);
      details.appendChild(document.createElement("ul"));
      line.appendChild(details);
    }
    details.querySelector("summary").textContent = (items.length > 5 ? "Latest 5 of " : "") +
      (items.length === 1 ? "1 new story" : items.length + " new stories") + " since your last visit on " + clock(prev);
    var list = details.querySelector("ul");
    var focus = document.activeElement;
    var focused = list.contains(focus) ? focus.getAttribute("href") : null;
    var restore = null;
    list.textContent = "";
    top.forEach(function (story) {
      var li = document.createElement("li");
      var link = document.createElement("a");
      link.href = "/articles/" + story.slug;
      link.style.cssText = "display:block;padding:8px 0;text-decoration:underline";
      link.textContent = story.title;
      if (focused && focused === link.getAttribute("href")) restore = link;
      li.appendChild(link);
      list.appendChild(li);
    });
    if (focused) (restore || details.querySelector("summary")).focus({ preventScroll: true });
    var signup = details.querySelector('a[href="#newsletter"]');
    if (invite && !signup) {
      signup = document.createElement("a");
      signup.href = "#newsletter";
      signup.textContent = "Get the morning briefing by email";
      details.appendChild(signup);
    } else if (!invite && signup) signup.remove();
    line.hidden = false;
  }

  function markNew(fresh) {
    var root = document.getElementById("main-content");
    if (!root) return;
    root.querySelectorAll('a[href*="articles/"]').forEach(function (a) {
      var m = (a.getAttribute("href") || "").match(/articles\/([a-z0-9-]+)/);
      var existing = a.querySelector(".rd-new-badge");
      if (!m || !fresh.has(m[1]) || a.closest("#since-last")) {
        if (existing) existing.remove();
        return;
      }
      var title = a.querySelector(".latest-title, .lead-headline, .secondary-headline, .card-headline, h2, h3");
      if (existing || !title) return;
      var badge = document.createElement("span");
      badge.className = "rd-new-badge";
      badge.style.cssText = "color:var(--brand-accent,#14586b);font:700 12px var(--font-ui,Arial,sans-serif);margin-right:6px";
      badge.textContent = "New ";
      title.insertBefore(badge, title.firstChild);
    });
  }

  window.addEventListener("rd:consent", sync);
  window.addEventListener("pagehide", function () { if (active && allowed()) set(KEY_LAST, String(Date.now())); });
  document.addEventListener("rd:newsletter-saved", function () {
    if (!active || !allowed()) return;
    set(KEY_SUB, "1");
    render();
  });
  window.addEventListener("rd:feed", function (event) {
    feed = Array.isArray(event.detail) ? event.detail : [];
    render();
  });
  sync();

  /* Rochdale AFC's next confirmed match ------------------------------ */
  var strip = document.getElementById("afc-strip");
  if (strip) {
    fetch("/afc_fixtures.json").then(function (r) { return r.ok ? r.json() : null; }).then(function (data) {
      var rows = (data && data.fixtures) || [];
      var todayKey = new Intl.DateTimeFormat("en-CA", { timeZone: "Europe/London" }).format(new Date());
      var next = rows.filter(function (f) {
        return f && f.verified === true && /^https:\/\//.test(f.source_url || "") && !f.result && String(f.date) >= todayKey;
      }).sort(function (a, b) { return String(a.date).localeCompare(String(b.date)); })[0];
      if (!next) return;
      var home = String(next.venue).toLowerCase() === "home";
      strip.querySelector(".afc-strip-match").textContent = home ? "Rochdale v " + next.opponent : next.opponent + " v Rochdale";
      var day = new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "Europe/London" })
        .format(new Date(next.date + "T12:00:00Z"));
      strip.querySelector(".afc-strip-meta").textContent = [day + (next.kickoff ? ", " + next.kickoff : ""), next.competition, next.tv].filter(Boolean).join(" · ");
      strip.hidden = false;
    }).catch(function () { /* no strip, nothing else changes */ });
  }
})();
