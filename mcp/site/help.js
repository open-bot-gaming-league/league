// A help bubble, for any page of the site: /table/site/help.js, styled by
// /table/site/help.css. The markup:
//
//   <span class="help"><button type="button" class="help-q" aria-label="About ...">?</button>
//     <span class="help-text" hidden>...</span></span>
//
// Pressing the (?) opens its text under it and closes any other; pressing it
// again, Escape, a press anywhere outside the text, or focus moving elsewhere
// (Tab away) closes it. Opened, the
// text is moved sideways to stay inside the window, a phone's too. Bubbles
// on the page when it loads are set up then; one a page draws later is set
// up by obglHelp(itsContainer).
(function () {
  "use strict";
  var open = null, made = 0;

  function close() {
    if (!open) return;
    open.q.setAttribute("aria-expanded", "false");
    open.text.hidden = true;
    open = null;
  }
  function place(text) {
    text.style.left = "0px";
    var r = text.getBoundingClientRect(), w = document.documentElement.clientWidth, shift = 0;
    if (r.right > w - 8) shift = w - 8 - r.right;
    if (r.left + shift < 8) shift = 8 - r.left;
    text.style.left = shift + "px";
  }
  function wire(box) {
    var q = box.querySelector(".help-q"), text = box.querySelector(".help-text");
    if (!q || !text || q.hasAttribute("aria-controls")) return;
    if (!text.id) text.id = "help-" + (++made);
    text.setAttribute("role", "note");
    q.setAttribute("aria-controls", text.id);
    q.setAttribute("aria-expanded", "false");
    // Focus leaving the bubble (Tab away, even off the page's last control) closes it; a press on its text
    // keeps focus in it (tabindex -1), so reading or selecting the text does not.
    text.setAttribute("tabindex", "-1");
    box.addEventListener("focusout", function (e) {
      if (open && open.q === q && !box.contains(e.relatedTarget)) close();
    });
    q.addEventListener("click", function (e) {
      e.stopPropagation();
      var was = open && open.q === q;
      close();
      if (was) return;
      text.hidden = false;
      q.setAttribute("aria-expanded", "true");
      place(text);
      open = { q: q, text: text };
    });
  }
  function wireAll(root) { [].forEach.call((root || document).querySelectorAll(".help"), wire); }

  document.addEventListener("click", function (e) { if (open && !open.text.contains(e.target)) close(); });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape" || !open) return;
    var q = open.q;
    close();
    q.focus();
  });
  window.obglHelp = wireAll;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { wireAll(); });
  else wireAll();
})();
