"""The ring table at /table/ring/ (table_web.RingWeb): its page, files and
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

from conftest import USER_A, USER_B, _site
from oauth.store import MemoryStore


class FakeRing(BaseHTTPRequestHandler):
    """The ring table's API.md, just enough: a page, a file, and tables
    that count hands and moves; a table with a person answers only its
    owner."""

    tables: dict = {}
    mine: dict = {}  # owner -> their play table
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
            t = self._table(q.get("table", [""])[0], q.get("owner", [""])[0])
            if t is None:
                return self._send(404, {"error": "no table"})
            return self._send(200, {"table": t, "hand": FakeRing.tables[t]["hand"]})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeRing.seen.append(("POST", self.path, body))
        if self.path == "/api/new":
            t = self._open(body.get("owner", ""), body.get("play"))  # the opener: who the sign-in named
            return self._send(200, {"table": t, "hand": 0})
        t = self._table(body.get("table"), body.get("owner", ""))
        if t is None:
            return self._send(404, {"error": "no table"})
        tb = FakeRing.tables[t]
        if self.path == "/api/next":
            if tb["hand"] != body.get("hand"):
                return self._send(409, {"error": "not that hand"})
            tb["hand"] += 1
            return self._send(200, {"table": t, "hand": tb["hand"]})
        if self.path == "/api/act":
            tb["moves"] += 1
            return self._send(200, {"table": t, "hand": tb["hand"], "moves": tb["moves"]})
        self._send(404, {"error": "not found"})

    @staticmethod
    def _open(opener, play):
        """A new table; one with a person closes its opener's last, as the ring table does."""
        t = f"t{len(FakeRing.tables) + 1}"
        FakeRing.tables[t] = {"opener": opener, "owner": opener if play else None, "hand": 0, "moves": 0}
        if play:
            if opener in FakeRing.mine:
                FakeRing.tables[FakeRing.mine[opener]]["closed"] = True
            FakeRing.mine[opener] = t
        return t

    def _table(self, t, owner):
        if not t and owner:
            t = FakeRing.mine.get(owner)
        tb = FakeRing.tables.get(t)
        if tb is None or tb.get("closed"):
            return None
        return t if tb["owner"] in (None, owner) else None  # a watched table has no owner


@pytest.fixture
def ring_site(serve_asgi, free_port, monkeypatch):
    ring = ThreadingHTTPServer(("127.0.0.1", 0), FakeRing)
    threading.Thread(target=ring.serve_forever, daemon=True).start()
    monkeypatch.setenv("OBGL_RING_URL", f"http://127.0.0.1:{ring.server_address[1]}/")
    try:
        with _site(serve_asgi, free_port, MemoryStore()) as s:
            yield s
    finally:
        ring.shutdown()


@pytest.mark.asyncio
async def test_the_ring_table_needs_sign_in_but_its_files_do_not(ring_site):
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        for path in ("/table/ring", "/table/ring/"):
            r = await http.get(path)
            assert r.status_code == 303 and r.headers["location"].startswith("/table/signin?next="), path
        assert "ring" in r.headers["location"]
        for method, path in (("GET", "/table/ring/api/info"), ("GET", "/table/ring/api/state"),
                             ("POST", "/table/ring/api/new"), ("POST", "/table/ring/api/next"),
                             ("POST", "/table/ring/api/act")):
            r = await http.request(method, path, json={} if method == "POST" else None)
            assert r.status_code == 401 and r.json()["signIn"].startswith("/table/signin"), path
        r = await http.get("/table/ring/cards/AS.svg")
        assert r.status_code == 200 and r.content == b"<svg/>"
        for path in ("/table/ring/api/other", "/table/ring/%2E%2E/api/info", "/table/ring/nothing.js"):  # no API call without sign-in
            assert (await http.get(path)).status_code == 404, path


@pytest.mark.asyncio
async def test_the_ring_table_signed_in(ring_site):
    async with ring_site.browser(USER_A) as browser:
        page = await browser.get("/table/ring/")
        assert page.status_code == 200 and '<base href="/table/ring/">' in page.text
        assert (await browser.get("/table/ring/api/info")).json() == {"seats": 6}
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
        assert owner and ("GET", "/api/state?" + urlencode({"owner": owner, "table": t})) in FakeRing.seen  # the table, and who asks
        assert (await browser.get("/table/ring/api/state", params={"table": "nope"})).status_code == 404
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
    and naming any other, a table only watched or one closed since the
    owner opened a new one, finds no table (404) and moves nothing, so a
    move decided at an old table is never played at the new one. It
    cannot open a table only watched, and another account's token never
    reaches the owner's table."""
    token, bobs = await _token(ring_site, USER_A), await _token(ring_site, USER_B)
    async with ring_site.browser(USER_A) as alice:
        watched = (await alice.post("/table/ring/api/new", json={})).json()["table"]
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        auth, bob = {"Authorization": f"Bearer {token}"}, {"Authorization": f"Bearer {bobs}"}
        assert (await http.get("/table/ring/api/info", headers=auth)).status_code == 200
        assert (await http.post("/table/ring/api/new", json={}, headers=auth)).status_code == 403
        assert (await http.post("/table/ring/api/new", json={"seed": "3"}, headers=auth)).status_code == 403
        assert (await http.get("/table/ring/api/state", headers=auth)).status_code == 404  # no play table yet
        r = await http.post("/table/ring/api/new", json={"play": True}, headers=auth)
        assert r.status_code == 200
        mine = r.json()["table"]
        owner = FakeRing.tables[mine]["owner"]
        for params in ({}, {"table": mine}):
            r = await http.get("/table/ring/api/state", params=params, headers=auth)
            assert r.status_code == 200 and r.json()["table"] == mine, params
        for params in ({"table": watched}, {"table": "t999"}):
            assert (await http.get("/table/ring/api/state", params=params, headers=auth)).status_code == 404, params
        r = await http.post("/table/ring/api/act", json={"table": watched, "hand": 0, "step": 0, "kind": "call"}, headers=auth)
        assert r.status_code == 404 and FakeRing.tables[mine]["moves"] == 0
        r = await http.post("/table/ring/api/next", json={"table": watched, "hand": 0}, headers=auth)
        assert r.status_code == 404 and FakeRing.tables[watched]["hand"] == 0 and FakeRing.tables[mine]["hand"] == 0
        r = await http.post("/table/ring/api/act", json={"hand": 0, "step": 0, "kind": "call"}, headers=auth)
        assert r.status_code == 200 and r.json()["table"] == mine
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
    account, even one that names the first as owner, finds no table. A
    table only watched is open to anyone signed in who has its id."""
    async with ring_site.browser(USER_A) as alice:
        r = await alice.post("/table/ring/api/new", json={"play": True, "owner": "someone else"})
        assert r.status_code == 200
        t = r.json()["table"]
        owner = FakeRing.tables[t]["owner"]
        assert owner not in ("", "someone else")
        r = await alice.post("/table/ring/api/act", json={"table": t, "hand": 0, "step": 0, "kind": "check"})
        assert r.status_code == 200 and r.json()["moves"] == 1
        assert FakeRing.seen[-1] == ("POST", "/api/act", {"table": t, "hand": 0, "step": 0, "kind": "check", "owner": owner})
        watched = (await alice.post("/table/ring/api/new", json={})).json()["table"]
    async with ring_site.browser(USER_B) as bob:
        for method, path, body in (("GET", "/table/ring/api/state", None),
                                   ("POST", "/table/ring/api/next", {"table": t, "hand": 0, "owner": owner}),
                                   ("POST", "/table/ring/api/act", {"table": t, "hand": 0, "step": 1, "kind": "fold", "owner": owner})):
            r = await bob.request(method, path, json=body, params={"table": t, "owner": owner} if body is None else None)
            assert r.status_code == 404, (path, r.status_code)
        assert FakeRing.tables[t] == {"opener": owner, "owner": owner, "hand": 0, "moves": 1}
        for spelling in ("Owner", "OWNER", "owneR"):  # no other spelling of owner reaches the ring table
            r = await bob.post("/table/ring/api/next", json={"table": t, "hand": 0, "owner": "x", spelling: owner})
            assert r.status_code == 404 and FakeRing.seen[-1][2] == {"table": t, "hand": 0, "owner": f"github:{USER_B['id']}"}, spelling
        r = await bob.get("/table/ring/api/state", params={"table": watched})
        assert r.status_code == 200 and r.json()["table"] == watched  # a table only watched is anyone's to watch
