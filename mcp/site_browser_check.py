"""A headless-browser check of the league's header on the session pages
(mcp/site/league.js; the table pages' own checks see it on theirs). Run by
mcp/test_site_browser.py, which serves the league with a session
directory and a fake GitHub; not shipped.

    <python with playwright> site_browser_check.py <base URL> [shot dir]

Prints OK or FAIL per step; exit 0 when every step passes.
$OBGL_LEAGUE_CONNECTOR: the league's connector address, which FOLD puts in the cards.
Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

NAV = ["Sessions", "Boards", "Live Table", "Your bots", "Docs"]  # signed in
WAYS = ["/table/ring/", "/docs/connect", "/docs/sdk"]  # the landing page's ways in: its cards, and its table's buttons
# The window shapes the landing page must fit (FOLD): a phone both ways, a tablet, laptops, 1080p, ultrawide, short-wide.
SHAPES = [("phone-portrait", 390, 844), ("phone-landscape", 844, 390), ("tablet", 768, 1024), ("small-laptop", 1024, 600),
          ("laptop", 1366, 768), ("fhd", 1920, 1080), ("ultrawide", 2560, 1080), ("short-wide", 1600, 560)]
# The landing page's windows past the shapes that its layout has broken at before (FOLD), each a regression check:
# the heading above the fold where it is needed (641 px wide and up, 380 px tall and up), and everywhere nothing over
# the table and no sideways scroll. The dense sweep of every window is landing_sweep_check.py, run on demand.
EDGE_WINDOWS = [
    (640, 700), (641, 700),  # either side of where the phone's layout ends
    (800, 680),  # one column, below 861 px: two columns there left the blurb too narrow and the heading below the fold
    (881, 800),  # two columns, the headline on two lines: a fixed table budget pushed the heading below the fold
    (861, 601), (861, 630), (861, 631),  # either side of where a short window puts the heading under the table
    (900, 320),  # under 380 px tall the table at its least height: the column must not shrink past it
    (300, 640), (320, 640), (340, 640),  # a phone: a three-line headline, and the league's address in the cards
]
HEAD_MIN_W, HEAD_MIN_H = 641, 380  # where 'How do you want to play?' must show above the fold
# At a window: the heading inside it, the table ending above what comes under it (the column's box can end before
# the table does, and the table would then overlap what follows), and no sideways scroll. Read straight after a
# resize: the layout is the page's own, not the frame's.
HEAD_IN = """() => { const r = document.querySelector('.ways-h').getBoundingClientRect();
  return [r.top >= 0 && r.bottom <= innerHeight,
    document.querySelector('.watch').getBoundingClientRect().bottom <= document.querySelector('.below').getBoundingClientRect().top + 0.5,
    document.documentElement.scrollWidth <= innerWidth]; }"""
# What is whole on screen at a window of [w, h], at its top: the table's buttons (inside the frame and the window, and drawn),
# the three cards, every plate inside the frame, the frame inside the window's width, and any sideways scroll.
FOLD = """([W, H]) => {
  const f = document.querySelector('.watch iframe'), F = f.getBoundingClientRect(), d = f.contentDocument;
  const whole = (r, x0, y0, x1, y1) => r.width > 0 && r.left >= x0 - 0.5 && r.top >= y0 - 0.5 && r.right <= x1 + 0.5 && r.bottom <= y1 + 0.5;
  const inWin = r => whole(r, 0, 0, W, H), inFrame = r => whole(r, 0, 0, F.width, F.height);
  const shift = r => ({ left: r.left + F.left, top: r.top + F.top, right: r.right + F.left, bottom: r.bottom + F.top, width: r.width });
  const drawn = (doc, a, x, y) => { for (let e = a; e; e = e.parentElement) { const s = doc.defaultView.getComputedStyle(e); if (s.display === 'none' || s.visibility !== 'visible' || +s.opacity === 0) return false; }
    const hit = doc.elementFromPoint(x, y); return !!hit && a.contains(hit); };
  const centre = r => [(r.left + r.right) / 2, (r.top + r.bottom) / 2];
  const items = [...document.querySelectorAll('ul.ways > li')], cards = items.map(e => e.getBoundingClientRect());
  // A way shows when it is drawn: no box up its tree hidden, see-through or not displayed, and the point at its centre
  // hits it, in the frame and on the page (nothing covers it or the frame). A card the same, on the page.
  const seen = a => { const [x, y] = centre(a.getBoundingClientRect()); return drawn(d, a, x, y) && drawn(document, f, x + F.left, y + F.top); };
  const links = [...d.querySelectorAll('#ways a.way')], ways = links.map(a => a.getBoundingClientRect());
  return { ways: ways.length === 3 && ways.every(r => inFrame(r) && inWin(shift(r))) && links.every(seen), cards: cards.length === 3 && cards.every(inWin) && items.every(e => drawn(document, e, ...centre(e.getBoundingClientRect()))),
           plates: [...d.querySelectorAll('.seat')].every(e => inFrame(e.getBoundingClientRect())),
           head: (h => !!h && inWin(h.getBoundingClientRect()) && drawn(document, h, ...centre(h.getBoundingClientRect())))(document.querySelector('.ways-h')),
           header_fits: (h => h.scrollWidth <= h.clientWidth)(document.querySelector('header.league-header')),
           frame_in: F.left >= -0.5 && F.right <= W + 0.5, scrolls_x: document.documentElement.scrollWidth > W,
           frame: [Math.round(F.width), Math.round(F.height)] };
}"""


# The league's header: whether its line fits (it never scrolls), the mark and Sign in / Sign out wholly on screen, and
# each item it may leave out, in the order it leaves them out, with whether it shows.
HEADER_FIT = """() => {
  const h = document.querySelector('header.league-header'), W = innerWidth;
  const on = e => !!e && e.getClientRects().length > 0, whole = e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= W; };
  const keys = ['nav-bots', 'nav-boards', 'nav-sessions', 'credits', 'nav-ring', 'feedback', 'nav-docs'];
  const el = k => k === 'credits' ? h.querySelector('.lg-credits') : h.querySelector('[data-key="' + k + '"]');
  return { fits: h.scrollWidth <= h.clientWidth,
           always: [h.querySelector('.lg-mark'), h.querySelector('#league-signout, #league-signin')].every(e => on(e) && whole(e)),
           order: keys.filter(k => el(k)).map(k => [k, on(el(k)) && whole(el(k))]) };
}"""


# Whether an element's text is wholly seen: at the corners and middle of each of its text's line boxes, a point
# inside the window whose topmost element is the element itself (nothing over it, no ancestor clipping it).
UNOBSCURED = """sel => {
  const e = document.querySelector(sel), range = document.createRange(), W = innerWidth, H = innerHeight, points = [];
  range.selectNodeContents(e);
  for (const r of range.getClientRects()) {
    for (const [x, y] of [[r.left + 1, r.top + 1], [r.right - 1, r.top + 1], [r.left + 1, r.bottom - 1], [r.right - 1, r.bottom - 1],
                          [(r.left + r.right) / 2, (r.top + r.bottom) / 2]]) {
      const inside = x >= 0 && x < W && y >= 0 && y < H, at = inside && document.elementFromPoint(x, y);
      points.push(inside && !!at && e.contains(at));
    }
  }
  return { all: points.length > 0 && points.every(Boolean), points: points.length, seen: points.filter(Boolean).length };
}"""


# The page's width, the outermost elements past the screen's right edge (not inside a box that scrolls),
# and each visual line of the summary lines: its parts grouped by their top, with each separator that shows.
PHONE_PAGE = """() => {
  const W = document.documentElement.clientWidth, wide = [];
  const scrolls = e => { for (let p = e.parentElement; p; p = p.parentElement) { const o = getComputedStyle(p).overflowX; if (o === 'auto' || o === 'scroll' || o === 'hidden') return true; } return false; };
  for (const e of document.querySelectorAll('body *')) {
    const r = e.getBoundingClientRect();
    if (r.width && r.right > W + 0.5 && !scrolls(e) && !(e.parentElement && e.parentElement.getBoundingClientRect().right > W + 0.5 && !scrolls(e.parentElement)))
      wide.push((e.tagName + '.' + e.className + '#' + e.id).slice(0, 80) + ' ' + Math.round(r.right));
  }
  const lines = [], dangling = [];
  for (const l of document.querySelectorAll('.summary .l1, .summary .l2')) {
    const rows = {};
    for (const c of l.children) {  // a part, and its separator if it is drawn (.lines clips one starting a line)
      const r = c.getBoundingClientRect(), sep = c.querySelector('.sep'), s = sep && sep.getBoundingClientRect();
      const shown = s && document.elementFromPoint((s.left + s.right) / 2, (s.top + s.bottom) / 2) === sep;  // drawn, not clipped
      const text = (shown ? '\u00B7 ' : '') + [...c.childNodes].filter(n => n !== sep).map(n => n.textContent).join('').trim();
      (rows[Math.round(r.top)] = rows[Math.round(r.top)] || []).push(text);
    }
    for (const t of Object.keys(rows).sort((a, b) => a - b)) {
      const text = rows[t].join(' ').trim();
      lines.push(text);
      if (text.startsWith('\u00B7') || text.endsWith('\u00B7')) dangling.push(text);
    }
  }
  return {width: document.documentElement.scrollWidth, wide, lines, dangling};
}"""


def said(locator):
    """A summary line's text as read: its parts (each a box of its own) one space apart."""
    return " ".join(locator.inner_text().split())


def measured_run(lost=False):
    """A session's run with times as measured in the cloud (three tables
    in two waves), put through session_open.compute as the server does:
    (compute, the hands at each table). lost: its last table's end, and
    its wave's, never came."""
    import session_open

    def at(s):  # seconds after 09:34:50 UTC, as a record's RFC 3339 time
        return f"2026-12-09T09:{34 + int(50 + s) // 60:02d}:{(50 + s) % 60:06.3f}Z"
    q = session_open.epoch(at(0))
    times = [(6.1, 18.1, 121.8, 3792), (8.5, 17.7, 121.7, 4653), (74.1, 84.1, 123.1, 1758)]
    records = [{"table": t, "state": "done", "stop_reason": "stopped", "hands": n,
                "wall": {"times": {"up": at(up), "loading": at(up + 0.5), "ready": at(ready), "hand1": at(ready + 0.01), "ended": at(end)}}}
               for t, (up, ready, end, n) in enumerate(times)]
    progress = {"launches": [{"wave": 1, "first": 0, "tables": 2, "per_task": 1, "at": q, "ended": q + 124},
                             {"wave": 2, "first": 2, "tables": 1, "per_task": 1, "at": q + 65, "ended": q + 126}]}
    if lost:  # the last table's end never came, nor its wave's: its record last showed 30 s of play
        records[2] = {**records[2], "state": "running", "wall": {"clock0": at(84.2), "elapsed_ms": 30_000,
                                                                 "times": {k: v for k, v in records[2]["wall"]["times"].items() if k != "ended"}}}
        progress["launches"][1]["ended"] = None
    return session_open.compute(progress, records, q, True), [n for *_, n in times]


def header(page):
    # Who is signed in, and the stats drawn from the session list: a fetch of its own, which can land later.
    page.wait_for_function("() => !!document.querySelector('header.league-header .lg-who')"
                           " && !!document.querySelector('header.league-header #league-latest')", timeout=10000)
    return page.evaluate("""() => { const h = document.querySelector('header.league-header');
  return { first: document.body.firstElementChild === h, brand: h.querySelector('.lg-brand').getAttribute('href'),
           nav: [...h.querySelectorAll('nav a')].map(a => [a.textContent, a.getAttribute('href'), a.classList.contains('lg-here')]),
           who: h.querySelector('.lg-who').textContent,
           latest: (h.querySelector('#league-latest a') || {}).getAttribute ? h.querySelector('#league-latest a').getAttribute('href') : null }; }""")


# Keys pressed on a focused header link, as the tables' key handlers see them
# (dispatched, so Enter does not also leave the page).
HEADER_KEYS = ["Enter", "r", "f", "c", "k", " "]

# The site's public pages (no sign-in): each in the league's shell.
PUBLIC = ["/", "/news", "/docs/", "/docs/privacy", "/docs/terms", "/docs/connect", "/docs/readme", "/docs/coding-agent", "/docs/sdk", "/table/feedback/"]

# The pages PINNED scrolls, signed in: the league's own and the reading pages.
PINNED = ["/", "/news", "/docs/connect", "/table/sessions/", "/table/sessions/alices", "/table/boards/", "/table/bots/", "/table/feedback/"]
# Scrolled to the end of the page: is the header at the top of the window, and on top there (the point at its mark is the header's)?
# A page that scrolls is checked at its own end. One that fits the window is checked where it stands, then gets a
# spacer at the end of its main and is checked scrolled, so every page is checked scrolled. The window must be what
# scrolls: a main that scrolls inside itself (its content past its own height) fails.
PINNED_AT = """() => { const h = document.querySelector('header.league-header');
  const look = () => { const b = h.querySelector('.lg-brand').getBoundingClientRect(), at = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return { top: Math.round(h.getBoundingClientRect().top), onTop: !!at && h.contains(at) }; };
  let fits = null;
  if (document.documentElement.scrollHeight <= innerHeight) {
    fits = look();
    const pad = document.createElement('div'); pad.style.height = (2 * innerHeight) + 'px'; (document.querySelector('main') || document.body).append(pad); }
  const room = document.documentElement.scrollHeight - innerHeight; window.scrollTo(0, room);
  const main = document.querySelector('main');
  return { room, fits, scrolled: scrollY > 0, inner: !!main && getComputedStyle(main).overflowY !== 'visible' && main.scrollHeight > main.clientHeight + 1, ...look() }; }"""
# A link to a part of the page: the last part below the window that the page can scroll to the top, given an id and
# its address; where it lands, against the header's bottom.
PINNED_LINK = """() => { const h = document.querySelector('header.league-header'), end = document.documentElement.scrollHeight - innerHeight;
  const at = [...document.querySelectorAll('main *')].filter(e => { const r = e.getBoundingClientRect(); return r.height > 0 && r.top + scrollY > innerHeight && r.top + scrollY < end; }).pop();
  if (!at) return null;
  at.id = at.id || 'pinned-part';
  location.hash = '#' + at.id;
  return { part: at.tagName + '#' + at.id, y: scrollY, top: at.getBoundingClientRect().top, under: h.getBoundingClientRect().bottom }; }"""


def press_on_header(page):
    """Focuses the header's last nav link and sends it HEADER_KEYS; returns the
    focused link's text."""
    return page.evaluate("""keys => { const a = [...document.querySelectorAll('header.league-header nav a')].pop();
  a.focus();
  for (const key of keys) a.dispatchEvent(new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true}));
  return document.activeElement === a ? a.textContent : null; }""", HEADER_KEYS)


def header_keeps_focus(page):
    """Redraws the header's stats twice (a session page hands its list on with
    obgl:sessions) with a nav link, then the latest session link, focused:
    returns the data-key focused after each redraw."""
    return page.evaluate("""() => {
  const h = document.querySelector('header.league-header');
  const list = net => ({sessions: [], recent: {hands: 100, net_bb: net, latest: {id: 'focus-check', net_bb: net}, partial: false}});
  const send = net => dispatchEvent(new CustomEvent('obgl:sessions', {detail: list(net)}));
  const got = [];
  send(5);
  h.querySelector('nav a').focus();
  send(6);
  got.push(document.activeElement.getAttribute('data-key'));
  h.querySelector('[data-key=latest]').focus();
  send(7);
  got.push(document.activeElement.getAttribute('data-key'), h.querySelector('[data-key=latest]').textContent);
  return got; }""")


def copy_works(page, origin, button, code):
    """A Copy button: it fills the clipboard and, with no clipboard, selects the text."""
    text = page.locator(code).inner_text().strip()
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
    page.locator(button).click()
    page.wait_for_function("b => document.querySelector(b + ' span').textContent === 'Copied'", arg=button, timeout=3000)
    assert page.evaluate("() => navigator.clipboard.readText()") == text, "Copy did not put the text on the clipboard"
    page.wait_for_function("b => document.querySelector(b + ' span').textContent === 'Copy'", arg=button, timeout=4000)
    page.evaluate("() => Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })")   # as on plain http
    page.evaluate("() => getSelection().removeAllRanges()")
    page.locator(button).click()
    assert page.evaluate("() => getSelection().toString().trim()") == text, "with no clipboard, Copy did not select the text"
    page.wait_for_function("b => document.querySelector(b + ' span').textContent === 'Copy'", arg=button, timeout=4000)
    return text


def name_league_connector(page):
    """Puts the league's own connector address ($OBGL_LEAGUE_CONNECTOR) in the landing page's cards: it is longer
    than a local server's, and a long address could widen a phone's page unseen."""
    named = page.evaluate("""u => { const cs = [...document.querySelectorAll('.ways code')].filter(c => c.textContent.endsWith('/mcp'));
  cs.forEach(c => { c.textContent = u; }); return cs.length; }""", os.environ["OBGL_LEAGUE_CONNECTOR"])
    assert named == 1, ("the connector's address in the cards", named)


def windows_wrong(page, windows):
    """The landing page at each window: those where 'How do you want to play?' is needed and below the fold, and
    those where the table is over what follows or the page scrolls sideways (with which)."""
    below, overlaps = [], []
    for w, h in windows:
        page.set_viewport_size({"width": w, "height": h})
        head, clear, narrow = page.evaluate(HEAD_IN)
        if w >= HEAD_MIN_W and h >= HEAD_MIN_H and not head:
            below.append((w, h))
        if not (clear and narrow):
            overlaps.append((w, h, clear, narrow))
    return below, overlaps


def downloaded_token(download):
    """A token file from the page: obgl-token.txt, the token and a newline, nothing else."""
    assert download.suggested_filename == "obgl-token.txt", download.suggested_filename
    with open(download.path()) as f:
        data = f.read()
    assert data.startswith("obgl_pt_") and data.endswith("\n") and data.count("\n") == 1, repr(data[:12])
    return data.strip()


def main():
    from playwright.sync_api import sync_playwright

    base, shots = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
    failed, errors = [], []
    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        page = browser.new_context(viewport={"width": 1280, "height": 800}).new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        steps = []

        # Every step routes through these, never page.route/unroute itself. A handler can still be running when its
        # step unroutes it (a header's list fetch, sent as the step's last page loads); the next navigation then
        # cancels its request and the fulfill fails, "Route is already handled!", in whatever step comes next.
        # So unroute() returns only once no handler is running.
        running = [0]
        counted = {}

        def route(pattern, fn):
            def run(r):
                running[0] += 1
                try:
                    fn(r)
                finally:
                    running[0] -= 1
            counted[(pattern, fn)] = run
            page.route(pattern, run)

        def unroute(pattern, fn=None):
            if fn is None:
                page.unroute(pattern)
                for k in [k for k in counted if k[0] == pattern]:
                    del counted[k]
            else:
                page.unroute(pattern, counted.pop((pattern, fn)))
            deadline = time.monotonic() + 10
            while running[0]:
                assert time.monotonic() < deadline, "a route handler still running 10 s after its unroute"
                page.wait_for_timeout(10)

        def step(name):
            def add(fn):
                steps.append((name, fn))
                return fn
            return add

        @step("LIST: the session list, signed in, has the league's header: first on the page, its nav with Sessions marked, who, the latest session")
        def _():
            page.goto(base + "/table/sessions/")
            said = page.locator("main").inner_text()  # the site's own sign-in, not a third party asking
            assert "Sign in to take advantage of the full range of features." in said and "wants to" not in said, said
            page.get_by_role("button", name="Continue with GitHub").click()  # the fake GitHub approves
            page.wait_for_url(base + "/table/sessions/")
            got = header(page)
            want = {"first": True, "brand": "/", "who": "alice", "latest": "/table/sessions/alices",
                    "nav": [["Sessions", "/table/sessions/", True], ["Boards", "/table/boards/", False], ["Live Table", "/table/ring/", False],
                            ["Your bots", "/table/bots/", False], ["Docs", "/docs/", False]]}
            assert got == want, got
            # The league's mark, O13, served beside the header and drawn by it.
            mark = page.evaluate("""async () => { const m = getComputedStyle(document.querySelector('header.league-header .lg-mark'));
  const r = await fetch('/table/site/o13.svg'); return [(m.maskImage || m.webkitMaskImage).includes('/table/site/o13.svg'), r.status, (await r.text()).startsWith('<svg')]; }""")
            assert mark == [True, 200, True], mark
            if shots:
                page.screenshot(path=os.path.join(shots, "sessions-1280.png"))

        @step("BOTS: Your bots, from the header: the program token made (a file for the agent, shown once, Copy), "
              "regenerated and revoked; the ring table's Add AI help; the versions, or why there are none; each version's division, "
              "and the help bubble saying what each is, at 1280 and 390 px")
        def _():
            page.on("dialog", lambda d: d.accept())  # the page confirms a regenerate and a revoke
            page.locator("header.league-header nav a[data-key=nav-bots]").click()
            page.wait_for_url(base + "/table/bots/")
            got = header(page)
            assert got["first"] and got["who"] == "alice" and [n[0] for n in got["nav"] if n[2]] == ["Your bots"], got
            page.wait_for_function("() => !document.getElementById('token-make-row').hidden", timeout=5000)
            assert page.locator("#token-have").is_hidden(), "a token shown before one was made"
            # The six-seat table is on here: a way for an agent to play beside the user with no token.
            help_ = page.locator("#token-ring-help")
            page.wait_for_function("() => !document.getElementById('token-ring-help').hidden", timeout=5000)
            assert "Add AI help" in help_.inner_text() and help_.locator("a").get_attribute("href") == "/table/ring/"
            # This server keeps no bot submissions: the list says so, as the API does.
            page.wait_for_function("() => document.getElementById('versions-error').textContent !== ''", timeout=5000)
            assert "not set up" in page.locator("#versions-error").inner_text()
            page.locator("#token-label").fill("my bot")
            with page.expect_download(timeout=5000) as dl:
                page.locator("#token-label").press("Enter")
            token = downloaded_token(dl.value)
            page.wait_for_function("() => !document.getElementById('token-new').hidden", timeout=5000)
            assert "workspace folder" in page.locator("#token-new").inner_text()
            page.locator("#token-where summary").click()  # where the file went, per system, and a second download's name
            where = page.locator("#token-where").inner_text()
            assert "Windows:" in where and "macOS:" in where and "obgl-token (1).txt" in where, where
            assert "/table/api/info" in page.locator("#token-check").inner_text()
            page.wait_for_function("() => !document.getElementById('token-have').hidden && document.getElementById('token-name').textContent === 'my bot'",
                                   timeout=5000)
            assert page.locator("#token-make-row").is_hidden(), "Make a token is still offered with a token made"
            page.locator("#token-show summary").click()  # the token as text, too: secondary
            assert copy_works(page, base, "#token-copy", "#token-value") == token
            if shots:
                page.screenshot(path=os.path.join(shots, "bots-1280.png"), full_page=True)
            with page.expect_download(timeout=5000) as dl:
                page.locator("#token-regenerate").click()
            new = downloaded_token(dl.value)
            assert new != token and page.locator("#token-value").text_content().strip() == new
            assert page.locator("#token-have").is_visible() and page.locator("#token-make-row").is_hidden()
            page.locator("#token-revoke").click()
            page.wait_for_function("() => !document.getElementById('token-make-row').hidden", timeout=5000)
            assert page.locator("#token-have").is_hidden() and page.locator("#token-new").is_hidden()
            assert page.locator("#token-error").inner_text() == "", page.locator("#token-error").inner_text()
            # Where submissions are kept, each version is a row (the list as the API gives it).
            listed = "**/table/api/bots"
            route(listed, lambda route: route.fulfill(json={"open": "sub-2", "bots": [
                {"name": "alpha", "version": 1, "created_at": 1765000000, "abi": 1, "division": "beginner"},
                {"name": "alpha", "version": 2, "created_at": 1765100000, "abi": 2, "division": "league"},
                {"name": "beta", "version": 1, "created_at": 1765200000, "division": "practice"}]}))
            try:
                page.reload()
                page.wait_for_function("() => !document.getElementById('versions-list').hidden", timeout=5000)
                rows = page.evaluate("() => [...document.querySelectorAll('#versions-list tbody tr')].map(r => [...r.children].map(c => c.textContent))")
                assert [(r[0], r[1], r[3], r[4]) for r in rows] == [("alpha", "v1", "Nowhere (heads-up)", "Beginner"),
                                                                   ("alpha", "v2", "Six-seat tables", "League Bot"),
                                                                   ("beta", "v1", "\u2014", "Practice Bot")], rows
                assert page.locator("#versions-open").is_visible() and page.locator("#versions-none").is_hidden()
                # The Division column's help bubble: what each division is, opened by its (?), inside the window, at a
                # desk's width and a phone's (where the page does not scroll sideways); Escape and a press outside close it.
                for width in (1280, 390):
                    page.set_viewport_size({"width": width, "height": 800})
                    q, text = page.locator("#division-help .help-q"), page.locator("#division-help .help-text")
                    assert text.is_hidden() and q.get_attribute("aria-expanded") == "false"
                    q.click()
                    assert text.is_visible() and q.get_attribute("aria-expanded") == "true"
                    said = " ".join(text.inner_text().split())
                    for want in ("Beginner:", "League Bot:", "Practice Bot:", "before it closed", "One bot per coach at any session table", "for 7 days",
                                 "until enough other coaches have League bots", "can't be withdrawn"):
                        assert want in said, (width, want, said)
                    box = text.bounding_box()
                    fits = page.evaluate("() => [document.documentElement.clientWidth, document.documentElement.scrollWidth]")
                    assert box["x"] >= 0 and box["x"] + box["width"] <= fits[0] and fits[1] <= fits[0], (width, box, fits)
                    if shots:
                        page.screenshot(path=os.path.join(shots, f"bots-division-help-{width}.png"))
                    page.keyboard.press("Escape")
                    assert text.is_hidden() and page.evaluate("() => document.activeElement.classList.contains('help-q')")
                    q.click()
                    page.locator("h1").click()
                    assert text.is_hidden(), "a press outside the bubble left it open"
                    q.focus()
                    page.keyboard.press("Enter")
                    assert text.is_visible(), "Enter on the (?) did not open it"
                    text.click()
                    assert text.is_visible(), "a press on the bubble's own text closed it"
                    q.focus()
                    page.keyboard.press("Tab")
                    assert text.is_hidden(), "tabbing away from the bubble left it open"
                    if width == 390:  # Submitted and Plays at give the phone's width to the rest
                        assert page.locator("#versions-list th.wide").first.is_hidden() and page.locator("#versions-list td.division").first.is_visible()
            finally:
                page.set_viewport_size({"width": 1280, "height": 800})
                unroute(listed)
            page.go_back()

        @step("ERROR: a plain-text 500 (a proxy's, or a server's that failed) is said in words with its status, not as a JSON parse error")
        def _():
            listed = "**/table/sessions/api/list"
            route(listed, lambda route: route.fulfill(status=500, content_type="text/plain", body="Internal Server Error"))
            try:
                page.goto(base + "/table/sessions/")
                page.wait_for_selector("p.error", timeout=10000)
                said = page.text_content("p.error")
            finally:
                unroute(listed)
            assert "HTTP 500" in said and "Try again" in said and "JSON" not in said and "token" not in said, said

        # The account's versions as the dialog's tests see them: six-seat ones, a heads-up one (never offered),
        # one filed before version numbers, a name that is markup; the league's latest number per name.
        VERSIONS = {"open": None, "latest": {"alpha": "0.9.0", "beta": "1.2.3", "old": "0.1.0"}, "bots": [
            {"name": "alpha", "version": 1, "semver": "0.9.0", "created_at": 1765000000, "abi": 2, "division": "beginner"},
            {"name": "old", "version": 1, "semver": "0.1.0", "created_at": 1765300000, "abi": 1, "division": "league"},
            {"name": "beta", "version": 3, "semver": "1.2.3", "created_at": 1765200000, "abi": 2, "division": "league"},
            {"name": "<b>x</b>", "version": 1, "created_at": 1765100000, "abi": 2, "division": "league"}]}

        def ns_open():
            return page.evaluate("() => !!document.querySelector('dialog.ns') && document.querySelector('dialog.ns').open")

        def ns_view():
            return page.evaluate("() => [...document.querySelectorAll('dialog.ns .ns-view')].filter(v => !v.hidden).map(v => v.dataset.view)")

        @step("NEWBOT: New Bot Version, large at the top of Sessions (beside New Session) and of Your bots: its dialog asks the division "
              "(Beginner or League, no Practice), the bot's name (the most recent version's) and its number (that bot's latest, the "
              "patch one up; 1.0.0 for a new name; a number typed is kept); a bad name, a bad number or one on file (heads-up ones too) is said; Get the "
              "prompt mints a submit key (one that works, a new one each time) into the agent's prompt with the name, number and "
              "division; Copy; Back keeps the fields; a key that comes back after its dialog closed is dropped; a failed mint said in the server's words; at 390 px a sheet, no wider than the screen")
        def _():
            bots_api, mint = "**/table/api/bots", "**/table/api/submit-key"

            def some(route):
                route.fulfill(json=VERSIONS)

            route(bots_api, some)
            try:
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(base + "/table/sessions/")
                page.wait_for_selector("button[data-new-bot]", timeout=10000)
                big = page.evaluate("""() => [...document.querySelectorAll('.ns-buttons button.ns-big')].map(b => {
  const r = b.getBoundingClientRect(); return [b.querySelector('b').textContent, b.hasAttribute('data-new-session'), Math.round(r.top), Math.round(r.height)]; })""")
                assert [b[:2] for b in big] == [["New Session", True], ["New Bot Version", False]], big
                assert all(b[2] < 200 and b[3] >= 56 for b in big) and big[0][2] == big[1][2], big  # large, side by side, at the top
                page.locator("button[data-new-bot]").click()
                page.wait_for_function("() => document.querySelector('dialog.ns') && document.querySelector('dialog.ns').open", timeout=5000)
                assert ns_view() == ["bot"]
                assert page.evaluate("() => [...document.querySelectorAll('input[name=ns-division]')].map(i => i.value)") == ["beginner", "league"]
                # The most recent six-seat version is beta's (League): its division and name, its latest number's patch one up.
                assert page.locator("#ns-league").is_checked() and page.input_value("#ns-name") == "beta" and page.input_value("#ns-semver") == "1.2.4"
                if shots:
                    page.screenshot(path=os.path.join(shots, "newbot-dialog-1280.png"))
                page.fill("#ns-name", "alpha")
                assert page.input_value("#ns-semver") == "0.9.1"
                page.fill("#ns-name", "brand-new")
                assert page.input_value("#ns-semver") == "1.0.0"
                page.fill("#ns-semver", "2.0.0")
                page.fill("#ns-name", "beta")
                assert page.input_value("#ns-semver") == "2.0.0"  # a number typed is the coach's: a name change keeps it
                for name, semver, said in (("Beta Bot", "2.0.0", "A bot's name is"), ("beta", "1.2", "A version is three whole numbers"),
                                           ("beta", "01.2.3", "A version is three whole numbers"),
                                           ("old", "0.1.0", "old v0.1.0 is on file already"),  # a heads-up version's number is taken too
                                           ("beta", "1.2.3", "beta v1.2.3 is on file already")):
                    page.fill("#ns-name", name)
                    page.fill("#ns-semver", semver)
                    page.locator("#ns-next").click()
                    page.wait_for_function("() => document.getElementById('ns-bot-error').textContent !== ''", timeout=3000)
                    got = page.locator("#ns-bot-error").inner_text()
                    assert got.startswith(said) and ns_view() == ["bot"], (name, semver, got)
                assert "(1.2.4 is free)" in got, got
                if shots:
                    page.screenshot(path=os.path.join(shots, "newbot-dialog-taken-1280.png"))
                page.fill("#ns-semver", "1.2.4")
                page.check("#ns-beginner")
                page.focus("#ns-semver")
                page.keyboard.press("Enter")  # the form's submit: Get the prompt
                page.wait_for_function("() => document.getElementById('ns-prompt').textContent.includes('obgl_sk_')", timeout=10000)
                assert ns_view() == ["prompt"] and page.locator("#ns-what").inner_text() == "beta v1.2.4 (Beginner)"
                text = page.locator("#ns-prompt").text_content()
                keys = re.findall(r"obgl_sk_[A-Za-z0-9_-]+", text)
                assert len(keys) == 2 and keys[0] == keys[1] and len(keys[0]) == 8 + 43, keys
                key = keys[0]
                assert text.startswith("Build me a poker bot for the Open Bot Gaming League and submit it as beta version 1.2.4, in the Beginner division."), text
                assert f"OBGL_TABLE={base}/table/ OBGL_TOKEN={key} go run ./sdk/cmd/bot submit -name beta -version 1.2.4 -wasm beta.wasm -division beginner" in text, text
                assert f"{base}/docs/SDK.md" in text and "{" not in text and "}" not in text, text  # every slot filled
                # The key is a key here: the submission routes take it (this server keeps no bots: 503), the rest refuse it.
                # (page.request: the page's routes, which answer api/bots here, are not in its way)
                said = [page.request.get(base + p, headers={"Authorization": "Bearer " + key}).status
                        for p in ("/table/api/bots/submissions/" + "0" * 32, "/table/api/bots")]
                assert said == [503, 403], said
                if shots:
                    page.screenshot(path=os.path.join(shots, "newbot-prompt-1280.png"))
                assert copy_works(page, base, "#ns-copy", "#ns-prompt") == text.strip()
                # Back: the fields as they were; the prompt again is a new key, League now.
                page.locator("#ns-prompt-back").click()
                assert ns_view() == ["bot"] and page.input_value("#ns-name") == "beta" and page.input_value("#ns-semver") == "1.2.4"
                page.check("#ns-league")
                page.locator("#ns-next").click()
                page.wait_for_function("k => document.getElementById('ns-prompt').textContent.includes('obgl_sk_') && "
                                       "!document.getElementById('ns-prompt').textContent.includes(k)", arg=key, timeout=10000)
                assert "-division league" in page.locator("#ns-prompt").text_content()
                page.locator("#ns-done").click()
                assert not ns_open()
                page.wait_for_function("() => !document.getElementById('ns-prompt').textContent", timeout=2000)  # cleared as it closed
                # A key that comes back after its dialog was closed is dropped: the next dialog stays as it is.
                late = []

                def hold(r):
                    late.append(r)

                route(mint, hold)
                try:
                    page.locator("button.ns-big[data-new-bot]").click()
                    page.wait_for_function("() => document.querySelector('dialog.ns').open", timeout=5000)
                    page.locator("#ns-next").click()
                    page.wait_for_function("() => document.getElementById('ns-next').getAttribute('aria-disabled') === 'true'", timeout=5000)
                    page.keyboard.press("Escape")
                    page.locator("button.ns-big[data-new-session]").click()
                    page.wait_for_function("() => document.querySelector('dialog.ns').open && document.getElementById('ns-title').textContent === 'New Session'", timeout=5000)
                    deadline = time.monotonic() + 5
                    while not late and time.monotonic() < deadline:
                        page.wait_for_timeout(50)
                    assert late, "Get the prompt asked for no key"
                    late.pop().fulfill(json={"key": "obgl_sk_" + "L" * 43})
                    page.wait_for_timeout(300)
                    assert ns_view() == ["bot"] and page.locator("#ns-title").inner_text() == "New Session", ns_view()
                    assert "obgl_sk_" not in page.locator("#ns-prompt").text_content(), "a closed dialog's key took over the next one"
                    assert page.locator("#ns-next").get_attribute("aria-disabled") == "false", "a closed dialog's key held Next"
                    page.keyboard.press("Escape")
                finally:
                    unroute(mint, hold)
                # Your bots: the same button at the top; at 390 px the dialog is a sheet and the page no wider than the screen.
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(base + "/table/bots/")
                page.wait_for_selector("#versions-list tbody tr", timeout=10000)
                top = page.evaluate("() => { const b = document.querySelector('.titlerow button.ns-big[data-new-bot]'); return b && Math.round(b.getBoundingClientRect().top); }")
                assert top is not None and top < 200, top
                page.locator(".titlerow button[data-new-bot]").click()
                page.wait_for_function("() => document.querySelector('dialog.ns') && document.querySelector('dialog.ns').open", timeout=5000)
                box = page.locator("dialog.ns").bounding_box()
                assert abs(box["y"] + box["height"] - 844) <= 1 and abs(box["width"] - 390) <= 1, box  # a sheet from the bottom
                wide = page.evaluate(PHONE_PAGE)
                assert wide["width"] <= 390 and not wide["wide"], wide
                if shots:
                    page.screenshot(path=os.path.join(shots, "newbot-dialog-390.png"))
                page.locator("#ns-next").click()
                page.wait_for_function("() => document.getElementById('ns-prompt').textContent.includes('obgl_sk_')", timeout=10000)
                wide = page.evaluate(PHONE_PAGE)
                assert wide["width"] <= 390 and not wide["wide"], wide
                if shots:
                    page.screenshot(path=os.path.join(shots, "newbot-prompt-390.png"))
                page.keyboard.press("Escape")

                def busy(route):
                    route.fulfill(status=429, json={"error": "too many submit keys at once: wait 30 s"})

                route(mint, busy)
                try:
                    page.locator(".titlerow button[data-new-bot]").click()
                    page.wait_for_function("() => document.querySelector('dialog.ns').open", timeout=5000)
                    page.locator("#ns-next").click()
                    page.wait_for_function("() => document.getElementById('ns-bot-error').textContent !== ''", timeout=5000)
                    assert page.locator("#ns-bot-error").inner_text() == "too many submit keys at once: wait 30 s" and ns_view() == ["bot"]
                finally:
                    unroute(mint, busy)
                page.keyboard.press("Escape")
            finally:
                unroute(bots_api, some)
                page.set_viewport_size({"width": 1280, "height": 800})

        @step("NEWSESSION: New Session from a version's own row on Your bots (none on a heads-up one) opens the same first page as "
              "New Bot Version with that version fixed (its division, name and number, not to change); from Sessions, a choice of "
              "versions (six-seat, newest first, the newest chosen) whose fields follow it; every label matches Your bots' Version "
              "column (the number, or a version filed before numbers by its count); with none on file, or only Practice's, it says which and points to New Bot Version; versions read for an earlier press change nothing; "
              "the last page says the money and Start starts one session for any number of presses, the same request key on a retry "
              "after a 500 (closing the dialog and a reload between) and a new one after a refusal; short of credits (unless retrying a "
              "start with no clear answer) it says so; Back returns to the first page; at 390 px a sheet from the bottom")
        def _():
            credits = [1000]
            bots_api, header_api, new_api = "**/table/api/bots", "**/table/site/api/header", "**/table/sessions/api/new"

            def header_(route):
                got = route.fetch()
                route.fulfill(response=got, json={**got.json(), "credits": credits[0]})

            def none(route):
                route.fulfill(json={"bots": [], "open": None, "latest": {}})

            def some(route):
                route.fulfill(json=VERSIONS)

            asked, held = [], []

            def new(route):  # held until the test answers it, so presses land while a start is pending
                asked.append(json.loads(route.request.post_data))
                held.append(route)

            def answer(status, body):
                deadline = time.monotonic() + 5
                while not held and time.monotonic() < deadline:
                    page.wait_for_timeout(50)
                held.pop(0).fulfill(status=status, json=body)

            def press(sel):  # a New Session button: the dialog open on its first page
                page.locator(sel).first.click()
                page.wait_for_function("() => document.querySelector('dialog.ns') && document.querySelector('dialog.ns').open", timeout=5000)
                assert ns_view() == ["bot"] and page.locator("#ns-title").inner_text() == "New Session", (ns_view(), page.locator("#ns-title").inner_text())

            def last_page():  # Next: the version, the money and Start
                page.locator("#ns-next").click()
                assert ns_view() == ["session"], (ns_view(), page.locator("#ns-bot-error").inner_text())

            def first_page():
                return page.evaluate("""() => ({division: (document.querySelector('input[name=ns-division]:checked') || {}).value,
  fixed: document.getElementById('ns-divisions').disabled && document.getElementById('ns-name').disabled && document.getElementById('ns-semver').disabled,
  name: document.getElementById('ns-name').value, semver: document.getElementById('ns-semver').value,
  pair: !document.getElementById('ns-pair').hidden, choose: !document.getElementById('ns-choose').hidden,
  next: document.getElementById('ns-next').textContent})""")

            route(header_api, header_)
            route(bots_api, none)
            try:
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(base + "/table/sessions/")
                press("button.ns-big[data-new-session]")
                assert page.locator("#ns-none").is_visible() and page.locator("#ns-next").is_hidden() and page.locator("#ns-fields").is_hidden(), (page.locator("#ns-none").is_visible(), page.locator("#ns-next").is_hidden(), page.locator("#ns-fields").is_hidden())
                assert page.locator("#ns-none").inner_text().startswith("You have no six-seat version on file yet. New Bot Version"), page.locator("#ns-none").inner_text()
                page.locator("#ns-to-bot").click()
                assert ns_view() == ["bot"] and page.locator("#ns-title").inner_text() == "New Bot Version", ns_view()
                assert page.input_value("#ns-name") == "" and page.input_value("#ns-semver") == "1.0.0" and page.locator("#ns-beginner").is_checked(), first_page()
                assert not page.locator("#ns-name").is_disabled(), first_page()
                page.keyboard.press("Escape")
                assert not ns_open(), "Escape left the dialog open"
                unroute(bots_api, none)

                def practice(route):  # a coach whose six-seat versions are all Practice's (and one heads-up)
                    route.fulfill(json={"open": None, "latest": {"p": "1.0.0"}, "bots": [
                        {"name": "p", "version": 1, "semver": "1.0.0", "created_at": 1765000000, "abi": 2, "division": "practice"},
                        {"name": "h", "version": 1, "created_at": 1765100000, "abi": 1, "division": "league"}]})

                route(bots_api, practice)
                press("button.ns-big[data-new-session]")
                assert page.locator("#ns-none").is_visible() and page.locator("#ns-next").is_hidden(), page.locator("#ns-none").is_visible()
                assert page.locator("#ns-none").inner_text().startswith(
                    "Your versions on file were submitted to Practice, which plays no more sessions. New Bot Version"), page.locator("#ns-none").inner_text()
                page.keyboard.press("Escape")
                unroute(bots_api, practice)
                route(bots_api, some)
                route(new_api, new)
                # Your bots: each version by its number (one filed before numbers by its count, quietly), a New Session on each
                # six-seat version's row and none on the heads-up one; beta's opens beta, fixed.
                page.goto(base + "/table/bots/")
                page.wait_for_selector("#versions-list tbody tr", timeout=10000)
                rows = page.evaluate("""() => [...document.querySelectorAll('#versions-list tbody tr')].map(r => [r.cells[0].textContent, r.cells[1].textContent,
  r.cells[1].classList.contains('quiet'), !!r.querySelector('button.ns-small[data-new-session]')])""")
                assert rows == [["alpha", "v0.9.0", False, True], ["old", "v0.1.0", False, False], ["beta", "v1.2.3", False, True],
                                ["<b>x</b>", "v1", True, True]], rows
                press("#versions-list tbody tr:nth-child(3) button[data-new-session]")
                assert first_page() == {"division": "league", "fixed": True, "name": "beta", "semver": "1.2.3", "pair": True, "choose": False, "next": "Next"}
                if shots:
                    page.screenshot(path=os.path.join(shots, "newsession-row-1280.png"))
                last_page()
                assert page.locator("#ns-summary").inner_text() == "beta v1.2.3 \u00b7 League"
                assert page.locator("#ns-money").inner_text() == "You have 1,000 credits. This session: 100. After: 900."
                assert page.locator("#ns-start").inner_text() == "Start \u00b7 100 credits"
                if shots:
                    page.screenshot(path=os.path.join(shots, "newsession-final-1280.png"))
                page.locator("#ns-session-back").click()
                assert ns_view() == ["bot"] and first_page()["name"] == "beta", first_page()
                page.keyboard.press("Escape")
                press("#versions-list tbody tr:nth-child(4) button[data-new-session]")  # filed before version numbers: its count
                assert first_page()["semver"] == "1", first_page()
                last_page()
                assert page.locator("#ns-summary").inner_text() == "<b>x</b> v1 \u00b7 League"
                page.keyboard.press("Escape")
                # Versions read for an earlier press, answering after a later press opened the dialog, change nothing.
                unroute(bots_api, some)
                early = []

                def first_held(route):
                    if not early:
                        early.append(route)
                        return
                    route.fulfill(json=VERSIONS)

                route(bots_api, first_held)
                try:
                    page.goto(base + "/table/sessions/")
                    page.wait_for_selector("button.ns-big[data-new-bot]", timeout=10000)
                    page.locator("button.ns-big[data-new-bot]").click()  # its versions held: the dialog waits for them
                    deadline = time.monotonic() + 5
                    while not early and time.monotonic() < deadline:
                        page.wait_for_timeout(50)
                    assert early, "New Bot Version read no versions"
                    press("button.ns-big[data-new-session]")
                    early.pop().fulfill(json={"open": None, "latest": {"zz": "9.0.0"}, "bots": [
                        {"name": "zz", "version": 1, "semver": "9.0.0", "created_at": 1766000000, "abi": 2, "division": "beginner"}]})
                    page.wait_for_timeout(300)
                    assert page.locator("#ns-title").inner_text() == "New Session" and first_page()["name"] == "beta", first_page()
                    last_page()
                    assert page.locator("#ns-summary").inner_text() == "beta v1.2.3 \u00b7 League", page.locator("#ns-summary").inner_text()
                    page.keyboard.press("Escape")
                finally:
                    unroute(bots_api, first_held)
                route(bots_api, some)
                # Sessions: a choice of every six-seat version, newest first, the newest chosen; the fields follow it.
                page.goto(base + "/table/sessions/")
                press("button.ns-big[data-new-session]")
                options = page.evaluate("() => [...document.querySelectorAll('#ns-version option')].map(o => o.textContent)")
                assert [o.split(" \u00b7 ")[0] for o in options] == ["beta v1.2.3", "<b>x</b> v1", "alpha v0.9.0"], options
                got = first_page()
                assert got["choose"] and not got["pair"] and got["fixed"] and got["division"] == "league" and page.input_value("#ns-version") == "0", got
                page.select_option("#ns-version", index=2)
                assert first_page()["division"] == "beginner", first_page()
                if shots:
                    page.screenshot(path=os.path.join(shots, "newsession-pick-1280.png"))
                page.select_option("#ns-version", index=0)
                last_page()
                assert page.locator("#ns-summary").inner_text() == "beta v1.2.3 \u00b7 League"
                # A 500: maybe started, so the retry sends the same key; a refusal: the next try has a new key.
                page.locator("#ns-start").click()
                page.wait_for_timeout(100)
                assert page.locator("#ns-start").inner_text() == "Starting\u2026"
                page.locator("#ns-start").click(force=True)  # pending: aria-disabled, pressed anyway
                page.keyboard.press("Enter")
                page.wait_for_timeout(300)
                assert len(asked) == 1 and asked[0]["bot"] == "beta" and asked[0]["version"] == 3 and asked[0]["size"] == 10000, asked
                answer(500, {"error": "The league's server failed on this."})
                page.wait_for_function("() => document.getElementById('ns-error').textContent !== ''", timeout=5000)
                # Closed and opened again: the unsettled start's key is still the one sent.
                page.keyboard.press("Escape")
                press("button.ns-big[data-new-session]")
                last_page()
                assert page.locator("#ns-money").inner_text().startswith("Your last start of this version had no clear answer.")
                page.locator("#ns-start").click()
                page.wait_for_timeout(300)
                assert len(asked) == 2 and asked[1]["request"] == asked[0]["request"], asked
                answer(500, {"error": "The league's server failed on this."})
                page.wait_for_function("() => document.getElementById('ns-error').textContent !== ''", timeout=5000)
                # A reload too, and from beta's own row: the key is kept for the version until the answer is definite.
                page.goto(base + "/table/bots/")
                page.wait_for_selector("#versions-list tbody tr", timeout=10000)
                press("#versions-list tbody tr:nth-child(3) button[data-new-session]")
                last_page()
                page.locator("#ns-start").click()
                answer(400, {"error": "no such version"})
                page.wait_for_function("() => document.getElementById('ns-error').textContent === 'no such version'", timeout=5000)
                assert len(asked) == 3 and asked[2]["request"] == asked[0]["request"] and asked[2]["bot"] == "beta", asked
                # Refused: settled, so the next Start of that version is a new start with a new key.
                with page.expect_navigation(timeout=10000):
                    page.locator("#ns-start").click()
                    answer(200, {"session": "s-1", "state": "queued", "tables": 2, "url": "/table/sessions/alices"})
                assert page.url == base + "/table/sessions/alices" and len(asked) == 4, (page.url, asked)
                assert asked[3]["request"] != asked[2]["request"] and asked[3]["bot"] == "beta", asked
                assert page.evaluate("() => sessionStorage.length") == 0  # started: settled, nothing kept
                # Short of credits: said, and no Start.
                credits[0] = 40
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(base + "/table/sessions/")
                press("button.ns-big[data-new-session]")
                box = page.locator("dialog.ns").bounding_box()
                assert abs(box["y"] + box["height"] - 844) <= 1 and abs(box["width"] - 390) <= 1, box  # a sheet from the bottom
                if shots:
                    page.screenshot(path=os.path.join(shots, "newsession-pick-390.png"))
                last_page()
                said = page.locator("#ns-money").inner_text()
                assert said.startswith("You have 40 credits; this session costs 100.") and "1,000 free credits each day you sign in" in said, said
                assert page.locator("#ns-start").get_attribute("aria-disabled") == "true"
                page.locator("#ns-start").click(force=True)
                assert len(asked) == 4, asked
                wide = page.evaluate(PHONE_PAGE)
                assert wide["width"] <= 390 and not wide["wide"], wide
                if shots:
                    page.screenshot(path=os.path.join(shots, "newsession-short-390.png"))
                page.keyboard.press("Escape")
                # Short, but an earlier start of this version had no clear answer: its key may go again
                # (it finds that session, no second charge); a new start of another version may not.
                page.evaluate("() => sessionStorage.setItem('obgl-new-session:beta:3', 'kept-for-beta-0123456789')")
                page.reload()
                press("button.ns-big[data-new-session]")
                last_page()
                assert page.locator("#ns-money").inner_text().startswith("Your last start of this version had no clear answer.")
                assert page.locator("#ns-start").get_attribute("aria-disabled") == "false"
                page.locator("#ns-session-back").click()
                page.select_option("#ns-version", index=2)
                last_page()
                assert page.locator("#ns-start").get_attribute("aria-disabled") == "true"
                page.locator("#ns-session-back").click()
                page.select_option("#ns-version", index=0)
                last_page()
                with page.expect_navigation(timeout=10000):
                    page.locator("#ns-start").click()
                    answer(200, {"session": "s-1", "state": "queued", "tables": 2, "url": "/table/sessions/alices"})
                assert len(asked) == 5 and asked[4]["request"] == "kept-for-beta-0123456789" and asked[4]["bot"] == "beta", asked
            finally:
                for api in (header_api, bots_api, new_api):
                    unroute(api)
                page.set_viewport_size({"width": 1280, "height": 800})

        @step("LEADERBOARDS: Boards, from the header: both boards a row a bot version (no coach), bb/100 with its hands and its "
              "range only when known, points a table; each board's help bubble on screen; the top of how many; at 1280 and 390 px "
              "no wider than the screen; why a row has no range, in a row under its own, in view at once and wholly unobscured, on a full board, by a press at 390 px and by the keyboard at 1280; the real API's empty boards "
              "say so; a failed read says the server's words")
        def _():
            row = {"rank": 1, "bot": "jaguar", "version": 2, "label": "jaguar v2", "sessions": 3, "hands": 1_000_000,
                   "bb_per_100": 4.125, "se_bb_per_100": 1.5, "spread_hands": 1_000_000, "tables": 300, "points_per_table": 5.25}
            long = "a" * 30 + "-long-name-for-a-bot v12"  # a bot's name may be long: the board wraps it
            bb = {"board": "bb100", "read_at": 1_765_000_000, "ranked": 150, "standings": [
                row, {**row, "rank": 2, "label": long, "bb_per_100": -2.5, "se_bb_per_100": None, "spread_hands": 400, "hands": 900},
                {**row, "rank": 2, "label": "badger v1", "bb_per_100": -2.5, "se_bb_per_100": None, "spread_hands": 1, "hands": 1},
                {**row, "rank": 4, "label": "flat v1", "bb_per_100": -0.001, "se_bb_per_100": 0.004}]}  # rounds to 0.00
            # A full board (TOP rows): the reason for a row near the top must show there, with no scrolling.
            bb["standings"] += [{**row, "rank": k, "label": f"filler v{k}", "bb_per_100": -3.0 - k} for k in range(5, 101)]
            pts = {**bb, "board": "points", "ranked": 2, "standings": [row, {**row, "rank": 2, "label": "badger v1", "points_per_table": 3.0}]}
            api = "**/table/boards/api?*"

            def boards(route):
                route.fulfill(json=pts if "board=points" in route.request.url else bb)

            route(api, boards)
            try:
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(base + "/table/sessions/")
                page.locator("header.league-header nav a[data-key=nav-boards]").click()
                page.wait_for_url(base + "/table/boards/")
                page.wait_for_selector("#board-points table.board", timeout=10000)
                page.wait_for_selector("#board-bb100 table.board", timeout=10000)
                got = header(page)
                assert [n[0] for n in got["nav"] if n[2]] == ["Boards"], got
                cells = page.evaluate("""() => [...document.querySelectorAll('.boards table.board')].map(t =>
                  [...t.rows].map(r => [...r.cells].map(c => [c.textContent, (c.querySelector('[title]') || {}).title || ''])))""")
                b, p = cells
                assert [c[0] for c in b[0]] == ["#", "Bot", "bb/100", "\u00B1", "Hands"], b[0]
                assert [c[0] for c in b[1]] == ["1", "jaguar v2", "+4.13", "1.50", "1,000,000"], b[1]
                assert [c[0] for c in b[2]][:3] == ["2", long, "\u22122.50"] and b[2][3][0].startswith("\u2013?"), b[2]
                assert b[3][3][0].startswith("\u2013?"), b[3]
                assert [c[0] for c in b[4]][2:4] == ["+0.00", "0.00"], b[4]  # a tiny negative reads 0.00, not \u22120.00
                assert [[c[0] for c in r] for r in p] == [["#", "Bot", "Points a table", "Tables"], ["1", "jaguar v2", "5.25", "300"],
                                                          ["2", "badger v1", "3.00", "300"]], p
                notes = page.evaluate("() => [...document.querySelectorAll('.boards .scroll p.note')].map(n => n.textContent)")
                assert notes[0].startswith("The top 100 of 150 versions, as of ") and notes[1].startswith("2 versions, as of "), notes
                text = page.locator("main").inner_text()
                assert "coach" not in text.lower() and "github:" not in text, text
                for width in (1280, 390):
                    page.set_viewport_size({"width": width, "height": 800})
                    page.wait_for_timeout(200)
                    wide = page.evaluate(PHONE_PAGE)
                    assert wide["width"] <= width and not wide["wide"], (width, wide)
                    for board in ("bb100", "points"):
                        q = page.locator(f"#board-{board} h2 .help-q")
                        q.click()
                        bubble = page.locator(f"#board-{board} h2 .help-text")
                        assert bubble.is_visible(), (width, board)
                        r = bubble.bounding_box()
                        assert r["x"] >= 0 and r["x"] + r["width"] <= width, (width, board, r)
                        page.keyboard.press("Escape")
                        assert bubble.is_hidden(), (width, board)
                    # Why a row has no range: its (?) by a press at 390 px, by the keyboard at 1280, says so in a row under
                    # its own, on screen right away (no scrolling by the check) and wholly seen (no box clipping it).
                    for n, why in ((2, "the spread of 400 of its 900 hands is known"), (3, "badger v1: too few hands for a range.")):
                        q = page.locator(f"#board-bb100 tbody tr:nth-child({n}) button.why")
                        text = page.locator(f"#board-bb100 tbody tr:nth-child({n}) + tr.why-row #why-bb100")
                        if width == 390:
                            q.click()  # a tap is a click to the page
                        else:
                            q.focus()
                            page.keyboard.press("Enter")
                        assert text.is_visible() and why in text.inner_text() and q.get_attribute("aria-expanded") == "true", (width, n)
                        seen = page.evaluate(UNOBSCURED, "#why-bb100")  # inside the window as it is: nothing scrolled to it
                        assert seen["all"], (width, n, seen)
                        if shots and width == 390 and n == 2:
                            page.screenshot(path=os.path.join(shots, "boards-why-390.png"))
                        page.keyboard.press("Escape")
                        assert text.is_hidden() and q.get_attribute("aria-expanded") == "false", (width, n)
                        assert page.evaluate("() => document.activeElement.classList.contains('why')"), (width, n)
                    if shots:
                        page.screenshot(path=os.path.join(shots, f"boards-{width}.png"), full_page=True)
                page.set_viewport_size({"width": 1280, "height": 800})
                unroute(api, boards)

                def failed(route):
                    route.fulfill(status=500, json={"error": "The league's server failed to read this. It is logged; try again in a minute."})

                route(api, failed)
                page.reload()
                page.wait_for_selector("#board-bb100 p.error", timeout=10000)
                assert page.text_content("#board-bb100 p.error").startswith("The league's server failed to read this.")
                unroute(api, failed)
                page.reload()  # the real API: nothing filed here
                page.wait_for_selector("#board-points p.empty:not(:empty)", timeout=10000)
                page.wait_for_function("() => [...document.querySelectorAll('.boards p.empty')].every(p => p.textContent.startsWith('No version'))", timeout=10000)
            finally:
                unroute(api)
                page.set_viewport_size({"width": 1280, "height": 800})

        @step("ONE: one session's page has the same header")
        def _():
            page.goto(base + "/table/sessions/alices")
            got = header(page)
            assert got["first"] and got["who"] == "alice" and [n[0] for n in got["nav"]] == NAV and got["nav"][0][2], got

        @step("DATABASE: the session's database link downloads a SQLite file of its hands, next to its hand logs' link and the SDK's starter scripts")
        def _():
            link = page.locator('#download a[data-key="database"]')
            link.wait_for(timeout=10000)
            assert link.inner_text() == "Download this database of your hands", link.inner_text()
            assert page.locator('#download a[data-key="download"]').get_attribute("href").endswith("/api/s/alices/hands.jsonl.gz")
            scripts = page.locator('#download a[data-key="scripts"]')
            assert scripts.inner_text() == "starter scripts" and scripts.get_attribute("href") == (
                "https://github.com/open-bot-gaming-league/league/tree/main/poker/engine/sdk/analysis")
            assert "and ask your agent to analyze it. Some starter scripts are in the SDK." in page.locator("#download").inner_text()
            with page.expect_download(timeout=10000) as dl:
                link.click()
            assert dl.value.suggested_filename == "alices-hands.sqlite", dl.value.suggested_filename
            with open(dl.value.path(), "rb") as f:
                assert f.read(16) == b"SQLite format 3\x00"

        @step("BOARDS: the finished session's boards: your row on the opponents board, your bb/100 in the pots together, where your hands ended, your results by hand")
        def _():
            page.wait_for_selector("table.board tr.you", timeout=10000)
            got = page.evaluate("""() => {
  const panels = [...document.querySelectorAll('.panel')];
  const find = t => panels.find(p => (p.querySelector('h2') || {}).textContent === t);
  const opp = find('Opponents'), ends = find('Where your hands ended'), made = find('Your results by hand');
  return {heads: [...opp.querySelectorAll('th')].map(e => e.textContent),
          you: [...opp.querySelectorAll('tr.you td')].map(e => e.textContent),
          rows: ends ? [...ends.querySelectorAll('tbody tr')].map(r => r.firstChild.textContent) : null,
          made: made ? [...made.querySelectorAll('tbody tr')].map(r => r.firstChild.textContent) : null};
}""")
            assert "Your bb/100 in those hands" in got["heads"] and got["you"][0] == "You" and got["you"][2].endswith("%"), got
            assert got["rows"] == ["Folded before the flop", "Folded on the flop", "Folded on the turn", "Folded on the river",
                                   "Won, everyone else folded", "Showdown"], got
            assert got["made"] == ["High card", "A pair", "Two pair or better"], got
            if shots:
                page.screenshot(path=os.path.join(shots, "session-boards-1280.png"), full_page=True)

        @step("VIEWS: each board and the chips chart has its own table picker (all tables, or one): one table's board is its "
              "own hands', the others stay on all tables, its chips are its line alone; at 1280 and 390 the pickers sit "
              "unobscured on the page; a poll while a picker is pressed leaves it in place")
        def _():
            pickers = ["chips", "opponents", "positions", "endings", "made"]
            READ = """() => {
  const panel = w => document.querySelector('select.view[data-view="' + w + '"]').closest('.panel');
  const rows = w => [...panel(w).querySelectorAll('table.board tbody tr')].map(r => [...r.children].map(c => c.textContent));
  const svg = panel('chips').querySelector('svg.chart'), t = [...svg.querySelectorAll('text')].map(e => e.textContent);
  return {pickers: [...document.querySelectorAll('select.view')].map(s => [s.dataset.view, [...s.options].map(o => o.textContent), s.value]),
          positions: rows('positions'), opponents: rows('opponents'), endings: rows('endings'), made: rows('made'),
          paths: svg.querySelectorAll('path').length, axis: t[t.length - 1], note: panel('chips').querySelector('p.note').textContent};
}"""
            SEEN = """sel => {  // the picker on screen, and what is at its middle and corners is the picker itself
  const e = document.querySelector(sel); e.scrollIntoView({block: 'center'});
  const r = e.getBoundingClientRect(), pts = [[r.left + 2, r.top + 2], [r.right - 2, r.top + 2], [r.left + 2, r.bottom - 2],
                                               [r.right - 2, r.bottom - 2], [(r.left + r.right) / 2, (r.top + r.bottom) / 2]];
  return {inside: r.left >= 0 && r.right <= innerWidth && r.width >= 80 && r.height >= 30,
          ok: pts.every(([x, y]) => document.elementFromPoint(x, y) === e)};
}"""
            def choose(w, value):  # as a press does it: the picker marked pressed and focused, then the table chosen
                sel = f'select.view[data-view="{w}"]'
                page.dispatch_event(sel, "pointerdown")
                page.focus(sel)
                page.select_option(sel, value)

            api = page.evaluate("() => fetch('/table/sessions/api/s/alices/stats').then(r => r.json())")
            by = api["by_table"]
            assert sorted(by) == ["0", "1"] and by["0"]["hands"] + by["1"]["hands"] == api["hands"], sorted(by)
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 844})
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("table.board tr.you", timeout=10000)
                start = page.evaluate(READ)
                assert start["pickers"] == [[w, ["All tables", "Table 0", "Table 1"], ""] for w in pickers], start["pickers"]
                assert start["paths"] == 3 and start["axis"] == "hand 40 of each table", start
                for w in pickers:
                    got = page.evaluate(SEEN, f'select.view[data-view="{w}"]')
                    assert got["inside"] and got["ok"], (width, w, got)
                # Positions to table 1: its hands are table 1's; the opponents board stays on all tables.
                choose("positions", "1")
                got = page.evaluate(READ)
                assert [int(r[1].replace(",", "")) for r in got["positions"]] == [p["hands"] for p in by["1"]["positions"]], got["positions"]
                assert got["opponents"] == start["opponents"] and got["endings"] == start["endings"], got
                # The opponents board to table 0: your row's hands and each bot's are table 0's.
                choose("opponents", "0")
                got = page.evaluate(READ)
                assert got["opponents"][0][1] == f'{by["0"]["you"]["hands"]:,}', got["opponents"][0]
                assert [r[0].split(" ")[0] for r in got["opponents"][1:]] == [o["name"] for o in by["0"]["opponents"]], got["opponents"]
                assert [int(r[1].replace(",", "")) for r in got["positions"]] == [p["hands"] for p in by["1"]["positions"]], got
                assert [s[2] for s in got["pickers"]] == ["", "0", "1", "", ""], got["pickers"]
                # Endings and hands made, one table each.
                choose("endings", "1")
                choose("made", "0")
                got = page.evaluate(READ)
                assert [int(r[1].replace(",", "")) for r in got["endings"]] == [e["hands"] for e in by["1"]["endings"]], got["endings"]
                assert [int(r[1].replace(",", "")) for r in got["made"]] == [m["hands"] for m in by["0"]["made"]], got["made"]
                # The chips chart to table 1: its line alone, the bold one, by its own hands; then back to all tables.
                choose("chips", "1")
                got = page.evaluate(READ)
                assert got["paths"] == 1 and got["axis"] == "hand 40", got
                assert got["note"] == "Your net at table 1 alone, after each of its hands.", got["note"]
                focused = page.evaluate("() => document.activeElement.dataset.key")
                assert focused == "view-chips", focused  # the redraw gives the focus back
                if shots:
                    page.screenshot(path=os.path.join(shots, f"session-views-{width}.png"), full_page=True)
                choose("chips", "")
                got = page.evaluate(READ)
                assert got["paths"] == 3 and got["opponents"][0][1] == f'{by["0"]["you"]["hands"]:,}', got
                wide = page.evaluate(PHONE_PAGE)
                assert not wide["wide"] and wide["width"] <= width, (width, wide)

            # A session still playing redraws each poll; a picker being pressed is not redrawn under the finger.
            one, stats, polls = "**/table/sessions/api/s/alices", "**/table/sessions/api/s/alices/stats*", [0]

            ended, done_answers = [False], [0]

            def live(route):  # running, until ended: then the fixture's own done session
                body = route.fetch().json()
                if ended[0]:
                    done_answers[0] += 1
                else:
                    body["session"].update(state="running", result=None)
                route.fulfill(json=body)

            def growing(route):  # each answer a point more: every poll changes the page
                body = route.fetch().json()
                polls[0] += 1
                body["chips"]["total"].append([41 + polls[0], 0.0])
                route.fulfill(json=body)

            route(one, live)
            route(stats, growing)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector('select.view[data-view="chips"]', timeout=10000)
                page.evaluate("() => { const s = document.querySelector('select.view[data-view=chips]'); window.__picker = s; "
                              "s.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true})); }")
                at = polls[0]
                page.wait_for_timeout(2500)
                assert polls[0] >= at + 2, polls  # it kept polling
                assert page.evaluate("() => window.__picker === document.querySelector('select.view[data-view=chips]')"), "redrawn under the press"
                choose("chips", "0")
                page.wait_for_function("() => window.__picker !== document.querySelector('select.view[data-view=chips]') && "
                                       "document.querySelectorAll('#chips svg.chart path').length === 1", timeout=5000)
                now = polls[0]
                page.wait_for_timeout(2500)
                assert polls[0] >= now + 2 and page.evaluate("() => document.querySelector('select.view[data-view=chips]').value") == "0", polls
                # The session ends while a picker is pressed: its end is held back with the rest (nothing polls after
                # it), and drawn when the press ends, by leaving the picker or by Escape: the done page's boards show.
                for end_press in ("blur", "Escape"):
                    ended[0], done_answers[0] = False, 0
                    page.goto(base + "/table/sessions/alices")
                    page.wait_for_selector('select.view[data-view="chips"]', timeout=10000)
                    assert page.locator("table.board tr.you").count() == 0  # live: no boards
                    page.focus('select.view[data-view="chips"]')
                    page.dispatch_event('select.view[data-view="chips"]', "pointerdown")
                    page.evaluate("() => { window.__picker = document.querySelector('select.view[data-view=chips]'); }")
                    ended[0] = True
                    for _ in range(50):
                        if done_answers[0]:
                            break
                        page.wait_for_timeout(100)
                    page.wait_for_timeout(1500)  # the done answer drawn, if anything drew it
                    assert done_answers[0] >= 1, done_answers
                    assert page.locator("table.board tr.you").count() == 0, end_press  # held back under the press
                    assert page.evaluate("() => window.__picker === document.querySelector('select.view[data-view=chips]')"), end_press
                    if end_press == "blur":
                        page.evaluate("() => document.activeElement.blur()")
                    else:
                        page.keyboard.press("Escape")
                    page.wait_for_selector("table.board tr.you", timeout=5000)  # the done session's boards
            finally:
                unroute(one, live)
                unroute(stats, growing)
                page.set_viewport_size({"width": 1280, "height": 800})

        @step("WAVES: actual tables and hands; a given-up session keeps its recorded hands and has no live cards")
        def _():
            one = "**/table/sessions/api/s/alices"
            given_up = False

            def waves(route):
                body = route.fetch().json()
                s = body["session"]
                s["plan"].update(tables=0, hand_cap=0)
                s["tables"].append({**s["tables"][0], "table": 7, "hands": 0, "state": "loading"})
                if given_up:
                    s.update(state="failed", result=None, progress=0)
                route.fulfill(json=body)

            route(one, waves)
            try:
                for given_up in (False, True):
                    page.goto(base + "/table/sessions/alices")
                    page.wait_for_selector("#content .summary")
                    assert page.locator("#content h1").inner_text().endswith(" at 2 tables")
                    assert "80 hands played" in page.locator("#content .sub").inner_text()
                    assert "up to 0" not in page.locator("#content .sub").inner_text()
                    assert page.locator("#content .summary .l1").inner_text().startswith("80 hands")
                    assert "so far" not in page.locator("#content .summary .l1").inner_text()
                    status = page.locator("#content #status").inner_text()
                    assert ("Given up" in status) == given_up and ("Stopped by" in status) != given_up, status
            finally:
                unroute(one, waves)

        @step("DEFENSE: a defending coach's row is marked Defense with its versions vs the challenger; its page is titled from its seat, with a seat picker that asks the boards for that seat")
        def _():
            lst, one, stats = "**/table/sessions/api/list", "**/table/sessions/api/s/alices", "**/table/sessions/api/s/alices/stats*"
            asked = []

            def as_list(route):
                body = route.fetch().json()
                body["sessions"][0].update(defense=True, seats=["Badger", "Cheetah"])
                route.fulfill(json=body)

            seen = []

            def as_one(route):
                body = route.fetch().json()
                seen.append(body)
                body.update(defense=True, seats=["Badger", "Cheetah"])
                body["row"].update(defense=True, seats=["Badger", "Cheetah"])
                route.fulfill(json=body)

            def as_stats(route):  # Alice's own boards stand in for a seat's: the page only needs boards back
                asked.append(route.request.url)
                route.fulfill(response=route.fetch(url=route.request.url.split("?")[0]))

            route(lst, as_list)
            route(one, as_one)
            route(stats, as_stats)
            try:
                page.goto(base + "/table/sessions/")
                page.wait_for_selector("#content tr.row", timeout=10000)
                cell = page.locator("#content tr.row td").nth(2).inner_text()
                assert cell == "Defense Badger, Cheetah vs Jaguar", cell
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("#content .summary", timeout=10000)
                assert page.locator("#content h1").inner_text().startswith("Defense Badger against Jaguar"), page.locator("#content h1").inner_text()
                assert asked and asked[-1].endswith("/stats"), asked
                page.click('#content a[href="?seat=Cheetah"]')
                try:
                    page.wait_for_selector("#content h1:has-text('Defense Cheetah against Jaguar')", timeout=10000)
                except Exception as e:
                    raise AssertionError(f"after the seat picker: {page.url} {page.locator('#content').inner_text()[:300]!r}") from e
                assert asked[-1].endswith("/stats?seat=Cheetah"), asked
                assert page.locator("#content .sub b").inner_text() == "Cheetah"
                # The Tables board counts the seat's version, not the challenger: its header says whose net, table 0's cell is Cheetah's there.
                tables = page.locator('#content [data-scroll="tables"]')
                assert "Cheetah\u2019s net bb" in tables.locator("thead").inner_text(), tables.locator("thead").inner_text()
                want = sum(e["net"] for e in seen[-1]["session"]["tables"][0]["entries"] if e["name"] == "Cheetah") / 100
                got = tables.locator("tbody tr").first.locator("td").nth(2).inner_text()
                assert got.replace("\u2212", "-").lstrip("+") == f"{want:.1f}", (got, want)
            finally:
                unroute(lst, as_list)
                unroute(one, as_one)
                unroute(stats, as_stats)

        @step("STOPWORDS: a session played in waves says what its scheduler stopped it for, in words, and names only its tables' other reasons")
        def _():
            one = "**/table/sessions/api/s/alices"

            def waves(route):
                body = route.fetch().json()
                body["session"]["compute"]["stop"] = "target"
                body["session"]["result"]["stops"] = {"stopped": 2, "outgrowth": 1}
                route.fulfill(json=body)

            route(one, waves)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("#content #status")
                status = page.locator("#content #status").inner_text()
            finally:
                unroute(one, waves)
            assert status.startswith("Stopped by its target (its size in hands") and "a bot outgrowing its memory \u00D7 1" in status, status
            assert status.count("\u00D7") == 1, status  # the tables' stopped (the session's own stop) is not named again

            def lost_and_given_up(route):
                body = route.fetch().json()
                body["session"]["compute"]["stop"] = "target"
                body["session"]["result"]["stops"] = {"stopped": 2, "": 1}  # a table whose last record never came
                body["session"]["tables"][0].pop("stop_reason", None)
                route.fulfill(json=body)

            route(one, lost_and_given_up)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("table.board tr.you")
                status = page.locator("#content #status").inner_text()
                cells = page.evaluate("""() => [...document.querySelectorAll('.panel')].find(p => (p.querySelector('h2') || {}).textContent === 'Tables')
                  .querySelector('tbody tr').lastElementChild.textContent""")
            finally:
                unroute(one, lost_and_given_up)
            assert "nothing recorded" in status and " by  \u00D7" not in status and "nothing recorded" in cells, (status, cells)

            def failed_start(route):
                body = route.fetch().json()
                body["session"].update(state="failed", result=None)
                body["session"]["compute"]["stop"] = "start_failed"
                route.fulfill(json=body)

            route(one, failed_start)
            try:
                page.goto(base + "/table/sessions/alices")
                page.get_by_text("Given up", exact=True).wait_for()
                status = page.locator("#content #status").inner_text()
            finally:
                unroute(one, failed_start)
            assert "Stopped by no table starting" in status, status

        @step("LATE RESULT: a given-up fixed session keeps its final layout and picks up a late result")
        def _():
            detail = page.context.new_page()
            one = "**/table/sessions/api/s/alices"
            published = False

            def fixed(route):
                body = route.fetch().json()
                if not published:
                    body["session"].update(state="failed", result=None, progress=0)
                route.fulfill(json=body)

            try:
                detail.clock.install()
                detail.route(one, fixed)
                detail.goto(base + "/table/sessions/alices")
                detail.get_by_text("Given up", exact=True).wait_for()
                assert detail.get_by_text("Net so far", exact=True).count() == 0
                published = True
                detail.clock.fast_forward(15_000)
                detail.locator("#content #status").get_by_text("Stopped by", exact=False).wait_for(timeout=4000)
                assert not detail.locator("#content #status").get_by_text("Given up", exact=True).count()
            finally:
                detail.close()

        @step("SUMMARY: a finished session's two lines (hands, bb/100 with its range, net, place; tables at their Hz), and Cloud Compute says honestly that a session filed before tables' times were kept has no timeline")
        def _():
            page.goto(base + "/table/sessions/alices")
            page.wait_for_selector("#content .summary")
            l1, l2 = said(page.locator("#content .summary .l1")), said(page.locator("#content .summary .l2"))
            assert re.fullmatch(r"80 hands \u00B7 [+\u2212][\d,]+ bb/100 \u00B1 [\d,]+ \u00B7 \([+\u2212][\d,]+ to [+\u2212][\d,]+\) \u00B7 [+\u2212][\d,]+ bb \u00B7 [1-6](st|nd|rd|th)", l1), l1
            assert re.fullmatch(r"2 tables @ [\d,]+ Hz", l2), l2  # a directory's session: no waves, no times
            assert page.locator("#content .summary .place").inner_text() in ("1st", "2nd", "3rd", "4th", "5th", "6th")
            assert "before the league kept each table\u2019s times" in page.locator("#compute").inner_text()
            assert page.locator("#compute svg").count() == 0

        @step("COMPUTE: a session run in waves: the line says tables @ Hz, jobs in waves, runtime and total, and Cloud Compute draws each table's start and play with its own Hz, the second wave's launch and queue to done")
        def _():
            one = "**/table/sessions/api/s/alices"
            compute, hands = measured_run()

            def waves(route):
                body = route.fetch().json()
                body["session"]["compute"] = compute
                body["row"].update(tables=3, hz=127, compute={k: compute[k] for k in ("jobs", "waves", "runtime", "total", "total_bound")})
                route.fulfill(json=body)

            route(one, waves)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("#compute svg")
                l2 = said(page.locator("#content .summary .l2"))
                assert l2 == "3 tables @ 127 Hz \u00B7 3 jobs in 2 waves \u00B7 1m45s runtime \u00B7 2m06s total", l2
                got = page.evaluate("""() => {
  const svg = document.querySelector('#compute svg'), cs = getComputedStyle(document.documentElement);
  return {texts: [...svg.querySelectorAll('text')].map(t => t.textContent),
          play: [...svg.querySelectorAll('rect')].filter(r => r.getAttribute('fill') === 'var(--copper)').length,
          start: [...svg.querySelectorAll('rect')].filter(r => r.getAttribute('fill') === 'var(--rim)').length,
          copper: cs.getPropertyValue('--copper').trim(), fits: svg.getBoundingClientRect().right <= document.querySelector('#compute').getBoundingClientRect().right + 0.5};
}""")
                assert got["play"] == 3 and got["start"] == 6 and got["copper"] == "#b9794c" and got["fits"], got
                for want in ("3,792 hands \u00B7 37 Hz", "4,653 hands \u00B7 45 Hz", "1,758 hands \u00B7 45 Hz",
                             "wave 2 launched +1m05s", "queue to done 2m06s", "queued", "start 18s", "start 19s"):
                    assert want in got["texts"], (want, got["texts"])
                if shots:
                    page.locator("#compute").screenshot(path=os.path.join(shots, "session-compute-1280.png"))
                    page.screenshot(path=os.path.join(shots, "session-summary-1280.png"))
                # At a phone's width the two lines stay on screen and the panel scrolls inside itself, its labels full size.
                page.set_viewport_size({"width": 390, "height": 800})
                narrow = page.evaluate("""() => { const s = document.querySelector('#compute .scroll'), sum = document.querySelector('#content .summary');
  return {scrolls: s.scrollWidth > s.clientWidth, sum: sum.getBoundingClientRect().right, panel: document.querySelector('#compute').getBoundingClientRect().right}; }""")
                assert narrow["scrolls"] and narrow["sum"] <= 390 and narrow["panel"] <= 390, narrow
                if shots:
                    page.screenshot(path=os.path.join(shots, "session-summary-390.png"), full_page=True)
                page.set_viewport_size({"width": 1280, "height": 800})
            finally:
                unroute(one, waves)

        @step("LOST: a table whose end never came plays to the latest its record showed, says its end was not recorded, and with the last wave's end unknown the total is the least it was")
        def _():
            one = "**/table/sessions/api/s/alices"
            compute, _ = measured_run(lost=True)
            assert compute["runtime"] is None and compute["total_bound"], compute

            def lost(route):
                body = route.fetch().json()
                body["session"]["compute"] = compute
                body["row"].update(compute={k: compute[k] for k in ("jobs", "waves", "runtime", "total", "total_bound")})
                route.fulfill(json=body)

            route(one, lost)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("#compute svg")
                l2 = said(page.locator("#content .summary .l2"))
                assert "runtime" not in l2 and "\u2265 " in l2 and l2.endswith(" total"), l2
                got = page.evaluate("""() => { const svg = document.querySelector('#compute svg');
  return {texts: [...svg.querySelectorAll('text')].map(t => t.textContent),
          play: [...svg.querySelectorAll('rect')].filter(r => r.getAttribute('fill') === 'var(--copper)').length}; }""")
                assert got["play"] == 3 and "1,758 hands \u00B7 end not recorded" in got["texts"], got
            finally:
                unroute(one, lost)

        @step("LISTROW: a row's \u25B8 opens its two lines with the bots it played against, without leaving the list; again closes them")
        def _():
            page.goto(base + "/table/sessions/")
            tw = page.locator('tr.row[data-id="alices"] button.tw')
            tw.click()
            detail = page.locator('tr.row[data-id="alices"] + tr.detail')
            detail.wait_for()
            assert page.url == base + "/table/sessions/" and tw.get_attribute("aria-expanded") == "true"
            assert detail.locator(".summary .l1").inner_text().startswith("80 hands")
            assert detail.locator(".summary .l3").inner_text().startswith("vs "), detail.locator(".summary .l3").inner_text()
            if shots:
                page.screenshot(path=os.path.join(shots, "sessions-open-1280.png"))
            page.locator('tr.row[data-id="alices"] button.tw').click()
            page.wait_for_selector('tr.row[data-id="alices"] + tr.detail', state="detached")

        @step("PHONEPAGE: at 390 wide a finished session's page and the list with a row opened scroll no wider than the screen (a wide board scrolls inside its panel), and no summary line starts or ends with its separator")
        def _():
            # Every panel present: the boards (opponents, positions, endings, by hand, tables) and a drawn Cloud Compute.
            one = "**/table/sessions/api/s/alices"
            compute, _ = measured_run()

            def waves(route):
                body = route.fetch().json()
                body["session"]["compute"] = compute
                body["row"].update(tables=3, hz=127, compute={k: compute[k] for k in ("jobs", "waves", "runtime", "total", "total_bound")})
                route.fulfill(json=body)

            listed, polls = "**/table/sessions/api/list", [0]

            def more(route):  # once polls[0] is set, each answer has one hand more: a list that changed
                body = route.fetch().json()
                for s in body["sessions"]:
                    s["hands"] += polls[0]
                route.fulfill(json=body)

            route(one, waves)
            route(listed, more)
            page.set_viewport_size({"width": 390, "height": 800})
            try:
                for url, ready in ((base + "/table/sessions/alices", "table.board tr.you"), (base + "/table/sessions/", "tr.row")):
                    page.goto(url)
                    page.wait_for_selector(ready, timeout=10000)
                    if url.endswith("/alices"):
                        heads = page.evaluate("() => [...document.querySelectorAll('.panel h2')].map(h => h.textContent)")
                        assert all(h in heads for h in ("Cloud Compute", "Opponents", "Your positions", "Where your hands ended",
                                                         "Your results by hand", "Tables", "Your chips over hands")), heads
                        assert page.locator("#compute svg").count() == 1
                    if url.endswith("/sessions/"):
                        page.locator('tr.row[data-id="alices"] button.tw').click()
                        page.wait_for_selector("tr.detail .summary")
                        # A poll that changes the list redraws it: the list's box keeps where it was scrolled to,
                        # its focused chevron (the one just pressed) given the focus back without scrolling to it.
                        set_to = page.evaluate("() => { const b = document.querySelector('.listwrap'); b.scrollLeft = 180; return [b.scrollLeft, b.scrollWidth, b.clientWidth, b.dataset.scroll]; }")
                        polls[0] = 1
                        page.wait_for_function("() => document.querySelector('tr.row[data-id=alices] td:nth-child(5)').textContent.startsWith('81')", timeout=8000)
                        kept = page.evaluate("() => document.querySelector('.listwrap').scrollLeft")
                        assert kept == 180, (kept, set_to)
                    got = page.evaluate(PHONE_PAGE)
                    assert got["width"] <= 390 and not got["wide"], (url, got)
                    assert got["lines"] and not got["dangling"], (url, got)
                    if shots:
                        page.screenshot(path=os.path.join(shots, ("session" if "alices" in url else "sessions-open") + "-page-390.png"), full_page=True)
            finally:
                unroute(one, waves)
                unroute(listed, more)
                page.set_viewport_size({"width": 1280, "height": 800})

        @step("LOADMORE: the list comes 25 rows at a time; Load more adds the next page below without moving the page or the focus, and a session started meanwhile is added at the top without dropping a row")
        def _():
            listed, state = "**/table/sessions/api/list*", {"new": False}

            def pages(route):
                body = route.fetch(url=route.request.url.split("?")[0]).json()  # the real first page: its one row
                real = body["sessions"][0]
                every = ([{**real, "id": "brand-new", "started": "2099-01-01T00:00:00+00:00"}] if state["new"] else []) + \
                    [{**real, "id": f"s{k:02d}", "started": f"2026-11-{30 - k // 24:02d}T{23 - k % 24:02d}:00:00+00:00"} for k in range(55)]
                after = route.request.url.partition("after=")[2]
                at = 0 if not after else next(i for i, r in enumerate(every) if r["id"] == after) + 1
                page_rows = every[at:at + 25]
                body.update(sessions=page_rows, next=page_rows[-1]["id"] if at + 25 < len(every) else None)
                if after:
                    body.pop("recent", None)
                route.fulfill(json=body)

            route(listed, pages)
            try:
                page.goto(base + "/table/sessions/")
                page.wait_for_selector("button.more")
                count = lambda: page.locator("tr.row").count()  # noqa: E731
                assert count() == 25
                page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
                more = page.locator("button.more")
                more.focus()
                at = page.evaluate("() => window.scrollY")
                more.press("Enter")
                page.wait_for_function("() => document.querySelectorAll('tr.row').length === 50")
                kept = page.evaluate("() => [window.scrollY, document.activeElement.dataset.key]")
                assert kept == [at, "more"], (kept, at)
                state["new"] = True  # the next poll's first page starts with a new session
                page.wait_for_function("() => document.querySelectorAll('tr.row').length === 51", timeout=8000)
                ids = page.evaluate("() => [...document.querySelectorAll('tr.row')].map(r => r.dataset.id)")
                assert ids[0] == "brand-new" and ids[1:] == [f"s{k:02d}" for k in range(50)], ids
                page.locator("button.more").click()
                page.wait_for_function("() => document.querySelectorAll('tr.row').length === 56")
                assert page.locator("button.more").count() == 0  # the last page: no Load more
                page.set_viewport_size({"width": 390, "height": 800})
                width = page.evaluate("() => document.documentElement.scrollWidth")
                assert width <= 390, width
                if shots:
                    page.screenshot(path=os.path.join(shots, "sessions-more-390.png"))
                page.set_viewport_size({"width": 1280, "height": 800})
            finally:
                unroute(listed, pages)

        @step("LATEST: the header's 7-day bb/100 and latest session are the list's recent (the server's), not its rows'")
        def _():
            got = page.evaluate("""() => {
  const send = detail => dispatchEvent(new CustomEvent('obgl:sessions', {detail}));
  const latest = () => document.querySelector('#league-latest'), week = () => document.querySelector('.lg-stat .lg-v').textContent;
  const row = {id: 'on-the-page', state: 'done', started: new Date().toISOString(), hands: 80, net_bb: 6};
  send({sessions: [row], recent: {hands: 400, net_bb: -20, latest: {id: 'with-result', net_bb: 3}, partial: false}});
  const one = [latest().querySelector('a')?.getAttribute('href'), week()];
  send({sessions: [row], recent: {hands: 0, net_bb: 0, latest: null, partial: false}});
  const two = [latest().textContent, week()];
  send({sessions: [row], recent: {hands: 400, net_bb: -20, latest: null, partial: true}});
  const mark = document.querySelector('.lg-partial');
  return [...one, ...two, week(), mark && mark.title];
}""")
            assert got == ["/table/sessions/with-result", "\u22125.0", "\u2014", "\u2014", "\u22125.0*", "from your newest 200 sessions only"], got
            assert "\u22125.0" == got[1] and not got[1].endswith("*")  # no mark when every session was read

        def opponents_board(change):
            """The opponents board drawn from the session's stats as change() leaves them."""
            stats = "**/table/sessions/api/s/alices/stats"

            def edit(route):
                body = route.fetch().json()
                change(body)
                route.fulfill(json=body)
            route(stats, edit)
            try:
                page.goto(base + "/table/sessions/alices")
                page.wait_for_selector("table.board", timeout=10000)
                return page.evaluate("""() => {
  const panels = [...document.querySelectorAll('.panel')];
  const opp = panels.find(p => (p.querySelector('h2') || {}).textContent === 'Opponents');
  return {heads: [...opp.querySelectorAll('th')].map(e => e.textContent),
          rows: [...opp.querySelectorAll('tbody tr')].map(r => [...r.children].map(c => c.textContent)),
          note: opp.querySelector('p.note').textContent,
          ends: panels.some(p => (p.querySelector('h2') || {}).textContent === 'Where your hands ended'),
          made: panels.some(p => (p.querySelector('h2') || {}).textContent === 'Your results by hand')};
}""")
            finally:
                unroute(stats)

        @step("OLDBOARDS: boards filed before you, endings, results by hand and together_net read as before: no rate column, note, You row, endings or by-hand panel")
        def _():
            def old(body):
                body.pop("you"), body.pop("endings"), body.pop("made")
                for o in body["opponents"]:
                    for k in ("together_net", "cbet_chances", "cbet", "fcb_chances", "fcb"):
                        o.pop(k)
            got = opponents_board(old)
            assert got["heads"] == ["Bot", "Hands", "VPIP", "PFR", "Pots with you", "Your net against it", "Its net"], got
            assert got["rows"] and all(len(r) == 7 and r[0] != "You" for r in got["rows"]), got
            assert "bb/100" not in got["note"] and not got["ends"] and not got["made"], got

        @step("CHARTORDER: the chips chart says what its board's x is: time (0:00 to the session's length, each table's line from "
              "its first hand, at 1280 and 390), or for boards saved before: hands in the order they ended (all tables), or by hand "
              "number (each table's)")
        def _():
            stats = "**/table/sessions/api/s/alices/stats"
            seen = {}

            def chart_with(change):
                def edit(route):
                    body = route.fetch().json()
                    seen.setdefault("order", body["chips"].get("order"))
                    change(body["chips"])
                    route.fulfill(json=body)
                route(stats, edit)
                try:
                    page.goto(base + "/table/sessions/alices")
                    page.wait_for_selector("svg.chart", timeout=10000)
                    return page.evaluate("""() => {
  const panel = [...document.querySelectorAll('.panel')].find(p => ((p.querySelector('h2') || {}).textContent || '').startsWith('Your chips over'));
  const texts = [...panel.querySelectorAll('svg.chart text')].map(e => e.textContent);
  const svg = panel.querySelector('svg.chart'), box = svg.getBoundingClientRect();
  const starts = [...svg.querySelectorAll('path')].map(p => +p.getAttribute('d').slice(1).split(' ')[0]);
  const ends = [...svg.querySelectorAll('path')].map(p => +p.getAttribute('d').split('L').pop().split(' ')[0]);
  return {axis: texts[texts.length - 1], first: texts[texts.length - 2], note: panel.querySelector('p.note').textContent,
          head: panel.querySelector('h2').textContent, starts, ends,
          wide: box.right > document.documentElement.clientWidth || document.documentElement.scrollWidth > document.documentElement.clientWidth};
}""")
                finally:
                    unroute(stats)

            def legacy(chips):  # saved before boards said an order: two tables of two hands, the total at hand k
                chips.pop("order", None)
                chips.update(tables={"0": [[1, 1.0], [2, 2.0]], "1": [[1, -1.0], [2, 0.5]]}, total=[[1, 0.0], [2, 2.5]])

            def ended(chips):  # saved in "ended" order: the same four hands in the order they ended
                chips.update(order="ended", tables={"0": [[1, 1.0], [3, 2.0]], "1": [[2, -1.0], [4, 0.5]]},
                             total=[[1, 1.0], [2, 0.0], [3, 1.0], [4, 2.5]])
            by_hand = ("hand 2 of each table", "The bold line is your total at each table\u2019s hand 1, 2, 3\u2026; "
                       "the faint lines are the tables, which ran at different speeds.")
            got = chart_with(lambda chips: None)  # the fixture's own lines say no time: hand order
            assert seen["order"] == "hand" and got["axis"].endswith(" of each table") and got["note"] == by_hand[1], (seen, got)
            got = chart_with(legacy)
            assert (got["axis"], got["note"]) == by_hand, got
            got = chart_with(ended)
            assert (got["axis"], got["note"]) == ("hand 4, all tables", "The bold line is your total as the hands ended, all tables "
                                                  "together; the faint lines are the tables, which ran at different speeds."), got
            assert got["head"] == "Your chips over hands", got

            def in_time(chips):  # today's boards: seconds from the first hand, table 1 starting 60 s in, the session 1:05:05 long
                chips.update(order="time", tables={"0": [[0, 0.0], [30, 1.0], [3905, 2.0]], "1": [[60, 0.0], [90, -1.0], [3900, 0.5]]},
                             total=[[0, 0.0], [30, 1.0], [90, 0.0], [3900, 1.5], [3905, 2.5]])
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 844})
                got = chart_with(in_time)
                assert (got["head"], got["first"], got["axis"]) == ("Your chips over time", "0:00", "1:05:05 played"), got
                assert got["note"] == ("The bold line is your total over the session, all tables together; "
                                       "the faint lines are the tables, each from its first hand."), got
                # Table 0 and the total start at 0:00 (the left edge); table 1 a minute in, shifted right.
                # Paths: table 0, table 1, the total. Table 0 and the total start at 0:00 (x 84, the left edge of the
                # 900 wide plot); table 1 a minute in: 84 + 60 / 3905 * 900.
                assert got["starts"][0] == got["starts"][2] == 84 and abs(got["starts"][1] - 97.8) < 0.1, got
                assert not got["wide"], (width, got)
            page.set_viewport_size({"width": 1280, "height": 800})

            def short(chips):  # a run 0.2 s long: its own span fills the plot, said in tenths of a second
                chips.update(order="time", tables={"0": [[0, 0.0], [0.1, -1.0], [0.2, 1.0]]}, total=[[0, 0.0], [0.1, -1.0], [0.2, 1.0]])
            got = chart_with(short)
            assert (got["first"], got["axis"]) == ("0:00", "0.2 s played") and got["ends"] == [984, 984], got

        @step("NOTOGETHER: on new boards an opponent never played together shows a dash, and every row fills the columns")
        def _():
            def none_together(body):
                body["opponents"][0].update(together=0, together_net=0)
            got = opponents_board(none_together)
            assert got["heads"][4:6] == ["C-bet", "Folds to c-bet"] and got["heads"][8] == "Your bb/100 in those hands", got
            assert all(len(r) == 10 for r in got["rows"]) and got["rows"][0][0] == "You" and got["rows"][1][8] == "\u2014", got
            assert got["rows"][0][4].endswith(tuple("0123456789")) and "/" in got["rows"][0][4], got
            assert "C-bet:" in got["note"], got

        @step("NOCBETS: boards filed before the continuation bets have no c-bet columns, You row included")
        def _():
            def no_cbets(body):
                for o in [body["you"], *body["opponents"]]:
                    for k in ("cbet_chances", "cbet", "fcb_chances", "fcb"):
                        o.pop(k)
            got = opponents_board(no_cbets)
            assert "C-bet" not in got["heads"] and len(got["heads"]) == 8 and all(len(r) == 8 for r in got["rows"]), got
            assert got["rows"][0][0] == "You" and "C-bet:" not in got["note"], got

        @step("CREDITS: where sessions cost credits the header shows the balance (its header API answer given here)")
        def _():
            def with_credits(route):
                body = route.fetch().json()
                route.fulfill(json={**body, "credits": 1900})
            route("**/table/site/api/header", with_credits)
            page.reload()
            page.wait_for_selector("#league-credits", timeout=10000)
            got = page.evaluate("() => [document.querySelector('#league-credits').innerText, document.querySelector('.lg-credits .lg-k').innerText]")
            assert got == ["1,900", "CREDITS"], got
            if shots:
                page.screenshot(path=os.path.join(shots, "header-credits-1280.png"), clip={"x": 0, "y": 0, "width": 1280, "height": 60})

        @step("FEEDBACK: the header's Feedback opens a box that takes the keys and sends what is typed with this page's address")
        def _():
            page.locator("#league-feedback-open").click()
            page.wait_for_selector("#league-feedback:not([hidden])", timeout=5000)
            focus = page.evaluate("() => document.activeElement.id")
            assert focus == "league-feedback-text", focus
            page.keyboard.type("fold k r")  # the page's own keys stay in the box
            with page.expect_request("**/table/site/api/feedback") as sent:
                page.locator("#league-feedback-send").click()
            body = sent.value.post_data_json
            assert body == {"text": "fold k r", "page": base + "/table/sessions/alices"}, body
            page.wait_for_function("() => document.querySelector('#league-feedback-status').textContent === 'Thanks: sent.'", timeout=5000)
            left = page.evaluate("() => document.querySelector('#league-feedback-text').value")
            assert left == "", left
            if shots:
                page.screenshot(path=os.path.join(shots, "feedback-1280.png"))
            page.keyboard.press("Escape")  # the box has the keys again after a send
            assert page.locator("#league-feedback").is_hidden(), "Escape left the box open"
            focus = page.evaluate("() => document.activeElement.id")
            assert focus == "league-feedback-open", focus

        @step("HEADER: signed in, the header is one line at every width, never scrolling: what doesn't fit is left out in "
              "its order (Your bots, Boards, Sessions, Credits, Live Table, Feedback, Docs), the mark (its link named OBGL) and Sign out always on screen")
        def _():
            for width in (320, 390, 480, 760, 1024, 1280):
                page.set_viewport_size({"width": width, "height": 844})
                page.wait_for_timeout(300)
                got = page.evaluate(HEADER_FIT)
                assert got["fits"] and got["always"], (width, got)
                assert page.get_by_role("link", name="OBGL", exact=True).count() == 1, (width, "the mark's link has no name")
                flags = [on for _, on in got["order"]]
                assert flags == sorted(flags), (width, got)  # what is left out is the first of the order, nothing after it
                shown = [k for k, on in got["order"] if on]
                if width == 1280:  # room for every link
                    assert all(on for _, on in got["order"]), got
                if width >= 390:  # Docs, the last to go, at a phone's width and up
                    assert "nav-docs" in shown, (width, got)
                if shots and width in (320, 390):
                    page.screenshot(path=os.path.join(shots, f"header-{width}.png"), clip={"x": 0, "y": 0, "width": width, "height": 60})
            page.set_viewport_size({"width": 1280, "height": 800})

        @step("HOME: signed in, the landing page's header says who, with Sign out")
        def _():
            page.set_viewport_size({"width": 1280, "height": 800})
            page.goto(base + "/")
            page.wait_for_selector("header.league-header .lg-who", timeout=10000)
            got = page.evaluate("() => [document.querySelector('.lg-who').textContent, !!document.querySelector('#league-signout'), !!document.querySelector('#league-signin')]")
            assert got == ["alice", True, False], got
            page.go_back()

        @step("PINNED: the header never scrolls away: at a phone's width, both ways, scrolled to the end of each page it is at the top "
              "of the window and on top of the page; a link to a part of the page lands below it")
        def _():
            back = page.url
            for path in PINNED:
                for w, h in ((390, 844), (844, 390)):
                    page.set_viewport_size({"width": w, "height": h})
                    page.goto(base + path)
                    page.wait_for_selector("header.league-header .lg-who", state="attached", timeout=10000)  # cut at a phone's width
                    got = page.evaluate(PINNED_AT)
                    assert got["scrolled"], (path, w, h, "did not scroll", got)
                    assert not got["inner"], (path, w, h, "the page scrolls inside its main, not the window", got)
                    assert got["top"] == 0 and got["onTop"], (path, w, h, "the header scrolled away", got)
                    assert got["fits"] is None or got["fits"] == {"top": 0, "onTop": True}, (path, w, h, "the header is not on top", got)
            page.set_viewport_size({"width": 390, "height": 664})
            page.goto(base + "/docs/connect")  # long, and drawn by the server: its parts are there at load
            page.wait_for_selector("header.league-header .lg-who", state="attached", timeout=10000)
            got = page.evaluate(PINNED_LINK)
            assert got, "no part of the guide below the window to link to"
            assert got["y"] > 0 and got["top"] >= got["under"] - 0.5, ("a link to a part of the page lands under the header", got)
            page.set_viewport_size({"width": 1280, "height": 800})
            page.goto(back)

        @step("SIGNOUT: Sign out signs out: the page asks for sign-in again")
        def _():
            page.set_viewport_size({"width": 1280, "height": 800})
            page.locator("#league-signout").click()
            page.wait_for_url(lambda u: "/login" in u, timeout=10000)

        @step("FEEDBACKPAGE: signed out, the feedback page opens its box, which names the page it came from; Close goes back there")
        def _():
            unroute("**/table/site/api/header")  # CREDITS' answer, which would make a signed-out header signed in
            page.goto(base + "/docs/")
            page.goto(base + "/table/feedback/?from=/docs/")  # as the sign-in page's link opens it, from the page before
            page.wait_for_selector("#league-feedback:not([hidden])", timeout=5000)
            focus = page.evaluate("() => document.activeElement.id")
            assert focus == "league-feedback-text", focus
            page.keyboard.type("hello")
            with page.expect_request("**/table/site/api/feedback") as sent:
                page.locator("#league-feedback-send").click()
            assert sent.value.post_data_json == {"text": "hello", "page": base + "/docs/"}, sent.value.post_data_json
            page.wait_for_function("() => document.querySelector('#league-feedback-status').textContent === 'Thanks: sent.'", timeout=5000)
            if shots:
                page.screenshot(path=os.path.join(shots, "feedback-page-1280.png"))
            page.locator("#league-feedback-cancel").click()  # Close: back to the page it came from
            page.wait_for_url(base + "/docs/", timeout=5000)

        @step("LANDING: signed out, the landing page plays the recorded table in its frame, every seat's cards face up, "
              "dealt on with no request to a table's API, the ways in under its bottom seat (leaving the frame), "
              "then what the league is, the news, and the same three ways in as cards, inside the screen at 1280 and 390 px")
        def _():
            asked = []
            page.on("request", lambda r: asked.append(r.url) if "/table/replay/" in r.frame.url and "/api/" in r.url else None)
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 844})
                page.goto(base + "/")
                routes = page.locator("ul.ways > li").evaluate_all(
                    "els => els.map(e => { const r = e.getBoundingClientRect(); return [e.querySelector('a').getAttribute('href'), r.left, r.right, r.width]; })")
                assert [h for h, *_ in routes] == WAYS, routes  # three ways in
                assert all(left >= 0 and right <= width + 0.5 and w > 0 for _, left, right, w in routes), (width, routes)
                assert "[COPY" not in page.locator("body").inner_text()
                assert page.locator(".news li").count() == 2 and page.locator("h1").inner_text() == "Build a poker bot with AI. Compete online for free."
                frame = page.frame_locator("iframe[src^='/table/replay/']")
                frame.locator("#hand-number").filter(has_text="3").wait_for(state="attached", timeout=30000)  # two hands played, a third dealt (its bar hidden here)
                faces = frame.locator("#table .card .front img[src^='cards/']")
                faces.nth(11).wait_for(timeout=10000)  # the third hand's deal: every seat's two, face up
                assert frame.locator("#take").is_hidden() and frame.locator("#side").is_hidden() and frame.locator("#top").is_hidden()
                ways = frame.locator("#ways a.way").evaluate_all(
                    "els => els.map(a => [a.getAttribute('href'), a.target, a.querySelector('.way-icon').className, a.lastElementChild.textContent])")
                assert [w[0] for w in ways] == WAYS and all(w[1] == "_top" for w in ways), ways
                assert [w[3] for w in ways] == ["Take this seat", "Play with my AI", "Build a Bot"], ways
                # The ways sit under the bottom seat, inside the table.
                under = frame.locator("#table").evaluate("""t => { const T = t.getBoundingClientRect(), s = t.querySelectorAll('.seat')[0].getBoundingClientRect(),
  w = t.querySelector('#ways').getBoundingClientRect();
  return [s.bottom <= w.top + 0.5, w.bottom <= T.bottom + 0.5, w.left >= T.left - 0.5, w.right <= T.right + 0.5]; }""")
                assert all(under), (width, under)
                box = page.locator("iframe").bounding_box()
                plates = frame.locator(".seat").evaluate_all(
                    "els => els.map(e => { const r = e.getBoundingClientRect(); return [r.left, r.right, innerWidth]; })")
                assert box["x"] >= 0 and box["x"] + box["width"] <= width, (width, box)
                assert all(left >= 0 and right <= w + 0.5 for left, right, w in plates), (width, plates)
                if shots:
                    page.screenshot(path=os.path.join(shots, f"landing-{width}.png"))
            assert not asked, asked
            page.set_viewport_size({"width": 1280, "height": 800})

        @step("FOLD: at every window shape, the table fits its frame (every plate whole) and the frame the window's width, "
              "either the ways under the table's bottom seat or the three cards are whole on screen without scrolling, "
              "'How do you want to play?' is above the fold at every shape and in each of EDGE_WINDOWS where it is needed, nothing overlaps "
              "the table there, and the header is one line")
        def _():
            seen = {}
            for name, w, h in SHAPES:
                page.set_viewport_size({"width": w, "height": h})
                page.goto(base + "/")
                frame = page.frame_locator("iframe[src^='/table/replay/']")
                frame.locator("#hand-number").filter(has_text="1").wait_for(state="attached", timeout=30000)
                page.wait_for_timeout(300)  # the frame's ResizeObserver has laid the table out
                got = page.evaluate(FOLD, [w, h])
                seen[name] = got
                assert got["plates"] and got["frame_in"] and not got["scrolls_x"], (name, got)
                assert got["ways"] or got["cards"], (name, got)
                assert got["head"], (name, got)  # the hint that there is more below
                assert got["header_fits"], (name, got)
                if shots:
                    page.screenshot(path=os.path.join(shots, f"fold-{name}-{w}x{h}.png"))
            print("     ", {n: ("ways" if g["ways"] else "") + ("+cards" if g["cards"] else "") for n, g in seen.items()}, flush=True)
            # The cards name this server's connector; the league's own address is longer than a local one, so the
            # windows are measured with it (OBGL_LEAGUE_CONNECTOR), or a long address could widen a phone's page unseen.
            name_league_connector(page)
            below, overlaps = windows_wrong(page, EDGE_WINDOWS)
            assert not below, ("'How do you want to play?' below the fold", below)
            assert not overlaps, ("the table over what follows, or a sideways scroll", overlaps)
            page.set_viewport_size({"width": 1280, "height": 800})

        @step("TABORDER: at a phone's width, Tab goes through the landing page's ways and news in the order they show, down the page")
        def _():
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(base + "/")
            page.evaluate("() => { const h = document.querySelector('.ways-h'); h.tabIndex = -1; h.focus(); }")
            seen = []
            for _ in range(12):
                page.keyboard.press("Tab")
                at = page.evaluate("""() => { const a = document.activeElement, b = a.closest('.below');
  return b ? [a.closest('.news') ? 'news' : 'ways', a.getBoundingClientRect().top + scrollY] : null; }""")
                if at is None:
                    break
                seen.append(at)
            kinds = [k for k, _ in seen]
            assert kinds and "news" in kinds and kinds == sorted(kinds, key=["ways", "news"].index), seen
            tops = [t for _, t in seen]
            assert tops == sorted(tops), seen  # never back up the page
            page.set_viewport_size({"width": 1280, "height": 800})

        @step("STILL: on the landing page, with the window left alone, nothing snaps the table's cards and chips home in play: "
              "a plate resizing as its stack changes only moves the slots")
        def _():
            def counted(route):  # the served cardmotion.js, counting each snapAll in the frame's window
                body = route.fetch().text()
                assert body.count("  snapAll() {\n") == 1, "cardmotion.js has no snapAll to count"
                route.fulfill(body=body.replace("  snapAll() {\n", "  snapAll() { window.__snaps = (window.__snaps || 0) + 1;\n"),
                              headers={"Content-Type": "text/javascript"})
            route("**/table/replay/cardmotion.js*", counted)
            try:
                page.set_viewport_size({"width": 1100, "height": 520})
                page.goto(base + "/")
                frame = page.frame_locator("iframe[src^='/table/replay/']")
                frame.locator("#hand-number").filter(has_text="1").wait_for(state="attached", timeout=30000)
                page.wait_for_timeout(2000)  # laid out, its stylesheet in
                inner = next(f for f in page.frames if "/table/replay/" in f.url)
                before = inner.evaluate("() => [window.__snaps, document.getElementById('hand-number').textContent]")
                page.wait_for_timeout(12000)
                after = inner.evaluate("() => [window.__snaps, document.getElementById('hand-number').textContent]")
                assert before[0], ("the counted cardmotion.js was not the frame's", before)
                assert after[1] != before[1], ("the table did not play on", before, after)
                assert after[0] == before[0], ("cards and chips snapped home in play", before, after)
            finally:
                unroute("**/table/replay/cardmotion.js*")
                page.set_viewport_size({"width": 1280, "height": 800})

        @step("REPLAYSAFE: the replay page plays only the site's own recordings, fetched without following a redirect, "
              "and shows what a recording says as text, never as markup; ?replay= means nothing off the replay page")
        def _():
            pwned = '<img src="x" onerror="document.title=\'PWNED\'">'
            rec = json.loads(urllib.request.urlopen(base + "/table/site/fish-table.json").read())
            for st in rec["states"]:
                for x in st["seats"]:
                    x["holds"] = pwned
                    if x["cards"]:
                        # A card that breaks out of its img's alt, and one that is not a string at all (its first
                        # element is the whole payload): neither may become markup.
                        x["cards"] = ['" onerror="document.title=\'PWNED\'" x="', [pwned]]
            # By path: a pattern on the whole URL would also take the page itself, whose query names the recording.
            def at(path):
                return lambda url: urllib.parse.urlsplit(url).path == path
            routes = {at("/table/site/fish-table.json"): lambda r: r.fulfill(json=rec),
                      at("/table/site/moved.json"): lambda r: r.fulfill(status=302, headers={"Location": "/table/site/fish-table.json"})}
            for pattern, fn in routes.items():
                route(pattern, fn)
            try:
                page.goto(base + "/table/replay/?replay=/table/site/fish-table.json")
                try:
                    page.locator("#hand-number").filter(has_text="3").wait_for(timeout=30000)
                except Exception as e:
                    raise AssertionError(page.locator("#hand-label").inner_text() + " | " + "; ".join(errors[-3:])) from e
                assert page.title() != "PWNED" and page.locator('img[src="x"]').count() == 0, page.title()
                assert pwned in page.locator("#log").inner_text()  # said as text
                got = page.evaluate("""async () => {
  const r = await import('/table/replay/replay.js');
  const at = u => r.recordingOf(new URL(u, location.href));
  const refused = async f => { try { await r.replaySource(f)('GET', 'api/info'); return null; } catch (e) { return e.message; } };
  return { ring: at('/table/ring/?replay=/table/site/fish-table.json'), here: at('/table/replay/?replay=/table/site/x.json'),
           none: at('/table/replay/'),
           refused: await Promise.all(['/authorize?client_id=c&redirect_uri=http://x', '/table/site/api/header',
             location.origin + '/table/site/fish-table.json', '/table/site/fish-table.json?x=1', '/table/site/../oauth/a.json',
             '/table/site/moved.json'].map(refused)) }; }""")
                assert got["ring"] is None and got["here"] == "/table/site/x.json" and got["none"] is None, got
                assert all(got["refused"]), got  # the last: a redirect, even to a recording of this site
            finally:
                for pattern in routes:
                    unroute(pattern)

        @step("WRAP: the replay page plays past a recording's last hand and on from its first again")
        def _():
            rec = json.loads(urllib.request.urlopen(base + "/table/site/fish-table.json").read())
            rec["states"] = rec["states"][:3]  # the table before its deal, hand 1, hand 2
            assert [s["hand"] for s in rec["states"]] == [0, 1, 2], [s["hand"] for s in rec["states"]]
            fish = lambda url: urllib.parse.urlsplit(url).path == "/table/site/fish-table.json"
            route(fish, lambda r: r.fulfill(json=rec))
            try:
                page.goto(base + "/table/replay/?replay=/table/site/fish-table.json")
                for hand in ("2", "1", "2"):  # the last hand, the first again, and on
                    try:
                        page.locator("#hand-number").filter(has_text=re.compile(f"^{hand}$")).wait_for(timeout=30000)
                    except Exception as e:
                        raise AssertionError(f"waiting for hand {hand}: " + page.locator("#hand-label").inner_text()
                                             + " | " + "; ".join(errors[-3:])) from e
            finally:
                unroute(fish)

        @step("PUBLIC: signed out, every public page has the league's header first (nav, Feedback, Sign in) on the dark shell, and fits a phone")
        def _():
            for path in PUBLIC:
                page.set_viewport_size({"width": 1280, "height": 800})
                page.goto(base + path)
                try:
                    page.wait_for_selector("header.league-header #league-signin", timeout=10000)
                except Exception as e:
                    raise AssertionError(f"{path}: no header with Sign in") from e
                got = page.evaluate("""() => { const h = document.querySelector('#league-header');
  return { first: document.body.firstElementChild === h, feedback: !!h.querySelector('#league-feedback-open'),
           signin: h.querySelector('#league-signin').getAttribute('href'), nav: h.querySelectorAll('nav a').length,
           brand: h.querySelector('.lg-brand').getAttribute('href'), sessions: !!h.querySelector('nav a[href="/table/sessions/"]'),
           bg: getComputedStyle(document.body).backgroundColor }; }""")
                assert got["sessions"] and got["brand"] == "/", (path, got)  # the mark goes to the landing page, signed in or out
                assert page.locator('header.league-header nav a[href="/table/"]').count() == 0, (path, "signed out, /table/ is linked")
                assert got["first"] and got["feedback"] and got["signin"].startswith("/table/signin") and got["nav"] >= 1, (path, got)
                assert got["bg"] == "rgb(13, 17, 23)", (path, got["bg"])  # the shell's dark page, not the plain white one
                page.set_viewport_size({"width": 390, "height": 844})
                page.wait_for_timeout(100)
                fits = page.evaluate("""() => [...document.querySelectorAll('header.league-header nav a, #league-feedback-open, #league-signin')]
  .every(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.left >= 0 && r.right <= innerWidth; })""")
                assert fits, (path, "the header is off a phone's screen")
                if shots:
                    page.screenshot(path=os.path.join(shots, "public" + path.replace("/", "_") + "-390.png"))
            page.set_viewport_size({"width": 1280, "height": 800})
            if shots:
                page.goto(base + "/docs/privacy")
                page.wait_for_selector("header.league-header #league-signin", timeout=10000)
                page.screenshot(path=os.path.join(shots, "public-privacy-1280.png"))

        @step("CONNECT: the phone guide loads all five illustrations and copies the displayed address")
        def _():
            page.set_viewport_size({"width": 390, "height": 844})
            page.goto(base + "/docs/connect", wait_until="load")
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth"), "guide overflows"
            images = page.locator(".connect-steps img")
            assert images.count() == 5 and images.evaluate_all("imgs => imgs.every(i => i.naturalWidth === 700 && i.alt)")
            url = page.locator("#connector-address").inner_text()
            button = page.get_by_role("button", name="Copy URL")
            # Observe the real click handler at the clipboard boundary without relying on host clipboard state.
            page.evaluate("""Object.defineProperty(navigator, 'clipboard', {value: {
                writeText: async text => { window.copiedConnector = text; }
            }, configurable: true})""")
            button.click()
            assert page.evaluate("window.copiedConnector") == url
            assert page.locator("#copy-status").inner_text() == "Copied."
            # A block returns undefined; Playwright must not invoke the stub itself.
            page.evaluate("""() => {
                navigator.clipboard.writeText = async () => { throw new Error('denied'); };
            }""")
            button.click()
            assert page.locator("#copy-status").inner_text().startswith("Could not copy automatically.")
            assert page.evaluate("window.getSelection().toString()") == url

        for name, fn in steps:
            try:
                fn()
                print("OK", name, flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append(name)
                print("FAIL", name, "-", type(e).__name__, str(e).splitlines()[0] if str(e) else "", flush=True)
                break
        if errors:
            failed.append("errors")
            print("FAIL page errors:", errors[:3], flush=True)
        browser.close()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
