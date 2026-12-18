// The league's header: the same on every page of the site (the session
// pages, Your bots, the tables, and the reading pages: landing,
// docs, news, legal; pages.render). Served by the league
// (account_web.py) at /table/site/league.js; the table pages get it from the
// league's proxy, which adds it to their <head>, so the tables' own pages
// stay the league's guests and know nothing of it.
//
// It puts <header class="league-header"> first in the body and marks the body
// "with-league-header" (a page lays itself out under the header with that), and the
// page's <html> too (league.css: the header stays at the top of the window as the
// page scrolls, and a link to a part of the page lands below it). What it
// shows: the league's mark, the nav (Sessions and Boards when the league has
// session pages, the six-seat table when it has one, and, signed in, Your bots,
// not at a phone's width), the
// account's last 7 days and latest session (the session list's recent), who is
// signed in, Feedback, and Sign out; signed out, the nav, Feedback and Sign
// in. The script tag's data-here names the page it is on.
// Feedback opens a box under the header: what is typed there is sent, with
// the page's address, to /table/site/api/feedback (feedback.py), signed in
// or not. The pages without the header link the feedback page instead,
// whose box is open (data-here "feedback") and names the page in its ?from=.
// Keys pressed on it are its own: the tables' key handlers leave them alone.
// Sessions and the stats show only where the league has session pages.
(function () {
  "use strict";
  var SITE = "/table/site/api/header";
  var LIST = "/table/sessions/api/list";
  var READ = 200;  // the sessions the list reads for the stats (session_web.RECENT_READ): past it, recent.partial
  var SESSIONS = "/table/sessions";
  var REFRESH_MS = 60000;  // the stats, while the page is open (a session page sends its own list as it polls)
  var here = (document.currentScript && document.currentScript.dataset.here) || "";
  var head = null, site = null, guest = null, list = null;  // guest: signed out, {signIn, nav}

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(x, d) { return Number(x).toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 }); }
  function signed(x, d) { return (x >= 0 ? "+" : "\u2212") + num(Math.abs(x), d); }
  function cls(x) { return x >= 0 ? "lg-pos" : "lg-neg"; }

  function link(key, href, label) {
    return '<a data-key="nav-' + key + '" href="' + href + '"' + (here === key ? ' class="lg-here" aria-current="page"' : "") + ">" + label + "</a>";
  }

  // The header is one line at every width: it never scrolls or wraps. What doesn't fit is left out, in this
  // order (the first left out first), until the line fits: the account's name, the session stats, then the
  // short labels (no "OBGL" beside the mark, no "table", Feedback and Sign out as icons), then the links.
  // The mark and Sign in / Sign out always stay.
  var CUT = [".lg-who", ".lg-stat:not(.lg-credits)", "compact", '[data-key="nav-bots"]', '[data-key="nav-boards"]',
    '[data-key="nav-sessions"]', ".lg-credits", '[data-key="nav-ring"]', "#league-feedback-open", '[data-key="nav-docs"]'];
  function fit() {
    head.classList.remove("lg-compact");
    head.querySelectorAll(".lg-cut").forEach(function (e) { e.classList.remove("lg-cut"); });
    for (var i = 0; i < CUT.length && head.scrollWidth > head.clientWidth; i++) {
      if (CUT[i] === "compact") head.classList.add("lg-compact");
      else head.querySelectorAll(CUT[i]).forEach(function (e) { e.classList.add("lg-cut"); });
    }
  }

  // The 7-day bb/100 and the latest session: the session list's first page's recent (the server's sums
  // over every session of the week, not only the page's rows).
  function stats(recent) {
    var last = recent.latest;
    var latest = last ? '<a data-key="latest" class="' + cls(last.net_bb) + '" href="' + SESSIONS + "/" + encodeURIComponent(last.id) + '">' +
      signed(last.net_bb) + " bb</a>" : "\u2014";
    return '<div class="lg-stat"><span class="lg-k">7-day bb/100</span><span class="lg-v">' +
      (recent.hands ? '<span class="' + cls(recent.net_bb) + '">' + signed(recent.net_bb / recent.hands * 100, 1) + "</span>" : "\u2014") +
      (recent.partial ? '<span class="lg-partial" title="from your newest ' + READ + ' sessions only">*</span>' : "") + "</span></div>" +
      '<div class="lg-stat"><span class="lg-k">Latest session</span><span class="lg-v" id="league-latest">' + latest + "</span></div>";
  }

  // The header is built once; each part is redrawn only when its text
  // changes, and a control that had the keyboard's focus has it again after
  // (a redraw replaces the part's nodes).
  var PARTS = ["brand", "nav", "stats", "credits", "feedback", "me"];
  var FEEDBACK = "/table/site/api/feedback";
  var FEEDBACK_MAX = 4000;  // characters (feedback.py)
  function build() {
    head = document.createElement("header");
    head.className = "league-header";
    head.id = "league-header";
    head.innerHTML = PARTS.map(function (p) {
      return (p === "feedback" ? '<span class="lg-spacer"></span>' : "") + '<span class="lg-part" data-part="' + p + '"></span>';
    }).join("") + box();
    document.body.insertBefore(head, document.body.firstChild);
    document.body.classList.add("with-league-header");
    document.documentElement.classList.add("with-league-header");  // links to a part of the page land below the header (league.css)
    addEventListener("resize", fit);
    if (document.fonts) document.fonts.ready.then(fit);  // a font that loads late changes the widths
  }
  function put(part, html) {
    var el = head.querySelector('[data-part="' + part + '"]');
    if (el.dataset.drawn === html) return;
    var had = document.activeElement, key = had && el.contains(had) ? had.getAttribute("data-key") : null;
    el.innerHTML = html;
    el.dataset.drawn = html;
    var again = key && el.querySelector('[data-key="' + key + '"]');
    if (again) again.focus();
  }

  function draw() {
    if (!head) build();
    var nav = site ? site.nav : guest ? guest.nav || {} : {};
    var who = site && site.account ? site.account.name : "";
    put("brand", '<a class="lg-brand" data-key="brand" aria-label="OBGL" href="/">' +
      '<span class="lg-mark" aria-hidden="true"></span><span class="lg-name">OBGL</span></a>');
    put("nav", "<nav>" + (nav.sessions ? link("sessions", SESSIONS + "/", "Sessions") : "") +
      (nav.boards ? link("boards", "/table/boards/", "Boards") : "") +
      (nav.ring ? link("ring", "/table/ring/", 'Live<span class="lg-long"> Table</span>') : "") +
      (site ? link("bots", "/table/bots/", "Your bots") : "") +  // signed in only
      link("docs", "/docs/", "Docs") + "</nav>");
    put("stats", list && list.recent ? stats(list.recent) : "");
    // The account's compute credits, where sessions are queued here: what a session costs comes out of it.
    put("credits", site && site.credits != null ? '<div class="lg-stat lg-credits" title="Your compute credits"><span class="lg-k">Credits</span>' +
      '<span class="lg-v" id="league-credits">' + num(site.credits) + "</span></div>" : "");
    put("feedback", '<button type="button" id="league-feedback-open" data-key="feedback" title="Feedback" aria-expanded="' +
      (open() ? "true" : "false") + '" aria-controls="league-feedback"><span class="lg-fb-icon" aria-hidden="true"></span>' +
      '<span class="lg-fb-word">Feedback</span></button>');
    put("me", site ? '<span class="lg-who" title="' + esc(who) + '">' + esc(who) + "</span>" +
      '<button type="button" id="league-signout" data-key="signout" aria-label="Sign out" title="Sign out" data-href="' + esc(site.signOut) + '">' +
      '<span class="lg-out-icon" aria-hidden="true"></span><span class="lg-out-word">Sign out</span></button>' :
      guest && guest.signIn ? '<a class="lg-signin" id="league-signin" data-key="signin" href="' + esc(guest.signIn) + '">Sign in</a>' : "");
    fit();
  }

  function get(path) {
    return fetch(path, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error(path + ": " + r.status);
      return r.json();
    });
  }

  function refresh() {
    if (site && site.credits != null) get(SITE).then(function (s) { site = s; draw(); }, function () {});
    if (!site || !site.nav.sessions) return;
    get(LIST).then(function (l) { list = l; draw(); }, function () {});
  }

  // ---- Feedback -------------------------------------------------------------
  // The box is inside the header, so the tables' key handlers leave its keys alone.
  function box() {
    return '<div class="lg-feedback" id="league-feedback" role="dialog" aria-label="Feedback" hidden>' +
      '<label for="league-feedback-text">Tell us what you think, what broke, or what you wish this page did.</label>' +
      '<textarea id="league-feedback-text" rows="5" maxlength="' + FEEDBACK_MAX + '"></textarea>' +
      '<p class="lg-fb-note">Sent with this page\'s address, and your account if you are signed in.</p>' +
      '<div class="lg-fb-row"><span class="lg-fb-status" id="league-feedback-status" role="status"></span>' +
      '<button type="button" id="league-feedback-cancel">Close</button>' +
      '<button type="button" id="league-feedback-send">Send</button></div></div>';
  }
  function panel() { return document.getElementById("league-feedback"); }
  function open() { return !!panel() && !panel().hidden; }
  function show(on) {
    panel().hidden = !on;
    var b = document.getElementById("league-feedback-open");
    if (b) b.setAttribute("aria-expanded", on ? "true" : "false");
    if (on) document.getElementById("league-feedback-text").focus();
    else if (b && here !== "feedback") b.focus();
  }
  function status(text) { document.getElementById("league-feedback-status").textContent = text; }
  // The page the feedback is about: this one, or on the feedback page the one it was opened from.
  function about() {
    if (here !== "feedback") return location.href;
    var from = new URLSearchParams(location.search).get("from") || "";
    return from.charAt(0) === "/" && from.charAt(1) !== "/" ? location.origin + from : "";
  }
  function send() {
    var text = document.getElementById("league-feedback-text"), go = document.getElementById("league-feedback-send");
    if (!text.value.trim()) { status("Write something first."); text.focus(); return; }
    go.disabled = true;
    status("Sending\u2026");
    fetch(FEEDBACK, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
                      body: JSON.stringify({ text: text.value, page: about() }) })
      .then(function (r) {
        if (r.ok) { text.value = ""; status("Thanks: sent."); return; }
        return r.json().then(function (b) { status(b.error || "Not sent (" + r.status + ")."); },
                             function () { status("Not sent (" + r.status + ")."); });
      }, function () { status("Not sent: no connection. Try again."); })
      .then(function () { go.disabled = false; text.focus(); });
  }
  document.addEventListener("click", function (e) {
    var t = e.target.closest ? e.target : null;
    if (!t) return;
    if (t.closest("#league-feedback-open")) { status(""); show(!open()); }
    else if (t.closest("#league-feedback-cancel")) {
      // the page it came from: back, which keeps that page as it was (a sign-in in progress), else its address
      if (here === "feedback") { if (history.length > 1) history.back(); else location.href = about() || "/"; }
      else show(false);
    }
    else if (t.closest("#league-feedback-send")) send();
  });
  document.addEventListener("keydown", function (e) {
    if (e.key === "Escape" && open() && panel().contains(e.target)) show(false);
  });

  document.addEventListener("click", function (e) {
    var out = e.target.closest && e.target.closest("#league-signout");
    if (!out) return;
    // Signed out: this same page asks for sign-in again (and comes back here).
    fetch(out.dataset.href, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" })
      .catch(function () {}).then(function () { location.reload(); });
  });
  // A session page that polls its list hands it on, so the stats follow it without a second poll.
  addEventListener("obgl:sessions", function (e) { list = e.detail; draw(); });

  function start() {
    draw();
    if (here === "feedback") show(true);
    fetch(SITE, { credentials: "same-origin" }).then(function (r) {
      return r.json().then(function (b) {
        if (r.ok) {
          site = b;
          draw();
          if (!list) refresh();
          setInterval(refresh, REFRESH_MS);
        } else if (r.status === 401) {  // signed out: the nav, and Sign in
          guest = b;
          draw();
        }
      });
    }).catch(function () {});
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
