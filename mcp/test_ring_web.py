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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

from conftest import USER_A, _site
from oauth.store import MemoryStore


class FakeRing(BaseHTTPRequestHandler):
    """The ring table's API.md, just enough: a page, a file, and tables
    that count hands."""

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
        if self.path.startswith("/api/state?table="):
            t = self.path.split("=", 1)[1]
            if t in FakeRing.tables:
                return self._send(200, {"table": t, "hand": FakeRing.tables[t]})
            return self._send(404, {"error": "no table"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeRing.seen.append(("POST", self.path, body))
        if self.path == "/api/new":
            t = f"t{len(FakeRing.tables) + 1}"
            FakeRing.tables[t] = 0
            return self._send(200, {"table": t, "hand": 0})
        if self.path == "/api/next":
            if FakeRing.tables.get(body.get("table")) != body.get("hand"):
                return self._send(409, {"error": "not that hand"})
            FakeRing.tables[body["table"]] += 1
            return self._send(200, {"table": body["table"], "hand": FakeRing.tables[body["table"]]})
        self._send(404, {"error": "not found"})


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
                             ("POST", "/table/ring/api/new"), ("POST", "/table/ring/api/next")):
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
        assert ("GET", f"/api/state?table={t}") in FakeRing.seen  # only the table is passed on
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
                             ("POST", "/table/ring/api/new"), ("POST", "/table/ring/api/next")):
            r = await http.request(method, path, json={} if method == "POST" else None, headers=auth)
            assert r.status_code == 403, (path, r.status_code)
