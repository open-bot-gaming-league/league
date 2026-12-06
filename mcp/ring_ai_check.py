"""A headless-browser check of AIs at the ring table page, against the real
ring table server (poker/arena/cmd/ringtable): the owner gives chair 2 to an
AI on the page and gets the code to paste; an AI joins with that code over
the API and plays its chair; the page shows the AI by the name it gave, says
the table is waiting for it, plays out the AI's moves as they come, and Take
back gives the chair to a bot again. Run by mcp/test_ring_browser.py; not
shipped.

    <python with playwright> ring_ai_check.py RING_URL

RING_URL is a running ring table server. With $OBGL_BROWSER_SHOTS set to a
directory, the FITS step saves its screenshots there. A small proxy in this process
stands in for the league's sign-in: it names the owner on every request
the page makes, as the league does. Exit 0 when every step passes;
otherwise it prints the failed step and exits 1.

Chrome: $OBGL_BROWSER_CHROME, else Playwright's own.
"""

import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OWNER = "github:7"
SHOTS = os.environ.get("OBGL_BROWSER_SHOTS")  # a directory for screenshots, if set


def forward(ring, method, path, body=None, headers=None):
    """A request to the ring table: (status, content type, bytes)."""
    req = urllib.request.Request(ring + path.lstrip("/"), data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


def proxy(ring):
    class Owner(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, got):
            status, ctype, data = got
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except BrokenPipeError:  # the page let go of the request (a reload): nothing to answer
                pass

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path in ("/api/state", "/api/info"):
                query = urllib.parse.urlencode({**dict(urllib.parse.parse_qsl(query)), "owner": OWNER})
            self.reply(forward(ring, "GET", path + ("?" + query if query else "")))

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            body["owner"] = OWNER
            self.reply(forward(ring, "POST", self.path, json.dumps(body).encode(), {"Content-Type": "application/json"}))

    return Owner


def ai(ring, code, name, body=None):
    """A call by the AI holding code: (status, state)."""
    method = "GET" if name == "state" else "POST"
    data = json.dumps({**(body or {}), "seat": code}).encode() if method == "POST" else None
    path = "api/state?" + urllib.parse.urlencode({"seat": code}) if method == "GET" else "api/" + name
    status, _, raw = forward(ring, method, path, data, {"Content-Type": "application/json"})
    return status, json.loads(raw)


def main():
    from playwright.sync_api import sync_playwright

    ring = sys.argv[1].rstrip("/") + "/"
    srv = ThreadingHTTPServer(("127.0.0.1", 0), proxy(ring))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/" % srv.server_address[1]
    failed = []
    with sync_playwright() as p:
        chrome = os.environ.get("OBGL_BROWSER_CHROME")
        browser = p.chromium.launch(**({"executable_path": chrome} if chrome else {}))
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: m.type == "error" and errors.append(m.text))
        plate = lambda i: page.locator("#seats .seat").nth(i)
        turn = lambda: page.locator("#turn").inner_text()
        code = {}

        def wait(cond, seconds, what):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if cond():
                    return
                page.mouse.move(300 + int(time.monotonic() * 10) % 200, 300)  # someone is there: no sleep
                page.wait_for_timeout(200)
            raise AssertionError(what)

        def owner_moves():
            """The owner's move if it is their turn: check, else call."""
            b = page.locator("#actions button.check, #actions button.call").first
            if b.count() and b.is_visible():
                b.click()
                return True
            return False

        def ai_state():
            status, s = ai(ring, code["c"], "state")
            assert status == 200, s
            return s

        steps = []

        def step(name):
            def add(fn):
                steps.append((name, fn))
                return fn
            return add

        @step("GIVE: Give to an AI on chair 2 shows the code to paste, with how to join")
        def _():
            page.goto(base)
            page.evaluate("() => localStorage.clear()")
            page.reload()
            page.locator("#speed").fill("4")
            page.locator("#play").click()
            wait(lambda: page.locator("body.playing").count() == 1, 10, "no table to play at")
            plate(2).locator(".ai button", has_text="Give to an AI").click()
            wait(lambda: page.locator("#invite").is_visible(), 10, "no invite dialog")
            text = page.locator("#invite-text").input_value()
            m = re.search(r"seat_[0-9a-f]{32}", text)
            assert m and "ring_join(seat=" in text and "chair 2" in text and "Authorization: Bearer" in text, text
            code["c"] = m.group(0)
            assert f"/play/{m.group(0)} and follow the links" in text, text  # for an agent with only web pages (play_web.py)
            page.locator("#invite-close").click()
            assert "Invited" in plate(2).locator(".ai").inner_text()

        @step("JOIN: the AI joins over the API; it sits down at a later hand under its name")
        def _():
            status, s = ai(ring, code["c"], "join", {"name": "Claude"})
            assert status == 200 and s["seats"][2]["ai"] == {"status": "joining"}, s

            def seated():
                owner_moves()
                return plate(2).locator(".n").inner_text() == "Claude"
            wait(seated, 60, "chair 2 never showed Claude")
            assert plate(2).locator(".ai").inner_text().startswith("AI"), plate(2).locator(".ai").inner_text()

        @step("FITS: on the owner's turn, with Claude seated in chair 2 and chair 5 waiting for an AI, the moves at "
              "1100x600 and 1280x720 are in view and clear of every seat, and every seat is in view, below the header, its AI line inside it")
        def _():
            plate(5).locator(".ai button", has_text="Give to an AI").click()
            wait(lambda: page.locator("#invite").is_visible(), 10, "no invite dialog for chair 5")
            page.locator("#invite-close").click()

            def owners_turn():
                s = ai_state()
                if s.get("legal") is not None:  # Claude's turn: Claude checks or calls
                    kind = "check" if s["legal"].get("check") else "call"
                    ai(ring, code["c"], "act", {"table": s["table"], "hand": s["hand"], "step": s["step"], "kind": kind})
                    return False
                return page.locator("#actions button").count() > 0
            wait(owners_turn, 60, "the owner's turn never came")
            missed = []
            for w, h in ((1100, 600), (1280, 720)):
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(500)
                got = page.evaluate("""() => {
  const r = e => e.getBoundingClientRect(), d = r(document.getElementById('dock'));
  const inView = b => b.width > 0 && b.left >= 0 && b.top >= 0 && b.right <= innerWidth + 0.5 && b.bottom <= innerHeight + 0.5;
  const meet = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const top = Math.max(0, ...[...document.querySelectorAll('header')].map(h => r(h).bottom).filter(b => b < innerHeight / 2));
  return {dock: inView(d), out: [...document.querySelectorAll('.seat')].filter(s => !inView(r(s)) || r(s).top < top - 0.5).map(s => s.querySelector('.n').textContent),
          spills: [...document.querySelectorAll('.seat .ai')].filter(e => e.scrollWidth > e.clientWidth + 0.5 || r(e).right > r(e.closest('.seat')).right).map(e => e.textContent),
          seats: [...document.querySelectorAll('.seat')].filter(s => meet(r(s), d)).map(s => s.querySelector('.n').textContent),
          ai: [2, 5].map(i => document.querySelectorAll('.seat')[i].querySelector('.ai').textContent)};
}""")
                if SHOTS:
                    page.screenshot(path=os.path.join(SHOTS, f"ring-ai-{w}x{h}.png"))
                if not got["dock"] or got["seats"] or not got["ai"][0].startswith("AI") or "Invited" not in got["ai"][1] or got["out"] or got["spills"]:
                    missed.append((w, h, got))
            page.set_viewport_size({"width": 1280, "height": 800})
            plate(5).locator(".ai button", has_text="Cancel").click()
            wait(lambda: "Give to an AI" in plate(5).locator(".ai").inner_text(), 10, "chair 5's invitation not cancelled")
            assert not missed, missed

        @step("WAIT: at the AI's turn the page says it waits for Claude, and plays the AI's move when it comes")
        def _():
            def ais_turn():
                owner_moves()
                return ai_state().get("legal") is not None
            wait(ais_turn, 60, "chair 2 never came to act")
            wait(lambda: turn().startswith("Waiting for Claude"), 10, "the page does not say it waits for Claude: " + turn())
            s = ai_state()
            kind = "check" if s["legal"].get("check") else "call"
            status, after = ai(ring, code["c"], "act", {"table": s["table"], "hand": s["hand"], "step": s["step"], "kind": kind})
            assert status == 200, after
            said = "Check" if kind == "check" else "Call"
            wait(lambda: said in plate(2).locator(".said").inner_text() or not turn().startswith("Waiting for Claude"), 10,
                 "the page did not play out the AI's move")

        @step("TAKE BACK: at the AI's turn, Take back moves the table on and a bot sits down at the next hand")
        def _():
            def ais_turn():
                owner_moves()
                return ai_state().get("legal") is not None
            wait(ais_turn, 60, "chair 2 never came to act again")
            wait(lambda: turn().startswith("Waiting for Claude"), 10, "not waiting for Claude: " + turn())
            plate(2).locator(".ai button", has_text="Take back").click()
            # The click's request is in flight when click() returns: wait
            # for the server to drop the AI's seat, don't read it once.
            last = []
            try:
                wait(lambda: last.append(ai(ring, code["c"], "state")[0]) or last[-1] == 404, 10, "")
            except AssertionError:
                raise AssertionError("the AI's seat still answers after Take back: %s" % last[-1]) from None

            def bot_back():
                owner_moves()
                return plate(2).locator(".n").inner_text() not in ("Claude", "")
            wait(bot_back, 60, "no bot sat down in chair 2")
            assert "Give to an AI" in plate(2).locator(".ai").inner_text()

        @step("STAND UP: at the owner's turn, Stand up (confirmed) checks or folds for them, and a bot plays their chair next hand")
        def _():
            def my_turn():
                return page.locator("#actions button").count() > 0
            wait(my_turn, 60, "the owner never came to act")
            asked = []
            page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
            plate(0).locator(".ai button", has_text="Stand up").click()
            wait(lambda: asked, 5, "Stand up asked no confirmation")
            assert my_turn() and "Stand up" in plate(0).locator(".ai").inner_text(), "a dismissed Stand up stood up"
            page.once("dialog", lambda d: d.accept())
            plate(0).locator(".ai button", has_text="Stand up").click()
            wait(lambda: not my_turn() and "You st" in plate(0).locator(".ai").inner_text(), 10,
                 "Stand up did not move the table on: " + plate(0).locator(".ai").inner_text())
            wait(lambda: plate(0).locator(".n").inner_text() not in ("You", ""), 60, "no bot sat down in the owner's chair")
            assert "You stood up" in plate(0).locator(".ai").inner_text()
            assert page.locator("#seats .seat.you").count() == 0, "the owner's old chair still looks like theirs"
            hand = page.locator("#hand-number").inner_text()
            wait(lambda: page.locator("#hand-number").inner_text() != hand, 30, "the table stopped dealing after the owner stood up")

        for name, fn in steps:
            try:
                fn()
                print("ok  ", name)
            except Exception as e:  # noqa: BLE001
                failed.append(name)
                print("FAIL", name, "\n     ", e)
                break
        if errors:
            failed.append("errors")
            print("FAIL browser errors:", errors)
        browser.close()
    srv.shutdown()
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
