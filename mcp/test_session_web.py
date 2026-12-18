"""The session pages at /table/sessions/ (session_web.SessionWeb): an
account's sessions, read from a session directory, behind the table's
sign-in.

    python -m pytest mcp/test_session_web.py -q
"""

import asyncio
import gzip
import datetime
import json
import math
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

from conftest import USER_A, USER_B, _site
from oauth.store import MemoryStore
import session_dir
from test_session_queue import sessionplan  # noqa: F401  (the fixture: the real plan drawer)

FIXTURE = Path(__file__).parent / "testdata" / "sessions" / "fixture-1"  # owner github:1001, USER_A


def _copy(root, name, owner):
    shutil.copytree(FIXTURE, root / name)
    plan = json.loads((root / name / "plan.json").read_text())
    if owner is None:
        plan.pop("owner")
    else:
        plan["owner"] = owner
    (root / name / "plan.json").write_text(json.dumps(plan))


@pytest.fixture(params=["dir", "cloud"])
def sessions_site(request, serve_asgi, free_port, monkeypatch, tmp_path):
    """Alice's, Bob's and an ownerless session, read from a session
    directory, or from what the session worker filed in the store and the
    hand-log bucket (here in memory)."""
    owners = {"alices": f"github:{USER_A['id']}", "bobs": f"github:{USER_B['id']}", "nobodys": None}
    store = MemoryStore()
    if request.param == "dir":
        for name, owner in owners.items():
            _copy(tmp_path, name, owner)
        monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    else:
        import session_blobs
        from test_session_store import directory, file_all

        blobs = session_blobs.MemoryBlobs()
        for name, owner in owners.items():
            file_all(asyncio.run, store, blobs, directory(tmp_path, name, owner))
        monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
        monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
        monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as s:
        yield s


@pytest.mark.asyncio
async def test_the_session_pages_need_sign_in(sessions_site):
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        for path in ("/table/sessions", "/table/sessions/", "/table/sessions/alices"):
            r = await http.get(path)
            assert r.status_code == 303, path
            loc = urlparse(r.headers["location"])
            assert loc.path == "/table/signin" and parse_qs(loc.query)["next"] == [path], path
        for path in ("/table/sessions/api/list", "/table/sessions/api/s/alices", "/table/sessions/api/s/alices/stats"):
            r = await http.get(path)
            assert r.status_code == 401 and r.json()["signIn"] == "/table/signin?next=%2Ftable%2Fsessions%2F", path
        # The boards' page and API: signed in too, and signing in comes back to the boards.
        for path in ("/table/boards", "/table/boards/"):
            r = await http.get(path)
            assert r.status_code == 303 and parse_qs(urlparse(r.headers["location"]).query)["next"] == [path], path
        r = await http.get("/table/boards/api")
        assert r.status_code == 401 and r.json()["signIn"] == "/table/signin?next=%2Ftable%2Fboards%2F"
        assert (await http.get("/table/sessions/static/boards.js")).status_code == 200
        assert (await http.get("/table/sessions/static/sessions.js")).status_code == 200
        for path in ("/table/sessions/static/nothing.js", "/table/sessions/static/..%2Fsession_web.py"):
            assert (await http.get(path)).status_code == 404, path
        # Where sign-in lands, /table/, goes on to the sessions where the league has them.
        r = await http.get("/table/")
        assert r.status_code == 303 and r.headers["location"] == "/table/sessions/"


@pytest.mark.asyncio
async def test_an_account_sees_its_own_sessions(sessions_site):
    async with sessions_site.browser(USER_A) as alice:
        page = await alice.get("/table/sessions/")
        assert page.status_code == 200 and 'data-page="list"' in page.text
        assert '<script src="/table/site/league.js" data-here="sessions" defer></script>' in page.text
        assert "default-src 'self'" in page.headers["content-security-policy"]
        page = await alice.get("/table/sessions/alices")
        assert page.status_code == 200 and 'data-page="session"' in page.text
        listed = (await alice.get("/table/sessions/api/list")).json()
        assert [s["id"] for s in listed["sessions"]] == ["alices"]
        assert listed["next"] is None and listed["recent"]["latest"] == {"id": "alices", "net_bb": listed["sessions"][0]["net_bb"]}
        assert "league" not in listed  # who is signed in is the league header's (/table/site/api/header)
        nav = (await alice.get("/table/site/api/header")).json()["nav"]
        assert nav["sessions"] is True and nav["boards"] is True
        # The boards, wherever the session pages are: read from the account store (none filed here: empty).
        page = await alice.get("/table/boards/")
        assert page.status_code == 200 and 'data-page="boards"' in page.text and 'data-here="boards"' in page.text
        empty = (await alice.get("/table/boards/api")).json()
        assert (empty["ranked"], empty["standings"]) == (0, [])
        result = json.loads((FIXTURE / "result.json").read_text())
        row = listed["sessions"][0]
        assert (row["state"], row["hands"], row["net_bb"]) == ("done", result["hands"], result["net_bb"])
        one = (await alice.get("/table/sessions/api/s/alices")).json()
        assert one["stops"] == {"tables": session_dir.STOPS, "session": session_dir.SESSION_STOPS}  # the page's only words for them
        own = lambda r: {k: v for k, v in r.items() if k not in ("session", "plan_sha")}  # noqa: E731
        assert own(one["session"]["result"]) == own(result) and one["log"][-1]["field"] == "result"
        assert one["row"] == row and one["session"]["compute"]["rows"]  # the page's two lines read its list row
        stats = (await alice.get("/table/sessions/api/s/alices/stats")).json()
        assert stats["hands"] == result["hands"] and {o["name"] for o in stats["opponents"]} == {"Badger", "Cheetah", "Anglerfish"}


@pytest.mark.asyncio
async def test_a_failed_read_is_a_json_500_the_page_can_say(sessions_site, monkeypatch, caplog):
    """Anything the reads raise (a store that is down) is logged with its
    traceback and answered as JSON with an error in words, as every other
    error is: never the plain-text 500 the page cannot parse."""
    import session_web

    def down(session):
        raise RuntimeError("503 Stream removed")

    monkeypatch.setattr(session_web, "run_log", down)
    async with sessions_site.browser(USER_A) as alice:
        r = await alice.get("/table/sessions/api/s/alices")
        assert r.status_code == 500 and r.headers["cache-control"] == "no-store"
        assert "try again" in r.json()["error"] and "503" not in r.text
    assert "sessions api GET /table/sessions/api/s/alices" in caplog.text and "503 Stream removed" in caplog.text


@pytest.mark.asyncio
async def test_another_accounts_session_is_no_session(sessions_site):
    async with sessions_site.browser(USER_B) as bob:
        assert [s["id"] for s in (await bob.get("/table/sessions/api/list")).json()["sessions"]] == ["bobs"]
        for sid in ("alices", "nobodys", "none", "%2E%2E", ".hidden"):  # (a bare .. the client resolves away)
            for tail in ("", "/stats"):
                r = await bob.get(f"/table/sessions/api/s/{sid}{tail}")
                assert r.status_code == 404, (sid, tail)


@pytest.mark.asyncio
async def test_a_program_token_reads_its_own_sessions_report_and_nothing_else(sessions_site):
    """The SDK's `bot report`: a program token reads one of its account's
    sessions (api/s/<id> and its /stats) exactly as its signed-in browser
    does; another account's session is no session (404); the list (403) and
    the hand logs (401, as before) stay the browser's; a revoked token reads
    nothing (401)."""
    reads = ("/table/sessions/api/s/alices", "/table/sessions/api/s/alices/stats")
    async with sessions_site.browser(USER_A) as alice:
        token = (await alice.post("/table/api/token", json={"label": "mine"})).json()["token"]
        seen = [(await alice.get(path)).json() for path in reads]
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        for path, want in zip(reads, seen):
            r = await http.get(path, headers=auth)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store", path
            assert r.json() == want and "set-cookie" not in r.headers, path
        for sid in ("bobs", "nobodys", "none"):
            for tail in ("", "/stats", "/hands.jsonl.gz", "/hands.sqlite"):
                assert (await http.get(f"/table/sessions/api/s/{sid}{tail}", headers=auth)).status_code == 404, (sid, tail)
        assert (await http.get("/table/sessions/api/list", headers=auth)).status_code == 403
        for tail in ("/hands.jsonl.gz", "/hands.sqlite"):  # its own session's hands, for its agent to analyze
            r = await http.get(f"/table/sessions/api/s/alices{tail}", headers=auth)
            assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and "set-cookie" not in r.headers, tail
    async with sessions_site.browser(USER_A) as alice:
        assert (await alice.post("/table/api/token/revoke", json={})).status_code == 200
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        for path in (*reads, "/table/sessions/api/s/alices/hands.jsonl.gz", "/table/sessions/api/s/alices/hands.sqlite"):
            assert (await http.get(path, headers=auth)).status_code == 401, path


@pytest.mark.asyncio
async def test_a_submit_key_reads_no_session(sessions_site):
    """A submit key submits a bot and nothing else: every session route,
    the hand logs' download too, refuses it in words (403), not a 500."""
    async with sessions_site.browser(USER_A) as alice:
        r = await alice.post("/table/api/submit-key", json={})
        assert r.status_code == 200, r.text
        auth = {"Authorization": f"Bearer {r.json()['key']}"}
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        for path in ("/table/sessions/api/list", "/table/sessions/api/s/alices", "/table/sessions/api/s/alices/stats",
                     "/table/sessions/api/s/alices/hands.jsonl.gz", "/table/sessions/api/s/alices/hands.sqlite"):
            r = await http.get(path, headers=auth)
            assert r.status_code == 403 and r.headers["cache-control"] == "no-store", (path, r.status_code, r.text)
            assert "a submit key only submits a bot" in r.text and "set-cookie" not in r.headers, (path, r.text)


@pytest.mark.asyncio
async def test_no_session_pages_without_a_sessions_dir(serve_asgi, free_port, monkeypatch):
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    with _site(serve_asgi, free_port, MemoryStore()) as site:
        async with site.browser(USER_A) as alice:
            for path in ("/table/sessions/", "/table/sessions/api/list", "/table/sessions/static/sessions.js"):
                assert (await alice.get(path)).status_code == 404, path


@pytest.mark.asyncio
async def test_the_owner_downloads_the_hand_logs(sessions_site):
    want = b"".join((FIXTURE / "hands" / f"{t}.jsonl").read_bytes() for t in range(2))
    async with sessions_site.browser(USER_A) as alice:
        r = await alice.get("/table/sessions/api/s/alices/hands.jsonl.gz")
        assert r.status_code == 200 and r.headers["content-type"] == "application/gzip"
        assert 'filename="alices-hands.jsonl.gz"' in r.headers["content-disposition"]
        got = [json.loads(l) for l in gzip.decompress(r.content).splitlines()]
        assert [(h["table"], h["hand"]) for h in got] == [(json.loads(l)["table"], json.loads(l)["hand"]) for l in want.splitlines()]
    async with sessions_site.browser(USER_B) as bob:
        for sid in ("alices", "nobodys", "none"):
            assert (await bob.get(f"/table/sessions/api/s/{sid}/hands.jsonl.gz")).status_code == 404, sid
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        assert (await http.get("/table/sessions/api/s/alices/hands.jsonl.gz")).status_code == 401


@pytest.mark.asyncio
async def test_the_owner_downloads_the_hands_as_a_database(sessions_site, tmp_path, monkeypatch):
    """The same hands as the hand logs, a row a hand, a seat, an action;
    the challenger's net in it is the session's boards' net; nothing
    built is left behind (in a temp folder of this test's own: /tmp is
    every run's, and theirs come and go)."""
    import sqlite3
    import tempfile

    temp, made, real_mkdtemp = tmp_path / "temp", [], tempfile.mkdtemp
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: made.append(real_mkdtemp(*a, **k)) or made[-1])
    want = [json.loads(l) for t in range(2) for l in (FIXTURE / "hands" / f"{t}.jsonl").read_text().splitlines()]
    async with sessions_site.browser(USER_A) as alice:
        r = await alice.get("/table/sessions/api/s/alices/hands.sqlite")
        assert r.status_code == 200 and r.headers["content-type"] == "application/vnd.sqlite3", r.headers
        assert 'filename="alices-hands.sqlite"' in r.headers["content-disposition"] and r.headers["cache-control"] == "no-store"
        stats = (await alice.get("/table/sessions/api/s/alices/stats")).json()
    (tmp_path / "h.sqlite").write_bytes(r.content)
    db = sqlite3.connect(tmp_path / "h.sqlite")
    assert dict(db.execute("SELECT key, value FROM info"))["hands"] == str(len(want)) == str(stats["hands"])
    assert db.execute("SELECT table_no, hand FROM hands ORDER BY table_no, hand").fetchall() == [(h["table"], h["hand"]) for h in want]
    assert db.execute("SELECT count(*) FROM seats").fetchone()[0] == sum(len(h["seats"]) for h in want)
    assert db.execute("SELECT count(*) FROM actions").fetchone()[0] == sum(len(h["events"]) for h in want)
    net = db.execute("SELECT sum(s.net) FROM seats s JOIN entries e USING (table_no, entry) WHERE e.challenger = 1").fetchone()[0]
    assert net / 100 == stats["chips"]["total"][-1][1]
    assert made and all(Path(m).parent == temp for m in made) and list(temp.iterdir()) == [], (made, list(temp.iterdir()))
    async with sessions_site.browser(USER_B) as bob:
        for sid in ("alices", "nobodys", "none"):
            assert (await bob.get(f"/table/sessions/api/s/{sid}/hands.sqlite")).status_code == 404, sid
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        assert (await http.get("/table/sessions/api/s/alices/hands.sqlite")).status_code == 401


@pytest.mark.asyncio
async def test_expired_hand_logs_say_so(serve_asgi, free_port, monkeypatch, tmp_path):
    import session_blobs
    from test_session_store import directory, file_all

    store, blobs = MemoryStore(), session_blobs.MemoryBlobs()
    await asyncio.to_thread(file_all, asyncio.run, store, blobs, directory(tmp_path, "alices", f"github:{USER_A['id']}"))
    blobs.objects.clear()
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as alice:
            assert (await alice.get("/table/sessions/api/s/alices/hands.jsonl.gz")).status_code == 410
            assert (await alice.get("/table/sessions/api/s/alices/hands.sqlite")).status_code == 410
            stats = (await alice.get("/table/sessions/api/s/alices/stats")).json()  # the report outlives its logs
            assert stats["hands"] == json.loads((FIXTURE / "result.json").read_text())["hands"]


def test_both_session_sources_refuse_to_start(monkeypatch, tmp_path):
    import session_blobs
    from conftest import league_app

    monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())
    with pytest.raises(SystemExit, match="set one"):
        league_app("http://127.0.0.1:1", "http://127.0.0.1:2", MemoryStore(), None)


@pytest.mark.asyncio
async def test_a_chunk_lost_mid_download_breaks_the_file(serve_asgi, free_port, monkeypatch, tmp_path):
    """No shorter file that looks whole: the response is cut off."""
    import session_blobs
    from session_blobs import chunk_name
    from test_session_store import directory, file_all

    store, blobs = MemoryStore(), session_blobs.MemoryBlobs()
    await asyncio.to_thread(file_all, asyncio.run, store, blobs, directory(tmp_path, "alices", f"github:{USER_A['id']}"))
    del blobs.objects[chunk_name("alices", (1, 5), 1, 2)]
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as alice:
            # The database is built before a byte is sent: a chunk gone is a 410, never a shorter database.
            assert (await alice.get("/table/sessions/api/s/alices/hands.sqlite")).status_code == 410
            try:
                r = await alice.get("/table/sessions/api/s/alices/hands.jsonl.gz")
            except httpx2.HTTPError:
                return  # cut off
            with pytest.raises(Exception):  # or a body that is not a whole gzip file
                gzip.decompress(r.content)


@pytest.mark.asyncio
async def test_a_chunk_cut_short_is_no_database(serve_asgi, free_port, monkeypatch, tmp_path):
    """A chunk whose gzip stream is cut short (its trailer gone) is a 410,
    not a database of the hands before the cut."""
    import session_blobs
    import session_web
    from session_blobs import chunk_name
    from test_session_store import directory, file_all

    store, blobs = MemoryStore(), session_blobs.MemoryBlobs()
    await asyncio.to_thread(file_all, asyncio.run, store, blobs, directory(tmp_path, "alices", f"github:{USER_A['id']}"))
    name = chunk_name("alices", (1, 5), 1, 2)
    blobs.objects[name] = blobs.objects[name][:-8]
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as alice:
            for _ in range(session_web.HELD + 1):  # each gives its slot back: a third does not wait for ever
                r = await alice.get("/table/sessions/api/s/alices/hands.sqlite")
                assert r.status_code == 410 and r.text == "this session's hand logs can't be read whole", (r.status_code, r.text)


@pytest.mark.asyncio
async def test_an_empty_chunk_is_no_database(serve_asgi, free_port, monkeypatch, tmp_path):
    """A chunk filed empty reads as no lines: its table is then short of
    the hands its record counts, a 410, not a shorter database."""
    import session_blobs
    from session_blobs import chunk_name
    from test_session_store import directory, file_all

    store, blobs = MemoryStore(), session_blobs.MemoryBlobs()
    await asyncio.to_thread(file_all, asyncio.run, store, blobs, directory(tmp_path, "alices", f"github:{USER_A['id']}"))
    blobs.objects[chunk_name("alices", (1, 5), 1, 2)] = b""
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as alice:
            r = await alice.get("/table/sessions/api/s/alices/hands.sqlite")
            assert r.status_code == 410 and r.text == "this session's hand logs can't be read whole", (r.status_code, r.text)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [None, BrokenPipeError, RuntimeError])
async def test_a_sent_file_goes_whatever_ends_its_send(tmp_path, fail):
    """All sent, the client gone mid-send, an error: the file's folder is
    deleted and done is called, once."""
    from session_web import TempFile

    folder = tmp_path / "f"
    folder.mkdir()
    (folder / "h.sqlite").write_bytes(b"x" * 300_000)
    done = []

    async def receive():
        await asyncio.sleep(3600)  # no disconnect message: the send ends it

    async def send(message):
        if fail and message["type"] == "http.response.body":
            raise fail("gone")

    r = TempFile(folder / "h.sqlite", folder, lambda: done.append(1), media_type="application/vnd.sqlite3")
    scope = {"type": "http", "method": "GET", "path": "/", "headers": []}
    if fail:
        with pytest.raises(fail):
            await r(scope, receive, send)
    else:
        await r(scope, receive, send)
    assert not folder.exists() and done == [1]


@pytest.mark.asyncio
async def test_a_download_cancelled_while_it_builds_still_cleans_up(tmp_path):
    """A cancel that lands while the database is built does not lose the
    file: the build's answer still comes back, and the cancel lands in its
    send, which deletes the file and gives back the slot."""
    from types import SimpleNamespace

    import anyio

    import session_web
    from account_web import BROWSER

    async def caller(request):
        return "acct", None, SimpleNamespace(kind=BROWSER)

    sw = session_web.SessionWeb.__new__(session_web.SessionWeb)
    sw.web = SimpleNamespace(caller=caller, _finish=lambda response, fresh: response)
    sw._seats = lambda account, sid: ["Me"]
    slot, folder, got = anyio.Semaphore(1), tmp_path / "f", []

    async def receive():
        await anyio.sleep(3600)

    async def send(message):
        got.append(message["type"])

    with anyio.CancelScope() as scope:
        def make(sid):
            folder.mkdir()
            (folder / "h.sqlite").write_bytes(b"x")
            anyio.from_thread.run_sync(scope.cancel)  # arrives while the thread builds
            return session_web.TempFile(folder / "h.sqlite", folder, slot.release)
        response = await sw._download(SimpleNamespace(path_params={"id": "s"}), make, slot=slot)
        assert isinstance(response, session_web.TempFile) and folder.exists() and slot.value == 0
        await response({"type": "http", "method": "GET", "path": "/", "headers": []}, receive, send)
    assert scope.cancelled_caught and not folder.exists() and slot.value == 1 and got == []


@pytest.mark.asyncio
async def test_a_database_holds_its_slot_until_it_is_sent(sessions_site, monkeypatch):
    """HELD bounds the files on disk, so a database keeps its slot while
    it is sent: with one slot, a second download waits for the first's
    send to end, then is sent too."""
    import threading

    import anyio

    import session_web

    gate, sending, calls = threading.Event(), threading.Event(), []
    real = session_web.TempFile.__call__

    async def first_waits(self, scope, receive, send):
        calls.append(1)
        if len(calls) == 1:
            sending.set()
            await anyio.to_thread.run_sync(gate.wait, 10)
        await real(self, scope, receive, send)

    monkeypatch.setattr(session_web, "HELD", 1)
    monkeypatch.setattr(session_web.TempFile, "__call__", first_waits)
    path = "/table/sessions/api/s/alices/hands.sqlite"
    async with sessions_site.browser(USER_A) as alice:
        first = asyncio.create_task(alice.get(path))
        assert await asyncio.to_thread(sending.wait, 10)
        second = asyncio.create_task(alice.get(path))
        await asyncio.sleep(1)
        assert not second.done() and len(calls) == 1  # waiting for the slot the first one's send holds
        gate.set()
        assert (await first).status_code == 200 and (await second).status_code == 200 and len(calls) == 2



@pytest.mark.asyncio
async def test_a_download_waits_a_while_for_a_slot_then_is_told_to_come_back(sessions_site, monkeypatch):
    """Slow clients holding every slot don't make others wait for ever:
    past SLOT_WAIT, a 503 with Retry-After; once a slot is free, a 200."""
    import threading

    import anyio

    import session_web

    gate, sending, calls = threading.Event(), threading.Event(), []
    real = session_web.TempFile.__call__

    async def first_waits(self, scope, receive, send):
        calls.append(1)
        if len(calls) == 1:
            sending.set()
            await anyio.to_thread.run_sync(gate.wait, 10)
        await real(self, scope, receive, send)

    monkeypatch.setattr(session_web, "HELD", 1)
    monkeypatch.setattr(session_web, "SLOT_WAIT", 0.5)
    monkeypatch.setattr(session_web.TempFile, "__call__", first_waits)
    path = "/table/sessions/api/s/alices/hands.sqlite"
    async with sessions_site.browser(USER_A) as alice:
        first = asyncio.create_task(alice.get(path))
        assert await asyncio.to_thread(sending.wait, 10)
        r = await alice.get(path)
        assert r.status_code == 503 and r.headers["retry-after"] == str(session_web.SLOT_RETRY), (r.status_code, r.headers)
        assert r.headers["cache-control"] == "no-store" and "busy" in r.text
        gate.set()
        assert (await first).status_code == 200 and (await alice.get(path)).status_code == 200


def test_a_sessions_page_reads_it_once_for_its_view_and_its_row():
    """api/s/<id> builds the session and its list row from one read (an
    open session's read walks every table's document), the owner's check
    included."""
    from types import SimpleNamespace

    from session_web import SessionWeb
    s = {"id": "x", "plan": {"owner": "github:1", "tables": 0, "challenger": {"name": "J"}}, "tables": [], "result": None}
    reads = []

    class Dir:
        def read(self, sid):
            reads.append(sid)
            return s, {"id": sid}

        def session(self, sid):
            raise AssertionError("read twice")

        summary = session

    web = SessionWeb(None, Dir())
    got = web.one("github:1", SimpleNamespace(path_params={"id": "x"}))
    assert got["row"] == {"id": "x"} and got["session"] == s and reads == ["x"]
    with pytest.raises(Exception) as e:
        web.one("github:2", SimpleNamespace(path_params={"id": "x"}))
    assert getattr(e.value, "status", None) == 404


class _Sessions:
    """A store of n sessions, newest first, an hour apart from now (the
    newest at now), each read counted: id s<k>, k from n-1 (the newest) to 0;
    every third is Bob's, every fifth not done."""

    def __init__(self, n, now):
        self.now, self.reads, self.ids = now, [], [f"s{k}" for k in reversed(range(n))]

    def started(self, sid):
        return self.now - 3600 * self.ids.index(sid)

    def owned(self, account):
        # as a store's list may hold ids whose read says another owner; each one's queued time
        return list(self.ids), {i: self.started(i) for i in self.ids}

    def read(self, sid):
        self.reads.append(sid)
        k = int(sid[1:])
        iso = datetime.datetime.fromtimestamp(self.started(sid), datetime.UTC).isoformat()
        row = {"id": sid, "started": iso, "state": "running" if k % 5 == 0 else "done", "hands": 100, "net_bb": float(k)}
        return {"plan": {"owner": "bob" if k % 3 == 0 else "alice"}, "tables": []}, row


def _page(web, after=None):
    from types import SimpleNamespace
    return web.list("alice", SimpleNamespace(query_params={} if after is None else {"after": after}))


def test_the_list_comes_a_page_at_a_time_and_a_new_session_moves_no_row_between_pages():
    """PAGE rows a page, newest first, the account's only; next is the
    cursor for the rest (None on the last page); a page reads only its own
    rows (and the first, the week's); a session started after a page was
    read comes before it and leaves the next page as it was."""
    import session_web
    from session_web import PAGE, SessionWeb
    now = 1_800_000_000.0
    store = _Sessions(200, now)
    web = SessionWeb(None, store, clock=lambda: now)
    first = _page(web)
    mine = [i for i in store.ids if int(i[1:]) % 3]
    assert [r["id"] for r in first["sessions"]] == mine[:PAGE] and first["next"]
    store.reads.clear()
    second = _page(web, first["next"])
    assert [r["id"] for r in second["sessions"]] == mine[PAGE:2 * PAGE] and "recent" not in second
    assert len(store.reads) == 1 + store.ids.index(mine[2 * PAGE - 1]) - store.ids.index(mine[PAGE - 1])  # the cursor's, its rows
    store.ids.insert(0, "s1000")  # started meanwhile: Alice's
    again = _page(web, first["next"])
    assert [r["id"] for r in again["sessions"]] == [r["id"] for r in second["sessions"]] and again["next"] == second["next"]
    rows, after = [], None
    while True:
        p = _page(web, after)
        rows += [r["id"] for r in p["sessions"]]
        if p["next"] is None:
            break
        after = p["next"]
    assert rows == [i for i in store.ids if int(i[1:]) % 3] and len(rows) == len(set(rows))
    good = first["next"]
    for bad in ("!!", good[:-2] + "zz", good + "=", good + "==", " " + good, good.replace("-", "+").replace("_", "/") + "+",
                good + "\n", good[:-1] + chr(ord(good[-1]) + 1)):
        with pytest.raises(Exception) as e:
            _page(web, bad)
        assert getattr(e.value, "status", None) == 400, bad
    real = store.read
    store.read = lambda sid: None if sid == mine[PAGE - 1] else real(sid)  # its record gone, its id still listed
    with pytest.raises(Exception) as e:
        _page(web, first["next"])
    assert getattr(e.value, "status", None) == 400
    store.read = real
    store.ids.remove(mine[PAGE - 1])  # its id gone too
    with pytest.raises(Exception) as e:
        _page(web, first["next"])
    assert getattr(e.value, "status", None) == 400
    bob = next(i for i in store.ids if int(i[1:]) % 3 == 0)  # a canonical cursor naming another owner's session
    with pytest.raises(Exception) as e:
        _page(web, session_web._cursor(bob))
    assert getattr(e.value, "status", None) == 400


def test_the_first_page_has_the_headers_numbers_over_the_whole_week():
    """recent: the done sessions started in the last 7 days, all of them
    (more than a page's), and the latest done session; read no further
    back than the week once a done one is seen, at most RECENT_READ."""
    import session_web
    from session_web import SessionWeb
    now = 1_800_000_000.0
    store = _Sessions(400, now)  # an hour apart: 168 in the week
    web = SessionWeb(None, store, clock=lambda: now)
    week = [i for i in store.ids if store.started(i) >= now - 7 * 86400]
    want = [i for i in week if int(i[1:]) % 3 and int(i[1:]) % 5]
    got = _page(web)["recent"]
    assert got["hands"] == 100 * len(want) and got["net_bb"] == sum(float(i[1:]) for i in want)
    assert got["latest"] == {"id": want[0], "net_bb": float(want[0][1:])}
    # 400 sessions: the newest 200 read, and all of the week (168) among them, so not partial
    assert len(set(store.reads)) == session_web.RECENT_READ and got["partial"] is False
    small = _Sessions(150, now)
    assert _page(SessionWeb(None, small, clock=lambda: now))["recent"]["partial"] is False  # all of them read
    # Nothing done yet in the week: the latest is the newest done one before it.
    old = _Sessions(30, now)
    web = SessionWeb(None, old, clock=lambda: now + 30 * 86400)
    got = _page(web)["recent"]
    assert got["hands"] == 0 and got["latest"]["id"] == next(i for i in old.ids if int(i[1:]) % 3 and int(i[1:]) % 5)


def test_recent_is_what_the_whole_list_gave_the_header_and_the_cap_shows_no_wrong_latest():
    """recent matches what the header computed from the whole list before
    pages (done sessions started in the last 7 days; the first done one),
    with far more than a page in the week. When RECENT_READ stops the walk
    before any done session, latest is None (the header shows a dash), not
    an older one, and partial says so."""
    import session_web
    from session_web import PAGE, SessionWeb
    now = 1_800_000_000.0
    store = _Sessions(session_web.RECENT_READ, now)  # every one read: the old client's whole list
    web = SessionWeb(None, store, clock=lambda: now)
    rows = [r for r in (store.read(i)[1] for i in store.ids) if int(r["id"][1:]) % 3]  # the whole list, Alice's
    week = [r for r in rows if r["state"] == "done" and datetime.datetime.fromisoformat(r["started"]).timestamp() >= now - 7 * 86400]
    assert len(week) > PAGE
    old = {"hands": sum(r["hands"] for r in week), "net_bb": sum(r["net_bb"] for r in week),
           "latest": next(({"id": r["id"], "net_bb": r["net_bb"]} for r in rows if r["state"] == "done"), None)}
    got = _page(web)["recent"]
    assert {k: got[k] for k in old} == old and got["partial"] is False

    class NotDoneFirst(_Sessions):  # the newest sessions all still playing
        def read(self, sid):
            owner, row = super().read(sid)
            return owner, {**row, "state": "running"} if self.ids.index(sid) < 10 else row

    store = NotDoneFirst(40, now)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(session_web, "RECENT_READ", 10)
        got = SessionWeb(None, store, clock=lambda: now).list("alice", __import__("types").SimpleNamespace(query_params={}))["recent"]
    assert got == {"hands": 0, "net_bb": 0, "latest": None, "partial": True}


def test_recent_counts_a_session_of_the_week_listed_after_an_older_one():
    """The list is in the order sessions were queued, which near the week's
    edge need not be their start times': one started inside the week but
    listed after one started just outside it still counts."""
    from session_web import SessionWeb
    now = 1_800_000_000.0
    edge = now - 7 * 86400

    class Inverted(_Sessions):
        def started(self, sid):
            return {"s4": edge + 5, "s2": edge - 5, "s1": edge + 1}.get(sid, super().started(sid))

    store = Inverted(5, now)  # newest first: s4 (playing? no: 4 % 5), s3 (Bob's), s2 (just before), s1 (just inside), s0
    got = _page(SessionWeb(None, store, clock=lambda: now))["recent"]
    assert got["hands"] == 200 and got["net_bb"] == 4.0 + 1.0 and got["partial"] is False


def test_the_headers_mark_names_the_servers_cap():
    """The header's mark for partial numbers says how many sessions they
    are from: the same number as RECENT_READ."""
    import re

    import session_web
    js = (Path(__file__).parent / "site" / "league.js").read_text()
    assert int(re.search(r"var READ = (\d+);", js).group(1)) == session_web.RECENT_READ


def _cut(n, now, started, done=lambda k: True, known=lambda k: True):
    """n of Alice's sessions, s<n-1> listed first: started[k] when s<k>
    started, done(k) whether it is done, known(k) whether the list keeps
    its queued time. The ids the list holds are in list order, whatever
    their starts."""
    class Cut(_Sessions):
        def started(self, sid):
            return started[int(sid[1:])]

        def owned(self, account):
            return list(self.ids), {i: self.started(i) for i in self.ids if known(int(i[1:]))}

        def read(self, sid):
            self.reads.append(sid)
            k = int(sid[1:])
            iso = session_dir.started_iso(self.started(sid))  # as the stores say it
            return {"plan": {"owner": "alice"}}, {"id": sid, "started": iso, "state": "done" if done(k) else "running",
                                                  "hands": 100, "net_bb": 1.0}
    return Cut(n, now)


def _whole(store, now):
    """recent() with every session read: what the numbers are."""
    import session_web
    from session_web import SessionWeb
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(session_web, "RECENT_READ", len(store.ids) + 1)
        return _page(SessionWeb(None, store, clock=lambda: now))["recent"]


@pytest.mark.parametrize("before", [1, 601, 30 * 86400])
def test_an_unread_session_of_the_week_behind_an_older_one_is_marked(before):
    """Queue order is not start order, by any amount: the last row read
    started `before` seconds before the week and the next, unread, a
    second inside it. Its hands are missing, and the mark says so."""
    import session_web
    from session_web import SessionWeb
    now = 1_800_000_000.0
    edge, n = now - session_web.RECENT_S, session_web.RECENT_READ + 1
    started = {k: now - 60 * (n - 1 - k) for k in range(n)}  # s<n-1> the newest
    started[1], started[0] = edge - before, edge + 1  # row 200 read, row 201 not
    store = _cut(n, now, started)
    got = _page(SessionWeb(None, store, clock=lambda: now))["recent"]
    assert _whole(_cut(n, now, started), now)["hands"] == got["hands"] + 100 and got["partial"] is True


def test_the_week_all_read_is_not_marked_and_an_unknown_start_is():
    """Every session of the week among those read: no mark, however many
    older ones were not read. A session the list has no time for (filed
    before it kept them), unread: marked."""
    import session_web
    from session_web import SessionWeb
    now = 1_800_000_000.0
    edge, n = now - session_web.RECENT_S, session_web.RECENT_READ + 50
    started = {k: edge - 1 - (49 - k) if k < 50 else now - (n - 1 - k) for k in range(n)}  # the 50 unread: before the week
    started[49] = edge - 1  # the newest unread: a second before it
    got = _page(SessionWeb(None, _cut(n, now, started), clock=lambda: now))["recent"]
    assert got["partial"] is False and got["hands"] == 100 * session_web.RECENT_READ
    got = _page(SessionWeb(None, _cut(n, now, started, known=lambda k: k != 3), clock=lambda: now))["recent"]
    assert got["partial"] is True


def test_the_mark_is_never_missing_from_numbers_short_of_the_whole():
    """Whatever the list's order, starts, states and the cap: numbers short
    of what reading every session gives are marked, and so is a latest not
    found."""
    import random
    import session_web
    from session_web import SessionWeb
    rng = random.Random(408)
    for _ in range(400):
        now = 1_800_000_000.0 + rng.choice([0, rng.random()])
        edge = now - session_web.RECENT_S
        n = rng.randint(1, 40)
        cap = rng.randint(1, 45)
        near = lambda: rng.choice([  # around the week's edge, either side, whole or not
            edge + rng.choice([-1, 0, 1]) * rng.choice([1, 2, 601, 86400]) + rng.choice([0, 0, rng.random()]),
            math.nextafter(math.floor(edge) + rng.randint(-1, 1), rng.choice([-math.inf, math.inf]))])
        started = {k: near() for k in range(n)}
        done = {k: rng.random() < 0.7 for k in range(n)}
        known = {k: rng.random() < 0.9 for k in range(n)}
        store = _cut(n, now, started, done.__getitem__, known.__getitem__)
        rng.shuffle(store.ids)  # list order: any
        whole = _whole(store, now)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(session_web, "RECENT_READ", cap)
            got = _page(SessionWeb(None, store, clock=lambda: now))["recent"]
        if not got["partial"]:
            assert got["hands"] == whole["hands"] and got["net_bb"] == whole["net_bb"]
            assert got["latest"] == whole["latest"]


def test_none_read_done_is_marked_though_the_unread_are_before_the_week():
    """The latest done session may be among those not read: marked, even
    when every one not read started before the week."""
    import session_web
    from session_web import SessionWeb
    now = 1_800_000_000.0
    edge, n = now - session_web.RECENT_S, session_web.RECENT_READ + 1
    started = {k: now - (n - 1 - k) for k in range(n)}
    started[0] = edge - 86400  # the one not read: before the week, and done
    store = _cut(n, now, started, done=lambda k: k == 0)
    got = _page(SessionWeb(None, store, clock=lambda: now))["recent"]
    assert got["latest"] is None and got["partial"] is True and _whole(store, now)["latest"] == {"id": "s0", "net_bb": 1.0}


@pytest.mark.parametrize("now", [1_800_000_000.0, 1_800_000_000.25])
def test_an_unread_start_just_short_of_a_second_is_judged_as_its_row_would_be(now):
    """A start a hair below a whole second reads, in its row, as that
    second (the microsecond rounds up). Unread at the week's edge, it is
    judged the same way: its hands are counted by a full read, so marked."""
    import session_web
    from session_web import SessionWeb
    n = session_web.RECENT_READ + 1
    edge = math.ceil(now - session_web.RECENT_S)
    started = {k: now - (n - 1 - k) for k in range(n)}
    started[1], started[0] = edge - 3600, math.nextafter(edge, -math.inf)  # the read one before the week; the unread one at its edge
    got = _page(SessionWeb(None, _cut(n, now, started), clock=lambda: now))["recent"]
    whole = _whole(_cut(n, now, started), now)
    assert whole["hands"] == got["hands"] + 100 and got["partial"] is True


@pytest.fixture(params=["dir", "cloud"])
def defense_site(request, serve_asgi, free_port, monkeypatch, tmp_path):
    """Alice's Lightweight session, in which Bob's version Badger defends."""
    from test_session_store import directory, file_all
    store = MemoryStore()
    d = directory(tmp_path, "alices", f"github:{USER_A['id']}", {"Badger": f"github:{USER_B['id']}"})
    if request.param == "dir":
        monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    else:
        import session_blobs
        blobs = session_blobs.MemoryBlobs()
        file_all(asyncio.run, store, blobs, d)
        monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
        monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
        monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as s:
        yield s



@pytest.fixture(params=[(p, k) for p in ("dir", "cloud") for k in ("unseated", "idle")], ids=lambda p: "-".join(p))
def unseated_site(request, serve_asgi, free_port, monkeypatch, tmp_path):
    """Alice's Lightweight session, in whose plan Bob's version Pangolin is
    drawn but no table seats it (unseated), or a table seats it and plays
    no hand with it (idle)."""
    from test_session_store import directory, file_all
    store = MemoryStore()
    where, how = request.param
    d = directory(tmp_path, "alices", f"github:{USER_A['id']}", **{how: {"Pangolin": f"github:{USER_B['id']}"}})
    if where == "dir":
        monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    else:
        import session_blobs
        blobs = session_blobs.MemoryBlobs()
        file_all(asyncio.run, store, blobs, d)
        monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
        monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
        monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    with _site(serve_asgi, free_port, store) as s:
        yield s, store


@pytest.mark.asyncio
async def test_a_coach_whose_version_never_played_sees_nothing_of_the_session(unseated_site):
    """Games are visible to the coaches whose bots played in them: Bob's
    version is in the plan's pool but sat at no table, so the session is
    not in his list, and its page, boards and hand logs are 404 to him,
    even with its id in his account's list (as the filing puts it)."""
    site, store = unseated_site
    from session_queue import ACCOUNTS
    bob_id = f"github:{USER_B['id']}"
    listed = await store.get(ACCOUNTS, bob_id)
    if listed is not None:  # the cloud filing indexes every pool account: the reads must still refuse
        assert "alices" in json.dumps(listed)
    async with site.browser(USER_B) as bob:
        assert (await bob.get("/table/sessions/api/list")).json()["sessions"] == []
        assert (await bob.get("/table/sessions/api/s/alices")).status_code == 404
        assert (await bob.get("/table/sessions/api/s/alices/stats")).status_code == 404
        assert (await bob.get("/table/sessions/api/s/alices/stats?seat=Pangolin")).status_code == 404
        assert (await bob.get("/table/sessions/api/s/alices/hands.jsonl.gz")).status_code == 404
        assert (await bob.get("/table/sessions/api/s/alices/hands.sqlite")).status_code == 404
    async with site.browser(USER_A) as alice:
        assert (await alice.get("/table/sessions/api/s/alices")).status_code == 200


@pytest.fixture(params=[(p, k) for p in ("dir", "cloud") for k in ("playing", "done")], ids=lambda p: "-".join(p))
def seeded_site(request, serve_asgi, free_port, monkeypatch, tmp_path):
    """Alice's Lightweight session, Bob's version Badger defending, with a
    plan seed long enough to look for; playing (no result, its tables'
    records not their last) or done."""
    from test_session_store import directory, file_all
    store = MemoryStore()
    where, how = request.param
    d = directory(tmp_path, "alices", f"github:{USER_A['id']}", {"Badger": f"github:{USER_B['id']}"}, seed="16045690984833335023")
    if where == "dir":
        if how == "playing":
            (d / "result.json").unlink()
            for f in d.glob("tables/*.json"):
                f.write_text(json.dumps({**json.loads(f.read_text()), "state": "running"}) + "\n")
        monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    else:
        import session_blobs
        blobs = session_blobs.MemoryBlobs()
        file_all(asyncio.run, store, blobs, d, **({"playing": True, "last": False} if how == "playing" else {}))
        monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
        monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
        monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: blobs)
    plan = json.loads((d / "plan.json").read_text())
    seeds = {plan["seed"], *(t["seed"] for t in plan["table"])}
    seeds |= {json.loads(f.read_text())["table_seed"] for f in d.glob("tables/*.json")}
    with _site(serve_asgi, free_port, store) as s:
        yield s, how, seeds


@pytest.mark.asyncio
async def test_no_seed_in_anything_the_owner_or_a_defender_reads(seeded_site):
    """A seed gives every card still to be dealt (the deck stream): the
    plan's seed, each table's in the plan and in its record are in no
    response the owner or a defending coach can read, while the session
    plays or after it is done."""
    site, how, seeds = seeded_site
    assert len(seeds) == 3 and all(len(x) >= 18 for x in seeds)
    for user, seat in ((USER_A, "Jaguar"), (USER_B, "Badger")):
        async with site.browser(user) as b:
            page = (await b.get("/table/sessions/api/s/alices")).json()
            assert (page["session"]["state"] == "done") == (how == "done"), page["session"]["state"]
            assert page["session"]["tables"] and page["session"]["plan"]["table"]  # the fields are there, less their seeds
            for path in ("/table/sessions/api/list", "/table/sessions/api/s/alices", "/table/sessions/api/s/alices/stats",
                         f"/table/sessions/api/s/alices/stats?seat={seat}", "/table/sessions/api/s/alices/hands.jsonl.gz",
                         "/table/sessions/api/s/alices/hands.sqlite"):
                r = await b.get(path)
                body = gzip.decompress(r.content) if path.endswith(".gz") else r.content
                assert r.status_code == 200, (user["login"], path)
                assert not [x for x in seeds if x.encode() in body], (user["login"], path)


@pytest.mark.asyncio
async def test_a_live_answer_carries_no_tables_own_boards(seeded_site):
    """While the session plays its page shows only the chips chart, which
    has a line a table: its boards come without by_table (each table's
    own boards), from the owner's seat or a defender's, in both stores;
    once it is done they come with them."""
    site, how, _ = seeded_site
    for user, seat in ((USER_A, "Jaguar"), (USER_B, "Badger")):
        async with site.browser(user) as b:
            st = (await b.get(f"/table/sessions/api/s/alices/stats?seat={seat}")).json()
            assert st["hands"] > 0 and st["chips"]["tables"], (user["login"], sorted(st))
            if how == "playing":
                assert "by_table" not in st, (user["login"], sorted(st))
            else:
                assert sorted(st["by_table"]) == sorted(st["chips"]["tables"]) and len(st["by_table"]) == 2, (user["login"], sorted(st))
    assert session_dir.shown({"hands": 1, "by_table": {}}, "ending") == {"hands": 1}  # finishing: still live


def test_another_coachs_raw_output_and_first_error_are_left_out_of_the_tables():
    """A bot's raw output, first error and fault detail are its coach's: the owner keeps
    its challenger's and the house fish's but not a defending coach's; a
    defending coach keeps its own version's but not the challenger's or
    another coach's."""
    from session_web import public_tables
    diag = {"output": "printed", "first_error": "oops", "fault": "trap: unreachable; last words: secret"}
    s = {"plan": {"owner": "github:1", "challenger": {"name": "Jaguar"},
                  "pool": [{"name": "Badger", "account": "github:2"}, {"name": "Okapi", "account": "github:3"}, {"name": "Bass"}]},
         "tables": [{"table": 0, "entries": [{"name": n, "net": 0, **diag} for n in ("Jaguar", "Badger", "Okapi", "Bass")]}]}

    def kept(account):
        return {e["name"] for e in public_tables(s, account)[0]["entries"] if "output" in e or "first_error" in e}
    assert kept("github:1") == {"Jaguar", "Bass"}
    assert kept("github:2") == {"Badger", "Bass"}
    assert all(e["net"] == 0 for e in public_tables(s, "github:2")[0]["entries"])  # only the diagnostics go
    faults = {e["name"]: e["fault"] for e in public_tables(s, "github:1")[0]["entries"]}
    assert faults["Jaguar"] == faults["Bass"] == diag["fault"]  # its own coach's and the fish's: the detail
    assert faults["Badger"] == faults["Okapi"] != diag["fault"] and "secret" not in faults["Okapi"]  # stood up, said generically
    assert "output" in s["tables"][0]["entries"][1]  # the stored records are not changed
    s["tables"][0]["error"] = "session: hand 3, seat 1: Badger's secret"
    assert public_tables(s, "github:2")[0]["error"] != s["tables"][0]["error"]  # Jaguar and Okapi sat there
    assert public_tables(s, "github:1")[0]["error"] != s["tables"][0]["error"]  # Badger and Okapi
    s["plan"]["pool"] = [{"name": "Bass"}]  # only the owner's bot and house fish: the owner reads the text
    s["tables"][0]["entries"] = [e for e in s["tables"][0]["entries"] if e["name"] in ("Jaguar", "Bass")]
    assert public_tables(s, "github:1")[0]["error"] == "session: hand 3, seat 1: Badger's secret"

def _badger(table_dir):
    """Badger's hands and net in the fixture's records, as a defense row counts them."""
    hands = net = 0
    for f in sorted(table_dir.glob("*.json")):
        for e in json.loads(f.read_text())["entries"]:
            if e["name"] == "Badger" and e["to"] >= e["from"]:
                hands, net = hands + e["to"] - e["from"] + 1, net + e["net"]
    return hands, round(net / 100, 2)


@pytest.mark.asyncio
async def test_a_defending_coach_sees_the_session_from_its_versions_seat(defense_site):
    """Bob's version defends in Alice's session: it is in Bob's list,
    marked defense, with Badger's hands and net (and in his header's week);
    its page, its boards from Badger's seat and its hand logs are his to
    read; a seat not his is refused; Alice's row and header are as they were."""
    hands, net = _badger(FIXTURE / "tables")
    result = json.loads((FIXTURE / "result.json").read_text())
    async with defense_site.browser(USER_A) as alice:
        mine = (await alice.get("/table/sessions/api/list")).json()
        assert mine["sessions"][0]["net_bb"] == result["net_bb"] and "defense" not in mine["sessions"][0]
        a_stats = (await alice.get("/table/sessions/api/s/alices/stats")).json()
        one = (await alice.get("/table/sessions/api/s/alices")).json()
        assert one["seats"] == ["Jaguar"] and one["defense"] is False
        assert not any("account" in e for e in one["session"]["plan"]["pool"])  # Bob's account is not in Alice's JSON
    async with defense_site.browser(USER_B) as bob:
        listed = (await bob.get("/table/sessions/api/list")).json()
        row = listed["sessions"][0]
        assert row["id"] == "alices" and row["defense"] is True and row["seats"] == ["Badger"]
        assert (row["hands"], row["net_bb"]) == (hands, net) and hands > 0 and net != result["net_bb"]
        one = (await bob.get("/table/sessions/api/s/alices")).json()
        assert one["seats"] == ["Badger"] and one["defense"] is True and one["row"] == row
        st = (await bob.get("/table/sessions/api/s/alices/stats")).json()
        assert st == (await bob.get("/table/sessions/api/s/alices/stats?seat=Badger")).json()
        # From Badger's seat: the challenger is an opponent. (The fixture is from before one coach a table, so
        # Badger sits twice at table 1: the other copy is an opponent too, as a second copy of a house bot is.)
        assert "Jaguar" in {o["name"] for o in st["opponents"]} and st != a_stats
        for seat in ("Jaguar", "Cheetah", "nobody"):
            assert (await bob.get(f"/table/sessions/api/s/alices/stats?seat={seat}")).status_code == 404, seat
        r = await bob.get("/table/sessions/api/s/alices/hands.jsonl.gz")
        assert r.status_code == 200 and gzip.decompress(r.content)  # all seats' cards: the same file as Alice's
        assert (await bob.get("/table/sessions/api/s/alices/hands.sqlite")).status_code == 200
        token = (await bob.post("/table/api/token", json={"label": "bobs"})).json()["token"]
    async with httpx2.AsyncClient(base_url=defense_site.base, timeout=10) as http:  # Bob's program reads what Bob's page does
        auth = {"Authorization": f"Bearer {token}"}
        assert (await http.get("/table/sessions/api/s/alices", headers=auth)).json() == one
        assert (await http.get("/table/sessions/api/s/alices/stats", headers=auth)).json() == st
        assert (await http.get("/table/sessions/api/s/alices/stats?seat=Jaguar", headers=auth)).status_code == 404


def test_a_defense_moves_the_defenders_week_and_not_the_challengers(tmp_path):
    """League defenses count toward a defending coach's header (its
    versions' hands and net); the challenger's week is its own as before."""
    from types import SimpleNamespace
    from session_dir import SessionDir
    from session_web import SessionWeb, _start
    from test_session_store import directory
    directory(tmp_path, "alices", "alice", {"Badger": "bob"})
    store = SessionDir(tmp_path)
    started = _start(store.read("alices")[1]["started"])
    hands, net = _badger(FIXTURE / "tables")
    result = json.loads((FIXTURE / "result.json").read_text())
    for when, bobs, alices in ((started + 60, (hands, net), (result["hands"], result["net_bb"])),
                               (started + 8 * 86400, (0, 0.0), (0, 0.0))):  # a week on: in neither
        web = SessionWeb(None, store, clock=lambda: when)
        for who, want in (("bob", bobs), ("alice", alices)):
            got = web.list(who, SimpleNamespace(query_params={}))["recent"]
            assert (got["hands"], got["net_bb"]) == want and got["partial"] is False, (who, when)
    assert web.list("carol", SimpleNamespace(query_params={}))["sessions"] == []  # no part in it: not listed


def test_a_version_drawn_that_never_sat_has_no_hands():
    from session_dir import defense_row
    s = {"id": "s", "state": "done", "started": "2026-01-01T00:00:00+00:00", "plan": {"challenger": {"name": "c"}},
         "tables": [{"table": 0, "hands": 9, "entries": [{"name": "late", "from": 10, "to": 9, "net": 0},
                                                         {"name": "sat", "from": 1, "to": 9, "net": 300}]}],
         "result": None, "progress": 1, "compute": {"jobs": 0, "waves": 0, "runtime": 0, "total": 0, "total_bound": 0}}
    assert (defense_row(s, ["late"])["hands"], defense_row(s, ["sat", "late"])["hands"]) == (0, 9)


@pytest.mark.asyncio
async def test_no_other_account_id_in_anything_a_defender_or_the_owner_reads(defense_site):
    """Every response each side can read, whole, names no other account:
    Bob's (defending) page, list, stats, stats?seat= and hand logs carry no
    Alice id, and Alice's none of Bob's."""
    alice, bob = f"github:{USER_A['id']}", f"github:{USER_B['id']}"
    for user, other, seat in ((USER_B, alice, "Badger"), (USER_A, bob, "Jaguar")):
        async with defense_site.browser(user) as b:
            for path in ("/table/sessions/api/list", "/table/sessions/api/s/alices", "/table/sessions/api/s/alices/stats",
                         f"/table/sessions/api/s/alices/stats?seat={seat}", "/table/sessions/api/s/alices/hands.jsonl.gz",
                         "/table/sessions/api/s/alices/hands.sqlite"):
                r = await b.get(path)
                body = gzip.decompress(r.content) if path.endswith(".gz") else r.content
                assert r.status_code == 200 and other.encode() not in body, (user["login"], path)


SDK_REPORT = Path(__file__).parent.parent / "poker" / "engine" / "sdk" / "testdata" / "report"


ROW_READ = ("challenger", "tables", "hands", "net_bb", "bb_per_100", "se_bb_per_100", "place", "players", "opponents")


def _sdk_reads(one: dict, stats: dict) -> dict:
    """What the SDK's SessionReport reads of a session's two answers
    (poker/engine/sdk/report.go): the rest of them it ignores."""
    s = one["session"]
    return {"one": {"session": {"id": s["id"], "state": s["state"], "compute": {"stop": s["compute"].get("stop")}},
                    "log": one["log"], "row": {k: one["row"][k] for k in ROW_READ}, "seats": one["seats"], "defense": one["defense"],
                    "stops": {"session": one["stops"]["session"]}},
            "stats": {"hands": stats["hands"], "you": stats["you"], "opponents": stats["opponents"]}}


@pytest.mark.asyncio
async def test_the_sdks_report_testdata_is_what_the_server_answers(sessions_site):
    """The SDK's report test (sdk/report_test.go) reads sdk/testdata/report:
    it must be what this server answers a program token for the fixture,
    so the two can't drift apart. OBGL_WRITE_SDK_TESTDATA=1 writes it."""
    async with sessions_site.browser(USER_A) as alice:
        token = (await alice.post("/table/api/token", json={"label": "sdk"})).json()["token"]
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        got = _sdk_reads((await http.get("/table/sessions/api/s/alices", headers=auth)).json(),
                         (await http.get("/table/sessions/api/s/alices/stats", headers=auth)).json())
    if os.environ.get("OBGL_WRITE_SDK_TESTDATA") == "1":
        SDK_REPORT.mkdir(parents=True, exist_ok=True)
        for name, body in got.items():
            (SDK_REPORT / f"{name}.json").write_text(json.dumps(body, indent=1, ensure_ascii=False) + "\n")
    for name, body in got.items():
        assert json.loads((SDK_REPORT / f"{name}.json").read_text()) == body, name


@pytest.mark.asyncio
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_the_sdks_bot_report_prints_a_session_of_its_accounts(sessions_site, tmp_path):
    """`go run ./sdk/cmd/bot report`, as a coach's agent runs it after a
    submit: the result and each opponent in plain lines, from this server;
    another account's session is no session; -log adds the log."""
    import subprocess
    import anyio.to_thread

    engine = Path(__file__).parent.parent / "poker" / "engine"
    built = subprocess.run(["go", "build", "-o", str(tmp_path / "bot"), "./sdk/cmd/bot"], cwd=engine,
                           capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    async with sessions_site.browser(USER_A) as alice:
        token = (await alice.post("/table/api/token", json={"label": "agent"})).json()["token"]
    env = {**os.environ, "OBGL_TABLE": f"{sessions_site.base}/table/", "OBGL_TOKEN": token}

    def bot(*args):
        return subprocess.run([str(tmp_path / "bot"), *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)

    result = json.loads((FIXTURE / "result.json").read_text())
    done = await anyio.to_thread.run_sync(lambda: bot("report", "alices"))
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert lines[0] == "session alices (Jaguar): done, 2 tables", lines
    assert lines[1].startswith(f"{result['hands']} hands, {result['net_bb']:+.1f} bb, {result['bb_per_100']:+.1f} bb/100 \u00b1 "), lines
    assert [line.split(":")[0] for line in lines if line.startswith("vs ")] == ["vs Anglerfish (x2)", "vs Badger (x2)", "vs Cheetah (x2)"], lines
    done = await anyio.to_thread.run_sync(lambda: bot("report", "-log", "alices"))
    assert done.returncode == 0 and done.stdout.splitlines()[:len(lines)] == lines and "log: Plan: 2 tables" in done.stdout
    done = await anyio.to_thread.run_sync(lambda: bot("report", "bobs"))
    assert done.returncode == 1 and "no such session" in done.stderr, done.stdout + done.stderr


@pytest.fixture(params=["beginner", "league"])
def queued_site(request, sessionplan, serve_asgi, free_port, monkeypatch):
    """A session just filed by the queue as staging files one: an open plan
    drawn by the real sessionplan, whose tables are drawn wave by wave, so
    its plan's table is null until the end (Go's nil slice). Beginner: Alice's
    against house bots; league: Alice's League version against Bob's
    defending version and house bots."""
    import dataclasses
    import session_blobs
    from test_session_queue import MINE, POOL, queue
    store = MemoryStore()
    asyncio.run(store.put("credits", f"github:{USER_A['id']}", {"balance": 1000, "day": "2026-12-08"}))
    mine, pool = MINE, POOL
    if request.param == "league":
        mine = dataclasses.replace(MINE, division="league")
        house = [dataclasses.replace(POOL[1], name=n) for n in ("Orca", "Perch", "Pike", "Trout", "Carp")]
        pool = [dataclasses.replace(POOL[0], account=f"github:{USER_B['id']}", version=1), *house]
    ix = asyncio.run(queue(sessionplan, store).add(f"github:{USER_A['id']}", mine, pool, session_id="s-q"))
    assert ix["plan"]["table"] is None and ix["state"] == "queued"  # the case: as staging files it
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())
    with _site(serve_asgi, free_port, store) as s:
        yield s, request.param


@pytest.mark.asyncio
async def test_a_session_whose_tables_are_drawn_as_it_plays_reads(queued_site):
    """A session run in waves is filed with no tables in its plan (table:
    null): its page, its list row and its boards read as a session waiting
    for its tables, for its owner; no 500. (A League one's defending
    coach reads nothing of it until their version sits at a table.)"""
    site, division = queued_site
    if division == "league":  # Bob's version defends, but has sat at no table yet: nothing of the session is his to read
        async with site.browser(USER_B) as b:
            assert (await b.get("/table/sessions/api/s/s-q")).status_code == 404
    for user in (USER_A,):
        async with site.browser(user) as b:
            r = await b.get("/table/sessions/api/s/s-q")
            assert r.status_code == 200, (user["login"], r.text)
            s = r.json()["session"]
            assert s["state"] in ("queued", "running") and s["tables"] == [] and not s["plan"].get("table"), s
            assert "seed" not in s["plan"]
            rows = (await b.get("/table/sessions/api/list")).json()
            assert [x["id"] for x in rows["sessions"]] == ["s-q"] and rows["sessions"][0]["state"] == s["state"], rows
            assert (await b.get("/table/sessions/s-q")).status_code == 200


@pytest.fixture
def open_done_site(serve_asgi, free_port, monkeypatch):
    """The fixture session played to its end as an open one (Open: table
    null in its plan, as staging files every session run in waves), its
    tables' messages filed by the worker, served from that store."""
    import session_blobs
    from test_session_worker import World, tables_messages
    w = World(stop="target")
    assert [w.send(m).status for m in tables_messages()] == ["filed"] * len(tables_messages())
    assert w.index()["plan"]["table"] is None and w.index()["state"] == "done"
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: w.blobs)
    with _site(serve_asgi, free_port, w.open()) as site:
        yield site


@pytest.mark.asyncio
async def test_an_open_session_played_to_the_end_shows_its_tables_results_and_hand_logs(open_done_site):
    """An open session (table null in its plan, as staging files every
    session run in waves) whose tables played and filed their records:
    its page has every table's record (hands, nets, how it stopped), the
    result and the boards, and its owner downloads its hand logs. The
    same results as the session played as a fixed plan."""
    from test_session_open import FIXED_RESULT
    from test_session_worker import SID, TABLES
    site = open_done_site
    want = [json.loads((FIXTURE / "tables" / f"{t}.json").read_text()) for t in range(TABLES)]
    async with site.browser(USER_A) as alice:
        r = await alice.get(f"/table/sessions/api/s/{SID}")
        assert r.status_code == 200, r.text
        page = r.json()
        s = page["session"]
        assert s["state"] == "done" and s["plan"]["table"] is None and s["plan"]["tables"] == 0
        assert [t["table"] for t in s["tables"]] == list(range(TABLES))
        for got, rec in zip(s["tables"], want):
            assert got["hands"] == rec["hands"] > 0 and got["stop_reason"] == rec["stop_reason"]
            assert [(e["name"], e["net"]) for e in got["entries"]] == [(e["name"], e["net"]) for e in rec["entries"]]
            assert "table_seed" not in got
        assert s["result"]["hands"] == FIXED_RESULT["hands"] and s["result"]["table"] == FIXED_RESULT["table"]
        assert page["row"]["state"] == "done" and page["row"]["hands"] == FIXED_RESULT["hands"]
        st = await alice.get(f"/table/sessions/api/s/{SID}/stats")
        assert st.status_code == 200 and st.json(), st.text
        h = await alice.get(f"/table/sessions/api/s/{SID}/hands.jsonl.gz")
        assert h.status_code == 200, h.text
        logs = b"".join((FIXTURE / "hands" / f"{t}.jsonl").read_bytes() for t in range(TABLES))
        assert gzip.decompress(h.content) == logs
        assert (await alice.get(f"/table/sessions/{SID}")).status_code == 200
