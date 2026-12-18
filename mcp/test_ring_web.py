"""The ring table at /table/ring/ (ring_web.RingWeb): its page, files and
API proxied to the ring table server behind the table's sign-in. A small
fake stands in for the ring table server (poker/arena/cmd/ringtable).

    python -m pytest mcp/test_ring_web.py -q
"""

import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import oauth_testing as ot
import programs
from conftest import USER_A, USER_B, _site
from oauth.store import MemoryStore


def _payload(result):
    """A tool result's JSON: its structured content, else its one text."""
    assert not result.is_error, result.content
    if result.structured_content is not None:
        return result.structured_content
    assert len(result.content) == 1
    return json.loads(result.content[0].text)


class FakeRing(BaseHTTPRequestHandler):
    """The ring table's API.md, just enough: a page, a file, and tables
    that count hands and moves; a table with a person answers only its
    owner."""

    tables: dict = {}
    mine: dict = {}  # owner -> their play table
    codes: dict = {}  # seat code -> its table
    race = False  # the next act finds its decision already made
    replace = False  # the next act finds its table closed: its owner opened a new one first
    seen: list = []

    def log_message(self, *args):
        pass

    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        FakeRing.seen.append(("GET", self.path))
        if self.path == "/":
            return self._send(200, b"<!doctype html><html><head><title>ring</title></head></html>", "text/html")
        if self.path == "/cards/AS.svg":
            return self._send(200, b"<svg/>", "image/svg+xml")
        if self.path.partition("?")[0] in ("/api/info", "/api/other"):
            owner = parse_qs(urlsplit(self.path).query).get("owner", [""])[0]
            mine = FakeRing.mine.get(owner)
            return self._send(200, {"seats": 6, **({"mine": mine} if mine and self.path.startswith("/api/info") else {})})
        if self.path.startswith("/api/state?"):
            q = parse_qs(urlsplit(self.path).query)
            t = self._table(q.get("table", [""])[0], q.get("owner", [""])[0], q.get("seat", [""])[0])
            if t is None:
                return self._send(404, {"error": "no table"})
            return self._send(200, self._state(t))
        self._send(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeRing.seen.append(("POST", self.path, body))
        if self.path == "/api/new":
            opener = body.get("owner", "")  # who the sign-in named
            t = self._open(opener, body.get("play"))
            return self._send(200, self._state(t))
        if self.path == "/api/act" and FakeRing.replace:
            FakeRing.replace = False
            self._open(body.get("owner", ""), True)
        t = self._table(body.get("table"), body.get("owner", ""), body.get("seat", ""))
        if t is None:
            return self._send(404, {"error": "no table"})
        tb = FakeRing.tables[t]
        if self.path == "/api/chair" and body.get("to") in ("agent", "both"):  # a code, in the owner's state
            code = f"seat_{len(FakeRing.codes) + 1}"
            FakeRing.codes[code] = t
            s = self._state(t)
            s["seats"][body["chair"]]["ai"] = {"status": "invited", "code": code, "expires": 3600}
            return self._send(200, s)
        if self.path in ("/api/join", "/api/chair"):
            return self._send(200, self._state(t))
        if self.path == "/api/next":
            if tb["hand"] != body.get("hand"):
                return self._send(409, {"error": "not that hand"})
            tb["hand"] += 1
            tb["step"], tb["over"] = 0, tb["owner"] is None  # a play table waits for its person's move
            return self._send(200, self._state(t))
        if self.path == "/api/act":
            if FakeRing.race:  # someone else's move on this decision lands first
                FakeRing.race = False
                tb["moves"] += 1
                tb["step"], tb["over"] = tb["step"] + 1, True
            if (body.get("hand"), body.get("step")) != (tb["hand"], tb["step"]):
                return self._send(409, {"error": "not that decision"})
            tb["moves"] += 1
            tb["step"], tb["over"] = tb["step"] + 1, True  # one move ends the hand
            return self._send(200, self._state(t))
        self._send(404, {"error": "not found"})

    @staticmethod
    def _state(t):
        """A state in the shape of API.md: every hand is the person calling
        the big blind, and it is over."""
        tb = FakeRing.tables[t]
        play, h = tb["owner"] is not None, tb["hand"]
        watching = tb.get("watching", False)  # the owner's own table, which they only watch: no chair is theirs
        waits = play and not tb["over"] and not watching
        names = ["You" if play else "Dove", "Badger", "Orca", "Jaguar", "Cheetah", "Anglerfish"]
        s = {"table": t, "hand": h, "over": tb["over"], "done": tb.get("done", False), "round": 0, "toAct": 0 if waits else -1,
             "step": tb["step"], "button": 5, "board": [], "showdown": False, "pots": [], "moves": tb["moves"],
             "blinds": [{"seat": 1, "amount": 50}, {"seat": 2, "amount": 100}] if h else [],
             "events": [{"seat": 0, "round": 0, "kind": "call", "to": 100, "cost": 100, "allIn": False}][:tb["step"]],
             "seats": [{"chair": c, "name": n, "start": 20000, "stack": 20000, "put": 0, "won": 0, "inRound": 0,
                        "folded": False, "allIn": False, "cards": ["As", "Kd"] if c == 0 or not play else [],
                        "hands": h, "net": 0, "rebuys": 0} for c, n in enumerate(names)]}
        if play and not watching:
            s["you"] = 0
        if waits:
            s["legal"] = {"fold": True, "check": False, "call": 100, "wager": "raise", "minTo": 200, "maxTo": 20000}
        return s

    @staticmethod
    def _open(opener, play):
        """A new table, its opener's (the site always names one): it closes their last, as the ring table does."""
        t = f"t{len(FakeRing.tables) + 1}"
        FakeRing.tables[t] = {"opener": opener, "owner": opener, "hand": 0, "moves": 0, "step": 0, "over": True,
                              "watching": not play}  # opened without play: the owner watches, in no chair
        if opener in FakeRing.mine:
            FakeRing.tables[FakeRing.mine[opener]]["closed"] = True
        FakeRing.mine[opener] = t
        return t

    def _table(self, t, owner, seat=""):
        if seat:
            at = FakeRing.codes.get(seat)
            return at if at and t in (None, "", at) else None
        if not t and owner:
            t = FakeRing.mine.get(owner)
        tb = FakeRing.tables.get(t)
        if tb is None or tb.get("closed"):
            return None
        return t if tb["owner"] == owner else None


@pytest.fixture
def ring_site(serve_asgi, free_port, monkeypatch):
    FakeRing.tables, FakeRing.mine, FakeRing.seen, FakeRing.race, FakeRing.replace = {}, {}, [], False, False
    FakeRing.codes = {}
    ring = ThreadingHTTPServer(("127.0.0.1", 0), FakeRing)
    threading.Thread(target=ring.serve_forever, daemon=True).start()
    monkeypatch.setenv("OBGL_RING_URL", f"http://127.0.0.1:{ring.server_address[1]}/")
    try:
        with _site(serve_asgi, free_port, MemoryStore()) as s:
            yield s
    finally:
        ring.shutdown()


@pytest.mark.asyncio
async def test_signed_out_the_ring_table_is_a_visitors(ring_site):
    """Signed out, the page is served (a visitor's, test_ring_visitors.py),
    and a browser with no table of its own has none to ask about until it
    opens one; the API says how to sign in."""
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        for path in ("/table/ring", "/table/ring/"):
            r = await http.get(path)
            assert r.status_code == 200 and '<base href="/table/ring/">' in r.text, path
        info = (await http.get("/table/ring/api/info")).json()
        assert info["visitor"] is True and info["signIn"].startswith("/table/signin") and "mine" not in info
        for method, path in (("GET", "/table/ring/api/state"), ("POST", "/table/ring/api/next"),
                             ("POST", "/table/ring/api/act"), ("POST", "/table/ring/api/chair")):
            r = await http.request(method, path, json={} if method == "POST" else None)
            assert r.status_code == 404, (path, r.status_code)
        r = await http.get("/table/ring/cards/AS.svg")
        assert r.status_code == 200 and r.content == b"<svg/>"
        for path in ("/table/ring/api/other", "/table/ring/%2E%2E/api/info", "/table/ring/nothing.js"):  # no API call without sign-in
            assert (await http.get(path)).status_code == 404, path


@pytest.mark.asyncio
async def test_the_ring_table_signed_in(ring_site):
    async with ring_site.browser(USER_A) as browser:
        page = await browser.get("/table/ring/")
        assert page.status_code == 200 and '<base href="/table/ring/">' in page.text
        assert '<script src="/table/site/league.js" data-here="ring" defer></script>' in page.text  # the league's header
        assert (await browser.get("/table/ring/api/info")).json() == {"seats": 6}
        header = (await browser.get("/table/site/api/header")).json()
        assert header == {"account": {"name": "alice"}, "signOut": "/table/signout", "nav": {"sessions": False, "boards": False, "ring": True}}
        assert FakeRing.seen[-1] == ("GET", "/api/info?" + urlencode({"owner": f"github:{USER_A['id']}"}))  # whose play table to name
        r = await browser.post("/table/ring/api/new", json={})
        assert r.status_code == 200
        t = r.json()["table"]
        r = await browser.post("/table/ring/api/next", json={"table": t, "hand": 0})
        assert r.status_code == 200 and r.json()["hand"] == 1
        r = await browser.post("/table/ring/api/next", json={"table": t, "hand": 0})
        assert r.status_code == 409  # the ring table's refusal, passed on
        r = await browser.get("/table/ring/api/state", params={"table": t, "other": "x"})
        assert r.status_code == 200 and r.json()["hand"] == 1
        owner = FakeRing.tables[t]["opener"]
        assert owner and FakeRing.seen[-1] == ("GET", "/api/state?" + urlencode({"owner": owner}))  # who asks: their own table
        r = await browser.get("/table/ring/api/state", params={"table": "nope"})  # a page names no table to read
        assert r.status_code == 200 and r.json()["table"] == t
        r = await browser.post("/table/ring/api/new", json={}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403


async def _token(site, user):
    async with site.browser(user) as browser:
        r = await browser.post("/table/api/token", json={"label": "mine"})
        assert r.status_code == 200, r.text
        return r.json()["token"]


@pytest.mark.asyncio
async def test_a_program_token_plays_its_owners_table_and_no_other(ring_site):
    """A program token may open its owner's table to play at and play it.
    Its state, next and act are about that table: naming none means it,
    and naming any other, one closed since the owner opened a new one or
    one that never was, finds no table (404) and moves nothing, so a move
    decided at an old table is never played at the new one. It cannot open
    a table without play, and another account's token never reaches the
    owner's table."""
    token, bobs = await _token(ring_site, USER_A), await _token(ring_site, USER_B)
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        auth, bob = {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {bobs}"}
        assert (await http.get("/table/ring/api/info", headers=auth)).status_code == 200
        assert (await http.post("/table/ring/api/new", json={}, headers=auth)).status_code == 403
        assert (await http.post("/table/ring/api/new", json={"seed": "3"}, headers=auth)).status_code == 403
        assert (await http.get("/table/ring/api/state", headers=auth)).status_code == 404  # no table yet
        r = await http.post("/table/ring/api/new", json={"play": True}, headers=auth)
        assert r.status_code == 200
        old = r.json()["table"]
        async with ring_site.browser(USER_A) as alice:  # the owner opens a new table on the page: the old one closes
            mine = (await alice.post("/table/ring/api/new", json={})).json()["table"]
        assert mine != old
        for params in ({}, {"table": mine}):
            r = await http.get("/table/ring/api/state", params=params, headers=auth)
            assert r.status_code == 200 and r.json()["table"] == mine, params
        for params in ({"table": old}, {"table": "t999"}):
            assert (await http.get("/table/ring/api/state", params=params, headers=auth)).status_code == 404, params
        r = await http.post("/table/ring/api/act", json={"table": old, "hand": 0, "step": 0, "kind": "call"}, headers=auth)
        assert r.status_code == 404 and FakeRing.tables[mine]["moves"] == 0
        r = await http.post("/table/ring/api/next", json={"table": old, "hand": 0}, headers=auth)
        assert r.status_code == 404 and FakeRing.tables[old]["hand"] == 0 and FakeRing.tables[mine]["hand"] == 0
        r = await http.post("/table/ring/api/act", json={"hand": 0, "step": 0, "kind": "call"}, headers=auth)
        assert r.status_code == 200 and r.json()["table"] == mine
        owner = FakeRing.tables[mine]["owner"]
        assert FakeRing.seen[-1] == ("POST", "/api/act", {"hand": 0, "step": 0, "kind": "call", "owner": owner})
        r = await http.post("/table/ring/api/next", json={"table": mine, "hand": 0}, headers=auth)
        assert r.status_code == 200 and r.json()["hand"] == 1
        assert FakeRing.seen[-1] == ("POST", "/api/next", {"hand": 0, "owner": owner, "table": mine})  # pinned
        for method, path in (("GET", "/table/ring/api/state"), ("POST", "/table/ring/api/act"), ("POST", "/table/ring/api/next")):
            r = await http.request(method, path, json={"table": mine, "hand": 1, "step": 0, "kind": "fold"} if method == "POST" else None,
                                   params={"table": mine} if method == "GET" else None, headers=bob)
            assert r.status_code == 404, (path, r.status_code)  # bob has no table to play at, and alice's is not his
        # The owner opens a new table (on the page, say) and deals it to the same decision as the old one's.
        async with ring_site.browser(USER_A) as alice:
            new = (await alice.post("/table/ring/api/new", json={"play": True})).json()["table"]
            assert (await alice.post("/table/ring/api/next", json={"table": new, "hand": 0})).json()["hand"] == 1
        r = await http.post("/table/ring/api/act", json={"table": mine, "hand": 1, "step": 0, "kind": "fold"}, headers=auth)
        assert r.status_code == 404 and FakeRing.tables[new]["moves"] == 0  # decided at the old table: not played
        r = await http.get("/table/ring/api/state", params={"table": new}, headers=auth)
        assert r.status_code == 200 and r.json()["table"] == new
    assert FakeRing.tables[mine]["moves"] == 1


@pytest.mark.asyncio
async def test_a_program_token_is_rate_limited_at_the_ring_table(ring_site):
    """The token's rate limit holds at the ring table too, before the ring
    table is asked: each next or act there plays bots' decisions."""
    token = await _token(ring_site, USER_A)
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=30) as http:
        auth = {"Authorization": f"Bearer {token}"}
        assert (await http.post("/table/ring/api/new", json={"play": True}, headers=auth)).status_code == 200
        asked = len(FakeRing.seen)
        answers = await asyncio.gather(*(http.get("/table/ring/api/state", headers=auth) for _ in range(100)))
        codes = [r.status_code for r in answers]
        assert 429 in codes and set(codes) <= {200, 429}, codes
        assert len(FakeRing.seen) - asked == codes.count(200)  # a refused request never reached the ring table
        over = next(r for r in answers if r.status_code == 429)
        assert int(over.headers["retry-after"]) >= 1


@pytest.mark.asyncio
async def test_a_ring_table_is_its_openers_alone(ring_site):
    """The sign-in names the owner on every call, over any the page sends:
    the account that opened a table with a person may play it; another
    account, even one that names the first as owner, finds no table."""
    async with ring_site.browser(USER_A) as alice:
        r = await alice.post("/table/ring/api/new", json={"play": True, "owner": "someone else"})
        assert r.status_code == 200
        t = r.json()["table"]
        owner = FakeRing.tables[t]["owner"]
        assert owner not in ("", "someone else")
        r = await alice.post("/table/ring/api/act", json={"table": t, "hand": 0, "step": 0, "kind": "check"})
        assert r.status_code == 200 and r.json()["moves"] == 1
        assert FakeRing.seen[-1] == ("POST", "/api/act", {"table": t, "hand": 0, "step": 0, "kind": "check", "owner": owner})
    async with ring_site.browser(USER_B) as bob:
        for method, path, body in (("GET", "/table/ring/api/state", None),
                                   ("POST", "/table/ring/api/next", {"table": t, "hand": 0, "owner": owner}),
                                   ("POST", "/table/ring/api/act", {"table": t, "hand": 0, "step": 1, "kind": "fold", "owner": owner})):
            r = await bob.request(method, path, json=body, params={"table": t, "owner": owner} if body is None else None)
            assert r.status_code == 404, (path, r.status_code)
        assert FakeRing.tables[t]["hand"] == 0 and FakeRing.tables[t]["moves"] == 1
        for spelling in ("Owner", "OWNER", "owneR"):  # no other spelling of owner reaches the ring table
            r = await bob.post("/table/ring/api/next", json={"table": t, "hand": 0, "owner": "x", spelling: owner})
            assert r.status_code == 404 and FakeRing.seen[-1][2] == {"table": t, "hand": 0, "owner": f"github:{USER_B['id']}"}, spelling


@pytest.mark.asyncio
async def test_a_page_names_no_version(ring_site):
    """A coach's version runs code its caller vouches for: a page names
    one of its owner's versions ({name, version}) and the web builds the
    rest, so a version with anything else is refused (400) before the ring
    table is asked, and no other spelling of version reaches it."""
    v = {"name": "Mine v1", "module": "0" * 64, "peak": 1, "files": {"module": "https://x.example/m", "native": "https://x.example/n"}}
    async with ring_site.browser(USER_A) as alice:
        t = (await alice.post("/table/ring/api/new", json={"play": True})).json()["table"]
        for spelling in ("version", "Version", "VERSION", "vErsion"):
            before = len(FakeRing.seen)
            r = await alice.post("/table/ring/api/chair", json={"table": t, "chair": 1, "to": "version", spelling: v})
            assert r.status_code == 400 and len(FakeRing.seen) == before, (spelling, r.text, FakeRing.seen[before:])
            await alice.post("/table/ring/api/chair", json={"table": t, "chair": 1, "to": "bot", spelling: v})
            sent = FakeRing.seen[-1]
            assert sent[1] == "/api/chair" and not any(k.casefold() == "version" for k in sent[2]), (spelling, sent)


@pytest.mark.asyncio
async def test_the_agent_plays_its_users_six_seat_table(ring_site):
    """ring_table opens the user's table if they have none, else returns
    the one they play; ring_act fills in the decision; a move the user made
    first comes back as the new state with a note, not as an error."""
    token = await ring_site.agent_token(USER_A)
    async with ot.mcp_client(f"{ring_site.base}/mcp", token) as mcp:
        tools = {t.name for t in (await mcp.list_tools()).tools}
        assert {"ring_table", "ring_act", "ring_next"} <= tools
        assert "error" in _payload(await mcp.call_tool("ring_act", {"action": "call"}))  # no table yet
        s = _payload(await mcp.call_tool("ring_table", {}))
        assert s["note"] == "opened a new table" and s["table_url"] == f"{ring_site.base}/table/ring/"
        assert s["hand"] == 0 and s["over"] and s["your_seat"] == 0 and not s["your_turn"]
        mine = s["table"]
        assert _payload(await mcp.call_tool("ring_table", {}))["table"] == mine  # ... and kept
        assert _payload(await mcp.call_tool("ring_act", {"action": "call"}))["note"].startswith("it is not your turn")
        s = _payload(await mcp.call_tool("ring_next", {}))
        assert s["your_turn"] and s["legal"]["call"] == 100 and s["your_cards"] == ["As", "Kd"] and (s["hand"], s["step"]) == (1, 0)
        assert "cards" not in s["seats"][1] and s["actions"][:2] == ["Badger posts the small blind, 50", "Orca posts the big blind, 100"]
        assert "error" in _payload(await mcp.call_tool("ring_next", {}))  # the hand is not over
        s = _payload(await mcp.call_tool("ring_act", {"action": "call"}))
        assert s["over"] and s["actions"][-1] == "You calls 100" and s["score"][0]["name"] == "You"
        assert FakeRing.seen[-1] == ("POST", "/api/act", {"hand": 1, "step": 0, "kind": "call", "owner": FakeRing.tables[mine]["owner"],
                                                         "table": mine})  # the table looked at, pinned
        s = _payload(await mcp.call_tool("ring_next", {}))
        FakeRing.race = True  # the user's move lands between the agent's look and its move
        s = _payload(await mcp.call_tool("ring_act", {"action": "fold"}))
        assert s["note"].startswith("nothing was played") and s["table"] == mine and s["over"]
        assert FakeRing.tables[mine]["moves"] == 2  # the user's move, not the agent's
        s = _payload(await mcp.call_tool("ring_next", {}))  # hand 3: the agent decides on step 0
        before = FakeRing.tables[mine]["moves"]
        FakeRing.race = True  # ... and the user plays it on the page first
        decision = {"table": s["table"], "hand": s["hand"], "step": s["step"]}
        s2 = _payload(await mcp.call_tool("ring_act", {"action": "call", **decision}))
        assert s2["note"].startswith(f"nothing was played: table {mine}, hand {s['hand']}, step 0") and FakeRing.tables[mine]["moves"] == before + 1
        s3 = _payload(await mcp.call_tool("ring_act", {"action": "call", **decision}))  # the stale view again
        assert s3["note"].startswith("nothing was played") and FakeRing.tables[mine]["moves"] == before + 1
        FakeRing.tables[mine]["done"] = True  # the table reaches its cap
        s = _payload(await mcp.call_tool("ring_table", {}))
        assert s["note"].startswith("the last table ended") and s["table"] != mine and not s["done"]


@pytest.mark.asyncio
async def test_the_agents_move_is_for_the_table_it_saw(ring_site):
    """A decision is its table, hand and step together. A move decided at a
    table the user has since replaced is not played at the new one, even
    at the same hand and step, whether the new table came before the
    agent's call or between its look and its move; a decision named only
    in part is refused."""
    token = await ring_site.agent_token(USER_A)
    async with ot.mcp_client(f"{ring_site.base}/mcp", token) as mcp:
        old = _payload(await mcp.call_tool("ring_table", {}))["table"]
        s = _payload(await mcp.call_tool("ring_next", {}))
        decision = {"table": old, "hand": s["hand"], "step": s["step"]}
        for part in ({"hand": 1, "step": 0}, {"table": old}, {"table": old, "step": 0}, {"table": "", "hand": 1, "step": 0}):
            r = _payload(await mcp.call_tool("ring_act", {"action": "fold", **part}))
            assert "together" in r["error"] and FakeRing.tables[old]["moves"] == 0, part
        async with ring_site.browser(USER_A) as alice:  # the user opens a new table and deals it to the same decision
            new = (await alice.post("/table/ring/api/new", json={"play": True})).json()["table"]
            assert (await alice.post("/table/ring/api/next", json={"table": new, "hand": 0})).json()["hand"] == 1
        r = _payload(await mcp.call_tool("ring_act", {"action": "fold", **decision}))
        assert r["note"].startswith(f"nothing was played: table {old}, hand 1, step 0") and r["table"] == new
        assert FakeRing.tables[new]["moves"] == 0
        decision = {"table": new, "hand": 1, "step": 0}
        FakeRing.replace = True  # the user opens yet another table between the agent's look and its move
        r = _payload(await mcp.call_tool("ring_act", {"action": "fold", **decision}))
        newer = FakeRing.mine[FakeRing.tables[new]["owner"]]
        assert r["note"].startswith(f"nothing was played: table {new}") and r["table"] == newer != new
        assert FakeRing.tables[new]["moves"] == 0 and FakeRing.tables[newer]["moves"] == 0
        s = _payload(await mcp.call_tool("ring_next", {}))  # deals the table there is now, named
        assert s["table"] == newer and s["hand"] == 1
        assert FakeRing.seen[-1][2]["table"] == newer


@pytest.mark.asyncio
async def test_the_ring_page_comes_back_whole_after_sign_in(ring_site):
    link = "/table/ring/?keep=1"
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=30) as http:
        r = await http.get(link)
        assert r.status_code == 200  # signed out: a visitor's page
        assert await ot.table_sign_in(http, ring_site.base, "github", next_path=link) == link
        page = await http.get(link)
        assert page.status_code == 200 and '<base href="/table/ring/">' in page.text


@pytest.mark.asyncio
async def test_a_page_reads_only_its_own_table(ring_site):
    """A page names no table to read: the site asks the ring table for the
    signed-in account's own, whatever ?table= the browser sends, so
    another account's table id gets nothing of that table (bob has none
    of his own: 404). Signed out, the same: a visitor's own."""
    async with ring_site.browser(USER_A) as alice:
        made = (await alice.post("/table/ring/api/new", json={"seed": "3", "SEED": "4"})).json()
        assert FakeRing.seen[-1][2] == {"owner": f"github:{USER_A['id']}"}  # no seed: a table of no one's, to watch by id
        link = f"/table/ring/api/state?table={made['table']}"
        assert (await alice.get(link)).json()["table"] == made["table"]
    async with ring_site.browser(USER_B) as bob:
        FakeRing.seen.clear()
        r = await bob.get(link)
        assert r.status_code == 404, r.text
        assert [(m, urlsplit(u).path, parse_qs(urlsplit(u).query)) for m, u in FakeRing.seen] == [
            ("GET", "/api/state", {"owner": [f"github:{USER_B['id']}"]})]
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=30) as visitor:
        FakeRing.seen.clear()
        assert (await visitor.get(link)).status_code == 404  # no visitor yet: no table
        assert not any(parse_qs(urlsplit(u).query).get("table") for _, u in FakeRing.seen)


async def _seat_code(site, user, chair=2):
    """user's play table, and a seat code for chair there, made on the page."""
    async with site.browser(user) as browser:
        t = (await browser.post("/table/ring/api/new", json={"play": True})).json()["table"]
        r = await browser.post("/table/ring/api/chair", json={"table": t, "chair": chair, "to": "agent", "owner": "someone else"})
        assert r.status_code == 200, r.text
        owner = FakeRing.tables[t]["owner"]
        assert FakeRing.seen[-1] == ("POST", "/api/chair", {"table": t, "chair": chair, "to": "agent", "owner": owner})
        return t, r.json()["seats"][chair]["ai"]["code"]


@pytest.mark.asyncio
async def test_a_seat_code_plays_its_chair_without_sign_in(ring_site):
    """The owner gives a chair to an AI on the page and gets a seat code.
    A request whose bearer token is that code needs no sign-in: it reaches
    the ring table as `seat`, never with an owner (any owner or seat the
    caller sends is dropped), and only for state, next, act and join; it
    cannot open a table, read info, or say who holds a chair. Only the page
    says who holds a chair: a program token cannot, and join without a
    seat code is refused."""
    t, code = await _seat_code(ring_site, USER_A)
    owner = FakeRing.tables[t]["owner"]
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        auth = {"Authorization": f"Bearer {code}"}
        r = await http.post("/table/ring/api/join", json={"name": "Claude", "owner": owner, "Seat": "x", "seat": "y"}, headers=auth)
        assert r.status_code == 200, r.text
        assert FakeRing.seen[-1] == ("POST", "/api/join", {"name": "Claude", "seat": code})
        nxt = r.json()["next"]  # the join's answer says what comes after playing
        assert nxt["agents"].endswith("/docs/AGENTS.md") and nxt["sdk"].endswith("/docs/SDK.md") and "program token" in nxt["text"]
        r = await http.get("/table/ring/api/state", params={"table": t, "owner": owner}, headers=auth)
        assert "next" not in r.json()  # only the join's
        assert r.status_code == 200 and FakeRing.seen[-1] == ("GET", "/api/state?" + urlencode({"seat": code, "table": t}))
        r = await http.post("/table/ring/api/next", json={"table": t, "hand": 0, "OWNER": owner}, headers=auth)
        assert r.status_code == 200 and FakeRing.seen[-1] == ("POST", "/api/next", {"hand": 0, "seat": code, "table": t})
        r = await http.post("/table/ring/api/act", json={"table": t, "hand": 1, "step": 0, "kind": "call"}, headers=auth)
        assert r.status_code == 200 and FakeRing.seen[-1] == ("POST", "/api/act", {"hand": 1, "step": 0, "kind": "call", "seat": code, "table": t})
        asked = len(FakeRing.seen)
        for method, name in (("GET", "info"), ("POST", "new"), ("POST", "chair")):
            r = await http.request(method, f"/table/ring/api/{name}", json={"play": True, "table": t, "chair": 3, "to": "bot"} if method == "POST" else None,
                                   headers=auth)
            assert r.status_code == 403, (name, r.status_code)
        assert len(FakeRing.seen) == asked  # refused before the ring table was asked
        r = await http.get("/table/ring/api/state", headers={"Authorization": "Bearer seat_unknown"})
        assert r.status_code == 404  # the ring table knows no such code
        assert (await http.get("/table/ring/api/state")).status_code == 404  # no code, no sign-in: no visitor's table either
    token = await _token(ring_site, USER_A)
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        auth = {"Authorization": f"Bearer {token}"}
        r = await http.post("/table/ring/api/chair", json={"table": t, "chair": 3, "to": "bot"}, headers=auth)
        assert r.status_code == 403
        for name in ("seat", "unseat", "stand"):  # the routes api/chair replaced are gone
            assert (await http.post(f"/table/ring/api/{name}", json={"table": t, "chair": 3}, headers=auth)).status_code in (404, 405), name
    async with ring_site.browser(USER_A) as alice:
        assert (await alice.post("/table/ring/api/join", json={"name": "me"})).status_code == 400
        r = await alice.post("/table/ring/api/chair", json={"table": t, "chair": 2, "to": "bot:Dove"})
        assert r.status_code == 200 and FakeRing.seen[-1] == ("POST", "/api/chair", {"table": t, "chair": 2, "to": "bot:Dove", "owner": owner})


@pytest.mark.asyncio
async def test_a_seat_code_is_rate_limited(ring_site):
    """A seat code has a program token's rate, before the ring table is asked."""
    _, code = await _seat_code(ring_site, USER_A)
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=30) as http:
        auth = {"Authorization": f"Bearer {code}"}
        asked = len(FakeRing.seen)
        answers = await asyncio.gather(*(http.get("/table/ring/api/state", headers=auth) for _ in range(100)))
        codes = [r.status_code for r in answers]
        assert 429 in codes and set(codes) <= {200, 429}, codes
        assert len(FakeRing.seen) - asked == codes.count(200)


@pytest.mark.asyncio
async def test_a_seat_code_has_its_rate_over_mcp_too(ring_site):
    """The ring tools with seat= count each request to the ring table
    against the code's rate, as the HTTP path does: an agent signed in as
    any account can't play someone's chair faster than the code may."""
    _, code = await _seat_code(ring_site, USER_A)
    token = await ring_site.agent_token(USER_B)
    async with ot.mcp_client(f"{ring_site.base}/mcp", token) as mcp:
        asked = len(FakeRing.seen)
        outs = [_payload(r) for r in await asyncio.gather(*(mcp.call_tool("ring_table", {"seat": code}) for _ in range(100)))]
        slowed = [o for o in outs if "slow down" in o.get("error", "")]
        assert slowed and all("table" in o for o in outs if o not in slowed), outs[-1]
        assert len(FakeRing.seen) - asked == len(outs) - len(slowed)  # refused before the ring table was asked


@pytest.mark.asyncio
async def test_an_agent_plays_a_chair_someone_gave_it(ring_site):
    """Another account's agent joins a chair at alice's table with her seat
    code and plays it: every call goes as the seat, not as its own user."""
    t, code = await _seat_code(ring_site, USER_A)
    token = await ring_site.agent_token(USER_B)
    async with ot.mcp_client(f"{ring_site.base}/mcp", token) as mcp:
        assert "ring_join" in {x.name for x in (await mcp.list_tools()).tools}
        s = _payload(await mcp.call_tool("ring_join", {"seat": code, "name": "ChatGPT"}))
        assert s["note"].startswith("joined") and s["table"] == t
        assert s["next"]["agents"].endswith("/docs/AGENTS.md") and "program token" in s["next"]["text"], s
        assert FakeRing.seen[-1] == ("POST", "/api/join", {"name": "ChatGPT", "seat": code})
        s = _payload(await mcp.call_tool("ring_table", {"seat": code}))
        assert s["table"] == t and "note" not in s  # no table opened for it
        s = _payload(await mcp.call_tool("ring_next", {"seat": code}))
        assert s["hand"] == 1 and FakeRing.seen[-1] == ("POST", "/api/next", {"hand": 0, "seat": code, "table": t})
        s = _payload(await mcp.call_tool("ring_act", {"action": "call", "seat": code}))
        assert FakeRing.seen[-1] == ("POST", "/api/act", {"hand": 1, "step": 0, "kind": "call", "seat": code, "table": t})
        assert not any(x[0] == "POST" and x[2].get("owner") == f"github:{USER_B['id']}" for x in FakeRing.seen if len(x) > 2)
        for tool, args in (("ring_table", {}), ("ring_next", {}), ("ring_act", {"action": "call"})):
            out = _payload(await mcp.call_tool(tool, {**args, "seat": "seat_gone"}))
            assert "no longer reaches a table" in out["error"], tool
        out = _payload(await mcp.call_tool("ring_join", {"seat": "seat_gone", "name": "x"}))
        assert "no longer reaches a table" in out["error"]


@pytest.mark.asyncio
async def test_the_agent_at_a_table_its_user_only_watches(ring_site):
    """A table the user opened to watch is theirs, and the agent is given
    it, not a new one: with no chair to play, a note says how to get one,
    and a move is not played."""
    token = await ring_site.agent_token(USER_A)
    async with ot.mcp_client(f"{ring_site.base}/mcp", token) as mcp:
        mine = _payload(await mcp.call_tool("ring_table", {}))["table"]
        FakeRing.tables[mine]["watching"] = True  # the user stood up: they watch their table, in no chair
        opened = sum(1 for x in FakeRing.seen if x[:2] == ("POST", "/api/new"))
        s = _payload(await mcp.call_tool("ring_table", {}))
        assert s["table"] == mine and "your_seat" not in s and s["note"].startswith("your user is only watching")
        assert sum(1 for x in FakeRing.seen if x[:2] == ("POST", "/api/new")) == opened  # kept, not replaced
        s = _payload(await mcp.call_tool("ring_act", {"action": "call"}))
        assert s["note"].startswith("nothing was played: your user is only watching") and FakeRing.tables[mine]["moves"] == 0
