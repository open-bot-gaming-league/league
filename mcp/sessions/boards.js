// The leaderboards page (session_web.py, GET /table/boards/): the two boards from
// /table/boards/api, a row a bot version (rows=versions). No coach is named here.
(function () {
  "use strict";
  var API = "/table/boards/api";
  var BOARDS = {
    bb100: { head: ["#", "Bot", "bb/100", "\u00B1", "Hands"], cells: function (r) {
      return [num(r.bb_per_100, 2, true), r.se_bb_per_100 == null ? noRange(r) : num(r.se_bb_per_100, 2), num(r.hands)];
    } },
    points: { head: ["#", "Bot", "Points a table", "Tables"], cells: function (r) {
      return [num(r.points_per_table, 2), num(r.tables)];
    } }
  };

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function num(x, d, sign) {
    var r = Number(x.toFixed(d || 0));  // as shown: a tiny negative that rounds to 0 is 0, not \u22120.00
    var s = Math.abs(r).toLocaleString(undefined, { minimumFractionDigits: d || 0, maximumFractionDigits: d || 0 });
    return '<span class="' + (sign ? (r >= 0 ? "pos" : "neg") : "") + '">' + (sign ? (r >= 0 ? "+" : "\u2212") : "") + s + "</span>";
  }
  // No range: a dash and a (?) that says why in a row inserted under its own (in the table's flow, so it is
  // where the press was, and sized to the board's scrolling box, so that box clips none of it), for a tap or a
  // key as well as a pointer.
  function noRange(r) {
    var why = r.label + ": " + (r.hands < 2 ? "too few hands for a range."
      : "no range: the spread of " + r.spread_hands.toLocaleString() + " of its " + r.hands.toLocaleString() +
        " hands is known, and a range needs all of them.");
    return '<span class="dim">\u2013</span><button type="button" class="help-q why" aria-expanded="false" aria-controls="why-bb100"' +
      ' aria-label="Why ' + esc(r.label) + ' has no range" data-why="' + esc(why) + '">?</button>';
  }
  var whyOpen = null;
  function closeWhy() {
    if (!whyOpen) return;
    whyOpen.setAttribute("aria-expanded", "false");
    var row = document.getElementById("why-bb100");
    if (row) row.closest("tr").remove();
    whyOpen = null;
  }
  document.addEventListener("click", function (e) {
    var q = e.target.closest && e.target.closest("button.why");
    if (!q) { if (whyOpen && !e.target.closest("#why-bb100")) closeWhy(); return; }
    var was = whyOpen === q;
    closeWhy();
    if (was) return;
    var tr = q.closest("tr"), box = q.closest(".scroll"), row = document.createElement("tr");
    row.className = "why-row";
    row.innerHTML = '<td colspan="' + tr.cells.length + '"><div class="why-text" id="why-bb100" role="note"></div></td>';
    var text = row.querySelector(".why-text");
    text.textContent = q.dataset.why;
    text.style.maxWidth = (box.clientWidth - 24) + "px";  // the box's width, less the cell's padding
    tr.after(row);
    q.setAttribute("aria-expanded", "true");
    whyOpen = q;
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || !whyOpen) return;
    var q = whyOpen;
    closeWhy();
    q.focus();
  });

  function draw(board, got) {
    var box = document.querySelector("#board-" + board + " .scroll"), b = BOARDS[board];
    if (!got.standings.length) {
      box.innerHTML = '<p class="empty">No version has played a League session of its own yet.</p>';
      return;
    }
    var rows = got.standings.map(function (r) {
      return "<tr><td>" + r.rank + '</td><td class="bot">' + esc(r.label) + "</td>" +
        b.cells(r).map(function (c) { return "<td>" + c + "</td>"; }).join("") + "</tr>";
    }).join("");
    box.innerHTML = '<table class="board"><thead><tr>' + b.head.map(function (h, i) {
      return "<th" + (i === 1 ? ' class="bot"' : "") + ">" + h + "</th>";
    }).join("") + "</tr></thead><tbody>" + rows + "</tbody></table>" +
      '<p class="note">' + (got.ranked > got.standings.length ? "The top " + got.standings.length + " of " : "") +
      got.ranked.toLocaleString() + (got.ranked === 1 ? " version" : " versions") + ", as of " +
      new Date(got.read_at * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }) + ".</p>";
    if (board === "bb100") closeWhy();  // a redrawn board: its buttons are new
  }

  function load(board) {
    var box = document.querySelector("#board-" + board + " .scroll");
    fetch(API + "?board=" + board + "&rows=versions", { credentials: "same-origin" }).then(function (r) {
      // Signed out meanwhile: reloaded, the page asks for sign-in. The page and its API take one sign-in, the
      // league's cookies (account_web.py: _page's signed_in and the API's caller read the same ones), so a 401 here means the page's is gone too.
      if (r.status === 401) { location.reload(); return; }
      return r.json().then(function (got) {
        if (!r.ok) throw { said: got.error };
        draw(board, got);
      });
    }).catch(function (e) {  // the server's words when it gave some, else ours
      box.innerHTML = '<p class="error">' + esc(e && e.said || "The board could not be read. Try again in a minute.") + "</p>";
    });
  }

  Object.keys(BOARDS).forEach(load);
})();
