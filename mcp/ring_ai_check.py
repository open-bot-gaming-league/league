"""A headless-browser check of the ring table page's Change Player dialog,
against the real ring table server (poker/arena/cmd/ringtable): the owner
gives chair 2 to their agent on the page and gets one link to give it; an
AI joins with that link's code over the API and plays its chair; the page
shows the AI by the name it gave, says the table is waiting for it, plays
out the AI's moves as they come, and a bot takes the chair back. Then the
owner gives their own chair to a bot they pick, sits down in another chair,
and shares it with an agent, whose name joins theirs once it acts. Add AI
help (the header's button) shares the owner's chair in one press, and goes
while an agent is in it. Standing up leaves the owner watching their
table, and Sit here yourself sits them down at that same table. Run by
mcp/test_ring_seats.py; not shipped.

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
            if self.path == "/api/touch":  # the site's (mcp/idle.py), not the ring table's: someone is there
                return self.reply((200, "application/json", b"{}"))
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

        def change(i, to):
            """Chair i's Change Player dialog, and the choice to ("bot": An SDK bot, Random)."""
            plate(i).locator(".ai button", has_text="Change Player").click()
            wait(lambda: page.locator("#chair").is_visible(), 10, f"no Change Player dialog for chair {i}")
            if to == "bot":
                page.locator("#chair-bot").select_option("")
                page.locator("#chair-bot-go").click()
            else:
                page.locator(f'#chair-choices button[data-to="{to}"]').click()

        def link_code(i):
            """The code in the link the page gives for chair i's agent; the dialog closed."""
            wait(lambda: page.locator("#invite").is_visible(), 10, f"no link for chair {i}'s agent")
            text = page.locator("#invite-text").input_value()
            m = re.fullmatch(r"Join my poker table: https?://[^ ]+/play/(seat_[0-9a-f]{32})", text)
            assert m, text
            page.locator("#invite-close").click()
            return m.group(1)

        @step("GIVE: Change Player on chair 2, Give it to your agent: one line with a link to give the agent")
        def _():
            page.goto(base)
            page.evaluate("() => localStorage.clear()")
            page.reload()
            page.locator("#speed").fill("4")
            wait(lambda: page.locator(".seat .ai button.link").count() == 6, 10, "no table of the owner's")
            change(0, "me")  # the owner's one table: they sit down at it, from the next hand
            def sat():
                owner_moves()
                return page.locator("body.playing").count() == 1 and plate(0).locator(".n").inner_text() == "You"
            wait(sat, 60, "the owner never sat down at chair 0: " + plate(0).locator(".n").inner_text())
            change(2, "agent")
            code["c"] = link_code(2)
            assert not page.locator("#chair").is_visible(), "the Change Player dialog stayed open"
            assert "Invited" in plate(2).locator(".ai").inner_text()

        @step("HELP: Add AI help shares the owner's chair: the same link twice; the AI joins it at once as the "
              "owner's chair, the button goes; Just you ends it, the code dies and the button is back")
        def _():
            help_ = page.locator("#ai-help")
            wait(help_.is_visible, 10, "no Add AI help for the owner")
            help_.click()
            c = link_code(0)
            assert "Invited" in plate(0).locator(".ai").inner_text(), plate(0).locator(".ai").inner_text()
            assert "nothing else" in page.locator("#invite-reach").inner_text()
            help_.click()  # invited, not yet joined: the same link again, no new code
            assert link_code(0) == c
            status, s = ai(ring, c, "join", {"name": "Gemini"})
            assert status == 200 and s["you"] == 0 and s["seats"][0]["ai"] == {"status": "seated"}, s
            wait(help_.is_hidden, 10, "Add AI help still shown with an agent in the owner's chair")
            change(0, "me")  # Just you
            wait(help_.is_visible, 10, "no Add AI help once the agent left")
            status, s = ai(ring, c, "state")
            assert status != 200, (status, s)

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
            change(5, "agent")
            link_code(5)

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
  // The owner's plate as wide as it gets (a rebuy, and an agent's long name beside theirs), whatever the
  // hands so far left it: the moves meeting it only once the owner has bought in again is still a miss.
  const you = document.querySelector('.seat.you'), n = you.querySelector('.n'), tag = you.querySelector('.tag');
  const kept = [n.textContent, tag.textContent];
  n.textContent = 'You & Claude the long-named agent'; tag.textContent = 'rebuys 12';
  const r = e => e.getBoundingClientRect(), d = r(document.getElementById('dock'));
  const inView = b => b.width > 0 && b.left >= 0 && b.top >= 0 && b.right <= innerWidth + 0.5 && b.bottom <= innerHeight + 0.5;
  const meet = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
  const top = Math.max(0, ...[...document.querySelectorAll('header')].map(h => r(h).bottom).filter(b => b < innerHeight / 2));
  const seats = [...document.querySelectorAll('.seat')];
  const got = {dock: inView(d), out: seats.filter(s => !inView(r(s)) || r(s).top < top - 0.5),
          spills: [...document.querySelectorAll('.seat .ai')].filter(e => e.scrollWidth > e.clientWidth + 0.5 || r(e).right > r(e.closest('.seat')).right).map(e => e.textContent),
          seats: seats.filter(s => meet(r(s), d)),
          ai: [2, 5].map(i => seats[i].querySelector('.ai').textContent)};
  [n.textContent, tag.textContent] = kept;  // the page's own text back before naming the seats
  const name = s => s.querySelector('.n').textContent;
  return {...got, out: got.out.map(name), seats: got.seats.map(name)};
}""")
                if SHOTS:
                    page.screenshot(path=os.path.join(SHOTS, f"ring-ai-{w}x{h}.png"))
                if not got["dock"] or got["seats"] or not got["ai"][0].startswith("AI") or "Invited" not in got["ai"][1] or got["out"] or got["spills"]:
                    missed.append((w, h, got))
            page.set_viewport_size({"width": 1280, "height": 800})
            bot5 = plate(5).locator(".n").inner_text()
            change(5, "bot")  # the agent never came: the bot there keeps the chair
            wait(lambda: "Invited" not in plate(5).locator(".ai").inner_text(), 10, "chair 5's invitation not cancelled")
            assert plate(5).locator(".n").inner_text() == bot5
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

        @step("TO A BOT: at the AI's turn, a Random SDK bot for chair 2 moves the table on and a bot sits down at the next hand")
        def _():
            def ais_turn():
                owner_moves()
                return ai_state().get("legal") is not None
            wait(ais_turn, 60, "chair 2 never came to act again")
            wait(lambda: turn().startswith("Waiting for Claude"), 10, "not waiting for Claude: " + turn())
            change(2, "bot")
            # The click's request is in flight when click() returns: wait
            # for the server to drop the AI's seat, don't read it once.
            last = []
            try:
                wait(lambda: last.append(ai(ring, code["c"], "state")[0]) or last[-1] == 404, 10, "")
            except AssertionError:
                raise AssertionError("the AI's seat still answers after it went to a bot: %s" % last[-1]) from None

            def bot_back():
                owner_moves()
                return plate(2).locator(".n").inner_text() not in ("Claude", "")
            wait(bot_back, 60, "no bot sat down in chair 2")
            assert plate(2).locator(".ai").inner_text() == "Change Player", plate(2).locator(".ai").inner_text()

        def my_turn():
            return page.locator("#actions button").count() > 0

        @step("STAND UP: at the owner's turn, Change Player on their chair warns of the check or fold and keeps the "
              "table's keys; Cancel changes nothing; an SDK bot picked by name checks or folds for them and plays "
              "their chair next hand")
        def _():
            wait(my_turn, 60, "the owner never came to act")
            plate(0).locator(".ai button", has_text="Change Player").click()
            wait(lambda: page.locator("#chair").is_visible(), 10, "no Change Player dialog")
            assert page.locator("#chair-leave").is_visible(), "no warning that leaving checks or folds"
            assert page.locator('#chair-choices button[data-to="me"]').count() == 0, "Sit here yourself, where the owner sits"
            page.keyboard.press("f")
            page.wait_for_timeout(500)
            assert my_turn(), "a key under the dialog played a move"
            page.keyboard.press("Escape")
            wait(lambda: not page.locator("#chair").is_visible(), 5, "Escape did not close the dialog")
            plate(0).locator(".ai button", has_text="Change Player").click()
            page.locator("#chair-close").click()
            assert my_turn() and plate(0).locator(".n").inner_text() == "You", "Cancel changed the chair"
            plate(0).locator(".ai button", has_text="Change Player").click()
            pick = page.locator("#chair-bot option").nth(1).inner_text()  # the first by name: Random comes before them
            page.locator("#chair-bot").select_option(pick)
            page.locator("#chair-bot-go").click()
            wait(lambda: not my_turn() and "You st" in plate(0).locator(".ai").inner_text(), 10,
                 "the bot did not move the table on: " + plate(0).locator(".ai").inner_text())
            wait(lambda: plate(0).locator(".n").inner_text() not in ("You", ""), 60, "no bot sat down in the owner's chair")
            assert plate(0).locator(".n").inner_text().split()[0] == pick, (pick, plate(0).locator(".n").inner_text())
            assert "You stood up" in plate(0).locator(".ai").inner_text()
            assert page.locator("#seats .seat.you").count() == 0, "the owner's old chair still looks like theirs"
            hand = page.locator("#hand-number").inner_text()
            wait(lambda: page.locator("#hand-number").inner_text() != hand, 30, "the table stopped dealing after the owner stood up")

        @step("SIT: Sit here yourself on chair 3: from the next hand the owner plays chair 3")
        def _():
            change(3, "me")
            wait(lambda: "from the next hand" in plate(3).locator(".ai").inner_text() or plate(3).locator(".n").inner_text() == "You",
                 10, "chair 3 does not say the owner sits there next: " + plate(3).locator(".ai").inner_text())
            wait(lambda: plate(3).locator(".n").inner_text() == "You" and my_turn(), 60, "the owner never came to act in chair 3")

        @step("BOTH: You and your agent on chair 3: a link; the agent joins at once and plays the owner's turn, "
              "and the chair reads You & its name")
        def _():
            change(3, "both")
            c = link_code(3)
            status, s = ai(ring, c, "join", {"name": "GPT"})
            assert status == 200 and s["you"] == 3 and s["seats"][3]["ai"] == {"status": "seated"}, s

            def agent_moves():
                status, s = ai(ring, c, "state")
                assert status == 200, s
                if s.get("legal") is None:
                    owner_moves()
                    return False
                kind = "check" if s["legal"].get("check") else "call"
                status, _ = ai(ring, c, "act", {"table": s["table"], "hand": s["hand"], "step": s["step"], "kind": kind})
                return status == 200
            wait(agent_moves, 60, "the shared chair never came to act")
            wait(lambda: plate(3).locator(".n").inner_text() == "You & GPT", 30,
                 "the shared chair reads " + plate(3).locator(".n").inner_text())
            assert "with your agent" in plate(3).locator(".ai").inner_text(), plate(3).locator(".ai").inner_text()

        @step("WATCH-SIT: standing up leaves the owner watching their same table: every chair has Change Player; "
              "Sit here yourself on chair 4 sits them down at that SAME table from the next hand")
        def _():
            table_of = lambda: page.evaluate("() => window.ring.table")  # the page names no table in its address
            played = table_of()
            held = [i for i in range(6) if plate(i).locator(".n").inner_text().startswith("You")]
            assert held, [plate(i).locator(".n").inner_text() for i in range(6)]
            change(held[0], "bot")  # the owner stands up: a bot takes their chair from the next hand
            def watching():
                owner_moves()
                return page.locator("body.playing").count() == 0
            try:
                wait(watching, 60, "standing up did not leave the owner watching")
            except AssertionError:
                raise AssertionError("standing up did not leave the owner watching: chair %d %r / %r; turn %r; you %r" % (
                    held[0], plate(held[0]).locator(".n").inner_text(), plate(held[0]).locator(".ai").inner_text(),
                    page.locator("#turn").inner_text(), page.evaluate("() => window.ring && window.ring.st && window.ring.st().you"))) from None
            watched = table_of()
            assert watched == played, (watched, played)
            wait(lambda: all(plate(i).locator(".ai button", has_text="Change Player").count() == 1 for i in range(6)), 10,
                 "a chair of the watched table has no Change Player")
            assert page.locator("body.playing").count() == 0 and page.locator("#note").count() == 0  # watching, said by no note
            plate(4).locator(".ai button", has_text="Change Player").click()
            wait(lambda: page.locator("#chair").is_visible(), 10, "no Change Player dialog for chair 4")
            sit = page.locator('#chair-choices button[data-to="me"]')
            assert sit.inner_text().startswith("Sit here yourself") and "a bot takes" not in sit.inner_text(), sit.inner_text()
            sit.click()
            wait(lambda: page.locator("body.playing").count() == 1, 20, "sitting down did not make the page a table played")
            assert table_of() == watched, (table_of(), watched)
            def sat():
                owner_moves()
                return plate(4).locator(".n").inner_text() == "You"
            wait(sat, 60, "chair 4 never became the owner's: " + plate(4).locator(".n").inner_text())
            assert table_of() == watched, (table_of(), watched)
            status, _, raw = forward(ring, "GET", "api/info?" + urllib.parse.urlencode({"owner": OWNER}))
            assert status == 200 and json.loads(raw).get("mine") == watched, raw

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
