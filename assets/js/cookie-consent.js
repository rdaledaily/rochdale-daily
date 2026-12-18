/* Rochdale Daily cookie consent and homepage enhancements. */
(function () {
  "use strict";

  var KEY = "rd-cookie-choice";
  // Legacy "optional-accepted" predates separate choices. It was an "Accept"
  // click covering analytics, so it counts as analytics consent (not as
  // remembering visits, which it never covered). Restored 18 Dec 2026: PR #304
  // had made it grant nothing, which silently switched off measurement for
  // every reader who had already said yes.
  var LEGACY_ACCEPTED = "optional-accepted";
  var BOTH = "both-v2";
  var ANALYTICS = "analytics-v2";
  var RETURNS = "returns-v2";
  var DECLINED = "essential-only";
  /* Bump this EVERY time editorial-theme.css or any script loaded through
     addStyle/addScript changes. The version rides on the URL as ?v=, so a
     browser that cached the previous copy is forced to fetch the new one.
     It was left at -1 through several stylesheet uploads on 10 Sep, so a
     browser that visited in the morning could keep serving that morning's
     stylesheet -- without the river or filter-bar rules -- all day. */
  var ASSET_VERSION = "20261218-ahrefs-restored";

  function read() {
    var value = null;
    try { value = window.localStorage.getItem(KEY); } catch (error) { return null; }
    if (value === LEGACY_ACCEPTED) {
      value = ANALYTICS;
      try { window.localStorage.setItem(KEY, ANALYTICS); } catch (error) { /* keep in memory */ }
    }
    return value;
  }

  var choice = read();
  function decided() {
    return [DECLINED, ANALYTICS, RETURNS, BOTH].indexOf(choice) !== -1;
  }
  window.rdCookieConsent = function () { return choice === BOTH || choice === ANALYTICS; };
  window.rdPersonalisationConsent = function () { return choice === BOTH || choice === RETURNS; };

  // Analytics and remembering visits are independent. A newsletter subscription
  // or an explicit request to remember a ward grants neither.
  var GA_ID = "G-FGW8TMCXBD";
  var analyticsLoaded = false;

  function loadAnalytics() {
    if (analyticsLoaded || !window.rdCookieConsent()) return;
    // Never load analytics on lookup or account links carrying private data.
    if (/[?&](?:postcode|email|token|key|password|q|query|search|code|address)=/i.test(location.search)) return;
    analyticsLoaded = true;
    window["ga-disable-" + GA_ID] = false;
    window.dataLayer = window.dataLayer || [];
    window.gtag = window.gtag || function () { window.dataLayer.push(arguments); };
    window.gtag("js", new Date());
    window.gtag("config", GA_ID, {
      allow_google_signals: false,
      allow_ad_personalization_signals: false,
      page_location: location.origin + location.pathname,
      page_referrer: document.referrer.split(/[?#]/)[0]
    });
    var script = document.createElement("script");
    script.async = true;
    script.src = "https://www.googletagmanager.com/gtag/js?id=" + GA_ID;
    script.setAttribute("data-rd-analytics", GA_ID);
    document.head.appendChild(script);
    // Ahrefs Web Analytics is cookieless and is added to every page by
    // functions/_middleware.js (HEAD_SNIPPETS), so it is not loaded here.
  }

  /* Reader actions that build return visits, recorded as GA4 events so they
     can be marked as key events (Admin > Events > "Mark as key event").
     GA had 0 key events on 28 Oct 2026, so none of what brings a reader back
     could be measured. Nothing is sent without analytics consent: gtag only
     exists after loadAnalytics(), and ga-disable stops it on withdrawal. */
  function track(name, params) {
    if (!window.rdCookieConsent() || !analyticsLoaded || typeof window.gtag !== "function") return;
    try { window.gtag("event", name, params || {}); } catch (error) { /* no-op */ }
  }
  window.rdTrack = track;
  document.addEventListener("rd:newsletter-saved", function () {
    track("newsletter_signup", { page_type: pageType() });
  });
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form || !form.id) return;
    if (/comment/i.test(form.id + " " + form.className)) track("comment_submit", { page_type: pageType() });
  }, true);
  document.addEventListener("click", function (event) {
    var el = event.target && event.target.closest ? event.target.closest("a, button") : null;
    if (!el) return;
    if (el.matches("[data-share]")) {
      track("share", { method: el.getAttribute("data-share"), content_type: "article" });
    } else if (el.closest(".read-next, .next-bar")) {
      track("read_next_click", { link_url: (el.getAttribute("href") || "").split(/[?#]/)[0] });
    } else if (/facebook\.com\/1240511409139789/.test(el.getAttribute("href") || "")) {
      track("facebook_follow_click", { page_type: pageType() });
    } else if (/\/news-alerts|\/my-rochdale/.test(el.getAttribute("href") || "")) {
      track("return_tool_click", { link_url: (el.getAttribute("href") || "").split(/[?#]/)[0] });
    }
  }, true);
  function pageType() {
    var path = window.location.pathname;
    if (path === "/" || /^\/index(?:\.html)?$/.test(path)) return "home";
    if (path.indexOf("/articles/") === 0) return "article";
    return "other";
  }

  /* Withdrawing consent must take effect at once, not on the next visit: stop
     any further hits on this page and remove the cookies Analytics set. */
  function stopAnalytics() {
    window["ga-disable-" + GA_ID] = true;
    var host = window.location.hostname;
    var domains = ["", host, "." + host, "." + host.replace(/^www\./, "")];
    var cookies;
    try { cookies = document.cookie; } catch (error) { return; }
    cookies.split(";").forEach(function (pair) {
      var name = pair.split("=")[0].trim();
      if (name !== "_ga" && name.indexOf("_ga_") !== 0) return;
      domains.forEach(function (domain) {
        document.cookie = name + "=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/" +
          (domain ? "; domain=" + domain : "");
      });
    });
  }

  function build() {
    var banner = document.getElementById("cookie-banner") || document.createElement("div");
    banner.className = "cookie";
    banner.id = "cookie-banner";
    banner.setAttribute("role", "region");
    banner.setAttribute("aria-label", "Cookie choices");
    banner.style.maxHeight = "80vh";
    banner.style.overflowY = "auto";
    banner.innerHTML =
      '<div class="wrap cookie-row"><div>' +
      '<p>May we remember visits on this device to highlight new stories and use Google Analytics to measure readership? <a style="color:inherit;text-decoration:underline" href="/privacy#cookies">Privacy</a></p>' +
      '<details id="cookie-options" style="font-size:14px;margin-top:6px"><summary style="cursor:pointer">Choose separately</summary>' +
      '<label style="display:block;padding:6px 0"><input type="checkbox" id="cookie-returns"> Remember visits for new stories and newsletter prompts</label>' +
      '<label style="display:block;padding:6px 0"><input type="checkbox" id="cookie-stats"> Analytics cookies and readership measurement</label>' +
      '<button type="button" id="cookie-save" class="cookie-decline">Save choices</button></details></div>' +
      '<div class="cookie-actions"><button class="cookie-decline" id="cookie-decline" type="button">Essential only</button>' +
      '<button class="cookie-accept" id="cookie-accept" type="button">Accept all</button></div></div>';
    if (!banner.parentNode) document.body.appendChild(banner);
    return banner;
  }

  function addStyle(href) {
    var existing = document.querySelector('link[data-rd-asset="' + href + '"]');
    // Shared CSS revalidates on every navigation. Changing a linked sheet's
    // URL here makes the browser download it a second time.
    if (existing) return;
    var style = document.createElement("link");
    style.rel = "stylesheet";
    style.href = href + "?v=" + ASSET_VERSION;
    style.setAttribute("data-rd-asset", href);
    document.head.appendChild(style);
  }

  function addScript(src, onError) {
    if (document.querySelector('script[data-rd-asset="' + src + '"]')) return;
    var script = document.createElement("script");
    script.src = src + "?v=" + ASSET_VERSION;
    script.defer = true;
    script.setAttribute("data-rd-asset", src);
    if (typeof onError === "function") script.addEventListener("error", onError);
    document.body.appendChild(script);
  }

  function loadEditorialTheme() {
    /* Homepage and generated article pages currently carry different generations
       of inline CSS. This shared final layer gives both the same publication
       system without touching the breaking/traffic ticker implementation. */
    if (document.getElementById("news-grid") || document.querySelector(".article-main")) {
      addStyle("/assets/css/editorial-theme.css");
    }
  }

  function upgradeTrustPage() {
    var main = document.querySelector("main.trust-wrap");
    if (!main) return;

    addStyle("/assets/css/trust-pages.css");
    document.body.classList.add("trust-newspaper-body");

    /* The header used to be rebuilt here into a gold wordmark bar with a black
       nav -- a second masthead that made the trust pages look like a different
       site. The standard masthead in the page is kept. The footer is still
       normalised, because these pages carry an inline black footer. */
    var footer = document.querySelector("body > footer");
    if (footer) {
      footer.className = "trust-newspaper-footer";
      footer.removeAttribute("style");
      footer.innerHTML =
        '<div class="trust-newspaper-footer__inner">' +
          '<strong>Rochdale Daily</strong> — independent local news for the Rochdale borough.' +
          '<div class="trust-newspaper-footer__links">' +
            '<a href="/about">About</a>' +
            '<a href="/editor">The editor</a>' +
            '<a href="/editorial-standards">Editorial standards</a>' +
            '<a href="/corrections-and-complaints">Corrections &amp; complaints</a>' +
            '<a href="/contact">Contact</a>' +
            '<a href="https://www.google.com/preferences/source?q=rochdaledaily.co.uk" target="_blank" rel="noopener">Prefer us on Google</a>' +
            '<a href="/privacy">Privacy</a>' +
            '<a href="#" data-cookie-settings>Cookie settings</a>' +
            '<a href="/terms">Terms</a>' +
            '<a href="/accessibility">Accessibility</a>' +
          '</div>' +
        '</div>';
    }
  }

  function pollLoadError() {
    /* Same rule as the poll script itself: if there is nothing to show, show
       nothing. Readers do not need to know a poll module failed to load. */
    var poll = document.getElementById("community-poll");
    if (poll && poll.parentNode) poll.parentNode.removeChild(poll);
  }

  function loadHomepageEnhancements() {
    if (!document.getElementById("news-grid")) return;
    addStyle("/assets/css/community-poll.css");
    addScript("/assets/js/homepage-ui.js");

    var anchor = document.getElementById("news-by-ward")
      || (document.getElementById("latest-news-title") && document.getElementById("latest-news-title").closest("section"));
    if (!anchor || document.getElementById("community-poll")) return;
    var section = document.createElement("section");
    section.id = "community-poll";
    section.setAttribute("aria-label", "Rochdale Daily community poll");
    section.hidden = true;  /* revealed by the poll script only when a poll is live */
    anchor.insertAdjacentElement("afterend", section);
    addScript("/assets/js/community-poll-v2.js", pollLoadError);

    window.setTimeout(function () {
      var current = document.getElementById("community-poll");
      if (current && current.hidden) pollLoadError();
    }, 15000);
  }

  function addNewsAlertsLink() {
    /* Article pages are generated separately. Add the public opt-in link to
       their existing navigation, without changing a single article file. */
    var list = document.querySelector(".primary-nav .nav-list");
    if (!list || list.querySelector('a[href="/news-alerts"]')) return;
    var item = document.createElement("li");
    var link = document.createElement("a");
    link.href = "/news-alerts";
    link.textContent = "News alerts";
    item.appendChild(link);
    list.appendChild(item);
  }

  function init() {
    loadEditorialTheme();
    upgradeTrustPage();
    var banner = build();
    var accept = document.getElementById("cookie-accept");
    var decline = document.getElementById("cookie-decline");

    var options = document.getElementById("cookie-options");
    var stats = document.getElementById("cookie-stats");
    var returns = document.getElementById("cookie-returns");
    var opener = null;

    function apply(next) {
      var reload = analyticsLoaded && next !== BOTH && next !== ANALYTICS;
      choice = next;
      stats.checked = window.rdCookieConsent();
      returns.checked = window.rdPersonalisationConsent();
      options.open = false;
      banner.classList.toggle("show", !decided());
      if (stats.checked) loadAnalytics();
      else if (reload || next === DECLINED || next === RETURNS) stopAnalytics();
      if (!returns.checked) {
        // Clear old unconsented visit data without reading it. Leave requested
        // settings such as the saved ward, sound switch and subscriptions alone.
        try {
          ["rd_last_visit", "rd_prev_visit", "rd_visit_days", "rd_new_story_seen_v1"].forEach(function (key) {
            window.localStorage.removeItem(key);
          });
        } catch (error) { /* unavailable storage */ }
        try {
          ["rd_visit_count", "rd_newsletter_prompted", "rd_new_story_alerted_v1"].forEach(function (key) {
            window.sessionStorage.removeItem(key);
          });
          for (var i = window.sessionStorage.length - 1; i >= 0; i--) {
            var key = window.sessionStorage.key(i);
            if (key && key.indexOf("rd_read_next_closed:") === 0) window.sessionStorage.removeItem(key);
          }
        } catch (error) { /* unavailable storage */ }
      }
      window.dispatchEvent(new CustomEvent("rd:consent", {
        detail: { analytics: stats.checked, personalisation: returns.checked }
      }));
      // Removing an executed script does not detach its listeners. Reload only
      // when withdrawing measurement on a page that actually loaded the tags.
      if (reload) window.location.reload();
    }

    function close(next) {
      try { window.localStorage.setItem(KEY, next); }
      catch (error) {
        // A failed update must never leave an old opt-in on the next page.
        try { window.localStorage.removeItem(KEY); } catch (ignored) {}
      }
      apply(next);
      if (opener) opener.focus();
      opener = null;
    }

    function open(event) {
      event.preventDefault();
      opener = event.currentTarget;
      banner.classList.add("show");
      options.open = true;
      decline.focus();
    }

    accept.addEventListener("click", function () { close(BOTH); });
    decline.addEventListener("click", function () { close(DECLINED); });
    document.getElementById("cookie-save").addEventListener("click", function () {
      close(stats.checked ? (returns.checked ? BOTH : ANALYTICS) : (returns.checked ? RETURNS : DECLINED));
    });
    var links = [].slice.call(document.querySelectorAll("[data-cookie-settings]"));
    var byId = document.getElementById("cookie-settings-link");
    if (byId && links.indexOf(byId) === -1) links.push(byId);
    links.forEach(function (link) { link.addEventListener("click", open); });

    apply(read());
    function sync() {
      var next = read();
      if (next !== choice) apply(next);
    }
    window.addEventListener("storage", function (event) {
      if (event.key === KEY || event.key === null) sync();
    });
    window.addEventListener("pageshow", function (event) { if (event.persisted) sync(); });
    loadHomepageEnhancements();
    addNewsAlertsLink();
    addScript("/assets/js/reader-growth.js");
    /* The in-article newsletter box, on every article page old and new. */
    if (document.querySelector(".article-main .article-copy")) addScript("/assets/js/article-signup.js");
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

