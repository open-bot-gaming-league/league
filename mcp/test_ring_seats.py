"""Several AIs at one six-seat table, end to end: the real ring table
server (poker/arena/cmd/ringtable, built here, with one animal bot in its
pool) behind this server's /table/ring/. The owner gives two chairs to AIs
on the page; two API clients, each with its own seat code and no sign-in,
join and play their chairs alongside the owner, each acting only for its
own and seeing only its own cards; a move from the wrong chair, or a stale
one, is refused. Skips without `go` on PATH.

The same in a headless browser (ring_ai_check.py, against the real ring
table): from the Change Player dialog the owner gives a chair to their agent
and gets one link, an AI joins with its code, the page waits for it and
plays its moves, and a bot takes the chair back; the owner gives their own
chair to a bot they pick, sits down in another, and shares it with an
agent, whose name joins theirs once it acts; Add AI help shares the
owner's chair in one press.
Skips unless OBGL_BROWSER_PYTHON names a python with Playwright.
"""

import asyncio
import os
import random
import shutil
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio.to_thread
import httpx2
import pytest

from conftest import USER_A, _free_port, _site
from oauth.store import MemoryStore

CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ring_ai_check.py")
ARENA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "poker", "arena")


@pytest.fixture
def real_ring(tmp_path, monkeypatch):
    """The ring table server, built and started; its URL in OBGL_RING_URL."""
    binary = str(tmp_path / "ringtable")
    built = subprocess.run(["go", "build", "-o", binary, "./cmd/ringtable"], cwd=ARENA, capture_output=True, text=True,
                           timeout=600)
    assert built.returncode == 0, built.stderr
    port = _free_port()
    bot = "Badger=" + os.path.join(ARENA, "guests", "tgen") + "@" + os.path.join(ARENA, "guests", "tgen", "animals", "badger")
    log = open(tmp_path / "ring.log", "w+")
    proc = subprocess.Popen([binary, "-addr", f"127.0.0.1:{port}", "-bot", bot], stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}/"
    try:
        deadline = time.monotonic() + 300  # it builds the bot as a ring module, then compiles it
        while True:
            try:
                urllib.request.urlopen(url + "health", timeout=1)
                break
            except OSError:
                assert proc.poll() is None and time.monotonic() < deadline, open(tmp_path / "ring.log").read()
                time.sleep(0.2)
        monkeypatch.setenv("OBGL_RING_URL", url)
        yield url
    finally:
        proc.terminate()
        proc.wait(10)
        log.close()


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_two_ais_and_their_owner_at_one_table(real_ring, serve_asgi, free_port):
    rng = random.Random(7)
    with _site(serve_asgi, free_port, MemoryStore()) as site:
        async with site.browser(USER_A) as owner, httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
            st = (await owner.post("/table/ring/api/new", json={"play": True})).json()
            table = st["table"]
            codes = {}
            for chair in (2, 4):
                r = await owner.post("/table/ring/api/chair", json={"table": table, "chair": chair, "to": "agent"})
                assert r.status_code == 200, r.text
                codes[chair] = r.json()["seats"][chair]["ai"]["code"]
            names = {2: "Claude", 4: "ChatGPT"}

            async def as_ai(chair, method, name, body=None, params=None):
                while True:  # a seat code has a program token's rate: wait it out
                    r = await http.request(method, f"/table/ring/api/{name}", json=body, params=params,
                                           headers={"Authorization": f"Bearer {codes[chair]}"})
                    if r.status_code != 429:
                        return r
                    await asyncio.sleep(float(r.headers["retry-after"]))

            for chair in codes:
                r = await as_ai(chair, "POST", "join", {"name": names[chair]})
                assert r.status_code == 200 and r.json()["you"] == chair, r.text
                assert r.json()["seats"][chair]["ai"] == {"status": "joining"}  # no code for the AI to see

            async def who(chair, method, name, body=None, params=None):
                if chair == 0:
                    return await owner.request(method, f"/table/ring/api/{name}", json=body, params=params)
                return await as_ai(chair, method, name, body, params)

            moved = {0: 0, 2: 0, 4: 0}
            for hand in range(1, 9):
                dealer = (0, 2, 4)[hand % 3]
                r = await who(dealer, "POST", "next", {"table": table, "hand": st["hand"]})
                assert r.status_code == 200, r.text
                st = r.json()
                assert [st["seats"][c]["name"] for c in (2, 4)] == ["Claude", "ChatGPT"]
                while not st["over"]:
                    for chair in moved:
                        r = await who(chair, "GET", "state", params={"table": table})
                        v = r.json()
                        assert r.status_code == 200 and v["you"] == chair and (v["step"], v["toAct"]) == (st["step"], st["toAct"])
                        for c, seat in enumerate(v["seats"]):
                            assert (len(seat["cards"]) == 2) == (c == chair), (chair, c, seat["cards"])
                        assert ("legal" in v) == (chair == st["toAct"])
                        if chair != st["toAct"]:
                            r = await who(chair, "POST", "act", {"table": table, "hand": st["hand"], "step": st["step"], "kind": "fold"})
                            assert r.status_code == 409, (chair, r.status_code)
                    actor, legal = st["toAct"], (await who(st["toAct"], "GET", "state", params={"table": table})).json()["legal"]
                    kinds = [k for k in ("fold", "check", "call") if legal.get(k)] + (["allin"] if legal.get("wager") and rng.random() < 0.1 else [])
                    move = {"table": table, "hand": st["hand"], "step": st["step"], "kind": rng.choice(kinds)}
                    r = await who(actor, "POST", "act", move)
                    assert r.status_code == 200, r.text
                    moved[actor] += 1
                    assert (await who(actor, "POST", "act", move)).status_code == 409  # the same move again: stale
                    st = r.json()
                if st["done"]:
                    break
            assert all(moved.values()), moved


@pytest.mark.browser
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
@pytest.mark.skipif(not os.environ.get("OBGL_BROWSER_PYTHON"), reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
def test_the_page_gives_a_chair_to_an_ai(real_ring):
    r = subprocess.run([os.environ["OBGL_BROWSER_PYTHON"], CHECK, real_ring], capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
