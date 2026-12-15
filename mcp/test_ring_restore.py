"""The web keeps each account's six-seat table, end to end: two real ring
table servers (poker/arena/cmd/ringtable with -snapshots, as the ring table
service runs) behind a stand-in for Cloud Run's session affinity (a cookie
names the instance; one that is gone, or no cookie, goes to one alive and
sets the cookie), behind this server's /table/ring/.

- No answer to a page, a program token, an agent over MCP, a seat code or
  a /play page carries the snapshot or the seed.
- A table stays on its instance while that instance is there (no restore);
  when it is gone, the next call restores the kept table on the other, the
  person's decision included, and a seat code finds it too.
- A copy left behind on an instance (the table restored elsewhere and
  moved on there) is dropped when a change is made to it, and the change
  made on the kept table: nothing the other instance did is undone, and a
  move for a decision that has passed is refused (409).
Skips without `go` on PATH.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import oauth_testing as ot
from conftest import USER_A, _site, served_url
from oauth.store import MemoryStore

ARENA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "poker", "arena")
SECRETS = ("snapshot", "seed")


class Affinity(BaseHTTPRequestHandler):
    """Cloud Run's session affinity as far as its client sees it: the
    cookie `inst` names the instance a request goes to."""

    backends: dict = {}  # name -> URL, of the instances alive
    force = None  # an instance every request goes to, whatever its cookie (affinity lost)
    seen: list = []  # (instance, method, path)
    turn = 0  # a request with no cookie, or one naming an instance gone: to each instance alive in turn

    def log_message(self, *args):
        pass

    def _route(self):
        cookie = dict(p.strip().split("=", 1) for p in (self.headers.get("Cookie") or "").split(";") if "=" in p)
        want = Affinity.force or cookie.get("inst")
        if want not in Affinity.backends:
            Affinity.turn += 1
            want = sorted(Affinity.backends)[Affinity.turn % len(Affinity.backends)]
        return want, cookie.get("inst") != want

    def _forward(self, method):
        name, set_cookie = self._route()
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method == "POST" else None
        Affinity.seen.append((name, method, self.path.partition("?")[0]))
        req = urllib.request.Request(Affinity.backends[name] + self.path.lstrip("/"), data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data is not None else {})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                status, body, ctype = r.status, r.read(), r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            status, body, ctype = e.code, e.read(), e.headers.get("Content-Type", "")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if set_cookie:
            self.send_header("Set-Cookie", f"inst={name}; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._forward("GET")

    def do_POST(self):
        self._forward("POST")


@pytest.fixture
def two_rings(tmp_path, monkeypatch):
    """Two ring table servers with -snapshots behind Affinity; its URL in
    OBGL_RING_URL. Yields {name: process}."""
    binary = str(tmp_path / "ringtable")
    built = subprocess.run(["go", "build", "-o", binary, "./cmd/ringtable"], cwd=ARENA, capture_output=True, text=True,
                           timeout=600)
    assert built.returncode == 0, built.stderr
    bot = "Badger=" + os.path.join(ARENA, "guests", "tgen") + "@" + os.path.join(ARENA, "guests", "tgen", "animals", "badger")
    procs, logs = {}, []
    Affinity.backends, Affinity.force, Affinity.seen, Affinity.turn = {}, None, [], 0
    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Affinity)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    try:
        for name in ("a", "b"):
            log = open(tmp_path / f"ring-{name}.log", "w+")
            logs.append(log)
            procs[name] = subprocess.Popen([binary, "-addr", "127.0.0.1:0", "-snapshots", "-tables", "4", "-bot", bot],
                                           stdout=log, stderr=subprocess.STDOUT)
            url = served_url(tmp_path / f"ring-{name}.log", procs[name], 300)
            deadline = time.monotonic() + 30
            while True:
                try:
                    urllib.request.urlopen(url + "health", timeout=1)
                    break
                except OSError:
                    assert procs[name].poll() is None and time.monotonic() < deadline
                    time.sleep(0.2)
            Affinity.backends[name] = url
        monkeypatch.setenv("OBGL_RING_URL", f"http://127.0.0.1:{proxy.server_address[1]}/")
        yield procs
    finally:
        proxy.shutdown()
        for p in procs.values():
            p.terminate()
            p.wait(10)
        for log in logs:
            log.close()


def gone(procs, name):
    """Instance `name` is gone (scaled in): its tables with it."""
    procs[name].terminate()
    procs[name].wait(10)
    del Affinity.backends[name]


def restores():
    return [s[0] for s in Affinity.seen if s[2] == "/api/restore"]


def clean(text):
    for word in SECRETS:
        assert f'"{word}"' not in text, text[:400]
    return text


def move(st):
    """A move the person may make, keeping the hand going: check or call."""
    legal = st["legal"]
    kind = "check" if legal.get("check") else "call" if legal.get("call") else "fold"
    return {"table": st["table"], "hand": st["hand"], "step": st["step"], "kind": kind}


async def post(http, name, body, **kw):
    r = await http.post(f"/table/ring/api/{name}", json=body, **kw)
    clean(r.text)
    return r


async def get(http, name, params, **kw):
    r = await http.get(f"/table/ring/api/{name}", params=params, **kw)
    clean(r.text)
    return r


async def a_decision(owner, st):
    """Deal on until the person is to act: a hand can be over before the
    person has a move (everyone folds to the big blind, say), however
    the cards fell. The state then."""
    for _ in range(50):
        if not st["over"]:
            assert st.get("legal"), st
            return st
        st = (await post(owner, "next", {"table": st["table"], "hand": st["hand"]})).json()
    raise AssertionError("the person never had a move in 50 hands")


async def second_decision(owner, st):
    """Play on (the person checking or calling) until the person is to act
    for a second time in one hand; the state then."""
    for _ in range(200):
        if st["over"]:
            st = (await post(owner, "next", {"table": st["table"], "hand": st["hand"]})).json()
            acted = 0
            continue
        if acted:
            return st
        r = await post(owner, "act", move(st))
        assert r.status_code == 200, r.text
        acted, hand, st = 1, st["hand"], r.json()
        if st["hand"] != hand:
            acted = 0
    raise AssertionError("the person never had a second decision in one hand")


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_the_web_keeps_the_table_and_restores_it_only_when_its_instance_is_gone(two_rings, serve_asgi, free_port):
    store = MemoryStore()
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as owner, httpx2.AsyncClient(base_url=site.base, timeout=60) as http:
            st = (await post(owner, "new", {"play": True})).json()
            table, account = st["table"], f"github:{USER_A['id']}"
            r = await post(owner, "chair", {"table": table, "chair": 3, "to": "agent"})  # invited, not yet joined
            code = r.json()["seats"][3]["ai"]["code"]
            seat = {"Authorization": f"Bearer {code}"}
            st = await second_decision(owner, (await get(owner, "state", {"table": table})).json())
            for _ in range(5):  # while its instance is there, the table stays on it: nothing is restored
                assert (await get(owner, "state", {"table": table})).status_code == 200
            assert restores() == []
            home = Affinity.seen[-1][0]
            kept = await store.get("live-tables", account)
            assert kept["table"] == table and kept["snapshot"]["session"]["current"]["actions"]

            gone(two_rings, home)  # the instance holding it is gone: the seat code's call restores it on the other
            r = await post(http, "join", {"name": "Claude"}, headers=seat)
            assert r.status_code == 200 and r.json()["you"] == 3, r.text
            assert restores() == [next(iter(Affinity.backends))]
            after = (await get(owner, "state", {"table": table})).json()
            for k in ("hand", "step", "toAct", "legal", "board"):
                assert after.get(k) == st.get(k), k
            assert after["seats"][0]["cards"] == st["seats"][0]["cards"]  # the same hand, at the same decision
            r = await post(owner, "act", move(after))  # the second decision, on the restored table
            assert r.status_code == 200, r.text
            assert len(restores()) == 1


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_every_change_answered_is_kept_however_many_and_comes_back_after_a_restore(two_rings, serve_asgi, free_port):
    """70 chair changes, each answered 200: each one is kept (the kept seq
    moves with every answer), and the table restored after its instance
    goes seats exactly what the last answer showed (names taken at a table
    once outgrew what the web keeps, and later changes were answered 200
    without being kept)."""
    store = MemoryStore()
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as owner:
            st = (await post(owner, "new", {"play": True})).json()
            table, account = st["table"], f"github:{USER_A['id']}"
            seq = (await store.get("live-tables", account))["seq"]
            for i in range(70):
                r = await post(owner, "chair", {"table": table, "chair": 1 + i % 5, "to": "bot"})
                assert r.status_code == 200, (i, r.text)
                kept = await store.get("live-tables", account)
                assert kept["seq"] > seq, (i, kept["seq"], seq)
                seq = kept["seq"]
            last = r.json()
            gone(two_rings, Affinity.seen[-1][0])
            after = (await get(owner, "state", {"table": table})).json()
            assert len(restores()) == 1
            names = lambda s: [(x.get("name"), (x.get("next") or {}).get("name")) for x in s["seats"]]
            assert names(after) == names(last)


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_a_copy_left_behind_is_dropped_and_nothing_the_kept_table_did_is_undone(two_rings, serve_asgi, free_port):
    store = MemoryStore()
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as owner:
            st = (await post(owner, "new", {"play": True})).json()
            table, account = st["table"], f"github:{USER_A['id']}"
            home = Affinity.seen[-1][0]
            other = next(n for n in Affinity.backends if n != home)
            st = await a_decision(owner, (await post(owner, "next", {"table": table, "hand": 0})).json())
            Affinity.force = other  # affinity lost: the table is restored there, and moves on there
            r = await post(owner, "chair", {"table": table, "chair": 5, "to": "bot"})
            assert r.status_code == 200 and restores() == [other]
            there = r.json()
            r = await post(owner, "act", move(there))
            assert r.status_code == 200
            moved = r.json()
            kept = await store.get("live-tables", account)
            Affinity.force = home  # back to the first instance, whose copy is behind
            r = await post(owner, "chair", {"table": table, "chair": 4, "to": "bot"})
            assert r.status_code == 200, r.text
            drops = [s for s in Affinity.seen if s[2] == "/api/drop"]
            assert drops == [(home, "POST", "/api/drop")] and restores() == [other, home]
            now = await store.get("live-tables", account)
            assert now["seq"] == kept["seq"] + 1 and now["copy"] != kept["copy"]
            assert now["snapshot"]["session"]["hands"] >= kept["snapshot"]["session"]["hands"]
            assert {q["chair"] for q in now["snapshot"].get("next", [])} >= {4, 5}  # both changes, neither undone
            # A move for a decision passed at the other instance: refused once the copy behind is gone.
            Affinity.force = other
            if not moved["over"]:
                assert (await post(owner, "act", move(moved))).status_code == 200
            Affinity.force = home
            stale = {"table": table, "hand": there["hand"], "step": there["step"], "kind": "fold"}
            assert (await post(owner, "act", stale)).status_code == 409


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_no_answer_on_any_path_carries_the_snapshot_or_the_seed(two_rings, serve_asgi, free_port):
    with _site(serve_asgi, free_port, MemoryStore()) as site:
        async with site.browser(USER_A) as owner, httpx2.AsyncClient(base_url=site.base, timeout=60) as http:
            st = (await post(owner, "new", {"play": True})).json()
            code = (await post(owner, "chair", {"table": st["table"], "chair": 2, "to": "agent"})).json()["seats"][2]["ai"]["code"]
            r = await http.get(f"/play/{code}/join", params={"name": "Pager"})  # a /play page joins the chair
            assert r.status_code == 200 and clean(r.text)
            clean((await http.get(f"/play/{code}")).text)
            clean((await http.get(f"/play/{code}/0/next")).text)
            r = await owner.post("/table/api/token", json={"label": "mine"})
            prog = {"Authorization": f"Bearer {r.json()['token']}"}
            st = (await get(http, "state", {}, headers=prog)).json()
            for _ in range(3):
                if st["over"]:
                    st = (await post(http, "next", {"table": st["table"], "hand": st["hand"]}, headers=prog)).json()
                elif st.get("legal"):
                    st = (await post(http, "act", move(st), headers=prog)).json()
                else:
                    break
            token = await site.agent_token(USER_A)
            async with ot.mcp_client(f"{site.base}/mcp", token) as mcp:
                for tool, args in (("ring_table", {}), ("ring_next", {}), ("ring_act", {"action": "call"})):
                    result = await mcp.call_tool(tool, args)
                    for c in result.content:
                        clean(getattr(c, "text", "") or "")
                    clean(json.dumps(result.structured_content or {}))
