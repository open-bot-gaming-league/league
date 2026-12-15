"""End to end: the ring table inside the web's own container (no
-snapshots) seats no coach's version a page names. A real ringtable runs
behind the real web; a signed-in browser's api/chair naming a version,
with files to fetch, is refused, nothing is fetched, and the chair keeps
its bot."""

import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import USER_A, _site, served_url  # noqa: E402
from oauth.store import MemoryStore  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(REPO, "poker", "engine")
ARENA = os.path.join(REPO, "poker", "arena")

pytestmark = pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")


class Files(BaseHTTPRequestHandler):
    """Anything asked for is counted, and served."""
    asked: list = []

    def do_GET(self):
        Files.asked.append(self.path)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"machine code")

    def log_message(self, *args):
        pass


@pytest.fixture
def real_ring(tmp_path):
    ring = tmp_path / "ringtable"
    built = subprocess.run(["go", "build", "-o", str(ring), "./cmd/ringtable"], cwd=ARENA, capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    bot = tmp_path / "bot.wasm"
    built = subprocess.run(["go", "build", "-buildmode=c-shared", "-tags", "obgl_ring", "-o", str(bot), "./sdk/example"],
                           cwd=ENGINE, env={**os.environ, "GOOS": "wasip1", "GOARCH": "wasm"}, capture_output=True,
                           text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    log = open(tmp_path / "ring.log", "w+")
    # Port 0: the ring table binds a port of its own and says which (served_url), so no other process can take it
    # between a pick and the bind.
    proc = subprocess.Popen([str(ring), "-addr", "127.0.0.1:0", "-bot", f"Example={bot}"], stdout=log, stderr=log)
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
        yield url
    finally:
        proc.kill()
        proc.wait()
        log.close()


@pytest.fixture
def site_with_ring(real_ring, serve_asgi, free_port, monkeypatch):
    monkeypatch.setenv("OBGL_RING_URL", real_ring)
    with _site(serve_asgi, free_port, MemoryStore()) as s:
        yield s


@pytest.mark.asyncio
async def test_a_page_cannot_seat_a_version_on_the_web_s_ring(site_with_ring):
    Files.asked = []
    files = ThreadingHTTPServer(("127.0.0.1", 0), Files)
    threading.Thread(target=files.serve_forever, daemon=True).start()
    at = f"http://127.0.0.1:{files.server_address[1]}"
    try:
        v = {"name": "Mine v1", "module": "0" * 64, "peak": 1 << 20,
             "files": {"module": at + "/module?sig=x", "native": at + "/native?sig=x"}}
        async with site_with_ring.browser(USER_A) as alice:
            r = await alice.post("/table/ring/api/new", json={"play": True})
            assert r.status_code == 200, r.text
            t = r.json()["table"]
            before = r.json()["seats"][1]["name"]
            for spelling in ("version", "Version"):
                r = await alice.post("/table/ring/api/chair", json={"table": t, "chair": 1, "to": "version", spelling: v})
                assert r.status_code in (400, 404), (spelling, r.status_code, r.text)
            st = (await alice.get("/table/ring/api/state", params={"table": t})).json()
            assert st["seats"][1]["name"] == before and not st["seats"][1].get("loading")
        time.sleep(0.5)  # a load, had one started, would have asked by now
        assert Files.asked == []
    finally:
        files.shutdown()
