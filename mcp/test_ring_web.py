"""The ring table at /table/ring/ (table_web.RingWeb): its page, files and
API proxied to the ring table server behind the table's sign-in. A small
fake stands in for the ring table server (poker/arena/cmd/ringtable).

    python -m pytest mcp/test_ring_web.py -q
"""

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
        if self.path in ("/api/info", "/api/other"):
            return self._send(200, {"seats": 6})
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
            t = f"t{len(FakeRing.tables) + 1}"
            opener = body.get("owner", "")  # who the sign-in named
            FakeRing.tables[t] = {"opener": opener, "owner": opener if body.get("play") else None, "hand": 0, "moves": 0}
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

    def _table(self, t, owner):
        tb = FakeRing.tables.get(t)
        return t if tb is not None and tb["owner"] in (None, owner) else None  # a watched table has no owner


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
        assert owner and ("GET", "/api/state?" + urlencode({"table": t, "owner": owner})) in FakeRing.seen  # the table, and who asks
        assert (await browser.get("/table/ring/api/state", params={"table": "nope"})).status_code == 404
        r = await browser.post("/table/ring/api/new", json={}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403


@pytest.mark.asyncio
async def test_a_program_token_is_not_a_key_to_the_ring_table(ring_site):
    async with ring_site.browser(USER_A) as browser:
        r = await browser.post("/table/api/token", json={"label": "mine"})
        assert r.status_code == 200, r.text
        token = r.json()["token"]
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        auth = {"Authorization": f"Bearer {token}"}
        for method, path in (("GET", "/table/ring/api/info"), ("GET", "/table/ring/api/state"),
                             ("POST", "/table/ring/api/new"), ("POST", "/table/ring/api/next"),
                             ("POST", "/table/ring/api/act")):
            r = await http.request(method, path, json={} if method == "POST" else None, headers=auth)
            assert r.status_code == 403, (path, r.status_code)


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
