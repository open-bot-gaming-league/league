// Your bots (account_web.py): the account's program token, and the bot versions it has submitted.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var API = "/table/api/";

  // One call to the league's API as the signed-in page: JSON both ways; an error answer throws its message.
  // Signed out, the page goes to sign-in and back here.
  function call(method, path, body) {
    var opts = { method: method, credentials: "same-origin", headers: {} };
    if (body !== undefined) { opts.headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(body); }
    return fetch(API + path, opts).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (b) {
        if (r.status === 401 && b.signIn) { location.href = "/table/signin?next=" + encodeURIComponent(location.pathname); }
        if (!r.ok) { var e = new Error(b.error || "HTTP " + r.status); e.status = r.status; throw e; }
        return b;
      });
    });
  }
  var when = function (s) { return new Date(s * 1000).toLocaleString(); };

  // The account's one program token, which a program sends as "Authorization: Bearer ...". Shown once, when
  // made (or regenerated); after that, its name, when it was made and last used.
  function showToken() {
    return call("GET", "token").then(function (b) {
      var t = b.token;
      $("token-make-row").hidden = !!t;
      $("token-have").hidden = !t;
      if (!t) return;
      $("token-name").textContent = t.label;
      $("token-when").textContent = "made " + when(t.created_at) + " \u00b7 " + (t.last_used_at ? "last used " + when(t.last_used_at) : "not used yet");
    });
  }
  // A token just made: a file to save in the coding agent's workspace (made here from the answer, so the token
  // is sent once), downloaded at once, and on the page too until it is left.
  var tokenURL = null;
  function showMade(made) {
    if (tokenURL) URL.revokeObjectURL(tokenURL);
    tokenURL = URL.createObjectURL(new Blob([made.token + "\n"], { type: "text/plain" }));
    var link = $("token-download");
    link.href = tokenURL;
    link.click();
    $("token-value").textContent = made.token;
    $("token-show").open = false;
    $("token-new").hidden = false; $("token-label").value = "";
  }
  function fail(err) { $("token-error").textContent = err.message; }
  function tokenStep(fn) {
    $("token-error").textContent = "";
    return Promise.resolve().then(fn).catch(fail).then(function () { return showToken().catch(fail); });
  }
  function makeToken() {
    return tokenStep(function () { return call("POST", "token", { label: $("token-label").value }).then(showMade); });
  }
  $("token-make").onclick = makeToken;
  $("token-label").addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); makeToken(); } });
  $("token-regenerate").onclick = function () {
    tokenStep(function () {
      if (!confirm("Regenerate the token? The one you have stops working at once; the new one is shown once.")) return;
      return call("POST", "token/regenerate", {}).then(showMade);
    });
  };
  $("token-revoke").onclick = function () {
    tokenStep(function () {
      if (!confirm("Revoke the token? A program using it stops at once.")) return;
      return call("POST", "token/revoke", {}).then(function () {
        $("token-new").hidden = true;
        if (tokenURL) { URL.revokeObjectURL(tokenURL); tokenURL = null; }
      });
    });
  };
  // Copy: the clipboard where the page may use it; otherwise (plain http, an iframe) select the text, ready for Ctrl+C.
  function copyText(btn, code) {
    var label = btn.firstChild;
    var done = function (ok) {
      btn.classList.toggle("ok", ok); label.textContent = ok ? "Copied" : "Select + Ctrl+C";
      setTimeout(function () { btn.classList.remove("ok"); label.textContent = "Copy"; }, 1600);
    };
    var select = function () {
      var r = document.createRange(); r.selectNodeContents(code);
      getSelection().removeAllRanges(); getSelection().addRange(r);
      try { return document.execCommand("copy"); } catch (e) { return false; }
    };
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(code.textContent).then(function () { done(true); }, function () { done(select()); });
    else done(select());
  }
  $("token-copy").onclick = function () { copyText($("token-copy"), $("token-value")); };

  // Where the six-seat table is on, a way for an agent to play beside the user with no token at all.
  fetch("/table/site/api/header", { credentials: "same-origin" }).then(function (r) { return r.json(); })
    .then(function (h) { $("token-ring-help").hidden = !(h.nav && h.nav.ring); }).catch(function () {});

  // The submitted versions, by bot and version, each with its division (bots.py; the help bubble in the column's head
  // says what each is); where submissions are not set up here (503), the error says so. Submitted and Plays at are
  // left out at a phone's width (bots.css).
  var PLAYS = { 1: "Nowhere (heads-up)", 2: "Six-seat tables" };
  var DIVISIONS = { beginner: "Beginner", practice: "Practice Bot", league: "League Bot" };
  function showVersions() {
    return call("GET", "bots").then(function (b) {
      var rows = b.bots.map(function (v) {
        var tr = document.createElement("tr");
        // A version's number (bot submit -version); one filed before numbers by its count, quietly.
        [v.name, "v" + (v.semver || v.version), when(v.created_at), PLAYS[v.abi] || "\u2014", DIVISIONS[v.division] || DIVISIONS.beginner].forEach(function (text, i) {
          var td = document.createElement("td");
          td.textContent = text;
          td.className = ["", v.semver ? "num" : "num quiet", "wide", "wide", "division " + (v.division in DIVISIONS ? v.division : "beginner")][i];
          tr.appendChild(td);
        });
        // A six-seat version plays a session again from its own row (newsession.js).
        var go = document.createElement("td");
        go.className = "go";
        if (v.abi === 2 && v.division !== "practice") {  // a Practice version plays no more sessions
          var b = document.createElement("button");
          b.type = "button";
          b.className = "ns-small";
          b.textContent = "New Session";
          b.setAttribute("data-new-session", "");
          b.dataset.bot = v.name;
          b.dataset.version = String(v.version);
          go.appendChild(b);
        }
        tr.appendChild(go);
        return tr;
      });
      var body = $("versions-list").querySelector("tbody");
      body.replaceChildren.apply(body, rows);
      $("versions-list").hidden = !rows.length;
      $("versions-none").hidden = !!rows.length;
      $("versions-open").hidden = !b.open;
    }).catch(function (err) { $("versions-error").textContent = err.message; });
  }

  showToken().catch(fail);
  showVersions();
})();
