// The session pages (session_web.py): the list of an account's sessions,
// and one session, watched while it plays and read as a report once done.
// Everything shown comes from the session API, which reads what the
// session runner wrote.
(function () {
  "use strict";
  var BASE = "/table/sessions";
  var API = BASE + "/api";
  var POLL_MS = 1000, IDLE_MS = 5000, LATE_MS = 15000;  // LATE_MS: a result may still come for an unpublished session
  // Words for why tables (STOPS) and a session (SESSION_STOPS) stopped: the
  // session API's (session_dir.py), set from each answer; a reason with no
  // words shows as it is.
  var STOPS = {}, SESSION_STOPS = {};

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
  function dur(s) { s = Math.round(s); return s >= 60 ? Math.floor(s / 60) + "m" + String(s % 60).padStart(2, "0") + "s" : s + "s"; }
  function ordinal(n) { return n + (n % 100 >= 11 && n % 100 <= 13 ? "th" : { 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th"); }
  function plural(n, one, many) { return num(n) + " " + (n === 1 ? one : many); }

  // A session's two lines (the top of its page; an opened row in the list), from its list row: how the
  // challenger did (hands, bb/100 and its range of one standard error, net, its place at its tables), then
  // how the cloud ran it (tables at their hands a second, jobs and waves, play's runtime, queued to done).
  // What a session still playing can't say yet (the error, the place, the total) is left out.
  // Each part after the first carries its separator just before it, in the gap; a part that starts a
  // line has its separator in the gap past the line's left edge, which .lines clips: no line starts or
  // ends with one, however the parts wrap.
  function joined(parts) {
    return parts.map(function (p, i) {
      return '<span class="part">' + (i ? '<span class="sep" aria-hidden="true">\u00B7</span>' : "") + p + "</span>";
    }).join("");
  }
  function lines(r, small) {
    var l1 = ["<span>" + plural(r.hands, "hand", "hands") + "</span>"], c = r.compute;
    if (r.bb_per_100 != null) {
      var x = r.bb_per_100, se = r.se_bb_per_100;
      l1.push('<span class="' + cls(x) + '">' + signed(x) + " bb/100" + (se != null ? ' <span class="se">\u00B1 ' + num(se) + "</span>" : " so far") + "</span>");
      if (se != null) l1.push('<span class="range ' + cls(x) + '">(' + signed(x - se) + " to " + signed(x + se) + ")</span>");
    }
    l1.push('<span class="' + cls(r.net_bb) + '">' + signed(r.net_bb) + " bb</span>");
    if (r.place != null) l1.push('<span class="place" title="your place by net a hand across your tables, among you and the ' + num(r.players - 1) + ' bots there (a bot seated twice counts once, its seats\u2019 hands together)">' + ordinal(r.place) + "</span>");
    var l2 = ["<span>" + plural(r.tables, "table", "tables") + " @ " + num(r.hz) + " Hz</span>"];
    if (c.jobs != null) l2.push("<span>" + plural(c.jobs, "job", "jobs") + " in " + plural(c.waves, "wave", "waves") + "</span>");
    if (c.runtime != null) l2.push("<span>" + dur(c.runtime) + " runtime</span>");
    if (c.total != null) l2.push("<span>" + (c.total_bound ? "\u2265 " : "") + dur(c.total) + " total</span>");
    return '<div class="summary' + (small ? " small" : "") + '"><div class="lines"><div class="l1">' + joined(l1) + '</div><div class="l2">' + joined(l2) + "</div></div>" +
      (small && r.opponents.length ? '<div class="l3">vs ' + esc(r.opponents.join(", ")) + "</div>" : "") + "</div>";
  }

  // Cloud Compute: each table's job over time from the session's queueing (compute: session_open.compute),
  // its machine starting and its bots loading faint, its play in copper, labelled with its own hands a second.
  function computePanel(c, live) {
    var head = '<div class="panel" id="compute"><h2>Cloud Compute</h2>';
    if (!c.timed) return head + '<p class="empty">' + (live ? "No table has started yet."
      : "No timeline: this session ran before the league kept each table\u2019s times.") + "</p></div>";
    var now = Date.now() / 1000, t0 = c.start, rows = c.rows, ends = [];
    // A table whose end never came (lost) plays to the latest its record showed it playing (seen).
    rows.forEach(function (r) { ends.push(r.ended != null ? r.ended : live ? now : r.seen != null ? r.seen : (r.hand1 || r.ready || r.up || t0)); });
    var span = Math.max.apply(null, ends.concat([t0 + (c.total || 0)])) - t0 || 1;
    var W = 1000, L = 72, R = 230, H = 30, top = 4, h = rows.length * H;
    var x = function (t) { return (L + (t - t0) / span * (W - L - R)).toFixed(1); };
    var bar = function (a, b, y, fill, op) {
      return a == null || b == null || b <= a ? "" : '<rect x="' + x(a) + '" y="' + y + '" width="' + (x(b) - x(a)).toFixed(1) + '" height="' + (H - 8) +
        '" rx="4" fill="' + fill + '"' + (op ? ' opacity="' + op + '"' : "") + "/>";
    };
    var svg = '<svg class="compute" viewBox="0 0 ' + W + " " + (h + top + 22) + '">';
    rows.forEach(function (r, i) {
      var y = top + i * H, from = r.launched != null ? r.launched : r.up != null ? r.up : r.loading, seated = r.hand1 != null ? r.hand1 : (live ? (r.ready || now) : r.ready);
      svg += '<text x="' + (L - 8) + '" y="' + (y + 15) + '" fill="var(--dim)" font-size="12" text-anchor="end">table ' + r.table + "</text>" +
        bar(from, r.up, y, "var(--rim)", ".45") + bar(r.up != null ? r.up : from, seated, y, "var(--rim)", ".85") + bar(r.hand1, ends[i], y, "var(--copper)");
      if (r.hand1 != null && from != null && x(r.hand1) - x(from) > 52)
        svg += '<text x="' + ((+x(from) + +x(r.hand1)) / 2).toFixed(1) + '" y="' + (y + 15) + '" fill="var(--text)" font-size="10" text-anchor="middle">start ' + dur(r.hand1 - from) + "</text>";
      var said = r.hands ? num(r.hands) + " hands" + (r.hz != null ? " \u00B7 " + num(r.hz) + " Hz" : live ? " \u00B7 playing" : " \u00B7 end not recorded") : "";
      svg += '<text x="' + (+x(ends[i]) + 8).toFixed(1) + '" y="' + (y + 15) + '" fill="var(--text)" font-size="12" font-weight="600">' + said + "</text>";
    });
    var foot = h + top + 16, waves = {};
    svg += '<text x="' + L + '" y="' + foot + '" fill="var(--dim)" font-size="11">' + (c.queued ? "queued" : "first start") + "</text>";
    rows.forEach(function (r) { if (r.wave > 1 && !(r.wave in waves) && r.launched != null) waves[r.wave] = r.launched; });
    Object.keys(waves).forEach(function (w) {
      svg += '<text x="' + x(waves[w]) + '" y="' + foot + '" fill="var(--dim)" font-size="11">wave ' + w + " launched +" + dur(waves[w] - t0) + "</text>";
    });
    if (c.total != null) svg += '<text x="' + (W - 4) + '" y="' + foot + '" fill="var(--dim)" font-size="11" text-anchor="end">queue to done ' + (c.total_bound ? "\u2265 " : "") + dur(c.total) + "</text>";
    return head + '<div class="scroll" data-scroll="compute">' + svg + '</svg></div><p class="note">One row per table: faint while its machine and bots start, copper while it plays, ' +
      "labelled with its hands a second over its whole play. The Hz above is the session\u2019s rate as its tables measured it.</p></div>";
  }

  // A table picker (select.view) someone is choosing from: its list may be open, and a redraw would close it.
  // Marked when pressed, cleared once chosen or left; a mark 10 s old is let go (its list was closed unseen).
  // A redraw held back so is made once the press ends (again: the page's own redraw from its last answers),
  // whatever the answer was: the last one may be the session's end, after which nothing polls.
  var PICK_MS = 10000, held = false, again = null;
  function release() {
    if (held && again) { held = false; again(); }
  }
  function picking(el) {
    var s = el.querySelector("select.view[data-picking]");
    return !!s && Date.now() - Number(s.dataset.picking) < PICK_MS;
  }
  document.addEventListener("pointerdown", function (e) {
    var s = e.target.closest && e.target.closest("select.view");
    if (s) { s.dataset.picking = String(Date.now()); setTimeout(release, PICK_MS + 50); }
  });
  function unpick(e) {
    if (!e.target.matches || !e.target.matches("select.view")) return;
    delete e.target.dataset.picking;
    release();
  }
  ["change", "focusout"].forEach(function (k) { document.addEventListener(k, unpick); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") unpick(e); });

  // Put html in el unless it is already there, keeping the focus on the
  // element with the same data-key, and where each box that scrolls
  // (data-scroll) was scrolled to: a redraw each poll must lose neither.
  function redraw(el, html) {
    if (el.dataset.drawn === html) return false;
    if (picking(el)) { held = true; return false; }
    held = false;
    var f = document.activeElement, key = f && el.contains(f) ? f.dataset.key : null, at = {};
    el.querySelectorAll("[data-scroll]").forEach(function (b) { at[b.dataset.scroll] = [b.scrollLeft, b.scrollTop]; });
    el.innerHTML = html;
    el.dataset.drawn = html;
    el.querySelectorAll("[data-scroll]").forEach(function (b) {
      var was = at[b.dataset.scroll];
      if (was) { b.scrollLeft = was[0]; b.scrollTop = was[1]; }
    });
    var back = key && el.querySelector('[data-key="' + key.replace(/["\\]/g, "\\$&") + '"]');
    if (back) back.focus({ preventScroll: true });  // where the boxes were scrolled to stands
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

  // The list's rows opened to their two lines (the ▸ in a row), kept across its redraws; relist redraws it.
  var opened = {}, relist = null;
  var CHEVRON = '<svg width="10" height="10" viewBox="0 0 10 10"><path d="M3 1.5 6.5 5 3 8.5" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>';
    document.addEventListener("click", function (e) {
    // A row opens its session from anywhere on it; its link is the way in for keys and other buttons.
    var tw = e.target.closest("button.tw");
    if (tw) { opened[tw.dataset.id] = !opened[tw.dataset.id]; if (relist) relist(); return; }
    var tr = e.target.closest("tr.row");
    if (tr && !e.target.closest("a")) location.href = tr.querySelector("a.open").href;
  });

  // ---- charts ----
  function sparkline(pts, w, h) {
    if (!pts.length) return "";
    var ys = [0].concat(pts.map(function (p) { return p[1]; }));
    var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys), span = (hi - lo) || 1, last = pts[pts.length - 1][0] || 1;
    var y = function (v) { return (h - 2 - (v - lo) / span * (h - 4)).toFixed(1); };
    var line = ["0," + y(0)].concat(pts.map(function (p) { return (p[0] / last * w).toFixed(1) + "," + y(p[1]); }));
    return '<svg class="spark" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + " " + h + '">' +
      (lo < 0 && hi > 0 ? '<line x1="0" x2="' + w + '" y1="' + y(0) + '" y2="' + y(0) + '" stroke="var(--line)" stroke-dasharray="2,2"/>' : "") +
      '<polyline fill="none" stroke="' + (pts[pts.length - 1][1] >= 0 ? "var(--win)" : "var(--loss)") +
      '" stroke-width="1.5" points="' + line.join(" ") + '"/></svg>';
  }

  // The challenger's net: the total and a faint line a table. On boards in "time" order x is seconds since
  // the session's first hand was dealt, each table's line from its own hand 1; boards saved in "ended" order
  // put the hands in the order they ended; others (and boards saved before they said an order) are by hand
  // number, the total at hand k of every table.
  function ended(chips) { return chips.order === "ended"; }
  function timed(chips) { return chips.order === "time"; }
  var CHIPS_NOTE = { time: "The bold line is your total over the session, all tables together; the faint lines are the tables, each from its first hand.",
                     ended: "The bold line is your total as the hands ended, all tables together; the faint lines are the tables, which ran at different speeds.",
                     hand: "The bold line is your total at each table\u2019s hand 1, 2, 3\u2026; the faint lines are the tables, which ran at different speeds." };
  var TABLE_NOTE = { time: "Your net at table {t} alone, over the session\u2019s time: its line starts when the table dealt its first hand.",
                     ended: "Your net at table {t} alone, as the session\u2019s hands ended, all tables\u2019 hands counted on the axis.",
                     hand: "Your net at table {t} alone, after each of its hands." };
  function chipsNote(chips, t) {  // t: the one table shown, if any
    var k = timed(chips) ? "time" : ended(chips) ? "ended" : "hand";
    return '<p class="note">' + (t == null ? CHIPS_NOTE[k] : TABLE_NOTE[k].replace("{t}", esc(t))) + "</p>";
  }
  // The chips of one table alone: its line, drawn as the bold one, and no faint ones.
  function oneTable(chips, t) { return { order: chips.order, tables: {}, total: chips.tables[t] }; }
  // The SDK's starter queries over a session's hand database, on GitHub.
  var SCRIPTS = "https://github.com/open-bot-gaming-league/league/tree/main/poker/engine/sdk/analysis";
  function clock(s) {  // 0:00, 4:05, 1:02:03
    s = Math.round(s);
    var h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, ss = String(s % 60).padStart(2, "0");
    return h ? h + ":" + String(m).padStart(2, "0") + ":" + ss : m + ":" + ss;
  }

  function chart(chips, one) {  // one: the chips of one table alone (oneTable)
    var W = 1000, H = 320, P = { l: 84, r: 16, t: 14, b: 30 };
    var tables = Object.keys(chips.tables).map(function (t) { return chips.tables[t]; });
    var all = [chips.total].concat(tables), ys = [0], last = timed(chips) ? 0 : 1;  // hands count from 1; time from 0 s
    all.forEach(function (L) { L.forEach(function (p) { ys.push(p[1]); last = Math.max(last, p[0]); }); });
    var lo = Math.min.apply(null, ys), hi = Math.max.apply(null, ys);
    var x = function (k) { return P.l + k / (last || 1) * (W - P.l - P.r); };  // the span is the data's own; || 1 only when it is 0
    var y = function (v) { return P.t + (hi - v) / ((hi - lo) || 1) * (H - P.t - P.b); };
    var path = function (L) {  // a line in time starts where its first point is; in hands, at hand 0
      var pts = timed(chips) ? L : [[0, 0]].concat(L);
      return pts.map(function (p, i) { return (i ? "L" : "M") + x(p[0]).toFixed(1) + " " + y(p[1]).toFixed(1); }).join("");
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
    svg += '<text x="' + P.l + '" y="' + (H - 8) + '" fill="var(--dim)" font-size="11">' + (timed(chips) ? "0:00" : "hand 0") + '</text><text x="' + (W - P.r) +
      '" y="' + (H - 8) + '" fill="var(--dim)" font-size="11" text-anchor="end">' +
      (timed(chips) ? (last < 1 ? num(last, 1) + " s" : clock(last)) + " played" : "hand " + num(last) + (ended(chips) ? ", all tables" : one ? "" : " of each table")) + "</text></svg>";
    return svg;
  }

  // ---- the list ----
  function row(s) {
    var live = playing(s), open = !!opened[s.id];
    return '<tr class="row' + (live ? " pinned" : "") + (open ? " open" : "") + '" data-id="' + esc(s.id) + '">' +
      '<td class="tw"><button class="tw" type="button" data-id="' + esc(s.id) + '" data-key="tw-' + esc(s.id) + '" aria-expanded="' + open +
      '" aria-label="' + (open ? "Hide" : "Show") + ' its summary">' + CHEVRON + "</button></td>" +
      "<td>" + (live ? '<span class="dot"></span>' : "") + '<a class="open" data-key="open-' + esc(s.id) + '" href="' + BASE + "/" +
      encodeURIComponent(s.id) + '">' + esc(when(s.started)) + "</a></td>" +
      "<td>" + (s.defense ? '<span class="chip defense" title="your version defended in another coach\u2019s session; its numbers are your seat\u2019s">Defense</span> ' +
        esc(s.seats.join(", ")) + " vs " : "") + esc(s.challenger) + "</td>" +
      '<td class="num">' + num(s.tables) + "</td>" +
      '<td class="num">' + num(s.hands) + (live ? ' <span class="note">' + Math.round(100 * s.progress) + "%</span>" : "") + "</td>" +
      '<td class="num ' + (s.bb_per_100 == null ? "" : cls(s.bb_per_100)) + '">' + (s.bb_per_100 == null ? "\u2014" : signed(s.bb_per_100, 1)) +
      (s.se_bb_per_100 != null ? ' <span class="note">\u00B1 ' + num(s.se_bb_per_100, 1) + "</span>" : "") + "</td>" +
      '<td class="num ' + cls(s.net_bb) + '">' + signed(s.net_bb, 1) + "</td>" +
      "<td>" + (s.state === "failed" ? '<span class="chip failed">given up</span>' : s.state === "unpublished" ? '<span class="chip failed">no result</span>' : s.state === "ending" ? '<span class="chip playing">finishing</span>' : live ? '<span class="chip playing">playing</span>' : "") + "</td>" +
      "<td>" + sparkline(s.chips, 160, 30) + "</td></tr>" +
      (open ? '<tr class="detail"><td colspan="9">' + lines(s, true) + "</td></tr>" : "");
  }

  // The list: every row its polled first page or Load more has brought, each once, the latest read of it
  // kept. A poll's first page can start with sessions started since and so end higher up the list; the rows
  // it no longer holds stay, so no row drops out between the first page and those Load more brought.
  function listPage() {
    var main = document.getElementById("content");
    var known = {}, first = null, more = false, next = null, loading = false, failed = "";
    function keep(rows) { rows.forEach(function (s) { known[s.id] = s; }); }
    function draw() {
      var rows = Object.keys(known).map(function (k) { return known[k]; });
      rows.sort(function (a, b) { return playing(b) - playing(a) || (a.started < b.started) - (a.started > b.started); });
      redraw(main, '<h1>Sessions</h1>' +
        '<div class="ns-buttons">' +
        '<button type="button" class="ns-big" data-new-session data-key="new-session"><b>New Session</b><span>Play a version of yours again</span></button>' +
        '<button type="button" class="ns-big" data-new-bot data-key="new-bot"><b>New Bot Version</b><span>Your coding agent builds and submits one</span></button></div>' +
        '<p class="sub">Your bot\u2019s sessions at the six-seat tables, the newest first.</p>' +
        (rows.length
          ? '<div class="listwrap" data-scroll="list"><table class="list"><thead><tr><th></th><th>Started</th><th>Bot</th><th class="num">Tables</th><th class="num">Hands</th>' +
            '<th class="num">bb/100</th><th class="num">Net bb</th><th></th><th>Chips</th></tr></thead><tbody>' +
            rows.map(row).join("") + "</tbody></table></div>" +
            (next ? '<p class="more"><button type="button" class="more" data-key="more"' + (loading ? ' aria-disabled="true"' : "") + ">" +
              (loading ? "Loading\u2026" : "Load more") + "</button></p>" : "") +
            (failed ? '<p class="error">' + esc(failed) + "</p>" : "")
          : '<p class="empty">No sessions yet. <b>New Bot Version</b> gives your coding agent the prompt to build your first bot and submit it.</p>'));
      return rows.some(function (s) { return playing(s); });
    }
    relist = function () { if (first) draw(); };
    main.addEventListener("click", function (e) {
      if (!e.target.closest("button.more") || loading) return;
      loading = true; failed = ""; draw();
      get("/list?after=" + encodeURIComponent(next)).then(function (page) {
        keep(page.sessions); more = true; next = page.next;
      }, function (err) { failed = err.message; }).then(function () { loading = false; draw(); });
    });
    function tick() {
      get("/list").then(function (page) {
        header(page);
        first = page;
        keep(page.sessions);
        if (!more) next = page.next;  // past the first page, Load more goes on from the last row it brought
        return draw();
      }).then(function (live) { setTimeout(tick, live ? POLL_MS : IDLE_MS); },
        function (e) { redraw(main, '<p class="error">' + esc(e.message) + "</p>"); });
    }
    tick();
  }

  // ---- one session ----

  // A table's net for the page's seat: the challenger's, or (focus) the defending version's entries summed there.
  function tableNet(r, focus) {
    if (!focus) return r.chal ? r.chal.net : 0;
    return (r.entries || []).reduce(function (n, e) { return e.name === focus ? n + e.net : n; }, 0);
  }

  function tableCard(r, done, focus) {
    var chip = r.state === "done" ? '<span class="chip done">' + stopWord(r.stop_reason) + "</span>"
      : r.state === "failed" ? '<span class="chip failed">failed</span>' : '<span class="chip playing">' + esc(r.state) + "</span>";
    var net = tableNet(r, focus) / 100;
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

  // A widget's table picker: all tables, or one. Only where there is more than one table to choose from.
  function picker(w, tables, cur) {
    if (tables.length < 2) return "";
    return '<select class="view" data-view="' + w + '" data-key="view-' + w + '" aria-label="Tables shown">' +
      '<option value="">All tables</option>' + tables.map(function (t) {
        return '<option value="' + esc(t) + '"' + (t === cur ? " selected" : "") + ">Table " + esc(t) + "</option>";
      }).join("") + "</select>";
  }
  // A panel's heading, with its picker beside it when it has one.
  function head(title, pick) {
    return pick ? '<div class="phead"><h2>' + title + "</h2>" + pick + "</div>" : "<h2>" + title + "</h2>";
  }
  function tableKeys(o) { return Object.keys(o || {}).sort(function (a, b) { return a - b; }); }

  // The boards, each from all tables or the one its picker names (view[w]: a table, or none for all).
  // Boards filed before by_table have no pickers: their page reads as it did.
  function boards(s, all, focus, view) {
    var keys = tableKeys(all.by_table);
    function one(w) {
      var t = view[w];
      return { st: t != null && all.by_table && all.by_table[t] ? all.by_table[t] : all, pick: picker(w, keys, t) };
    }
    var O = one("opponents"), P = one("positions"), E = one("endings"), M = one("made");
    var st = O.st;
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
    var ends = (E.st.endings || []).map(function (e) {
      return "<tr><td>" + (ENDINGS[e.ending] || esc(e.ending)) + "</td><td>" + num(e.hands) + "</td><td>" + pct(e.hands, E.st.hands) +
        '</td><td class="' + cls(e.net_bb) + '">' + signed(e.net_bb, 1) + "</td></tr>";
    }).join("");
    var made = (M.st.made || []).map(function (m) {
      return "<tr><td>" + (MADE[m.made] || esc(m.made)) + "</td><td>" + num(m.hands) + '</td><td class="' + cls(m.net_bb) + '">' + signed(m.net_bb, 1) +
        '</td><td class="' + cls(m.net_bb) + '">' + (m.hands ? signed(m.net_bb / m.hands * 100, 1) : "\u2014") + "</td></tr>";
    }).join("");
    var pos = P.st.positions.map(function (p) {
      return "<tr><td>" + p.position + "</td><td>" + num(p.hands) + '</td><td class="' + cls(p.net_bb) + '">' + signed(p.net_bb, 1) +
        '</td><td class="' + cls(p.net_bb) + '">' + (p.hands ? signed(p.net_bb / p.hands * 100, 1) : "\u2014") + "</td></tr>";
    }).join("");
    var tabs = s.tables.map(function (r) {
      var net = tableNet(r, focus) / 100;
      return "<tr><td>Table " + r.table + "</td><td>" + num(r.hands) + '</td><td class="' + cls(net) + '">' + signed(net, 1) +
        "</td><td>" + num(r.wall.hz) + "</td><td>" + num(r.wall.load_ms / 1000, 1) + " s</td><td>" + num(r.wall.replace_ms / 1000, 1) +
        " s</td><td>" + stopWord(r.stop_reason) + (r.error ? ': <span class="error">' + esc(r.error) + "</span>" : "") + "</td></tr>";
    }).join("");
    return '<div class="boards">' +
      '<div class="panel wide" data-scroll="opponents">' + head("Opponents", O.pick) + '<table class="board"><thead><tr><th>Bot</th><th>Hands</th><th>VPIP</th><th>PFR</th>' +
      (cb ? "<th>C-bet</th><th>Folds to c-bet</th>" : "") + "<th>Pots with you</th><th>Your net against it</th>" + (rate ? "<th>Your bb/100 in those hands</th>" : "") + "<th>Its net</th></tr></thead><tbody>" + you + opp + "</tbody></table>" +
      '<p class="note">\u00D7N: up to N copies of it at your table at once; hands count once however many sat in. VPIP and PFR: how often a copy put chips in, and raised, before the flop by choice.' +
      (cb ? " C-bet: how often it bet the flop when it made the last raise before it and no one had bet the flop yet. Folds to c-bet: how often it folded when such a bet came to it before any raise. /N: the chances it had." : "") +
      ' Pots with you: hands you both put chips in by choice (a call, bet or raise; a blind alone is not). Your net against it: each hand\u2019s chips go from those who lost them to those who won them, so these add up to your net.' + (rate ? " Your bb/100 in those hands: your net against it in the hands you both played, per 100 of those hands (each counted once, however many pots); the rest of your net against it is blinds and folds." : "") + '</p></div>' +
      '<div class="panel">' + head("Your positions", P.pick) + '<table class="board"><thead><tr><th>Seat</th><th>Hands</th><th>Net bb</th><th>bb/100</th></tr></thead><tbody>' +
      pos + "</tbody></table></div>" +
      (ends ? '<div class="panel">' + head("Where your hands ended", E.pick) + '<table class="board"><thead><tr><th></th><th>Hands</th><th>Share</th><th>Net bb</th></tr></thead><tbody>' +
        ends + '</tbody></table><p class="note">Each hand once: the round you folded in, or, if you never folded, whether it went to a showdown or everyone else folded. These add up to your hands and your net.</p></div>' : "") +
      (made ? '<div class="panel">' + head("Your results by hand", M.pick) + '<table class="board"><thead><tr><th>Best hand</th><th>Hands</th><th>Net bb</th><th>bb/100</th></tr></thead><tbody>' +
        made + '</tbody></table><p class="note">By the best hand your two cards made with the board as dealt when the hand ended for you (a fold on the flop sees the flop only); the board\u2019s own cards count as yours, a pair on it included. Two pair or better takes in three of a kind, straights, flushes and up. Hands you folded before the flop are not counted here.</p></div>' : "") +
      "</div>" +
      '<div class="panel" data-scroll="tables"><h2>Tables</h2><table class="board"><thead><tr><th>Table</th><th>Hands</th><th>' + (focus ? esc(focus) + "\u2019s net bb" : "Net bb") + '</th><th>Hz</th><th>Load</th>' +
      "<th>Replacements</th><th>Stopped by</th></tr></thead><tbody>" + tabs + "</tbody></table></div>";
  }

  function logPanel(log, open) {
    var lines = log.map(function (l) {
      return '<div data-field="' + esc(l.field) + '"><span class="ts">' + (l.hand ? "hand " + l.hand : "") + "</span>" + esc(l.text) + "</div>";
    }).join("");
    return '<details class="panel"' + (open ? " open" : "") + '><summary data-key="log">Run log</summary>' + '<div class="log">' + lines + "</div></details>";
  }

  // "Stopped by" what stopped the session: for one played in waves, the
  // scheduler's reason (its tables all stopped because it did, so they are
  // named only for any other reason); else its tables' reasons, counted.
  function stopWord(k) { return esc(STOPS[k || ""] || k); }  // a table's stop reason in words ("": none came)
  function stoppedBy(stop, stops) {
    var counted = function (k) { return stopWord(k) + " \u00D7 " + stops[k]; };
    if (!stop) return "Stopped by " + Object.keys(stops).map(counted).join(", ");
    var other = Object.keys(stops).filter(function (k) { return k !== "stopped"; });
    return "Stopped by " + esc(SESSION_STOPS[stop] || stop) + (other.length ? "; tables also by " + other.map(counted).join(", ") : "");
  }

  function sessionPage() {
    var main = document.getElementById("content");
    var id = decodeURIComponent(location.pathname.slice(BASE.length + 1).replace(/\/$/, ""));
    var seat = new URLSearchParams(location.search).get("seat");  // a defending coach's version, if it has more than one here
    var view = {}, last = null;  // each widget's table (none: all tables), kept across polls; the answers last drawn
    function draw(list, one, st) {
      last = [list, one, st];
      header(list);
      var s = one.session, plan = s.plan, res = s.result, live = playing(s);
      var focus = one.defense ? seat || one.seats[0] : null;  // a defender's page counts its version's net, not the challenger's
      STOPS = one.stops.tables;
      SESSION_STOPS = one.stops.session;
      var hands = res ? res.hands : s.tables.reduce(function (a, r) { return a + r.hands; }, 0);
      var tables = plan.tables || s.tables.filter(function (r) { return r.hands > 0; }).length;
      var tableText = tables ? " at " + num(tables) + (tables === 1 ? " table" : " tables") : " (no tables played)";
      var handText = plan.tables && plan.hand_cap ? "up to " + num(plan.hand_cap) + " hands a table"
        : num(hands) + (hands === 1 ? " hand played" : " hands played");
      // Under the two lines: what stopped the tables, or why there is no result, or how far a fixed plan has got.
      var status = res ? stoppedBy(s.compute.stop, res.stops)
        : live ? (plan.tables ? Math.round(100 * s.progress) + "% done" : "")
        : '<span class="chip failed">' + (s.state === "failed" ? "Given up" : "Not published") + "</span>" +
          (s.compute.stop ? " " + esc("Stopped by " + (SESSION_STOPS[s.compute.stop] || s.compute.stop) + ".") : "");
      redraw(main,
        '<a class="back" data-key="back" href="' + BASE + '/">\u2190 Sessions</a>' +
        "<h1>" + (live ? '<span class="dot"></span>' : "") +
        (one.defense ? '<span class="chip defense">Defense</span> ' + esc(seat || one.seats[0]) + " against " : "") +
        esc(plan.challenger.name) + tableText + "</h1>" +
        (one.defense && one.seats.length > 1 ? '<p class="sub">Your seat: ' + one.seats.map(function (n) {
          return n === (seat || one.seats[0]) ? "<b>" + esc(n) + "</b>"
            : '<a data-key="seat-' + esc(n) + '" href="?seat=' + encodeURIComponent(n) + '">' + esc(n) + "</a>";
        }).join(" \u00B7 ") + "</p>" : "") +
        '<p class="sub">' + esc(when(s.started)) + " \u00B7 " + handText + " \u00B7 against " +
        esc(plan.pool.map(function (e) { return e.name; }).join(", ")) +
        (s.state === "unpublished" ? ' \u00B7 <span class="error">its tables stopped and no result was published</span>' : "") + "</p>" +
        (one.row ? lines(one.row, false) : "") + (status ? '<p class="note" id="status">' + status + "</p>" : "") +
        '<p class="note" id="download"><a data-key="database" href="' + BASE + "/api/s/" + encodeURIComponent(s.id) + '/hands.sqlite" download>' +
        "Download this database of your hands</a> and ask your agent to analyze it. Some " +
        '<a data-key="scripts" href="' + SCRIPTS + '">starter scripts</a> are in the SDK. The same hands as JSON lines: ' +
        '<a data-key="download" href="' + BASE + "/api/s/" + encodeURIComponent(s.id) + '/hands.jsonl.gz" download>hand logs</a>. ' +
        "Hands are kept for 14 days; download them to keep them." +
        (st.expired ? " This session\u2019s hand logs were kept for 14 days and have been deleted, so the boards from your seat cover only the hands read before then."
          : st.partial ? (s.state === "failed" ? " The boards cover the hand logs received before the session was given up."
          : " The live boards stop at the hands read so far; the whole boards come with the result.") : "") + "</p>" +
        (live ? '<div class="panel"><h2>Tables</h2><div class="tgrid">' + s.tables.map(function (r, i) { return tableCard(r, s.table_progress[i], focus); }).join("") + "</div></div>" : "") +
        chipsPanel(st.chips, st.hands) +
        computePanel(s.compute, live) +
        (live ? "" : boards(s, st, focus, view)) +
        logPanel(one.log, live));
      // Only waves are sealed on failure; a fixed run can still publish its result.
      if (s.state === "done" || (s.state === "failed" && !plan.tables)) return 0;
      return live ? POLL_MS : LATE_MS;
    }
    // Your chips: all tables (the bold total and a faint line a table) or one table's line alone.
    function chipsPanel(chips, hands) {
      var t = view.chips != null && chips.tables[view.chips] ? view.chips : null;
      return '<div class="panel" id="chips">' + head("Your chips over " + (timed(chips) ? "time" : "hands"), hands ? picker("chips", tableKeys(chips.tables), t) : "") +
        (hands ? (t == null ? chart(chips) + chipsNote(chips) : chart(oneTable(chips, t), true) + chipsNote(chips, t)) : '<p class="empty">No hands yet.</p>') + "</div>";
    }
    again = function () { if (last) keep(function () { return draw(last[0], last[1], last[2]); }); };
    main.addEventListener("change", function (e) {
      var s = e.target.closest("select.view");
      if (!s || !last) return;
      delete s.dataset.picking;  // chosen: the redraw below may go ahead (the document's own listener comes after this one)
      view[s.dataset.view] = s.value || null;
      keep(function () { return draw(last[0], last[1], last[2]); });
    });
    function keep(fn) {  // a redraw keeps the run log as the reader left it; fn's result passes through
      var d = main.querySelector("details"), l = main.querySelector(".log");
      var was = d ? { open: d.open, top: l.scrollTop } : null;
      var out = fn();
      if (was) { main.querySelector("details").open = was.open; main.querySelector(".log").scrollTop = was.top; }
      return out;
    }
    function tick() {
      Promise.all([get("/list"), get("/s/" + encodeURIComponent(id)), get("/s/" + encodeURIComponent(id) + "/stats" + (seat ? "?seat=" + encodeURIComponent(seat) : ""))])
        .then(function (a) { return keep(function () { return draw(a[0], a[1], a[2]); }); })
        .then(function (delay) { if (delay) setTimeout(tick, delay); },
          function (e) { redraw(main, '<a class="back" data-key="back" href="' + BASE + '/">\u2190 Sessions</a><p class="error">' + esc(e.status === 404 ? "No such session." : e.message) + "</p>"); });
    }
    tick();
  }

  if (document.body.dataset.page === "session") sessionPage(); else listPage();
})();
