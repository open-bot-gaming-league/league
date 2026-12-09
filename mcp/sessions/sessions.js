// The session pages (session_web.py): the list of an account's sessions,
// and one session, watched while it plays and read as a report once done.
// Everything shown comes from the session API, which reads what the
// session runner wrote.
(function () {
  "use strict";
  var BASE = "/table/sessions";
  var API = BASE + "/api";
  var POLL_MS = 1000, IDLE_MS = 5000, LATE_MS = 15000;  // LATE_MS: a result may still come for an unpublished session
  var STOPS = { cap: "hand cap", clock: "minute of play", session_deadline: "session deadline",
                fault: "challenger stood up", host: "stopped", error: "error" };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(x, d) { return Number(x).toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 }); }
  function signed(x, d) { return (x >= 0 ? "+" : "\u2212") + num(Math.abs(x), d); }
  function cls(x) { return x >= 0 ? "pos" : "neg"; }
  function when(iso) {
    return new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
  }
  // Still to watch: a table playing, or every table stopped and the result not yet written.
  function playing(s) { return s.state === "running" || s.state === "ending"; }
  function pct(a, b) { return b ? Math.round(100 * a / b) + "%" : ""; }

  // Put html in el unless it is already there, keeping the focus on the
  // element with the same data-key (a redraw each poll must not lose it).
  function redraw(el, html) {
    if (el.dataset.drawn === html) return false;
    var f = document.activeElement, key = f && el.contains(f) ? f.dataset.key : null;
    el.innerHTML = html;
    el.dataset.drawn = html;
    var back = key && el.querySelector('[data-key="' + key.replace(/["\\]/g, "\\$&") + '"]');
    if (back) back.focus();
    return true;
  }

  // An answer that is not JSON (a server or proxy error page) is said in
  // words with its status, never as a JSON parse error.
  function get(path) {
    return fetch(API + path, { credentials: "same-origin" }).then(function (r) {
      return r.text().then(function (text) {
        var body = null;
        try { body = JSON.parse(text); } catch (_) { /* not JSON: said below */ }
        if (r.status === 401 && body && body.signIn) { location.href = body.signIn; throw new Error("sign in"); }
        if (!r.ok || body === null) {
          var e = new Error(body && body.error ? body.error :
            "The league's server could not answer (" + (r.ok ? "not JSON" : "HTTP " + r.status) + "). Try again in a minute.");
          e.status = r.status;
          throw e;
        }
        return body;
      });
    });
  }

  // The league's header (/table/site/league.js) shows the account's last 7
  // days and latest session from this list: it gets each one as it comes.
  function header(list) {
    dispatchEvent(new CustomEvent("obgl:sessions", { detail: list }));
  }

  document.addEventListener("click", function (e) {
    // A row opens its session from anywhere on it; its link is the way in for keys and other buttons.
    var tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("a")) location.href = tr.querySelector("a.open").href;
  });

  // ---- charts ----
  function sparkline(pts, w, h) {
    if (!pts.length) return "";
    var ys = [0].concat(pts.map(function (p) { return p[1]; }));
    var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys), span = (hi - lo) || 1, last = pts[pts.length - 1][0];
    var y = function (v) { return (h - 2 - (v - lo) / span * (h - 4)).toFixed(1); };
    var line = ["0," + y(0)].concat(pts.map(function (p) { return (p[0] / last * w).toFixed(1) + "," + y(p[1]); }));
    return '<svg class="spark" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + " " + h + '">' +
      (lo < 0 && hi > 0 ? '<line x1="0" x2="' + w + '" y1="' + y(0) + '" y2="' + y(0) + '" stroke="var(--line)" stroke-dasharray="2,2"/>' : "") +
      '<polyline fill="none" stroke="' + (pts[pts.length - 1][1] >= 0 ? "var(--win)" : "var(--loss)") +
      '" stroke-width="1.5" points="' + line.join(" ") + '"/></svg>';
  }

  // The challenger's net over hands: the total (hand k of every table) and a faint line a table.
  function chart(chips) {
    var W = 1000, H = 320, P = { l: 84, r: 16, t: 14, b: 30 };
    var tables = Object.keys(chips.tables).map(function (t) { return chips.tables[t]; });
    var all = [chips.total].concat(tables), ys = [0], last = 1;
    all.forEach(function (L) { L.forEach(function (p) { ys.push(p[1]); last = Math.max(last, p[0]); }); });
    var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys);
    var x = function (k) { return P.l + k / last * (W - P.l - P.r); };
    var y = function (v) { return P.t + (hi - v) / ((hi - lo) || 1) * (H - P.t - P.b); };
    var path = function (L) {
      return "M" + x(0).toFixed(1) + " " + y(0).toFixed(1) + L.map(function (p) { return "L" + x(p[0]).toFixed(1) + " " + y(p[1]).toFixed(1); }).join("");
    };
    var svg = '<svg class="chart" viewBox="0 0 ' + W + " " + H + '" preserveAspectRatio="none">';
    for (var g = 0; g <= 4; g++) {
      var v = lo + (hi - lo) * g / 4;
      svg += '<line x1="' + P.l + '" x2="' + (W - P.r) + '" y1="' + y(v) + '" y2="' + y(v) + '" stroke="var(--line)"/>' +
        '<text x="' + (P.l - 8) + '" y="' + (y(v) + 4) + '" fill="var(--dim)" font-size="11" text-anchor="end">' + signed(v) + " bb</text>";
    }
    svg += '<line x1="' + P.l + '" x2="' + (W - P.r) + '" y1="' + y(0) + '" y2="' + y(0) + '" stroke="var(--dim)" stroke-dasharray="4,3"/>';
    tables.forEach(function (L) { svg += '<path d="' + path(L) + '" fill="none" stroke="var(--accent)" stroke-opacity=".3" stroke-width="1"/>'; });
    var end = chips.total.length ? chips.total[chips.total.length - 1][1] : 0;
    svg += '<path d="' + path(chips.total) + '" fill="none" stroke="' + (end >= 0 ? "var(--win)" : "var(--loss)") + '" stroke-width="2.5"/>';
    svg += '<text x="' + P.l + '" y="' + (H - 8) + '" fill="var(--dim)" font-size="11">hand 0</text><text x="' + (W - P.r) +
      '" y="' + (H - 8) + '" fill="var(--dim)" font-size="11" text-anchor="end">hand ' + num(last) + " of each table</text></svg>";
    return svg;
  }

  // ---- the list ----
  function row(s) {
    var live = playing(s);
    return '<tr class="row' + (live ? " pinned" : "") + '" data-id="' + esc(s.id) + '">' +
      "<td>" + (live ? '<span class="dot"></span>' : "") + '<a class="open" data-key="open-' + esc(s.id) + '" href="' + BASE + "/" +
      encodeURIComponent(s.id) + '">' + esc(when(s.started)) + "</a></td>" +
      "<td>" + esc(s.challenger) + "</td>" +
      '<td class="num">' + num(s.tables) + "</td>" +
      '<td class="num">' + num(s.hands) + (live ? ' <span class="note">' + Math.round(100 * s.progress) + "%</span>" : "") + "</td>" +
      '<td class="num ' + (s.bb_per_100 == null ? "" : cls(s.bb_per_100)) + '">' + (s.bb_per_100 == null ? "\u2014" : signed(s.bb_per_100, 1)) +
      (s.se_bb_per_100 != null ? ' <span class="note">\u00B1 ' + num(s.se_bb_per_100, 1) + "</span>" : "") + "</td>" +
      '<td class="num ' + cls(s.net_bb) + '">' + signed(s.net_bb, 1) + "</td>" +
      "<td>" + (s.state === "failed" ? '<span class="chip failed">given up</span>' : s.state === "unpublished" ? '<span class="chip failed">no result</span>' : s.state === "ending" ? '<span class="chip playing">finishing</span>' : live ? '<span class="chip playing">playing</span>' : "") + "</td>" +
      "<td>" + sparkline(s.chips, 160, 30) + "</td></tr>";
  }

  function listPage() {
    var main = document.getElementById("content");
    function draw(list) {
      header(list);
      var rows = list.sessions.slice().sort(function (a, b) { return playing(b) - playing(a); });
      redraw(main, "<h1>Sessions</h1>" +
        '<p class="sub">Your bot\u2019s sessions at the six-seat tables, the newest first.</p>' +
        (rows.length
          ? '<table class="list"><thead><tr><th>Started</th><th>Bot</th><th class="num">Tables</th><th class="num">Hands</th>' +
            '<th class="num">bb/100</th><th class="num">Net bb</th><th></th><th>Chips</th></tr></thead><tbody>' +
            rows.map(row).join("") + "</tbody></table>"
          : '<p class="empty">No sessions yet.</p>'));
      return rows.some(function (s) { return playing(s); });
    }
    function tick() {
      get("/list").then(draw).then(function (live) { setTimeout(tick, live ? POLL_MS : IDLE_MS); },
        function (e) { redraw(main, '<p class="error">' + esc(e.message) + "</p>"); });
    }
    tick();
  }

  // ---- one session ----
  function card(k, v) { return '<div class="card"><div class="k">' + k + '</div><div class="v">' + v + "</div></div>"; }

  function tableCard(r, done) {
    var chip = r.state === "done" ? '<span class="chip done">' + esc(STOPS[r.stop_reason] || r.stop_reason) + "</span>"
      : r.state === "failed" ? '<span class="chip failed">failed</span>' : '<span class="chip playing">' + esc(r.state) + "</span>";
    var net = (r.chal ? r.chal.net : 0) / 100;
    return '<div class="tcard"><div class="top"><span>Table ' + r.table + "</span>" + chip + "</div>" +
      '<div class="hzv">' + num(r.wall ? r.wall.hz : 0) + " <small>Hz</small></div>" +
      '<div class="top"><span>' + num(r.hands) + " / " + num(r.hand_cap) + ' hands</span><span class="' + cls(net) + '">' + signed(net, 1) + " bb</span></div>" +
      '<div class="prog"><div style="width:' + 100 * done + '%"></div></div></div>';
  }

  var ENDINGS = { fold_preflop: "Folded before the flop", fold_flop: "Folded on the flop", fold_turn: "Folded on the turn",
                  fold_river: "Folded on the river", uncontested: "Won, everyone else folded", showdown: "Showdown" };
  var MADE = { high_card: "High card", pair: "A pair", two_pair_plus: "Two pair or better" };

  // Your bb/100 over the hands you and this bot both played: a dash when there were none.
  function perHand(o) {
    if (!o.together) return "<td>\u2014</td>";
    var r = o.together_net / o.together * 100;
    return '<td class="' + cls(r) + '">' + signed(r, 1) + "</td>";
  }

  // A share of a seat's chances, with how many there were: a dash when there were none.
  function chances(a, b) {
    return "<td>" + (b ? pct(a, b) + ' <span class="note">/' + num(b) + "</span>" : "\u2014") + "</td>";
  }

  function boards(s, st) {
    // Boards filed before together_net, or before the continuation bets, have no such columns at all: their page reads as it did.
    var rate = st.opponents.some(function (o) { return o.together_net != null; });
    var cb = st.opponents.some(function (o) { return o.cbet_chances != null; });
    function cbets(o) { return cb ? chances(o.cbet, o.cbet_chances) + chances(o.fcb, o.fcb_chances) : ""; }
    var opp = st.opponents.map(function (o) {
      return "<tr><td>" + esc(o.name) + (o.copies > 1 ? ' <span class="note">\u00D7' + o.copies + "</span>" : "") + "</td><td>" + num(o.hands) +
        "</td><td>" + pct(o.vpip, o.seat_hands) + "</td><td>" + pct(o.pfr, o.seat_hands) +
        "</td>" + cbets(o) + "<td>" + num(o.together) + '</td><td class="' + cls(o.challenger_net) + '">' + signed(o.challenger_net, 1) +
        "</td>" + (rate ? perHand(o) : "") + '<td class="' + cls(o.net) + '">' + signed(o.net, 1) + "</td></tr>";
    }).join("");
    // Your own VPIP and PFR, to read beside theirs (boards filed before it have no `you`).
    var you = st.you ? '<tr class="you"><td>You</td><td>' + num(st.you.hands) + "</td><td>" + pct(st.you.vpip, st.you.hands) +
      "</td><td>" + pct(st.you.pfr, st.you.hands) + "</td>" + cbets(st.you) + "<td></td><td></td>" + (rate ? "<td></td>" : "") + "<td></td></tr>" : "";
    var ends = (st.endings || []).map(function (e) {
      return "<tr><td>" + (ENDINGS[e.ending] || esc(e.ending)) + "</td><td>" + num(e.hands) + "</td><td>" + pct(e.hands, st.hands) +
        '</td><td class="' + cls(e.net_bb) + '">' + signed(e.net_bb, 1) + "</td></tr>";
    }).join("");
    var made = (st.made || []).map(function (m) {
      return "<tr><td>" + (MADE[m.made] || esc(m.made)) + "</td><td>" + num(m.hands) + '</td><td class="' + cls(m.net_bb) + '">' + signed(m.net_bb, 1) +
        '</td><td class="' + cls(m.net_bb) + '">' + (m.hands ? signed(m.net_bb / m.hands * 100, 1) : "\u2014") + "</td></tr>";
    }).join("");
    var pos = st.positions.map(function (p) {
      return "<tr><td>" + p.position + "</td><td>" + num(p.hands) + '</td><td class="' + cls(p.net_bb) + '">' + signed(p.net_bb, 1) +
        '</td><td class="' + cls(p.net_bb) + '">' + (p.hands ? signed(p.net_bb / p.hands * 100, 1) : "\u2014") + "</td></tr>";
    }).join("");
    var tabs = s.tables.map(function (r) {
      var net = r.chal.net / 100;
      return "<tr><td>Table " + r.table + "</td><td>" + num(r.hands) + '</td><td class="' + cls(net) + '">' + signed(net, 1) +
        "</td><td>" + num(r.wall.hz) + "</td><td>" + num(r.wall.load_ms / 1000, 1) + " s</td><td>" + num(r.wall.replace_ms / 1000, 1) +
        " s</td><td>" + esc(STOPS[r.stop_reason] || r.stop_reason) + (r.error ? ': <span class="error">' + esc(r.error) + "</span>" : "") + "</td></tr>";
    }).join("");
    return '<div class="boards">' +
      '<div class="panel wide"><h2>Opponents</h2><table class="board"><thead><tr><th>Bot</th><th>Hands</th><th>VPIP</th><th>PFR</th>' +
      (cb ? "<th>C-bet</th><th>Folds to c-bet</th>" : "") + "<th>Pots with you</th><th>Your net against it</th>" + (rate ? "<th>Your bb/100 in those hands</th>" : "") + "<th>Its net</th></tr></thead><tbody>" + you + opp + "</tbody></table>" +
      '<p class="note">\u00D7N: up to N copies of it at your table at once; hands count once however many sat in. VPIP and PFR: how often a copy put chips in, and raised, before the flop by choice.' +
      (cb ? " C-bet: how often it bet the flop when it made the last raise before it and no one had bet the flop yet. Folds to c-bet: how often it folded when such a bet came to it before any raise. /N: the chances it had." : "") +
      ' Pots with you: hands you both put chips in by choice (a call, bet or raise; a blind alone is not). Your net against it: each hand\u2019s chips go from those who lost them to those who won them, so these add up to your net.' + (rate ? " Your bb/100 in those hands: your net against it in the hands you both played, per 100 of those hands (each counted once, however many pots); the rest of your net against it is blinds and folds." : "") + '</p></div>' +
      '<div class="panel"><h2>Your positions</h2><table class="board"><thead><tr><th>Seat</th><th>Hands</th><th>Net bb</th><th>bb/100</th></tr></thead><tbody>' +
      pos + "</tbody></table></div>" +
      (ends ? '<div class="panel"><h2>Where your hands ended</h2><table class="board"><thead><tr><th></th><th>Hands</th><th>Share</th><th>Net bb</th></tr></thead><tbody>' +
        ends + '</tbody></table><p class="note">Each hand once: the round you folded in, or, if you never folded, whether it went to a showdown or everyone else folded. These add up to your hands and your net.</p></div>' : "") +
      (made ? '<div class="panel"><h2>Your results by hand</h2><table class="board"><thead><tr><th>Best hand</th><th>Hands</th><th>Net bb</th><th>bb/100</th></tr></thead><tbody>' +
        made + '</tbody></table><p class="note">By the best hand your two cards made with the board as dealt when the hand ended for you (a fold on the flop sees the flop only); the board\u2019s own cards count as yours, a pair on it included. Two pair or better takes in three of a kind, straights, flushes and up. Hands you folded before the flop are not counted here.</p></div>' : "") +
      "</div>" +
      '<div class="panel"><h2>Tables</h2><table class="board"><thead><tr><th>Table</th><th>Hands</th><th>Net bb</th><th>Hz</th><th>Load</th>' +
      "<th>Replacements</th><th>Stopped by</th></tr></thead><tbody>" + tabs + "</tbody></table></div>";
  }

  function logPanel(log, open) {
    var lines = log.map(function (l) {
      return '<div data-field="' + esc(l.field) + '"><span class="ts">' + (l.hand ? "hand " + l.hand : "") + "</span>" + esc(l.text) + "</div>";
    }).join("");
    return '<details class="panel"' + (open ? " open" : "") + '><summary data-key="log">Run log</summary>' + '<div class="log">' + lines + "</div></details>";
  }

  function sessionPage() {
    var main = document.getElementById("content");
    var id = decodeURIComponent(location.pathname.slice(BASE.length + 1).replace(/\/$/, ""));
    function draw(list, one, st) {
      header(list);
      var s = one.session, plan = s.plan, res = s.result, live = playing(s);
      var hands = res ? res.hands : s.tables.reduce(function (a, r) { return a + r.hands; }, 0);
      var tables = plan.tables || s.tables.filter(function (r) { return r.hands > 0; }).length;
      var tableText = tables ? " at " + num(tables) + (tables === 1 ? " table" : " tables") : " (no tables played)";
      var handText = plan.tables && plan.hand_cap ? "up to " + num(plan.hand_cap) + " hands a table"
        : num(hands) + (hands === 1 ? " hand played" : " hands played");
      var net = s.tables.reduce(function (a, r) { return a + r.chal.net; }, 0) / 100;
      var hz = s.tables.reduce(function (a, r) { return a + (r.wall ? r.wall.hz : 0); }, 0);
      var cards = res
        ? card("Hands", num(res.hands)) + card("bb/100", '<span class="' + cls(res.bb_per_100) + '">' + signed(res.bb_per_100, 1) +
            '</span> <span class="note">\u00B1 ' + num(res.se_bb_per_100, 1) + "</span>") +
          card("Net", '<span class="' + cls(res.net_bb) + '">' + signed(res.net_bb, 1) + " bb</span>") + card("Hz", num(res.hz)) +
          card("Stopped by", Object.keys(res.stops).map(function (k) { return esc(STOPS[k] || k) + " \u00D7 " + res.stops[k]; }).join(", "))
        : card("Hands", num(hands) + (live && plan.tables ? ' <span class="note">' + Math.round(100 * s.progress) + "% done</span>" : "")) +
          card(live ? "Net so far" : "Net", '<span class="' + cls(net) + '">' + signed(net, 1) + " bb</span>") +
          (live ? card("Hz", num(hz)) : card("Result", s.state === "failed" ? "Given up" : "Not published"));
      redraw(main,
        '<a class="back" data-key="back" href="' + BASE + '/">\u2190 Sessions</a>' +
        "<h1>" + (live ? '<span class="dot"></span>' : "") + esc(plan.challenger.name) + tableText + "</h1>" +
        '<p class="sub">' + esc(when(s.started)) + " \u00B7 " + handText + " \u00B7 against " +
        esc(plan.pool.map(function (e) { return e.name; }).join(", ")) +
        (s.state === "unpublished" ? ' \u00B7 <span class="error">its tables stopped and no result was published</span>' : "") + "</p>" +
        '<div class="cards">' + cards + "</div>" +
        '<p class="note" id="download"><a data-key="download" href="' + BASE + "/api/s/" + encodeURIComponent(s.id) + '/hands.jsonl.gz" download>Download hand logs</a> · Hand logs are kept for 14 days; download them to keep them.' +
        (st.partial ? (s.state === "failed" ? " The boards cover the hand logs received before the session was given up."
          : " The live boards stop at the hands read so far; the whole boards come with the result.") : "") + "</p>" +
        (live ? '<div class="panel"><h2>Tables</h2><div class="tgrid">' + s.tables.map(function (r, i) { return tableCard(r, s.table_progress[i]); }).join("") + "</div></div>" : "") +
        '<div class="panel"><h2>Your chips over hands</h2>' + (st.hands ? chart(st.chips) + '<p class="note">The bold line is your total at each table\u2019s hand 1, 2, 3\u2026; the faint lines are the tables, which ran at different speeds.</p>' : '<p class="empty">No hands yet.</p>') + "</div>" +
        (live ? "" : boards(s, st)) +
        logPanel(one.log, live));
      // Only waves are sealed on failure; a fixed run can still publish its result.
      if (s.state === "done" || (s.state === "failed" && !plan.tables)) return 0;
      return live ? POLL_MS : LATE_MS;
    }
    function keep(fn) {  // a redraw keeps the run log as the reader left it; fn's result passes through
      var d = main.querySelector("details"), l = main.querySelector(".log");
      var was = d ? { open: d.open, top: l.scrollTop } : null;
      var out = fn();
      if (was) { main.querySelector("details").open = was.open; main.querySelector(".log").scrollTop = was.top; }
      return out;
    }
    function tick() {
      Promise.all([get("/list"), get("/s/" + encodeURIComponent(id)), get("/s/" + encodeURIComponent(id) + "/stats")])
        .then(function (a) { return keep(function () { return draw(a[0], a[1], a[2]); }); })
        .then(function (delay) { if (delay) setTimeout(tick, delay); },
          function (e) { redraw(main, '<a class="back" data-key="back" href="' + BASE + '/">\u2190 Sessions</a><p class="error">' + esc(e.status === 404 ? "No such session." : e.message) + "</p>"); });
    }
    tick();
  }

  if (document.body.dataset.page === "session") sessionPage(); else listPage();
})();
