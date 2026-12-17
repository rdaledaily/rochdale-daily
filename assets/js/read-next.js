/* Rochdale Daily — thumb-reach story navigation.
 *
 * The problem this solves is posture, not decoration. An article on a phone is
 * ~8,000px tall. Until now the only way out of a story was to scroll to the
 * very bottom, past a legal note and a comments box, to reach four links. A
 * reader holding the phone one-handed had no way to say "done, next" without a
 * long scroll with their thumb.
 *
 * Two affordances, both in the bottom third of the screen where a thumb rests:
 *   1. A persistent "Next" bar carrying the actual next headline, so the reader
 *      always knows what they are moving to. It appears once they are properly
 *      into the story, and gets out of the way when they reach the real
 *      Read-next block (no point offering the same thing twice).
 *   2. A left swipe anywhere on the story advances to that same story.
 *
 * On swipe direction: a rightward swipe from the screen edge is the system BACK
 * gesture on both iOS and Android. Binding "next" to it would fight the phone's
 * own navigation, so forward is a LEFT swipe -- the page-turn direction, and
 * the same direction of travel the feed apps use for "onward".
 *
 * The next story is whatever the server already decided: the ward-first card
 * rendered into .read-next. No second source of truth, and if that block is
 * absent this script does nothing at all.
 */
(function () {
  "use strict";

  var MOBILE = window.matchMedia("(max-width: 820px)");
  if (!MOBILE.matches) return;

  var card = document.querySelector(".read-next .rn-card");
  if (!card) return;

  var href = card.getAttribute("href");
  var title = (card.querySelector(".rn-title") || {}).textContent || "Next story";
  var kicker = (card.querySelector(".rn-kicker") || {}).textContent || "";
  if (!href) return;
  try { const target=new URL(href,location.href);if(target.origin!==location.origin||!/^\/articles\/[a-z0-9-]+(?:\.html)?$/i.test(target.pathname)||target.pathname.replace(/\.html$/, '')===location.pathname.replace(/\.html$/, ''))return; }catch{return;}

  var readNext = document.querySelector(".read-next");
  var article = document.querySelector(".article-copy") || document.querySelector(".article-main") || document.body;
  var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---------------------------------------------------------------- the bar */
  var bar = document.createElement("a");
  bar.className = "next-bar";
  bar.style.visibility = "hidden";
  bar.tabIndex = -1;
  bar.setAttribute("aria-hidden", "true");
  bar.href = href;
  bar.setAttribute("aria-label", "Next story: " + title.trim());
  bar.innerHTML =
    '<span class="next-bar-label">Next' + (kicker ? " &middot; " + escapeHtml(kicker.trim()) : "") + "</span>" +
    '<span class="next-bar-title"></span>' +
    '<span class="next-bar-arrow" aria-hidden="true">&rsaquo;</span>';
  bar.querySelector(".next-bar-title").textContent = title.trim();
  document.body.appendChild(bar);

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  /* Show it once the reader is genuinely reading, and hide it once the real
     Read-next block is on screen so the same offer is not made twice.
     An observer is used rather than scroll arithmetic: the block's position
     moves as images load, and a stale measurement left the bar stuck on. */
  var shown = false;
  var atBlock = false;

  if (readNext && "IntersectionObserver" in window) {
    new IntersectionObserver(function (entries) {
      atBlock = entries[0].isIntersecting;
      update();
    }, { rootMargin: "0px 0px -10% 0px" }).observe(readNext);
  }

  function update() {
    var start = article.getBoundingClientRect().top + window.scrollY;
    var passed = window.scrollY - start;
    var cookieOpen = document.querySelector(".cookie.show");
    var inStory = article.getBoundingClientRect().bottom > window.innerHeight * 0.4;
    var want = passed > window.innerHeight * 0.5 && inStory && !atBlock && !cookieOpen;
    if (want !== shown) {
      shown = want;
      bar.classList.toggle("is-visible", want);
      bar.style.visibility = want ? "visible" : "hidden";
      bar.tabIndex = want ? 0 : -1;
      bar.setAttribute("aria-hidden", String(!want));
    }
  }
  var ticking = false;
  window.addEventListener(
    "scroll",
    function () {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(function () {
        update();
        ticking = false;
      });
    },
    { passive: true }
  );
  update();

  /* --------------------------------------------------------------- the swipe */
  var startX = 0, startY = 0, tracking = false;

  article.addEventListener("touchstart", function (event) {
    tracking=false;
    if(event.target.closest("a,button,input,textarea,select,[contenteditable]"))return;
    if(window.getSelection()?.toString())return;
    if (event.touches.length !== 1) return;
    var t = event.touches[0];
    /* Ignore touches that begin at the very edge: that is the OS back gesture
       territory, and stealing it makes the phone feel broken. */
    if (t.clientX < 24 || t.clientX > window.innerWidth - 24) return;
    startX = t.clientX;
    startY = t.clientY;
    tracking = true;
  }, { passive: true });

  article.addEventListener("touchcancel",()=>{tracking=false;},{passive:true});
  article.addEventListener("touchend", function (event) {
    if (!tracking) return;
    tracking = false;
    if(!event.changedTouches.length||window.getSelection()?.toString())return;
    var t = event.changedTouches[0];
    var dx = t.clientX - startX;
    var dy = t.clientY - startY;
    /* A deliberate horizontal swipe, not a scroll wobble: far enough across,
       and clearly more sideways than vertical. */
    if (dx < -70 && Math.abs(dx) > Math.abs(dy) * 2) {
      if (!reduced) document.body.classList.add("is-advancing");
      window.location.href = href;
    }
  }, { passive: true });
})();


/* Desktop reading prompt. Mobile keeps its existing thumb-reach next-story bar.
 * Invite a reader who is already engaged with the article to continue with a
 * genuinely selected related report. Never substitute a random archive link.
 */
(function () {
  "use strict";
  if (window.matchMedia("(max-width: 820px)").matches) return;
  const source = document.querySelector(".read-next .rn-card");
  const article = document.querySelector(".article-copy");
  const related = document.querySelector(".read-next");
  if (!source || !article || !related) return;
  let target;
  try { target = new URL(source.getAttribute("href") || "", location.href); }
  catch (_) { return; }
  if (target.origin !== location.origin || !/^\/articles\/[a-z0-9-]+(?:\.html)?$/i.test(target.pathname)) return;
  if (target.pathname.replace(/\.html$/, '') === location.pathname.replace(/\.html$/, '')) return;
  const title = (source.querySelector(".rn-title")?.textContent || "").trim();
  if (!title) return;
  const key = "rd_read_next_closed:" + location.pathname;
  function canRemember() {
    return typeof window.rdPersonalisationConsent === "function" && window.rdPersonalisationConsent() === true;
  }
  function wasDismissed() {
    try { return canRemember() && sessionStorage.getItem(key) === "1"; }
    catch (_) { return false; }
  }
  if (wasDismissed()) return;

  const style = document.createElement("style");
  style.textContent = [
    ".rd-read-next-prompt{position:fixed;bottom:20px;right:20px;z-index:140;width:min(355px,calc(100vw - 32px));background:#fff;color:#182e3a;border:1px solid #c7dce0;border-top:3px solid #136c76;box-shadow:0 12px 38px rgba(12,37,54,.18);border-radius:7px;padding:19px 45px 19px 19px;transform:translateY(calc(100% + 50px));opacity:0;pointer-events:none;transition:opacity .23s,transform .23s;font:14px/1.4 system-ui,-apple-system,sans-serif}",
    ".rd-read-next-prompt.is-visible{transform:translateY(0);opacity:1;pointer-events:auto}",
    ".rd-read-next-prompt .rd-nrp-label{display:block;color:#136c76;font-size:10px;font-weight:850;letter-spacing:.14em;text-transform:uppercase;margin-bottom:6px}",
    ".rd-read-next-prompt a{display:block;color:#182e3a;text-decoration:none;font:700 18px/1.27 Georgia,serif}",
    ".rd-read-next-prompt a:hover{text-decoration:underline;text-underline-offset:3px}",
    ".rd-read-next-prompt .rd-nrp-end{display:block;color:#136c76;margin-top:10px;font-size:11px;font-weight:800}",
    ".rd-read-next-prompt button{position:absolute;right:12px;top:12px;border:0;background:transparent;color:#516976;font-size:23px;line-height:1;cursor:pointer;padding:2px 6px}",
    ".rd-read-next-prompt button:focus-visible,.rd-read-next-prompt a:focus-visible{outline:3px solid #218c97;outline-offset:3px}",
    "@media(max-width:820px){.rd-read-next-prompt{display:none!important}}",
    "@media(prefers-reduced-motion:reduce){.rd-read-next-prompt{transition:none}}"
  ].join("");
  document.head.appendChild(style);

  const prompt = document.createElement("aside");
  prompt.className = "rd-read-next-prompt";
  prompt.style.visibility = "hidden";
  prompt.inert = true;
  prompt.setAttribute("aria-hidden", "true");
  prompt.setAttribute("aria-label", "Continue reading on Rochdale Daily");
  const close = document.createElement("button");
  close.type = "button"; close.textContent = "×";
  close.setAttribute("aria-label", "Dismiss read-next suggestion");
  close.addEventListener("click", () => {
    prompt.remove();
    dismissed = true;
    try { if (canRemember()) sessionStorage.setItem(key, "1"); } catch (_) {}
    window.removeEventListener("scroll", queue);
  });
  const label = document.createElement("span");
  label.className = "rd-nrp-label"; label.textContent = "Related story · Rochdale Daily";
  const link = document.createElement("a");
  link.href = target.pathname; link.textContent = title;
  const hint = document.createElement("span");
  hint.className = "rd-nrp-end"; hint.textContent = "Continue reading →";
  prompt.append(close,label,link,hint);
  if(document.getElementById('comments-root')){
   const discussion=document.createElement('a');discussion.href='#comments-root';discussion.textContent='What does this mean for your area? Join the discussion →';discussion.style.cssText='font:700 12px/1.5 system-ui;margin-top:12px;color:#136c76';prompt.append(discussion);
  }
  document.body.appendChild(prompt);

  let dismissed = false, visibleAtRelated = false, scheduled = false;
  // The consent script can load after read-next on archived articles.
  function respectDismissal() {
    if (!dismissed && wasDismissed()) {
      dismissed = true;
      prompt.remove();
      window.removeEventListener("scroll", queue);
    }
  }
  document.addEventListener("DOMContentLoaded", respectDismissal, { once: true });
  window.addEventListener("rd:consent", respectDismissal);
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(entries => {
      visibleAtRelated = entries.some(entry => entry.isIntersecting);
      update();
    },{rootMargin:"0px 0px -10% 0px"}).observe(related);
  }
  function update() {
    if (dismissed) return;
    const bounds = article.getBoundingClientRect();
    const articleTop = bounds.top + window.scrollY;
    const passed = window.scrollY + window.innerHeight * .6 - articleTop;
    const progressed = passed > Math.max(window.innerHeight * 1.1, article.offsetHeight * .48);
    const stillReading = bounds.bottom > window.innerHeight * .1;
    const shouldShow = progressed && stillReading && !visibleAtRelated && document.visibilityState === "visible";
    prompt.classList.toggle("is-visible",shouldShow);
    prompt.style.visibility = shouldShow ? "visible" : "hidden";
    prompt.inert = !shouldShow;
    prompt.setAttribute("aria-hidden", String(!shouldShow));
    // Don't obscure the cookie consent choices if they're still visible.
    if (shouldShow) {
      const cookie = document.querySelector(".cookie:not([hidden])");
      const height = cookie && getComputedStyle(cookie).display !== "none" ? cookie.getBoundingClientRect().height : 0;
      prompt.style.bottom = (height > 0 ? height + 15 : 20) + "px";
    }
  }
  function queue() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => { scheduled = false; update(); });
  }
  window.addEventListener("scroll",queue,{passive:true});
  window.addEventListener("resize",queue,{passive:true});
  document.addEventListener("visibilitychange",update);
  update();
})();

/* Rochdale Daily — "More from ... today" strip, high in the story.
 *
 * Measured 24 Nov – 1 Dec 2026 (Ahrefs Web Analytics): about 80% of visits end
 * after one page, and social arrivals bounce at 88%. The paper's onward links
 * (Read next, More on this, the mobile Next bar) all sit at or near the END of
 * a story, and most Facebook readers never get there: they read the top half
 * and close the tab. Crime pages are worse, because inline_related.py rightly
 * puts no in-text "Read more" lines on them.
 *
 * This puts up to three recent stories after the second paragraph, where the
 * reader still is, read from the per-category feed below when the page loads,
 * so it is current on every page rather than frozen at build time.
 *
 * Editorial rules kept:
 *   - crime, police and court stories never appear in this strip on an ordinary
 *     story (6 Nov rule: they stay out of ordinary stories' related boxes);
 *   - morning/evening briefings are never offered (they repeat the paper);
 *   - the same category only; the reader's own area first, then newest.
 * 1 Dec 2026 (Sarah): the strip must offer the same kind of story. A sport
 * story showed a homelessness story, a breast-screening notice and a planning
 * breach. It now reads /articles/category-latest/<category>.json (the newest
 * 12 stories in the story's own category, written by frontpage_pipeline.py),
 * same area first, nothing older than 30 days, and is headed "More sport" /
 * "More health news". No same-category story, no strip.
 * If the feed fails, or there is nothing to offer, the page is untouched.
 */
(function () {
  "use strict";

  var copy = document.querySelector(".article-copy");
  // Bail out quietly anywhere the page (or a test harness) lacks the DOM or
  // fetch this needs; the story must never depend on the strip.
  if (!copy || typeof copy.querySelector !== "function" || typeof fetch !== "function") return;
  if (copy.querySelector(".rd-more-today")) return;
  // An editorial inline link already occupies this space. Keep readers
  // with the story instead of stacking two recommendation boxes together.
  if (copy.querySelector(".rd-related-inline")) return;
  var paras = Array.prototype.filter.call(copy.children, function (el) {
    return el.tagName === "P" && !el.className;
  });
  var anchor = paras[1] || paras[0];
  if (!anchor) return;

  var here = location.pathname.replace(/\.html$/, "").replace(/\/+$/, "").split("/").pop();
  var CRIMEISH = /^(crime|court|courts|police|justice)$/i;
  var BRIEFING = /^(morning briefing|evening (briefing|wrap)|rochdale at 7)/i;

  // Also protect archived feeds where a court report was filed as News.
  var CRIME_TITLE = /\b(?:assault(?:ed|s)?(?![ -]+courses?\b)|arrest(?:ed|s)|stabb(?:ed|ings?)|murder(?!\s+mystery)|manslaughter|rape|sexual abuse|jailed|sentenced|convicted|charged with|pleads? (?:not )?guilty|crown court|magistrates[’']? court)\b/i;
  function isCrime(story) {
    return CRIMEISH.test(String(story.category || "")) || story.police_matter === true ||
      story.sensitive_story === true || CRIME_TITLE.test(String(story.title || ""));
  }
  function esc(value) {
    return String(value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function imageUrl(raw) {
    raw = String(raw || "");
    if (!raw) return "";
    if (/^https:\/\//i.test(raw)) return raw;
    if (/^[a-z]+:/i.test(raw)) return "";
    return "/" + raw.replace(/^\/+/, "");
  }

  var pageCategory = String((document.querySelector("meta[property='article:section']") || {}).content || "").trim().toLowerCase();
  if (!/^[a-z]+$/.test(pageCategory) || pageCategory === "events") return;
  var LABELS = { sport: "More sport", news: "More news" };
  var MAX_AGE_MS = 30 * 24 * 3600 * 1000;

  fetch("/articles/category-latest/" + pageCategory + ".json", { credentials: "omit" })
    .then(function (res) { return res.ok ? res.json() : null; })
    .then(function (data) {
      var all = data && Array.isArray(data.articles) ? data.articles : [];
      var self = null;
      for (var i = 0; i < all.length; i++) if (all[i] && all[i].slug === here) self = all[i];

      var thisIsCrime = self ? isCrime(self) : CRIMEISH.test(pageCategory);
      var area = String((self && self.area) || "").toLowerCase();
      var now = Date.now();

      var seen = new Set();
      var pool = all.filter(function (s) {
        if (!s || seen.has(s.slug) || s.requires_approval || s.hidden || s.draft || s.noindex || s.sponsored) return false;
        if (!s || !s.slug || s.slug === here || !s.title) return false;
        if (!/^[a-z0-9-]+$/i.test(s.slug)) return false;
        if (String(s.category || "").toLowerCase() !== pageCategory) return false;
        if (BRIEFING.test(String(s.title))) return false;
        if (!thisIsCrime && isCrime(s)) return false;
        var when = Date.parse(s.first_published_at || s.published_at || "");
        if (!isFinite(when) || when > now || now - when > MAX_AGE_MS) return false;
        seen.add(s.slug);
        return true;
      });
      if (!pool.length) return;

      // Same part of the borough first, then newest.
      var local = area ? pool.filter(function (s) { return String(s.area || "").toLowerCase() === area; }) : [];
      var picks = local.slice(0, 3);
      for (var j = 0; j < pool.length && picks.length < 3; j++) {
        if (picks.indexOf(pool[j]) === -1) picks.push(pool[j]);
      }

      var heading = LABELS[pageCategory] || "More " + pageCategory + " news";
      var items = picks.map(function (s) {
        var img = imageUrl(s.image_url || s.img);
        return '<li><a class="rd-more-link" href="/articles/' + esc(s.slug) + '">' +
          (img ? '<img src="' + esc(img) + '" alt="" loading="lazy" width="72" height="54">' : "") +
          '<span>' + esc(s.title) + "</span></a></li>";
      }).join("");

      var box = document.createElement("aside");
      box.className = "rd-more-today";
      box.setAttribute("aria-label", heading);
      box.innerHTML = '<p class="rd-more-title">' + esc(heading) + "</p><ul>" + items + "</ul>";

      // A delayed feed must not push the paragraph being read down the page.
      if (anchor.getBoundingClientRect && anchor.getBoundingClientRect().bottom < window.innerHeight) return;
      anchor.insertAdjacentElement("afterend", box);

      if (!document.getElementById("rd-more-today-css")) {
        var css = document.createElement("style");
        css.id = "rd-more-today-css";
        css.textContent =
          ".rd-more-today{margin:1.4em 0;padding:.8em 1em;border-top:3px solid var(--accent,#0b1f3a);border-bottom:1px solid var(--line,#d8e3e7);background:rgba(24,46,58,.03)}" +
          ".rd-more-title{margin:0 0 .5em;font:700 .78rem/1.2 var(--font-ui);letter-spacing:.06em;text-transform:uppercase;color:var(--muted,#5d7280)}" +
          ".rd-more-today ul{list-style:none;margin:0;padding:0}" +
          ".rd-more-today li+li{border-top:1px solid var(--line,#d8e3e7)}" +
          ".rd-more-link{display:flex;gap:.75em;align-items:center;padding:.55em 0;text-decoration:none;color:inherit;font-weight:600;line-height:1.3}" +
          ".rd-more-link:hover span,.rd-more-link:focus span{text-decoration:underline}" +
          ".rd-more-link img{flex:0 0 72px;width:72px;height:54px;object-fit:cover;border-radius:3px}";
        document.head.appendChild(css);
      }
    })
    .catch(function () { /* feed unavailable: leave the story exactly as it was */ });
})();
