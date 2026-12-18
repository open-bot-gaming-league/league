// New session: the button on Sessions and Your bots, and what it opens.
// A page puts <button type="button" data-new-session>New session</button> where it
// wants it, with this file and newsession.css; pressing it opens a dialog with two
// cards: New Bot Version (/table/bots/new: the prompt for the coach's coding agent)
// and Resubmit Bot Version, greyed until the account has a six-seat version on file.
// Resubmit: pick a version (newest first), see what it costs against the balance,
// and one Start, which goes to the new session's page. The size is 10,000 hands
// only. A Start carries a request key (session_start.py), made at the version's
// first Start and kept for that version (sessionStorage, so Back, closing the dialog
// and a reload keep it) until the answer is definite: a session's page, or a
// refusal. Every retry for that version sends it again, so a double press or a
// retry after a lost answer starts one session and charges once.
(function () {
  "use strict";
  var PRICE = 100;  // credits a 10,000-hand session costs (credits.SIZES; test_new_session.py checks)
  var SIX_SEAT = 2;  // the ABI a version must have to play a session (bots.RING; test_new_session.py checks)
  var REWARD = 1000;  // credits given each Pacific day the coach signs in (credits.REWARD; test_new_session.py checks)
  var dialog, versions = null, balance = null, pending = false, held = {};

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(n) { return Number(n).toLocaleString("en-US"); }
  function newKey() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    var b = new Uint8Array(16);
    crypto.getRandomValues(b);
    return Array.prototype.map.call(b, function (x) { return ("0" + x.toString(16)).slice(-2); }).join("");
  }
  // A version's request key: the one an unsettled start for it sent, else a new one,
  // kept until settle(). The server makes the session id from the account and the
  // key, so a key kept across a change of account starts nothing of the other's.
  function slot(v) { return "obgl-new-session:" + v.name + ":" + v.version; }
  function keyFor(v) {
    var k = held[slot(v)];
    try { k = k || sessionStorage.getItem(slot(v)); } catch (e) {}
    k = k || newKey();
    held[slot(v)] = k;
    try { sessionStorage.setItem(slot(v), k); } catch (e) {}
    return k;
  }
  function unsettled(v) {  // a key an earlier start of this version sent with no clear answer
    var k = v && held[slot(v)];
    try { k = k || (v && sessionStorage.getItem(slot(v))); } catch (e) {}
    return !!k;
  }
  function chosen() { return versions && versions[Number(dialog.querySelector("#ns-version").value)]; }
  function settle(v) {
    delete held[slot(v)];
    try { sessionStorage.removeItem(slot(v)); } catch (e) {}
  }
  function get(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (r) {
      return r.json().then(function (body) { return { status: r.status, body: body }; }, function () { return { status: r.status, body: {} }; });
    });
  }

  function build() {
    dialog = document.createElement("dialog");
    dialog.className = "ns";
    dialog.setAttribute("aria-labelledby", "ns-title");
    dialog.innerHTML =
      '<div class="ns-view" data-view="choose">' +
        '<h2 id="ns-title">New session</h2>' +
        '<a class="ns-card" id="ns-new" href="/table/bots/new"><b>New Bot Version</b>' +
          "<span>Your coding agent builds your bot and submits it. Its first session plays when the league accepts it.</span></a>" +
        '<button type="button" class="ns-card" id="ns-again" aria-disabled="true"><b>Resubmit Bot Version</b>' +
          "<span>A new session for a version you have on file: 10,000 hands.</span>" +
          '<span class="ns-why" id="ns-why">Looking for your versions&hellip;</span></button>' +
      "</div>" +
      '<div class="ns-view" data-view="again" hidden>' +
        '<h2 id="ns-again-title">Resubmit Bot Version</h2>' +
        '<label class="ns-field">Version <select id="ns-version"></select></label>' +
        '<p class="ns-line">10,000 hands, at new tables.</p>' +
        '<p class="ns-line" id="ns-money"></p>' +
        '<p class="ns-error" id="ns-error" role="alert"></p>' +
        '<div class="ns-row"><button type="button" class="link" id="ns-back">Back</button>' +
          '<button type="button" class="ns-start" id="ns-start">Start \u00B7 ' + PRICE + " credits</button></div>" +
      "</div>" +
      '<button type="button" class="ns-close" id="ns-close" aria-label="Close">\u00D7</button>';
    document.body.appendChild(dialog);
    var $ = function (id) { return dialog.querySelector("#" + id); };
    $("ns-close").onclick = function () { dialog.close(); };
    dialog.addEventListener("click", function (e) { if (e.target === dialog) dialog.close(); });  // the backdrop
    $("ns-again").onclick = function () { if (this.getAttribute("aria-disabled") !== "true") show("again"); };
    $("ns-back").onclick = function () { show("choose"); };
    $("ns-version").onchange = function () { $("ns-error").textContent = ""; money(); };
    $("ns-start").onclick = start;
  }

  function show(view) {
    dialog.querySelectorAll(".ns-view").forEach(function (v) { v.hidden = v.dataset.view !== view; });
    if (view === "again") {
      dialog.querySelector("#ns-error").textContent = "";
      money();
      dialog.querySelector("#ns-version").focus();
    } else {
      dialog.querySelector("#ns-again").focus();
    }
  }

  function money() {
    var line = dialog.querySelector("#ns-money"), start = dialog.querySelector("#ns-start");
    var short = balance != null && balance < PRICE, again = unsettled(chosen());
    line.classList.toggle("ns-short", short && !again);
    // An earlier start of this version had no clear answer: Start sends its key again, which
    // finds that session if it started and is not charged twice, so short or not it may go.
    line.textContent = again ? "Your last start of this version had no clear answer. Start again: it finds that session if it began, and charges at most once."
      : balance == null ? "This session: " + PRICE + " credits."
      : short ? "You have " + num(balance) + " credits; this session costs " + PRICE + ". You get " + num(REWARD) + " free credits each day you sign in to the league's site (Pacific time)."
      : "You have " + num(balance) + " credits. This session: " + PRICE + ". After: " + num(balance - PRICE) + ".";
    start.setAttribute("aria-disabled", (short && !again) || pending ? "true" : "false");
  }

  // What the dialog needs: the account's six-seat versions, newest first, and its balance.
  function load() {
    var again = dialog.querySelector("#ns-again"), why = dialog.querySelector("#ns-why");
    return Promise.all([get("/table/api/bots"), get("/table/site/api/header")]).then(function (got) {
      if (got[0].status === 401) { location.reload(); return; }
      balance = got[1].body && got[1].body.credits != null ? got[1].body.credits : null;
      if (got[0].status !== 200) {
        why.textContent = (got[0].body && got[0].body.error) || "Your versions could not be read.";
        return;
      }
      versions = (got[0].body.bots || []).filter(function (v) { return v.abi === SIX_SEAT; })
        .sort(function (a, b) { return b.created_at - a.created_at || (a.name < b.name ? -1 : 1); });
      if (!versions.length) {
        why.textContent = "Once a version of yours is on file.";
        return;
      }
      if (got[1].body.credits == null) {
        why.textContent = "Sessions are not started on this server.";
        return;
      }
      again.setAttribute("aria-disabled", "false");
      why.textContent = "";
      dialog.querySelector("#ns-version").innerHTML = versions.map(function (v, i) {
        var day = new Date(v.created_at * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
        return '<option value="' + i + '">' + esc(v.name) + " v" + v.version + " \u00B7 submitted " + esc(day) + "</option>";
      }).join("");
    }, function () { why.textContent = "Your versions could not be read."; });
  }

  function start() {
    var btn = dialog.querySelector("#ns-start"), err = dialog.querySelector("#ns-error");
    if (pending || btn.getAttribute("aria-disabled") === "true") return;
    var v = chosen();
    pending = true;
    btn.setAttribute("aria-disabled", "true");
    btn.textContent = "Starting\u2026";
    err.textContent = "";
    fetch("/table/sessions/api/new", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ bot: v.name, version: v.version, request: keyFor(v), size: 10000 }) }).then(function (r) {
      return r.json().then(function (body) { return { status: r.status, body: body }; }, function () { return { status: r.status, body: {} }; });
    }).then(function (got) {
      if (got.status === 200 && got.body.url) { settle(v); location.assign(got.body.url); return; }
      if (got.status === 401) { location.reload(); return; }
      // Refused (a 4xx): said in the server's words, and a new key for the next try. Else
      // (a 5xx) the start may have happened: the version keeps its key, so no try starts two.
      if (got.status >= 400 && got.status < 500) settle(v);
      err.textContent = got.body.error || "The league's server failed on this. Try again: it starts at most one session.";
      if (got.status !== 402) { done(); return; }
      get("/table/site/api/header").then(function (h) {  // short now: the balance as it is
        if (h.body && h.body.credits != null) balance = h.body.credits;
        done();
      }, done);
    }, function () {
      err.textContent = "The league could not be reached. Try again: it starts at most one session.";
      done();
    });
    function done() {
      pending = false;
      btn.textContent = "Start \u00B7 " + PRICE + " credits";
      money();
    }
  }

  function open() {
    if (!dialog) build();
    show("choose");
    dialog.showModal();
    load();
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-new-session]");
    if (b) open();
  });
})();
