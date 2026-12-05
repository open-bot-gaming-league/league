// The league's header: the same on every page of the site (the session
// pages, the six-seat table, the heads-up table). Served by the league
// (site_web.py) at /table/site/league.js; the table pages get it from the
// league's proxy, which adds it to their <head>, so the tables' own pages
// stay the league's guests and know nothing of it.
//
// It puts <header class="league-header"> first in the body and marks the body
// "with-league-header" (a page lays itself out under the header with that). What it
// shows: the league's mark, the nav (Sessions when the league has session
// pages, the six-seat table when it has one, the heads-up table), the
// account's last 7 days and latest session (from the session list), who is
// signed in, and Sign out. The script tag's data-here names the page it is on.
(function () {
  "use strict";
  var SITE = "/table/site/api/header";
  var LIST = "/table/sessions/api/list";
  var SESSIONS = "/table/sessions";
  var REFRESH_MS = 60000;  // the stats, while the page is open (a session page sends its own list as it polls)
  var here = (document.currentScript && document.currentScript.dataset.here) || "";
  var head = null, site = null, list = null;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(x, d) { return Number(x).toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 }); }
  function signed(x, d) { return (x >= 0 ? "+" : "\u2212") + num(Math.abs(x), d); }
  function cls(x) { return x >= 0 ? "lg-pos" : "lg-neg"; }
  function playing(s) { return s.state === "running" || s.state === "ending"; }

  function link(key, href, label) {
    return '<a data-key="nav-' + key + '" href="' + href + '"' + (here === key ? ' class="lg-here" aria-current="page"' : "") + ">" + label + "</a>";
  }

  // The 7-day bb/100 and the latest session, from the account's session list.
  function stats(rows) {
    var week = Date.now() - 7 * 86400e3;
    var recent = rows.filter(function (s) { return s.state === "done" && Date.parse(s.started) >= week; });
    var hands = recent.reduce(function (a, s) { return a + s.hands; }, 0);
    var net = recent.reduce(function (a, s) { return a + s.net_bb; }, 0);
    var live = rows.filter(playing)[0];
    var latest = live
      ? '<a class="lg-live" href="' + SESSIONS + "/" + encodeURIComponent(live.id) + '"><span class="lg-dot"></span>' +
        num(live.hands) + " hands \u00B7 " + num(live.hz) + " Hz \u00B7 " + Math.round(100 * live.progress) + "%</a>"
      : rows.length ? '<a class="' + cls(rows[0].net_bb) + '" href="' + SESSIONS + "/" + encodeURIComponent(rows[0].id) + '">' +
        signed(rows[0].net_bb) + " bb</a>" : "\u2014";
    return '<div class="lg-stat"><span class="lg-k">7-day bb/100</span><span class="lg-v">' +
      (hands ? '<span class="' + cls(net) + '">' + signed(net / hands * 100, 1) + "</span>" : "\u2014") + "</span></div>" +
      '<div class="lg-stat"><span class="lg-k">Latest session</span><span class="lg-v" id="league-latest">' + latest + "</span></div>";
  }

  function draw() {
    if (!head) {
      head = document.createElement("header");
      head.className = "league-header";
      head.id = "league-header";
      document.body.insertBefore(head, document.body.firstChild);
      document.body.classList.add("with-league-header");
    }
    var nav = site ? site.nav : {};
    var who = site && site.account ? site.account.name : "";
    var html = '<a class="lg-brand" href="' + (nav.sessions ? SESSIONS + "/" : "/table/") + '"><span class="lg-mark">OB</span><span class="lg-name">OBGL</span></a>' +
      "<nav>" + (nav.sessions ? link("sessions", SESSIONS + "/", "Sessions") : "") +
      (nav.ring ? link("ring", "/table/ring/", 'Six-seat<span class="lg-long"> table</span>') : "") +
      link("hu", "/table/", 'Heads-up<span class="lg-long"> table</span>') + "</nav>" +
      (list ? stats(list.sessions) : "") +
      '<span class="lg-spacer"></span>' +
      (site ? '<span class="lg-who" title="' + esc(who) + '">' + esc(who) + "</span>" +
        '<button type="button" id="league-signout" data-href="' + esc(site.signOut) + '">Sign out</button>' : "");
    if (head.dataset.drawn !== html) { head.innerHTML = html; head.dataset.drawn = html; }
  }

  function get(path) {
    return fetch(path, { credentials: "same-origin" }).then(function (r) {
      if (!r.ok) throw new Error(path + ": " + r.status);
      return r.json();
    });
  }

  function refresh() {
    if (!site || !site.nav.sessions) return;
    get(LIST).then(function (l) { list = l; draw(); }, function () {});
  }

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
    get(SITE).then(function (s) {
      site = s;
      draw();
      if (!list) refresh();
      setInterval(refresh, REFRESH_MS);
    }, function () {});
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
