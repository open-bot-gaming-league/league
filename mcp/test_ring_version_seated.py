"""End to end on this machine: a coach's version sits at the ring table.
A real ringtable with -snapshots -local-files (as the local stack runs
it) behind the real web, whose bots are files in a directory: the coach
submits the SDK's example for six seats, gives it a chair from the page,
and the ring table brings its files down from the web's own signed URLs
(LocalFiles.signed_url), loads it, and it plays."""

import hashlib
import os
import shutil
import subprocess
import sys
import time
import urllib.request

import anyio
import httpx2
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot_files import LocalFiles  # noqa: E402
from bot_check import GoBotCheck, LocalCheck  # noqa: E402
from bots import Bots, Limits  # noqa: E402
from conftest import USER_A, _site, served_url  # noqa: E402
from oauth.store import MemoryStore  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(REPO, "poker", "engine")
ARENA = os.path.join(REPO, "poker", "arena")

pytestmark = pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")


def _go(args, cwd, **env):
    built = subprocess.run(["go", *args], cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr


@pytest.fixture
def parts(tmp_path):
    out = {"ring": tmp_path / "ringtable", "botcheck": tmp_path / "botcheck", "six": tmp_path / "six.wasm"}
    _go(["build", "-o", str(out["ring"]), "./cmd/ringtable"], ARENA)
    _go(["build", "-o", str(out["botcheck"]), "./cmd/botcheck"], ARENA)
    _go(["build", "-buildmode=c-shared", "-tags", "obgl_ring", "-o", str(out["six"]), "./sdk/example"], ENGINE,
        GOOS="wasip1", GOARCH="wasm")
    return out


@pytest.fixture
def ring(parts, tmp_path):
    log = open(tmp_path / "ring.log", "w+")
    # Port 0: the ring table binds a port of its own and says which (served_url), so no other process can take it
    # between a pick and the bind.
    proc = subprocess.Popen([str(parts["ring"]), "-addr", "127.0.0.1:0", "-snapshots", "-local-files",
                             "-bot", f"Example={parts['six']}"], stdout=log, stderr=log)
    try:
        url = served_url(tmp_path / "ring.log", proc, 60)
        deadline = time.monotonic() + 60
        while True:
            assert proc.poll() is None, (tmp_path / "ring.log").read_text()
            try:
                urllib.request.urlopen(url + "health", timeout=1)
                break
            except OSError:
                assert time.monotonic() < deadline, "the ring table did not start"
                time.sleep(0.2)
        yield url, tmp_path / "ring.log"
    finally:
        proc.kill()
        proc.wait()
        log.close()


@pytest.fixture
def league(ring, parts, serve_asgi, free_port, monkeypatch, tmp_path):
    monkeypatch.setenv("OBGL_RING_URL", ring[0])

    def bots(base, store):
        check = GoBotCheck(str(parts["botcheck"]), house=[f"Example={parts['six']}"])
        return Bots(store, LocalFiles(str(tmp_path / "store"), base), LocalCheck(check, measure=check.measure, precompile=check.precompile),
                    Limits())
    with _site(serve_asgi, free_port, MemoryStore(), bots) as s:
        yield s


async def submitted(league, six: bytes) -> None:
    """USER_A's bot "mybot", version 1: the six-seat build, submitted and checked."""
    async with league.browser(USER_A) as alice:
        token = (await alice.post("/table/api/token", json={"label": "e2e"})).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        r = await http.post("/table/api/bots/submissions", headers=auth,
                            json={"semver": "1.0.0", "name": "mybot", "wasm": {"size": len(six), "sha256": hashlib.sha256(six).hexdigest()}})
        assert r.status_code == 200, r.text
        sub = r.json()
        up = await http.put(sub["uploads"][0]["session"], content=six,
                            headers={"Content-Range": f"bytes 0-{len(six) - 1}/{len(six)}"})
        assert up.status_code == 200, up.text
        r = await http.post(f"/table/api/bots/submissions/{sub['id']}/finalize", headers=auth)
        with anyio.fail_after(120):
            while r.json()["state"] == "checking":
                await anyio.sleep(0.1)
                r = await http.get(f"/table/api/bots/submissions/{sub['id']}", headers=auth)
        assert r.json()["state"] == "finalized", r.json()


@pytest.mark.asyncio
async def test_a_coachs_version_sits_and_plays_from_the_webs_own_signed_urls(league, ring, parts):
    await submitted(league, parts["six"].read_bytes())
    async with league.browser(USER_A) as alice:
        st = (await alice.post("/table/ring/api/new", json={"play": True})).json()
        t = st["table"]
        r = await alice.post("/table/ring/api/chair", json={"table": t, "chair": 1, "to": "version",
                                                            "version": {"name": "mybot", "version": 1}})
        assert r.status_code == 200, r.text
        r = await alice.post("/table/ring/api/chair", json={"table": t, "chair": 0, "to": "bot"})  # stand up: bots only
        assert r.status_code == 200, r.text
        st = r.json()
        assert st["seats"][1].get("loading") == "mybot v1", st["seats"][1]
        loaded = False
        with anyio.fail_after(120):
            while not (st["seats"][1]["name"] == "mybot v1" and st["seats"][1].get("hands", 0) >= 3):
                r = await alice.post("/table/ring/api/next", json={"table": t, "hand": st["hand"]})
                assert r.status_code == 200, (r.text, ring[1].read_text()[-2000:])
                st = r.json()
                assert not st["seats"][1].get("fault"), (st["seats"][1], ring[1].read_text()[-2000:])
                if st["seats"][1].get("loading"):
                    loaded = False
                    await anyio.sleep(0.1)
                elif loaded is False:  # it stopped loading: it sits now, or it never will
                    assert st["seats"][1]["name"] == "mybot v1", (st["seats"][1], ring[1].read_text()[-2000:])
                    loaded = True
