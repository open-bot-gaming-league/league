// New Bot Version and New session: the buttons on Sessions and Your bots, and the dialog
// they open. A page puts <button type="button" data-new-bot> and <button type="button"
// data-new-session> where it wants them (a version's own New session carries
// data-bot="NAME" data-version="N", N the league's own count of that bot's versions),
// with this file and newsession.css.
//
// New Bot Version asks for the division (Beginner or League), the bot's name (its most
// recent bot's) and its version number (that bot's highest, the patch one up), then
// shows the prompt for the coach's coding agent, with a submit key minted for it
// (POST /table/api/submit-key, submit_keys.py): the agent builds the bot and submits it
// under that name and number, and its first session plays when the league accepts it.
//
// New session plays a version on file again: the one its row names (shown, not chosen),
// or one picked from the list (newest first). It says what it costs against the balance,
// and Start goes to the new session's page. The size is 10,000 hands only. A Start
// carries a request key (session_start.py), made at the version's first Start and kept
// for that version (sessionStorage, so Back, closing the dialog and a reload keep it)
// until the answer is definite: a session's page, or a refusal. Every retry for that
// version sends it again, so a double press or a retry after a lost answer starts one
// session and charges once.
(function () {
  "use strict";
  var PRICE = 100;  // credits a 10,000-hand session costs (credits.SIZES; test_new_session.py checks)
  var SIX_SEAT = 2;  // the ABI a version must have to play a session (bots.RING; test_new_session.py checks)
  var REWARD = 1000;  // credits given each Pacific day the coach signs in (credits.REWARD; test_new_session.py checks)
  var NAME = /^[a-z0-9][a-z0-9-]{0,31}$/;  // a bot's name (bots.NAME; test_new_session.py checks)
  var SEMVER = /^(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})$/;  // a version's number (bots.SEMVER; test_new_session.py checks)
  var DIVISIONS = { beginner: "Beginner", league: "League" };
  var dialog, versions = null, filed = [], latest = {}, balance = null, starting = false, minting = null, held = {}, fixed = null, edited = false, mode = "bot";
  // Each opening of the dialog is one draft: an answer that comes back for an earlier one (a key
  // minted after its dialog was closed, versions read for an older press) is dropped.
  var draft = 0;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(n) { return Number(n).toLocaleString("en-US"); }
  function $(id) { return dialog.querySelector("#" + id); }
  function label(v) { return v.name + " v" + (v.semver || v.version); }  // as Your bots shows it: a version filed before numbers by its count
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
  function settle(v) {
    delete held[slot(v)];
    try { sessionStorage.removeItem(slot(v)); } catch (e) {}
  }
  function chosen() { return fixed || (versions && versions[Number($("ns-version").value)]); }
  function get(url) {
    return fetch(url, { credentials: "same-origin", headers: { Accept: "application/json" } }).then(function (r) {
      return r.json().then(function (body) { return { status: r.status, body: body }; }, function () { return { status: r.status, body: {} }; });
    });
  }

  // Version numbers: [major, minor, patch]. A version filed before numbers were asked for
  // has none (no semver).
  function parts(s) { var m = SEMVER.exec(s || ""); return m ? [+m[1], +m[2], +m[3]] : null; }
  function next(name) {  // the name's highest version number (the league's latest), the patch one up; 1.0.0 for a bot with none
    var top = Object.prototype.hasOwnProperty.call(latest, name) && parts(latest[name]);
    return top ? top[0] + "." + top[1] + "." + (top[2] + 1) : "1.0.0";
  }

  // The prompt for the coach's coding agent: {BASE} this server's address, {KEY} the
  // submit key, {NAME}, {SEMVER} and {DIVISION} what the dialog asked.
  var PROMPT = [
    "Build me a poker bot for the Open Bot Gaming League and submit it as {NAME} version {SEMVER}, in the {DIVISION_WORD} division.",
    "",
    "1. Read {BASE}/docs/SDK.md and follow its \"For your coding agent\" section, steps 1 to 4: get the league's code, start my bot from Bass (or from {NAME}'s last version if we have one), build it as a six-seat bot, and try it if this computer can.",
    "",
    "2. Leave out step 5 (the program token). To submit, use this submit key instead. It submits one version of my bot in the next hour, and nothing else:",
    "",
    "   {KEY}",
    "",
    "3. Submit with it from poker/engine, with the key in the command's environment only. Don't save it in a file, print it, or put it in a commit:",
    "",
    "   OBGL_TABLE={BASE}/table/ OBGL_TOKEN={KEY} go run ./sdk/cmd/bot submit -name {NAME} -version {SEMVER} -wasm {NAME}.wasm -division {DIVISION}",
    "",
    "4. If the league rejects the bot, fix what it says and run the same command again: the key works until a version is accepted, or the hour is up.",
    "",
    "5. When it is accepted, tell me in plain words. It then plays its first session (10,000 hands, " + PRICE + " of my credits), and I'll watch it on Sessions."
  ].join("\n");
  function prompt(key, name, semver, division) {
    var fill = { BASE: location.origin, KEY: key, NAME: name, SEMVER: semver, DIVISION: division, DIVISION_WORD: DIVISIONS[division] };
    return PROMPT.replace(/\{([A-Z_]+)\}/g, function (all, k) { return k in fill ? fill[k] : all; });
  }

  function build() {
    dialog = document.createElement("dialog");
    dialog.className = "ns";
    dialog.setAttribute("aria-labelledby", "ns-title");
    dialog.innerHTML =
      // The wizard's first page. New Bot Version: what the agent will submit, asked. New
      // Session: the same page with the version fixed (its row's, or one picked from the list).
      '<form class="ns-view" data-view="bot" novalidate>' +
        '<h2 id="ns-title">New Bot Version</h2>' +
        '<p class="ns-line" id="ns-none" hidden><span id="ns-none-why"></span> <button type="button" class="link" id="ns-to-bot">New Bot Version</button> gives your agent the prompt to build and submit one.</p>' +
        '<div id="ns-fields">' +
        '<fieldset class="ns-division" id="ns-divisions"><legend>Division</legend>' +
          '<label class="ns-pick"><input type="radio" name="ns-division" value="beginner" id="ns-beginner"><b>Beginner</b>' +
            "<span>Your bot plays the five beginner fish.</span></label>" +
          '<label class="ns-pick"><input type="radio" name="ns-division" value="league" id="ns-league"><b>League</b>' +
            "<span>Your bot plays bots other coaches entered in League, and for 7 days defends in their sessions. Can't be withdrawn.</span></label>" +
        "</fieldset>" +
        '<label class="ns-field" id="ns-choose" hidden>Version <select id="ns-version"></select></label>' +
        '<div class="ns-pair" id="ns-pair"><label class="ns-field">Bot name <input id="ns-name" autocomplete="off" spellcheck="false" maxlength="32"></label>' +
          '<label class="ns-field ns-semver">Version <input id="ns-semver" autocomplete="off" spellcheck="false" inputmode="decimal" maxlength="32"></label></div>' +
        '<p class="ns-hint" id="ns-hint">Lowercase letters, digits and dashes. Version: major.minor.patch, as 1.0.2.</p>' +
        "</div>" +
        '<p class="ns-error" id="ns-bot-error" role="alert"></p>' +
        '<div class="ns-row"><span></span><button type="submit" class="ns-start" id="ns-next">Get the prompt</button></div>' +
      "</form>" +
      // New Bot Version's last page: the prompt for the agent, with its key.
      '<div class="ns-view" data-view="prompt" hidden>' +
        '<h2 id="ns-prompt-title">Your agent\u2019s prompt</h2>' +
        '<p class="ns-line">Paste this into your coding agent. It builds the bot and submits it as <b id="ns-what"></b>.</p>' +
        '<div class="ns-promptbox"><pre id="ns-prompt" tabindex="0">Making your submit key\u2026</pre>' +
          '<button type="button" id="ns-copy" disabled><span>Copy</span></button></div>' +
        '<p class="ns-hint">The key in it works for one hour, for one version. Open New Bot Version again for a new one.</p>' +
        '<div class="ns-row"><button type="button" class="link" id="ns-prompt-back">Back</button>' +
          '<button type="button" class="ns-start" id="ns-done">Done</button></div>' +
      "</div>" +
      // New Session's last page: the version, what it costs, and Start.
      '<div class="ns-view" data-view="session" hidden>' +
        '<h2 id="ns-session-title">New Session</h2>' +
        '<p class="ns-line"><b id="ns-summary"></b></p>' +
        '<p class="ns-line">10,000 hands, at new tables.</p>' +
        '<p class="ns-line" id="ns-money"></p>' +
        '<p class="ns-error" id="ns-error" role="alert"></p>' +
        '<div class="ns-row"><button type="button" class="link" id="ns-session-back">Back</button>' +
          '<button type="button" class="ns-start" id="ns-start">Start \u00B7 ' + PRICE + " credits</button></div>" +
      "</div>" +
      // The versions could not be read: said, and nothing to choose from.
      '<div class="ns-view" data-view="fail" hidden><h2 id="ns-fail-title">Your versions</h2><p class="ns-error" id="ns-fail" role="alert"></p></div>' +
      '<button type="button" class="ns-close" id="ns-close" aria-label="Close">\u00D7</button>';
    document.body.appendChild(dialog);
    $("ns-close").onclick = function () { dialog.close(); };
    dialog.addEventListener("close", function () {  // the draft ends: no late answer lands, and its key leaves the page
      draft++;
      $("ns-prompt").textContent = "";
      $("ns-copy").disabled = true;
    });
    dialog.addEventListener("click", function (e) { if (e.target === dialog) dialog.close(); });  // the backdrop
    dialog.querySelector('[data-view="bot"]').addEventListener("submit", function (e) { e.preventDefault(); finish(); });
    $("ns-name").addEventListener("input", function () {
      $("ns-bot-error").textContent = "";
      if (!edited) $("ns-semver").value = next($("ns-name").value.trim());
    });
    $("ns-semver").addEventListener("input", function () { edited = true; $("ns-bot-error").textContent = ""; });
    $("ns-prompt-back").onclick = function () { show("bot"); };
    $("ns-session-back").onclick = function () { show("bot"); };
    $("ns-done").onclick = function () { dialog.close(); };
    $("ns-copy").onclick = copy;
    $("ns-to-bot").onclick = function () { fill(); show("bot"); };
    $("ns-version").onchange = function () { $("ns-bot-error").textContent = ""; shown(chosen()); };
    $("ns-start").onclick = start;
  }

  function show(view) {
    dialog.querySelectorAll(".ns-view").forEach(function (v) { v.hidden = v.dataset.view !== view; });
    dialog.setAttribute("aria-labelledby", { bot: "ns-title", prompt: "ns-prompt-title", session: "ns-session-title", fail: "ns-fail-title" }[view]);
    if (view === "bot") (mode === "bot" ? $("ns-name") : !$("ns-choose").hidden ? $("ns-version") : $("ns-next")).focus();
    else if (view === "prompt") $("ns-done").focus();
    else if (view === "fail") $("ns-close").focus();
    else {
      var v = chosen();
      $("ns-summary").textContent = label(v) + " \u00B7 " + DIVISIONS[v.division];
      $("ns-error").textContent = "";
      money();
      $("ns-start").focus();
    }
  }

  // The first page for each button. New Bot Version: the most recent version's division and
  // name, and that name's next number, to change. New Session: a version's own, not to change.
  function fill() {
    mode = "bot";
    fixed = null;
    var last = versions && versions[0];
    $("ns-title").textContent = "New Bot Version";
    $("ns-next").textContent = "Get the prompt";
    $("ns-none").hidden = true;
    $("ns-fields").hidden = $("ns-pair").hidden = $("ns-hint").hidden = $("ns-next").hidden = false;
    $("ns-choose").hidden = true;
    $("ns-divisions").disabled = $("ns-name").disabled = $("ns-semver").disabled = false;
    $("ns-" + (last && last.division in DIVISIONS ? last.division : "beginner")).checked = true;
    $("ns-name").value = last ? last.name : "";
    $("ns-semver").value = next($("ns-name").value);
    $("ns-bot-error").textContent = "";
    edited = false;
  }
  function session(bot, version) {
    mode = "session";
    var playable = (versions || []).filter(function (v) { return v.division in DIVISIONS; });  // a Practice version plays no more sessions
    fixed = bot ? playable.filter(function (v) { return v.name === bot && v.version === version; })[0] || null : null;
    var none = !fixed && !playable.length;
    $("ns-title").textContent = "New Session";
    $("ns-next").textContent = "Next";
    $("ns-none").hidden = !none;
    $("ns-none-why").textContent = versions && versions.length  // six-seat versions, every one of them Practice's
      ? "Your versions on file were submitted to Practice, which plays no more sessions."
      : "You have no six-seat version on file yet.";
    $("ns-fields").hidden = $("ns-next").hidden = none;
    $("ns-hint").hidden = true;
    $("ns-divisions").disabled = $("ns-name").disabled = $("ns-semver").disabled = true;
    $("ns-choose").hidden = !!fixed;
    $("ns-pair").hidden = !fixed;
    $("ns-bot-error").textContent = "";
    if (!fixed) $("ns-version").innerHTML = playable.map(function (v) {
      var day = new Date(v.created_at * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
      return '<option value="' + versions.indexOf(v) + '">' + esc(label(v)) + " \u00B7 submitted " + esc(day) + "</option>";
    }).join("");
    if (!none) shown(chosen());
  }
  function shown(v) {  // the version New Session plays, in the first page's fields
    $("ns-" + v.division).checked = true;
    $("ns-name").value = v.name;
    $("ns-semver").value = v.semver || String(v.version);  // one filed before numbers: its count, as Your bots shows it
  }

  function finish() {
    var err = $("ns-bot-error");
    if (mode === "session") {
      if (balance == null) { err.textContent = "Sessions are not started on this server."; return; }
      show("session");
      return;
    }
    var name = $("ns-name").value.trim(), semver = $("ns-semver").value.trim();
    var division = (dialog.querySelector('input[name="ns-division"]:checked') || {}).value;
    if (!NAME.test(name)) { err.textContent = "A bot's name is 1 to 32 lowercase letters, digits and dashes, starting with a letter or digit."; $("ns-name").focus(); return; }
    if (!parts(semver)) { err.textContent = "A version is three whole numbers: major.minor.patch, as 1.0.2."; $("ns-semver").focus(); return; }
    var taken = filed.some(function (v) { return v.name === name && v.semver === semver; });  // any version on file, heads-up ones too
    if (taken) { err.textContent = name + " v" + semver + " is on file already: give this one a new number (" + next(name) + " is free)."; $("ns-semver").focus(); return; }
    var btn = $("ns-next"), mine = draft;
    if (minting === mine) return;
    minting = mine;
    btn.setAttribute("aria-disabled", "true");
    err.textContent = "";
    fetch("/table/api/submit-key", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: "{}" })
      .then(function (r) {
        if (mine !== draft) return;  // its dialog was closed: the key goes unused and expires
        if (r.status === 401) { location.reload(); return; }  // signed out meanwhile: the page asks for sign-in
        return r.json().then(function (got) {
          if (mine !== draft) return;
          if (!r.ok) throw { said: got.error };
          $("ns-what").textContent = name + " v" + semver + " (" + DIVISIONS[division] + ")";
          $("ns-prompt").textContent = prompt(got.key, name, semver, division);
          $("ns-copy").disabled = false;
          show("prompt");
        });
      }).catch(function (e) {  // the server's words when it gave some, else ours
        if (mine === draft) err.textContent = (e && e.said) || "The league could not make your submit key. Try again in a minute.";
      }).then(function () {
        if (minting !== mine) return;
        minting = null;
        btn.setAttribute("aria-disabled", "false");
      });
  }

  // Copy: the clipboard where the page may use it; otherwise (plain http, an iframe) select the text, ready for Ctrl+C.
  function copy() {
    var btn = $("ns-copy"), code = $("ns-prompt"), text = btn.querySelector("span");
    function done(ok) {
      btn.classList.toggle("ok", ok);
      text.textContent = ok ? "Copied" : "Press Ctrl+C";
      setTimeout(function () { btn.classList.remove("ok"); text.textContent = "Copy"; }, 1600);
    }
    function select() {
      var range = document.createRange();
      range.selectNodeContents(code);
      var sel = window.getSelection();
      sel.removeAllRanges();
      sel.addRange(range);
      try { return document.execCommand("copy"); } catch (e) { return false; }
    }
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(code.textContent).then(function () { done(true); }, function () { done(select()); });
    else done(select());
  }

  function money() {
    var line = $("ns-money"), start = $("ns-start"), v = chosen();
    var short = balance != null && balance < PRICE, again = unsettled(v);
    line.classList.toggle("ns-short", short && !again);
    // An earlier start of this version had no clear answer: Start sends its key again, which
    // finds that session if it started and is not charged twice, so short or not it may go.
    line.textContent = again ? "Your last start of this version had no clear answer. Start again: it finds that session if it began, and charges at most once."
      : balance == null ? "This session: " + PRICE + " credits."
      : short ? "You have " + num(balance) + " credits; this session costs " + PRICE + ". You get " + num(REWARD) + " free credits each day you sign in to the league's site (Pacific time)."
      : "You have " + num(balance) + " credits. This session: " + PRICE + ". After: " + num(balance - PRICE) + ".";
    start.setAttribute("aria-disabled", !v || (short && !again) || starting ? "true" : "false");
  }

  // What the dialog needs: the account's six-seat versions, newest first, and its balance.
  // What one opening of the dialog reads: the account's versions (all on file, for New Bot Version's
  // check of a number taken; the six-seat ones newest first, for New Session) and its balance. It
  // sets nothing: open() takes it only for the draft that asked.
  function load() {
    return Promise.all([get("/table/api/bots"), get("/table/site/api/header")]).then(function (got) {
      if (got[0].status === 401) return { signedOut: true };
      if (got[0].status !== 200) throw { said: got[0].body && got[0].body.error };
      var all = got[0].body.bots || [];
      return {
        balance: got[1].body && got[1].body.credits != null ? got[1].body.credits : null,
        latest: got[0].body.latest || {},
        filed: all,
        versions: all.filter(function (v) { return v.abi === SIX_SEAT; })
          .sort(function (a, b) { return b.created_at - a.created_at || (a.name < b.name ? -1 : 1); })
      };
    });
  }

  function start() {
    var btn = $("ns-start"), err = $("ns-error"), mine = draft;
    if (starting || btn.getAttribute("aria-disabled") === "true") return;
    var v = chosen();
    starting = true;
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
      if (mine === draft) err.textContent = got.body.error || "The league's server failed on this. Try again: it starts at most one session.";
      if (got.status !== 402) { done(); return; }
      get("/table/site/api/header").then(function (h) {  // short now: the balance as it is
        if (h.body && h.body.credits != null) balance = h.body.credits;
        done();
      }, done);
    }, function () {
      if (mine === draft) err.textContent = "The league could not be reached. Try again: it starts at most one session.";
      done();
    });
    function done() {
      starting = false;
      btn.textContent = "Start \u00B7 " + PRICE + " credits";
      money();
    }
  }

  // Each button opens the dialog once the account's versions are read (the fields are filled from them).
  function open(how) {
    if (!dialog) build();
    var mine = ++draft;
    fixed = null;
    load().then(function (got) {
      if (mine !== draft) return;  // a later press opened it meanwhile: its answer is the one
      if (got.signedOut) { location.reload(); return; }  // signed out meanwhile: the page asks for sign-in
      balance = got.balance; latest = got.latest; filed = got.filed; versions = got.versions;
      $("ns-next").setAttribute("aria-disabled", "false");  // a key still being made for a closed draft holds nothing here
      if (how.bot) fill(); else session(how.name, how.version);
      show("bot");
      if (!dialog.open) dialog.showModal();
    }, function (e) {
      if (mine !== draft) return;
      $("ns-fail").textContent = (e && e.said) || "Your versions could not be read. Try again in a minute.";
      show("fail");
      if (!dialog.open) dialog.showModal();
    });
  }

  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-new-bot], [data-new-session]");
    if (!b) return;
    if (b.hasAttribute("data-new-bot")) open({ bot: true });
    else open({ name: b.dataset.bot || null, version: b.dataset.version ? Number(b.dataset.version) : null });
  });
})();
