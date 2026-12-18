// New Bot Version (account_web.py, GET /table/bots/new): a fresh submit key
// (POST /table/api/submit-key, submit_keys.py) put into the prompt for the
// coach's coding agent, with this server's address. Each load mints one.
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };

  function fill(key) {
    var text = $("prompt-text").content.textContent.trim();
    $("prompt").textContent = text.split("{BASE}").join(location.origin).split("{KEY}").join(key);
    $("prompt-copy").disabled = false;
  }

  // Copy: the clipboard where the page may use it; otherwise (plain http, an iframe) select the text, ready for Ctrl+C.
  function copy() {
    var btn = $("prompt-copy"), code = $("prompt"), label = btn.querySelector("span");
    function done(ok) {
      btn.classList.toggle("ok", ok);
      label.textContent = ok ? "Copied" : "Press Ctrl+C";
      setTimeout(function () { btn.classList.remove("ok"); label.textContent = "Copy"; }, 1600);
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
  $("prompt-copy").onclick = copy;

  fetch("/table/api/submit-key", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: "{}" })
    .then(function (r) {
      if (r.status === 401) { location.reload(); return; }  // signed out meanwhile: the page asks for sign-in
      return r.json().then(function (got) {
        if (!r.ok) throw { said: got.error };
        fill(got.key);
      });
    }).catch(function (e) {  // the server's words when it gave some, else ours
      $("prompt").textContent = "";
      $("prompt-error").textContent = (e && e.said) || "The page could not make your submit key. Reload it in a minute.";
    });
})();
