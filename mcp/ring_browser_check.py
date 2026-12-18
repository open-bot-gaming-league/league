"""A headless-browser check that the ring table page (poker/arena/cmd/ringtable/static)
goes to sleep: it stops asking for hands when its tab is hidden or nobody has touched it,
shows the pause screen, stays asleep when the tab comes back, and Resume starts it again.
At a table the person plays, it looks for moves made elsewhere (the user's agent) only awake,
and such a move keeps it awake.
It is served as the league serves it, with the league's header (league_header.py), and the check
sees the header there and, playing on a wide screen, the table and the moves on screen together.
Run by mcp/test_ring_browser.py; not shipped.

    <python with playwright> ring_browser_check.py

The page is served as it ships, from the repo, by a small fake of the ring table's API
(API.md) in this process: every hand is folded round to the big blind. The check counts the
page's api/ requests in the browser. The idle limits (30 minutes watched, 5 playing) are read from window.ring.idleMs
without #idle. Exit 0 when every step passes; otherwise it prints the
failed step and exits 1.

Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import collections
import json
import os
import re
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from league_header import SITE_FILES, SITE_PATH, with_league_header  # noqa: E402
from site_browser_check import header_keeps_focus, press_on_header  # noqa: E402


STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "poker", "arena", "cmd", "ringtable", "static")
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}
# Window sizes FITS plays at: the moves over the table (ring.css: from 1100x600), and under it.
DOCKS = [(1100, 600), (1100, 650), (1100, 1000), (1200, 600), (1280, 720), (1366, 768), (1440, 900), (1600, 900), (1920, 1080), (2560, 1440)]
UNDER = [(981, 700), (1000, 700), (1024, 768), (1000, 1300), (1280, 560), (1099, 800), (1400, 599)]
NAMES = ["Ann", "Bob", "Cat", "Dan", "Eve", "Fay"]
HEADER = {"account": {"name": "alice"}, "signOut": "/table/signout", "nav": {"sessions": False, "ring": True}}
SHOTS = os.environ.get("OBGL_BROWSER_SHOTS")
IDLE = 3  # seconds, through #idle=


def state(table, hand, you=None, decide=False):
    """The table after `hand` hands, each folded round to the big blind."""
    seats = [{"chair": c, "name": NAMES[c], "start": 20000, "stack": 20000, "put": 0, "won": 0,
              "folded": False, "allIn": False, "cards": [], "holds": "", "hands": hand, "net": 0,
              "rebuys": 0, "fault": "", "inRound": 0} for c in range(6)]
    s = {"table": table, "seed": "1", "hand": hand, "over": True, "done": False, "stopped": "", "round": 0,
         "toAct": -1, "step": 0, "button": 0, "blinds": [], "board": [], "showdown": False, "seats": seats,
         "events": [], "pots": []}
    if you is not None:  # a table the person plays at is theirs: they say who holds its chairs
        s["you"], s["owner"] = you, True
    if hand == 0:
        return s
    if you is not None and hand == 1 and decide:
        # the person's own decision, preflop: blinds in, nobody has moved
        s.update(over=False, toAct=you, step=0, button=4, events=[], pots=[],
                 blinds=[{"seat": 5, "amount": 50}, {"seat": you, "amount": 100}])
        s["seats"][5].update(put=50, stack=19950, inRound=50)
        s["seats"][you].update(put=100, stack=19900, inRound=100, cards=["As", "Kd"])
        s["legal"] = {"fold": True, "check": True, "wager": "raise", "minTo": 200, "maxTo": 20000}
        return s
    b = (hand - 1) % 6
    sb, bb = (b + 1) % 6, (b + 2) % 6
    s["button"] = b
    s["blinds"] = [{"seat": sb, "amount": 50}, {"seat": bb, "amount": 100}]
    for c in range(6):
        seats[c]["cards"] = ["As", "Kd"] if c == bb else ["7c", "2d"]
    seats[sb].update(put=50, stack=19950, folded=True)
    seats[bb].update(put=100, won=100, stack=20050)
    order = [(bb + k) % 6 for k in range(1, 6)]
    s["events"] = [{"seat": c, "round": 0, "kind": "fold", "to": 50 if c == sb else 0, "cost": 0, "allIn": False} for c in order]
    s["step"] = len(s["events"])
    s["pots"] = [{"amount": 100, "eligible": [bb]}]
    s["returned"] = {"seat": bb, "amount": 50}
    return s


class Fake(BaseHTTPRequestHandler):
    hands = {}
    you = {}
    acts = []
    touches = 0  # api/touch: the page saying someone is there
    mine = None  # the table the person last opened to play: api/info's mine
    moved = 0  # moves made elsewhere (the user's agent) at the person's decision: each one a new step

    def log_message(self, *args):
        pass

    def send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        if path == SITE_PATH + "/api/header":
            return self.send(200, HEADER)
        if path.startswith(SITE_PATH + "/") and path[len(SITE_PATH) + 1:] in SITE_FILES:
            name = path[len(SITE_PATH) + 1:]
            return self.send(200, SITE_FILES[name].read_bytes(), TYPES[os.path.splitext(name)[1]])
        if path == "/api/info":
            info = {"seats": 6, "smallBlind": 50, "bigBlind": 100, "buyIn": 20000, "hands": 100000, "pool": NAMES}
            return self.send(200, {**info, **({"mine": Fake.mine} if Fake.mine else {})})
        if path == "/api/state":  # the page names no table: the user's own (mine), as the site finds it
            t = urllib.parse.parse_qs(query).get("table", [Fake.mine])[0]
            if t not in self.hands:
                return self.send(404, {"error": "no table"})
            s = state(t, self.hands[t], self.you.get(t), decide=True)
            if s.get("legal"):
                s["step"] += Fake.moved
            return self.send(200, s)
        name = "index.html" if path == "/" else path.lstrip("/")
        full = os.path.normpath(os.path.join(STATIC, name))
        if not full.startswith(os.path.normpath(STATIC) + os.sep) or not os.path.isfile(full):
            return self.send(404, {"error": "no file"})
        body = open(full, "rb").read()
        if name == "index.html":
            body = with_league_header(body, "ring")  # as the league's proxy serves it (ring_web.RingWeb.page)
        self.send(200, body, TYPES.get(os.path.splitext(full)[1], "application/octet-stream"))

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/new":
            t = "t%d" % (len(self.hands) + 1)
            self.hands[t] = 0
            self.you[t] = 0 if body.get("play") else None
            Fake.mine = t  # the site names the owner: every table is the user's, played or watched
            return self.send(200, state(t, 0, self.you[t]))
        if self.path == "/api/next":
            t = body.get("table")
            if t not in self.hands:
                return self.send(404, {"error": "no table"})
            if body.get("hand") != self.hands[t]:
                return self.send(409, {"error": "not that hand"})
            self.hands[t] += 1
            return self.send(200, state(t, self.hands[t], self.you.get(t), decide=True))
        if self.path == "/api/touch":  # the site's idle rule (mcp/idle.py): someone is there
            Fake.touches += 1
            return self.send(200, {})
        if self.path == "/api/act":
            self.acts.append(body)
            return self.send(200, state(body.get("table"), self.hands.get(body.get("table"), 1), self.you.get(body.get("table"))))
        self.send(404, {"error": "no route"})


def unexpected_errors(errors, expected):
    """The browser errors logged, (text, the URL each is about), less
    Chrome's one 'status of 404' line for each 404 the page got for a table
    closed on purpose (expected: those 404s, counted by URL). Matched by URL,
    not by when it was logged: Chrome can deliver the line long after the
    step that caused it."""
    left, used = [], collections.Counter()
    for text, url in errors:
        if "status of 404" in text and used[url] < expected[url]:
            used[url] += 1
        else:
            left.append(text)
    return left


def main():
    from playwright.sync_api import sync_playwright  # here: unexpected_errors is tested without a browser

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/" % srv.server_address[1]
    failed = []
    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        requests, errors = [], []  # errors: (text, the URL it is about: the resource for a failed load)
        gone, expected = set(), collections.Counter()  # tables closed on purpose; per URL, its 404s for one of them
        page.on("request", lambda r: "/api/" in r.url and requests.append(r.url))
        page.on("pageerror", lambda e: errors.append((str(e), "")))
        page.on("console", lambda m: m.type == "error" and errors.append((m.text, m.location.get("url", ""))))

        def asked_for(req):  # the table a request names: ?table= or a JSON body's "table"
            t = urllib.parse.parse_qs(urllib.parse.urlsplit(req.url).query).get("table", [None])[0]
            if t is None and req.post_data:
                try:
                    t = json.loads(req.post_data).get("table")
                except ValueError:
                    pass
            return t

        def on_response(r):
            if r.status == 404 and asked_for(r.request) in gone:
                expected[r.url] += 1
        page.on("response", on_response)

        unexpected = lambda: unexpected_errors(errors, expected)
        asleep = lambda: page.locator("#asleep").is_visible()

        def wait(cond, seconds, what):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if cond():
                    return
                page.wait_for_timeout(100)  # not time.sleep: playwright delivers events only inside its own calls
            raise AssertionError(what)

        def hands_asked():
            return sum("/api/next" in u for u in requests)

        def quiet(seconds):
            n = len(requests)
            page.wait_for_timeout(seconds * 1000)
            assert len(requests) == n, f"{len(requests) - n} api requests while asleep"

        def nudge_for(seconds):
            """Input every half second: someone is there."""
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                page.mouse.move(300 + int(time.monotonic() * 10) % 200, 300)
                page.wait_for_timeout(500)

        def wait_nudged(cond, seconds, what):
            """wait(), with input every half second, so the page does not fall asleep meanwhile."""
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if cond():
                    return
                page.mouse.move(300 + int(time.monotonic() * 10) % 200, 300)
                page.wait_for_timeout(500)
            raise AssertionError(what)

        def new_table(play, frag=""):
            """A new table, as the user's agent opens one (the page offers none: the account's one table goes
            on), and the page opened at it."""
            t = page.evaluate("""async play => (await (await fetch('api/new', {method: 'POST',
                headers: {'Content-Type': 'application/json'}, body: JSON.stringify(play ? {play: true} : {})})).json()).table""", play)
            page.goto("about:blank")  # a new page load, even where only the fragment would differ
            page.goto(base + frag)
            wait(lambda: page.evaluate("() => window.ring && window.ring.table") == t, 5, "the page is not at the user's new table")
            return t

        def hide(hidden):
            page.evaluate(
                """hidden => {
                    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
                    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => hidden ? 'hidden' : 'visible' });
                    document.dispatchEvent(new Event('visibilitychange'));
                }""",
                hidden,
            )

        steps = []

        def step(name):
            def add(fn):
                steps.append((name, fn))
                return fn
            return add

        @step("AWAKE: with input, the page goes on asking for hands past the idle time")
        def _():
            page.goto(base + "#idle=%d" % IDLE)
            page.evaluate("() => localStorage.clear()")
            page.reload()
            page.locator("#speed").fill("4")
            n = hands_asked()
            nudge_for(IDLE + 6)  # a folded hand takes ~3 s to play out at the fastest speed
            assert not asleep(), "asleep with input"
            assert hands_asked() >= n + 2, f"only {hands_asked() - n} hands asked for with input"

        @step("IDLE: no input for the idle time puts up the pause screen, then no requests")
        def _():
            wait(asleep, IDLE + 3, "no pause screen within the idle time + 3 s")
            page.wait_for_timeout(1000)  # a hand already on its way still plays out
            quiet(4)
            assert page.locator("#resume").is_visible(), "no Resume button"

        @step("RESUME: Resume tells the server someone is there (api/touch), asks for the next hand at once, and hands go on")
        def _():
            n, touched = hands_asked(), Fake.touches
            page.locator("#resume").click()
            wait(lambda: hands_asked() > n, 1.5, "no hand asked for within 1.5 s of Resume")
            assert Fake.touches > touched, "Resume sent no api/touch"
            assert not asleep(), "pause screen still up after Resume"
            nudge_for(7)
            assert hands_asked() >= n + 2, "hands did not go on after Resume"

        @step("HIDDEN: a hidden tab sleeps at once and stays asleep when shown, until Resume")
        def _():
            hide(True)
            wait(asleep, 1, "no pause screen within 1 s of the tab going to the background")
            page.wait_for_timeout(1000)
            quiet(3)
            hide(False)
            nudge_for(2)
            assert asleep(), "woke without Resume when the tab came back"
            quiet(2)
            n = hands_asked()
            page.locator("#resume").click()
            wait(lambda: hands_asked() > n, 1.5, "no hand asked for within 1.5 s of Resume")

        @step("PAUSED: at a table only watched, a page paused by hand does not also fall asleep")
        def _():
            page.locator("#pause").click()
            page.wait_for_timeout((IDLE + 2) * 1000)
            assert not asleep(), "a page paused by hand fell asleep"
            page.locator("#pause").click()
            assert not asleep()

        @step("LIMITS: 30 minutes at a table only watched, 5 at a table the person plays")
        def _():
            page.goto(base)
            page.reload()
            wait(lambda: page.evaluate("() => !!window.ring"), 5, "no window.ring")
            assert page.evaluate("() => window.ring.idleMs()") == 1800000, page.evaluate("() => window.ring.idleMs()")
            new_table(True)
            wait(lambda: page.evaluate("() => window.ring.idleMs()") == 300000, 5, "a played table's limit is not 5 minutes")

        @step("FITS: playing, on the person's turn: from 1100x600 the table and the moves are on one screen, no scrolling, the moves wholly in view over the table's lower right; below it the moves are under the table; either way clear of every seat, and no button's label spilling out of it")
        def _():
            wait(lambda: page.locator("#actions button[data-key=F]").count() == 1, 5, "no Fold button at the person's decision")
            size = page.viewport_size
            try:
                missed = []
                for w, h in DOCKS + UNDER:
                    page.set_viewport_size({"width": w, "height": h})
                    page.wait_for_timeout(400)  # the table lays itself out again (a ResizeObserver)
                    got = page.evaluate("""() => {
  // The person's plate as wide as it gets (a rebuy, and an agent's long name beside theirs), whatever the
  // hands so far left it: the moves meeting it only once they have bought in again is still a miss.
  const you = document.querySelector('.seat.you'), n = you.querySelector('.n'), tag = you.querySelector('.tag');
  const kept = [n.textContent, tag.textContent];
  n.textContent = 'You & Claude the long-named agent'; tag.textContent = 'rebuys 12';
  const r = e => e.getBoundingClientRect(), d = r(document.getElementById('dock')), t = r(document.getElementById('table'));
  const inView = b => b.width > 0 && b.left >= 0 && b.top >= 0 && b.right <= innerWidth + 0.5 && b.bottom <= innerHeight + 0.5;
  const inside = (b, o) => b.left >= o.left - 0.5 && b.right <= o.right + 0.5 && b.top >= o.top - 0.5 && b.bottom <= o.bottom + 0.5;
  const meet = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const se = document.scrollingElement;
  // A move is any dock button but the keys' (?), which counts only while it shows: a bare page or a touch screen hides it.
  const shown = e => !e.closest('#keys-help') || e.checkVisibility();
  const got = {
    docked: getComputedStyle(document.getElementById('dock')).position === 'absolute',
    scrolls: se.scrollHeight > innerHeight + 1 || se.scrollWidth > innerWidth + 1,
    dock: inView(d), moves: [...document.querySelectorAll('#dock button, #dock input')].filter(shown).filter(e => !(inside(r(e), d) && inView(r(e)))).map(e => e.id || e.textContent.trim()),
    table: inView(t),
    lowerRight: d.left >= t.left + t.width / 2 && d.top >= t.top + t.height / 2 && d.right <= t.right + 0.5 && d.bottom <= t.bottom + 0.5,
    under: d.top >= t.bottom - 0.5,
    seats: [...document.querySelectorAll('.seat')].filter(s => meet(r(s), d)),
    spills: [...document.querySelectorAll('#actions button')].filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.textContent.trim()),
  };
  [n.textContent, tag.textContent] = kept;  // the page's own text back before naming the seats
  return {...got, seats: got.seats.map(s => s.querySelector('.n').textContent)}; }""")
                    if SHOTS and (w, h) in ((1280, 720), (1920, 1080), (1024, 768)):
                        page.screenshot(path=os.path.join(SHOTS, f"ring-play-{w}x{h}.png"))
                    if (w, h) in DOCKS:
                        want = {"docked": True, "scrolls": False, "dock": True, "moves": [], "table": True, "lowerRight": True, "under": False, "seats": [], "spills": []}
                        if got != want:
                            missed.append((w, h, {k: v for k, v in got.items() if v != want[k]}))
                    else:  # under the table: the page may scroll to them, but they cover nothing and none spills out
                        got = {k: got[k] for k in ("docked", "under", "seats", "spills")} | {"moves": page.evaluate("""() => {
  const d = document.getElementById('dock').getBoundingClientRect();
  const shown = e => !e.closest('#keys-help') || e.checkVisibility();  // the keys' (?): hidden on a bare page or a touch screen
  return [...document.querySelectorAll('#dock button, #dock input')].filter(shown).every(e => { const b = e.getBoundingClientRect();
    return b.width > 0 && b.left >= d.left - 0.5 && b.right <= d.right + 0.5 && b.right <= innerWidth + 0.5; }); }""")}
                        if got != {"docked": False, "under": True, "seats": [], "spills": [], "moves": True}:
                            missed.append((w, h, got))
                assert not missed, missed
            finally:
                page.set_viewport_size(size)
                page.wait_for_timeout(400)

        @step("KEYS-HELP: no notes under the table; at the person's decision a (?) beside the moves, in the dock, lists the keys; "
              "its bubble wholly on screen at 1280 and 390 wide; with no decision it is gone")
        def _():
            wait(lambda: page.locator("#actions button[data-key=F]").count() == 1, 5, "no Fold button at the person's decision")
            assert page.locator("#note, #side .note").count() == 0, "a note under the table"
            assert "Space pauses" not in page.locator("#side").inner_text()
            was = page.viewport_size
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 844})
                page.wait_for_timeout(300)
                q = page.locator("#keys-help .help-q")
                wait(q.is_visible, 5, "no keys help beside the moves at %d" % width)
                q.click()
                text = page.locator("#keys-help .help-text")
                wait(text.is_visible, 3, "the keys help did not open at %d" % width)
                said = " ".join(text.inner_text().split())
                assert all(k in said for k in ("F fold", "C check or call", "R or Enter", "1", "6 pick a size", "Space pauses")), said
                fit = page.evaluate("""() => { const q = document.querySelector('#keys-help .help-q').getBoundingClientRect(),
                  t = document.querySelector('#keys-help .help-text').getBoundingClientRect(),
                  d = document.getElementById('dock').getBoundingClientRect(),
                  hit = [...document.querySelectorAll('#actions button, #turn')].filter(e => { const r = e.getBoundingClientRect();
                    return e.id !== 'turn' && r.left < q.right && r.right > q.left && r.top < q.bottom && r.bottom > q.top; }).map(e => e.textContent);
                  return {inDock: q.left >= d.left && q.right <= d.right && q.top >= d.top && q.bottom <= d.bottom,
                          left: t.left, right: t.right, hit}; }""")
                assert fit["inDock"] and fit["left"] >= 0 and fit["right"] <= width and not fit["hit"], (width, fit)
                if os.environ.get("OBGL_BROWSER_SHOTS"):
                    page.screenshot(path=os.path.join(os.environ["OBGL_BROWSER_SHOTS"], "keys-help-%d.png" % width))
                page.keyboard.press("Escape")
                wait(text.is_hidden, 3, "Escape did not close the keys help")
            page.set_viewport_size(was)
            page.wait_for_timeout(300)

        @step("HEADER-KEYS: at the person's decision, Enter, R, F, C, K and Space on a focused header link send no move")
        def _():
            wait(lambda: page.locator("#actions button[data-key=F]").count() == 1, 5, "no Fold button at the person's decision")
            n = len(Fake.acts)
            assert press_on_header(page) == "Docs", "the header link did not keep the focus"
            page.wait_for_timeout(500)
            assert len(Fake.acts) == n, ("a key on the header sent a move", Fake.acts[n:])
            assert page.locator("#actions button[data-key=F]").count() == 1, "the decision went away"

        @step("KEYS: asleep at the person's own decision, F, a focused Fold and Tab do nothing; awake, F folds")
        def _():
            wait(lambda: page.locator("#actions button[data-key=F]").count() == 1, 5, "no Fold button at the person's decision")
            hide(True)
            wait(asleep, 1, "no pause screen within 1 s of the tab going to the background")
            hide(False)
            n = len(Fake.acts)
            page.keyboard.press("f")
            page.wait_for_timeout(500)
            assert len(Fake.acts) == n, "F sent a move while asleep"
            assert asleep(), "F woke the page"
            page.locator("#resume").click()
            wait(lambda: not asleep(), 1, "still asleep after Resume")
            fold = page.locator("#actions button[data-key=F]")
            fold.focus()  # focused before the page falls asleep; sleeping moves focus to Resume
            hide(True)
            wait(asleep, 1, "no pause screen")
            hide(False)
            for _ in range(12):  # Tab under the pause screen reaches nothing but its own button
                page.keyboard.press("Tab")
                assert page.evaluate("() => document.activeElement === document.body || !!document.activeElement.closest('#asleep')"), \
                    page.evaluate("() => document.activeElement.outerHTML.slice(0, 80)")
            assert asleep(), "Tab woke the page"
            fold.evaluate("el => el.click()")  # even a click on an inert button sends nothing
            page.wait_for_timeout(500)
            assert len(Fake.acts) == n, "Fold sent a move while asleep"
            page.locator("#resume").click()
            wait(lambda: not asleep(), 1, "still asleep after Resume")
            page.locator("body").focus()
            page.keyboard.press("f")
            wait(lambda: len(Fake.acts) == n + 1, 2, "F sent no move awake: the step cannot see the guard")
            assert Fake.acts[-1].get("kind") == "fold", Fake.acts[-1]
            wait(lambda: page.locator("#actions button").count() == 0, 5, "the moves stayed after folding")
            assert page.locator("#keys-help").is_hidden(), "the keys help outlasted the moves"

        @step("AGENT: at a table played, asleep asks nothing; awake, a move made elsewhere is shown and keeps it awake")
        def _():
            new_table(True, "#idle=%d" % IDLE)  # LIMITS left the page without #idle; hand 1 stops at the person's decision
            wait(lambda: page.locator("#actions button[data-key=F]").count() == 1, 5, "not at the person's decision")
            hide(True)
            wait(asleep, 1, "no pause screen within 1 s of the tab going to the background")
            hide(False)
            quiet(3)  # the page looks for moves made elsewhere every 2 s, but not asleep
            page.locator("#resume").click()
            wait(lambda: not asleep(), 1, "still asleep after Resume")
            n = len(requests)
            until = time.time() + IDLE + 3
            while time.time() < until:  # no input; the agent moves every second
                Fake.moved += 1
                page.wait_for_timeout(1000)
                assert not asleep(), "asleep while the agent was moving"
            assert sum("/api/state" in u for u in requests[n:]) >= 2, "the page did not look for moves made elsewhere"
            wait(asleep, IDLE + 3, "awake after the agent stopped and nobody touched the page")

        @step("PAUSED-PLAYED: at a table played, a page paused by hand still sleeps, asks nothing asleep, and wakes still paused")
        def _():
            page.locator("#resume").click()
            wait(lambda: not asleep(), 1, "still asleep after Resume")
            page.locator("#pause").click()
            hide(True)
            wait(asleep, 1, "a paused page at a table played did not sleep with its tab in the background")
            hide(False)
            quiet(3)  # awake and paused, it would look for moves made elsewhere every 2 s
            page.locator("#resume").click()
            wait(lambda: not asleep(), 1, "still asleep after Resume")
            assert page.locator("#pause").text_content() == "Play", "Resume took the pause off"
            page.locator("#pause").click()

        @step("PLAYER: at a table played, each seat's link says Change Player; its dialog is 'Seat N', changes next hand, the choices "
              "in the words ruled, an SDK bot picked from a list with Random first (no Any bot), and the SDK docs linked")
        def _():
            links = page.locator(".seat .ai button.link")
            wait_nudged(lambda: links.count() == 6, 6, "no Change Player link on each chair")
            assert set(links.all_inner_texts()) == {"Change Player"}, links.all_inner_texts()
            links.nth(3).click()
            wait(page.locator("#chair").is_visible, 3, "no dialog from Change Player")
            assert page.locator("#chair-title").inner_text() == "Seat 3", page.locator("#chair-title").inner_text()
            assert "Changes take effect next hand." in page.locator("#chair").inner_text()
            choices = page.evaluate("() => [...document.querySelectorAll('#chair-choices button')].map(b => [b.dataset.to, "
                                    "b.querySelector('b').textContent, b.querySelector('span').textContent])")
            assert choices == [["me", "Sit here yourself", "You the human play this seat"],
                               ["agent", "Give it to your agent", "You get a link to give to your agent - you don\u2019t see their cards"],
                               ["both", "You and your agent", "You get a link to give to your agent - you see the cards and share the hand"]], choices
            assert page.locator("label[for=chair-bot]").inner_text() == "An SDK bot"
            options = page.locator("#chair-bot option").all_inner_texts()
            assert options[0] == "Random" and len(options) > 2 and "Random" not in options[1:], options
            assert page.locator("#chair-sdk").inner_text() == "Check out how these bots are built in the SDK docs."
            assert page.locator("#chair-sdk a").get_attribute("href") == "/docs/sdk"
            dialog = page.locator("#chair").inner_text()
            assert not re.search(r"\bchairs?\b", dialog, re.I) and "Any bot" not in dialog and "house bot" not in dialog, dialog
            was = page.viewport_size
            for width in (1280, 390):  # the dialog whole on screen, its lines wrapped, nothing wider than the window
                page.set_viewport_size({"width": width, "height": 844})
                page.wait_for_timeout(200)
                fit = page.evaluate("""() => { const d = document.querySelector('#chair > div'), r = d.getBoundingClientRect();
                  return {left: r.left, right: r.right, page: document.documentElement.scrollWidth, wide: [...d.querySelectorAll('*')]
                    .filter(e => e.offsetParent && e.scrollWidth > e.clientWidth + 1 && getComputedStyle(e).overflowX !== 'visible').map(e => e.id || e.tagName)}; }""")
                assert fit["left"] >= 0 and fit["right"] <= width and fit["page"] <= width and not fit["wide"], (width, fit)
                if os.environ.get("OBGL_BROWSER_SHOTS"):
                    page.screenshot(path=os.path.join(os.environ["OBGL_BROWSER_SHOTS"], "seat-dialog-%d.png" % width))
            page.set_viewport_size(was)
            page.keyboard.press("Escape")
            wait(page.locator("#chair").is_hidden, 3, "the dialog stayed open after Escape")

        @step("HELP-CARD: Add AI help is a small button, not growing the card, beside the person's name on their own seat card, wholly in it "
              "and wholly visible at 1280, 1100, 640 and 390 wide, with a long name too (the name gives way, not the button); "
              "not in the toolbar; nowhere at a table only watched")
        def _():
            measure = """name => {
  const b = document.getElementById('ai-help'); if (!b || b.hidden) return null;
  const seat = b.closest('.seat'), seats = [...document.querySelectorAll('#seats .seat')], nm = b.previousElementSibling;
  const was = nm.textContent; if (name) nm.textContent = name;
  const r = b.getBoundingClientRect(), s = seat.getBoundingClientRect(), n = b.closest('.name').getBoundingClientRect();
  const got = {chair: seats.indexOf(seat), afterName: nm.classList.contains('n'),
          inToolbar: !!b.closest('#top'), font: parseFloat(getComputedStyle(b).fontSize),
          inside: r.left >= s.left && r.right <= s.right && r.top >= s.top && r.bottom <= s.bottom && r.right <= n.right + 0.5,
          whole: b.scrollWidth <= b.clientWidth + 0.5, nameWhole: nm.scrollWidth <= nm.clientWidth + 0.5,
          gap: r.left - nm.getBoundingClientRect().right,
          grows: (() => { b.hidden = true; const t = seat.getBoundingClientRect(); b.hidden = false;
                          return [s.width - t.width, s.height - t.height]; })()};
  nm.textContent = was;
  return got;
}"""
            missed = []
            for w in (1280, 1100, 640, 390):
                page.set_viewport_size({"width": w, "height": 800})
                for name in (None, "Avery Quinn Longname"):
                    got = page.evaluate(measure, name)
                    ok = (got and got["chair"] == 0 and got["afterName"] and not got["inToolbar"] and got["font"] <= 12
                          and got["inside"] and got["whole"] and 0 < got["gap"] <= 12 and max(got["grows"]) <= 0.5
                          and (name or got["nameWhole"]))
                    if not ok:
                        missed.append((w, name, got))
            page.set_viewport_size({"width": 1280, "height": 800})
            assert not missed, ("Add AI help cut off, outside the card or growing it", missed)
            if SHOTS:
                page.screenshot(path=os.path.join(SHOTS, "ring-help-card.png"))
            new_table(False)
            wait_nudged(lambda: page.evaluate("() => !document.getElementById('ai-help') || document.getElementById('ai-help').hidden"),
                        6, "Add AI help shown at a table only watched")
            new_table(True)
            wait_nudged(lambda: page.evaluate("() => { const b = document.getElementById('ai-help'); return !!b && !b.hidden; }"),
                        6, "no Add AI help back at a table played")

        @step("REPLACED: a page whose table is replaced elsewhere follows the user's new table and deals its first hand")
        def _():
            old = page.evaluate("() => window.ring.table")
            t = "t%d" % (len(Fake.hands) + 1)  # what the user's agent opening a new table does: the old one closes
            Fake.hands[t], Fake.you[t], Fake.mine = 0, 0, t
            del Fake.hands[old]
            gone.add(old)
            wait_nudged(lambda: Fake.hands[t] >= 1, 6, "the page did not deal the user's new table")
            assert page.evaluate("() => window.ring.table") == t
            # Chrome logs the old table's 404, which is how the page learns it has gone: unexpected() passes
            # over those lines by their URL; nothing else may be logged.
            assert not unexpected(), unexpected()

        @step("HEADER: the league's header heads the page: its nav (the Live Table marked), who is signed in, Sign out; a redraw keeps the focus; a long name shrinks, Sign out stays in view")
        def _():
            head = page.locator("header.league-header")
            wait(lambda: head.locator(".lg-who").count() == 1, 5, "no league header with who is signed in")
            assert head.locator("nav a.lg-here").inner_text() == "Live Table", head.locator("nav").inner_text()
            assert head.locator(".lg-who").inner_text() == "alice" and page.locator("#league-signout").is_visible()
            got = page.evaluate("""() => { const h = document.querySelector('header.league-header').getBoundingClientRect(), t = document.getElementById('top').getBoundingClientRect();
  return { first: document.body.firstElementChild.matches('header.league-header'), above: h.bottom <= t.top + 0.5, brand: getComputedStyle(document.querySelector('#top .brand')).display }; }""")
            assert got == {"first": True, "above": True, "brand": "none"}, got
            got = header_keeps_focus(page)
            assert got == ["nav-ring", "latest", "+7 bb"], ("a header redraw lost the focus", got)
            got = page.evaluate("""(name) => { const w = document.querySelector('header.league-header .lg-who'); w.textContent = name;
  const b = document.getElementById('league-signout').getBoundingClientRect();
  return { inside: b.width > 0 && b.left >= 0 && b.right <= innerWidth, clipped: w.scrollWidth > w.clientWidth }; }""", 'Alexandria Catherine Montgomery-Williams of the Very Long Display Name')
            assert got == {"inside": True, "clipped": True}, got
            # It never scrolls away: on a phone's short window the table runs past the bottom, and scrolled to the end the
            # header is still at the top of the window, on top of the table.
            page.set_viewport_size({"width": 390, "height": 664})
            page.wait_for_timeout(300)
            got = page.evaluate("""() => { window.scrollTo(0, document.documentElement.scrollHeight);
  const h = document.querySelector('header.league-header'), b = h.querySelector('.lg-brand').getBoundingClientRect();
  const at = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
  return { scrolled: scrollY > 0, top: Math.round(h.getBoundingClientRect().top), onTop: !!at && h.contains(at) }; }""")
            page.evaluate("() => window.scrollTo(0, 0)")
            page.set_viewport_size({"width": 1280, "height": 800})
            assert got == {"scrolled": True, "top": 0, "onTop": True}, ("the header scrolled away", got)

        @step("TORN: a table's answer the page cannot read is asked again, never taken for no table: the page goes on at the user's table")
        def _():
            torn, mine = [], Fake.mine

            def cut(route):  # the first state the page asks for answers 200 with nothing readable
                if torn:
                    return route.continue_()
                torn.append(route.request.url)
                route.fulfill(status=200, content_type="application/json", body="")
            page.route("**/api/state*", cut)
            try:
                page.reload()
                wait(lambda: torn, 5, "the page asked for no table's state")
                wait(lambda: page.evaluate("() => window.ring && window.ring.table") == mine, 5,
                     "after an unreadable answer the page is not at the user's table")
            finally:
                page.unroute("**/api/state*", cut)
            assert Fake.mine == mine, f"an unreadable answer opened a new table, {Fake.mine}, over the user's {mine}"
            assert not unexpected(), unexpected()

        for name, fn in steps:
            try:
                fn()
                print("OK", name, flush=True)
            except Exception as e:  # noqa: BLE001
                failed.append(name)
                print("FAIL", name, "-", type(e).__name__, str(e).splitlines()[0] if str(e) else "", flush=True)
                break
        left = unexpected()
        if left:
            failed.append("errors")
            print("FAIL browser errors:", left[:3], flush=True)
        browser.close()
    srv.shutdown()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
