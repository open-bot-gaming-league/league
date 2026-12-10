"""The session pages at /table/sessions/ (session_web.SessionWeb): an
account's sessions, read from a session directory, behind the table's
sign-in.

    python -m pytest mcp/test_session_web.py -q
"""

import asyncio
import gzip
import datetime
import json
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
            assert r.status_code == 401 and r.json()["signIn"].startswith("/table/signin"), path
        assert (await http.get("/table/sessions/static/sessions.js")).status_code == 200
        for path in ("/table/sessions/static/nothing.js", "/table/sessions/static/..%2Fsession_web.py"):
            assert (await http.get(path)).status_code == 404, path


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
        assert (await alice.get("/table/site/api/header")).json()["nav"]["sessions"] is True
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
async def test_a_program_token_is_refused(sessions_site):
    async with sessions_site.browser(USER_A) as alice:
        r = await alice.post("/table/api/token", json={"label": "mine"})
        token = r.json()["token"]
    async with httpx2.AsyncClient(base_url=sessions_site.base, timeout=10) as http:
        for path in ("/table/sessions/api/list", "/table/sessions/api/s/alices", "/table/sessions/api/s/alices/stats"):
            r = await http.get(path, headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 403, path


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
            stats = (await alice.get("/table/sessions/api/s/alices/stats")).json()  # the report outlives its logs
            assert stats["hands"] == json.loads((FIXTURE / "result.json").read_text())["hands"]


def test_both_session_sources_refuse_to_start(monkeypatch, tmp_path):
    import session_blobs
    from conftest import league_app

    monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())
    with pytest.raises(SystemExit, match="set one"):
        league_app("http://127.0.0.1:1", "http://127.0.0.1:2", MemoryStore(), None, None)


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
            try:
                r = await alice.get("/table/sessions/api/s/alices/hands.jsonl.gz")
            except httpx2.HTTPError:
                return  # cut off
            with pytest.raises(Exception):  # or a body that is not a whole gzip file
                gzip.decompress(r.content)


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
    assert got["row"] == {"id": "x"} and got["session"] is s and reads == ["x"]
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
        return list(self.ids)  # as a store's list may hold ids whose read says another owner

    def read(self, sid):
        self.reads.append(sid)
        k = int(sid[1:])
        iso = datetime.datetime.fromtimestamp(self.started(sid), datetime.UTC).isoformat()
        row = {"id": sid, "started": iso, "state": "running" if k % 5 == 0 else "done", "hands": 100, "net_bb": float(k)}
        return {"plan": {"owner": "bob" if k % 3 == 0 else "alice"}}, row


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
    assert len(set(store.reads)) == session_web.RECENT_READ and got["partial"]  # 400 sessions: the newest 200 read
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
