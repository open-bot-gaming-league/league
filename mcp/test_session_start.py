"""session_start.py: a signed-in coach starts a session for one of their
bots, from the browser (POST /table/sessions/api/new) or their agent (the
start_session tool), against the house pool; the plan is drawn by the real
sessionplan. The route's Pub/Sub case runs against an emulator
(PUBSUB_EMULATOR_HOST) and skips without one.
"""

import asyncio
import dataclasses
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import oauth_testing as ot
from bot_files import LocalFiles, native_key
from bot_check import HEADS_UP, RING, LocalCheck
from bots import Bots, Limits
from conftest import USER_A, USER_B, Wiring, _site
from oauth.store import MemoryStore
from session_queue import Conflict, GoPlanner, QueueError, Seat, SessionQueue, data_sha
import session_run
import session_start
from session_start import SessionStarter, load_pool, staging, session_starter_from_env
from test_bots import WASM, submit as _submit
from test_session_queue import Ran, sessionplan  # noqa: F401  (the fixture)

ME = f"github:{USER_A['id']}"
ANIMAL_PEAK, NEURAL_PEAK = 10551296, 51904512  # as the image's pool file has them
DATA = {"config.json": b'{"style": "tight"}', "w/weights.bin": b"\x01" * 1000}


@pytest.fixture
def pool_file(tmp_path):
    """A pool file like the image's: a module shared by two bots with their
    own data, one with no data; with peaks, or (peaks=False) without."""
    def make(peaks=True):
        root = tmp_path / ("pool" if peaks else "nopeaks")
        (root / "ring").mkdir(parents=True, exist_ok=True)
        (root / "ring" / "tgen.wasm").write_bytes(b"\0asm\x01\0\0\0tgen")
        (root / "ring" / "plain.wasm").write_bytes(b"\0asm\x01\0\0\0plain")
        for animal in ("badger", "jaguar"):
            (root / "animals" / animal).mkdir(parents=True, exist_ok=True)
            (root / "animals" / animal / "config.json").write_text(json.dumps({"animal": animal}))
        bots = [{"name": "Badger", "module": "ring/tgen.wasm", "data": "animals/badger", "peak_bytes": ANIMAL_PEAK},
                {"name": "Jaguar", "module": "ring/tgen.wasm", "data": "animals/jaguar", "peak_bytes": ANIMAL_PEAK},
                {"name": "Plain", "module": "ring/plain.wasm", "peak_bytes": NEURAL_PEAK}]
        if not peaks:
            for b in bots:
                b.pop("peak_bytes")
        (root / "pool.json").write_text(json.dumps({"bots": bots}))
        return str(root / "pool.json")
    return make



async def submit(*args, division="beginner", **kw):
    """test_bots.submit, a Beginner version unless said: a Practice or
    League version draws from the Lightweight pool, which test_division_pool
    starts."""
    return await _submit(*args, division=division, **kw)

def _bots(store, tmp_path, said):
    return Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), LocalCheck(lambda wasm: said), Limits())


async def _filed_before(store, tmp_path, abi="absent"):
    """A version filed before the league took six-seat bots only: as one
    filed now, its ABI rewritten (abi) or left out ("absent": before
    versions had one)."""
    await submit(_bots(store, tmp_path, RING), ME)

    def old(entry):
        entry = {k: v for k, v in entry.items() if k != "abi"}
        return entry if abi == "absent" else {**entry, "abi": abi}
    await store.update("account-bots", ME, lambda i: {**i, "versions": [old(v) for v in i["versions"]]})


def _starter(sessionplan, store, bots, pool, ran, **kw):
    q = SessionQueue(store, GoPlanner(sessionplan), ran.runner(store, **kw))
    return SessionStarter(q, bots, "tmg-bots", load_pool(pool, "tmg-bots"))


def test_the_images_pool_has_a_peak_for_every_bot_and_files_the_image_makes():
    """deploy/cloudrun/session-pool.json: every bot has its measured peak
    (without one, no session fits the job), and its module and data are
    what the Dockerfile puts at those paths under /app."""
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(repo, "deploy", "cloudrun", "session-pool.json"), encoding="utf-8") as f:
        bots = json.load(f)["bots"]
    with open(os.path.join(repo, "deploy", "cloudrun", "Dockerfile"), encoding="utf-8") as f:
        dockerfile = f.read()
    with open(os.path.join(repo, "deploy", "local", "ring-data.sha256"), encoding="utf-8") as f:
        staged = f.read()
    assert len({b["name"] for b in bots}) == len(bots) == 5  # one per defender's chair: every table seats them all
    for b in bots:
        assert b["peak_bytes"] > 0, b
        module = b["module"].removeprefix("arena/ring/")
        assert f"-o /out/ring/{module} " in dockerfile and "COPY --from=guestbuilder /out/ring/ ./arena/ring/" in dockerfile, b
        if "data" in b:
            assert b["data"].startswith("table/data/") and f" {b['data'].removeprefix('table/data/')}/" in staged, b


def test_the_pool_is_hashed_and_staged_by_sha(pool_file):
    pool = load_pool(pool_file(), "tmg-bots")
    badger, jaguar, plain = pool
    assert badger.module_sha == jaguar.module_sha and badger.module_url == f"gs://tmg-bots/house/{badger.module_sha}"
    assert badger.data_sha != jaguar.data_sha and list(badger.data_files) == ["config.json"]
    assert badger.data_sha == data_sha([{"path": "config.json", "size": badger.data_bytes,
                                         "sha256": badger.data_files["config.json"].rsplit("/", 1)[1]}])
    assert plain.data_sha == "" and plain.data_files == {} and plain.peak_bytes == NEURAL_PEAK
    staged = staging(pool_file(), "tmg-bots")  # each file once: the shared module once
    assert len(staged) == 4 and len({gs for _, gs in staged}) == 4 and all(f.is_file() for f, _ in staged)


@pytest.mark.asyncio
async def test_a_six_seat_bot_is_queued_as_the_bots_bucket_keeps_it(sessionplan, pool_file, tmp_path):
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    started = await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot")
    assert started["state"] == "queued"
    msg = ran.requests[0]
    ch = msg["plan"]["challenger"]
    v = (await bots.list(ME))["bots"][0]
    assert ch["name"] == "mybot v1" and ch["module_sha"] == v["wasm"]["sha256"]
    assert msg["modules"][ch["module_sha"]] == f"gs://tmg-bots/bots/{ME}/{v['wasm']['sha256']}"
    files = msg["data"][ch["data_sha"]]
    assert sorted(files) == sorted(DATA) and all(u.startswith(f"gs://tmg-bots/bots/{ME}/") for u in files.values())
    assert {e["name"] for e in msg["plan"]["pool"]} == {"Badger", "Jaguar", "Plain"}
    assert (await store.get("sessions", started["session"]))["owner"] == ME
    assert msg["native"] == {}  # no artifact made of its module: the job compiles it


@pytest.mark.asyncio
async def test_the_challengers_artifact_is_given_when_the_league_made_one(sessionplan, pool_file, tmp_path):
    """A version whose module the league compiled when it checked it has
    its artifact's place in the plan message, under its module's sha; the
    house bots have none there (the image has theirs)."""
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    bots.checker.precompile = lambda wasm: b"native " + wasm
    await submit(bots, ME, data=DATA)
    await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot")
    msg = ran.requests[0]
    sha = msg["plan"]["challenger"]["module_sha"]
    assert msg["native"] == {sha: f"gs://tmg-bots/{native_key(ME, sha)}"}


@pytest.mark.asyncio
async def test_a_failed_look_for_the_artifact_queues_the_session_without_it(sessionplan, pool_file, tmp_path, caplog):
    """The artifact only makes the start faster: if whether it is there
    cannot be read, the session is queued without it (the job compiles the
    bot), and that is logged."""
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    bots.checker.precompile = lambda wasm: b"native " + wasm
    await submit(bots, ME, data=DATA)
    size = bots.files.size
    bots.files.size = lambda key: (_ for _ in ()).throw(OSError("storage said 503")) if key.endswith(".native") else size(key)
    started = await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot")
    assert started["state"] == "queued" and ran.requests[0]["native"] == {}
    assert any("could not be read; queued without it" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_only_the_challenger_has_an_artifact_of_the_leagues(sessionplan, pool_file, tmp_path):
    store = MemoryStore()
    pool = load_pool(pool_file(), "tmg-bots")
    me = dataclasses.replace(pool[0], name="mine", native_url="gs://tmg-bots/bots/x/y.native")
    q = SessionQueue(store, GoPlanner(sessionplan), Ran().runner(store))
    with pytest.raises(QueueError, match="only the challenger"):
        await q.add(ME, pool[1], [me, *pool[2:]])
    with pytest.raises(QueueError, match="only the challenger"):
        await q.add(ME, dataclasses.replace(me, native_url="https://elsewhere/y.native"), pool[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("measured, reserved", [(44 << 20, 256 << 20), (300 << 20, 600 << 20), (900 << 20, (1 << 30) - 1018),
                                                ("it stopped in the check (trap: x)", (1 << 30) - 1018), (None, (1 << 30) - 1018)])
async def test_a_version_measured_at_its_check_is_reserved_from_its_peak(sessionplan, pool_file, tmp_path, measured, reserved):
    """A version whose memory was measured when it was checked is reserved
    from its peak (twice it, at least 256 MiB); one not measured (it has no
    peak, or versions are not measured here), or whose twice would pass
    it, has all a seat (1 GiB) leaves beside its 1,018 bytes of data. The
    measurement is given the module and its data as files in a folder."""
    seen = []

    def measure(wasm, folder):
        seen.append((wasm, {os.path.relpath(os.path.join(d, f), folder): open(os.path.join(d, f), "rb").read()
                            for d, _, fs in os.walk(folder) for f in fs}))
        return measured

    store, ran = MemoryStore(), Ran()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), LocalCheck(lambda wasm: 2, measure=None if measured is None else measure),
                Limits())
    await submit(bots, ME, data=DATA)
    v = (await bots.list(ME))["bots"][0]
    started = await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot")
    plan = ran.requests[0]["plan"]
    assert started["state"] == "queued" and plan["challenger"]["memory_bytes"] == reserved
    if measured is None:
        assert "memory_bytes" not in v and "memory_unmeasured" not in v
        return
    assert len(seen) == 1 and seen[0][1] == DATA and seen[0][0].startswith(b"\0asm")
    assert v.get("memory_bytes") == (measured if isinstance(measured, int) else None)
    assert v.get("memory_unmeasured") == (measured if isinstance(measured, str) else None)


@pytest.mark.asyncio
async def test_a_bot_seen_to_outgrow_its_peak_is_reserved_from_what_it_used(sessionplan, pool_file, tmp_path):
    """bot-peaks (a session saw it outgrow its seat) raises the peak its
    reservation is made from; a lower one there does not lower it."""
    store, ran = MemoryStore(), Ran()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), LocalCheck(lambda wasm: 2, measure=lambda wasm, folder: 200 << 20),
                Limits())
    await submit(bots, ME, data=DATA)
    starter = _starter(sessionplan, store, bots, pool_file(), ran)
    await starter.start(ME, "mybot")
    me = ran.requests[-1]["plan"]["challenger"]
    assert me["memory_bytes"] == 400 << 20 and me["data_sha"]
    key = session_run.peak_key(me)
    await store.put(session_run.PEAKS, key, {"peak_bytes": 300 << 20, "outgrowths": 1, "at": 1.0})
    await starter.start(ME, "mybot")
    assert ran.requests[-1]["plan"]["challenger"]["memory_bytes"] == 600 << 20  # twice the peak seen
    await store.put(session_run.PEAKS, key, {"peak_bytes": 150 << 20, "outgrowths": 2, "at": 2.0})
    await starter.start(ME, "mybot")
    assert ran.requests[-1]["plan"]["challenger"]["memory_bytes"] == 400 << 20  # its own peak, the higher


@pytest.mark.asyncio
@pytest.mark.parametrize("bot, version, why", [("nobot", None, "no bot 'nobot'"), ("mybot", 2, "at version 2"),
                                               ("", None, "name one of your bots"), ("mybot", "1", "name one of your bots")])
async def test_a_bot_it_cannot_find_is_refused(sessionplan, pool_file, tmp_path, bot, version, why):
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME)
    with pytest.raises(QueueError, match=why):
        await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, bot, version)
    assert not ran.requests



@pytest.mark.asyncio
async def test_a_heads_up_bot_is_refused_with_why(sessionplan, pool_file, tmp_path):
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 1)
    await _filed_before(store, tmp_path, HEADS_UP)
    with pytest.raises(QueueError, match=r"mybot 1\.0\.\d+ is a heads-up bot.*obgl_ring"):
        await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot")
    assert not ran.requests and not await store.get("account-sessions", ME)


@pytest.mark.asyncio
@pytest.mark.parametrize("abi", ["absent", None])
async def test_a_version_with_no_abi_is_refused_and_not_checked(sessionplan, pool_file, tmp_path, abi):
    """A version filed before versions recorded their ABI ("absent"), or
    one whose check did not say (None), is refused, its module not checked
    now (nothing here runs a coach's module) and nothing filed."""
    store, ran = MemoryStore(), Ran()
    await _filed_before(store, tmp_path, abi)
    before = await store.get("account-bots", ME)
    bots = _bots(store, tmp_path, RING)
    bots.checker.wasm = lambda wasm: pytest.fail("a coach's module was checked at a session's start")
    with pytest.raises(QueueError, match=r"could not confirm that mybot 1\.0\.\d+ is built for six seats"):
        await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot")
    assert await store.get("account-bots", ME) == before
    assert not ran.requests and not await store.get("account-sessions", ME)


def test_the_env_needs_the_bots_in_a_bucket_and_a_pool(pool_file, tmp_path):
    q, bots = object(), _bots(MemoryStore(), tmp_path, 2)
    assert session_starter_from_env({}, None, bots) is None
    for env, why in (({}, "OBGL_BOT_STORE=gcs"), ({"OBGL_BOT_STORE": "local:/x"}, "OBGL_BOT_STORE=gcs"),
                     ({"OBGL_BOT_STORE": "gcs:b"}, "OBGL_SESSION_POOL")):
        with pytest.raises(ValueError, match=why):
            session_starter_from_env(env, q, bots)
    s = session_starter_from_env({"OBGL_BOT_STORE": "gcs:b", "OBGL_SESSION_POOL": pool_file()}, q, bots)
    assert s.bucket == "b" and len(s.pool) == 3


@pytest.fixture
def start_site(serve_asgi, free_port, monkeypatch, tmp_path, sessionplan, pool_file):
    """The league with sessions started here: the session pages read from
    the store (the hand-log bucket in memory), run requests filed in `ran`
    (test_session_queue.Ran), Alice with a six-seat bot."""
    import session_blobs

    def make(ran):
        monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
        monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
        monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())
        store = MemoryStore()

        def wiring(base, store):
            bots = _bots(store, tmp_path, 2)
            return Wiring(bots, session_starter=_starter(sessionplan, store, bots, pool_file(), ran))
        return _site(serve_asgi, free_port, store, wiring)
    return make


@pytest.mark.asyncio
async def test_the_browser_starts_a_session(start_site):
    ran = Ran()
    with start_site(ran) as site:
        async with site.browser(USER_A) as alice:
            await submit(site.wiring.bots, ME, data=DATA)
            assert len(ran.requests) == 1  # the submission's own session (bots.py): this is a second
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 200, r.text
            sid = r.json()["session"]
            assert r.json()["url"] == f"/table/sessions/{sid}" and len(ran.requests) == 2
            rows = (await alice.get("/table/sessions/api/list")).json()["sessions"]
            assert [row["id"] for row in rows][0] == sid and len(rows) == 2  # newest first
            for body, why in (({"bot": "nobot"}, "no bot"), ([1], "JSON object"), ({"bot": "mybot", "version": 9}, "version 9")):
                r = await alice.post("/table/sessions/api/new", json=body)
                assert r.status_code == 400 and why in r.json()["error"], (body, r.text)
            r = await alice.post("/table/sessions/api/new", content=b"{", headers={"content-type": "application/json"})
            assert r.status_code == 400
            # As every browser POST: not from another origin, and JSON, so
            # no form on another site starts a session and spends credits.
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot"}, headers={"origin": "https://evil.example"})
            assert r.status_code == 403
            r = await alice.post("/table/sessions/api/new", content=b'{"bot": "mybot"}', headers={"content-type": "text/plain"})
            assert r.status_code == 415
            assert len(ran.requests) == 2 and len((await site.wiring.bots.store.get("account-sessions", ME))["ids"]) == 2
        async with site.browser(USER_B) as bob:  # Bob has no bot called mybot: Alice's is not his
            r = await bob.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 400 and "no bot" in r.json()["error"]
        async with httpx2.AsyncClient(base_url=site.base, timeout=10) as anon:
            assert (await anon.post("/table/sessions/api/new", json={"bot": "mybot"})).status_code == 401
        assert len(ran.requests) == 2


@pytest.mark.asyncio
async def test_a_start_that_fails_unexpectedly_does_not_say_try_again(start_site, monkeypatch):
    """A failed POST may have queued the session before it failed: its 500
    says to look at the sessions first, never to try again (a second
    start would spend a second session's credits)."""
    import session_start

    async def fails(self, account, bot, version, request, size):
        raise RuntimeError("after the queue")

    monkeypatch.setattr(session_start.SessionStarter, "start", fails)
    with start_site(Ran()) as site:
        async with site.browser(USER_A) as alice:
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 500 and "look at your sessions" in r.json()["error"], r.text
            assert "try again" not in r.json()["error"]


@pytest.mark.asyncio
async def test_the_agent_starts_a_session(start_site):
    ran = Ran()
    with start_site(ran) as site:
        await submit(site.wiring.bots, ME, data=DATA)
        token = await site.agent_token(USER_A)
        async with ot.mcp_client(f"{site.base}/mcp", token) as mcp:
            assert "start_session" in {t.name for t in (await mcp.list_tools()).tools}
            got = json.loads((await mcp.call_tool("start_session", {"bot": "mybot"})).content[0].text)
            assert got["state"] == "queued" and got["url"] == f"{site.base}/table/sessions/{got['session']}"
            bad = json.loads((await mcp.call_tool("start_session", {"bot": "nobot"})).content[0].text)
            assert "no bot" in bad["error"]
        async with httpx2.AsyncClient(base_url=site.base, timeout=10, headers={"Authorization": f"Bearer {token}"}) as prog:
            # The route is the browser's: a token is not a browser (and an
            # MCP token is not a program token either).
            assert (await prog.post("/table/sessions/api/new", json={"bot": "mybot"})).status_code in (401, 403)
    assert len(ran.requests) == 2  # the submission's own session, and the agent's


@pytest.mark.asyncio
async def test_the_session_pages_see_a_signed_in_coach(start_site):
    """The sign-in cookies are the whole site's (Path=/): the session pages
    and their API know the coach, and a browser not signed in is sent to sign in."""
    with start_site(Ran()) as site:
        async with site.browser(USER_A) as alice:
            assert {c.path for c in alice.cookies.jar if c.name.startswith("obgl_table_")} == {"/"}
            for path in ("/table/sessions/", "/table/sessions/some-session"):
                r = await alice.get(path)
                assert r.status_code == 200 and r.headers["content-type"].startswith("text/html"), (path, r.status_code)
            assert (await alice.get("/table/sessions/api/list")).json() == \
                {"sessions": [], "next": None, "recent": {"hands": 0, "net_bb": 0.0, "latest": None, "partial": False}}
        async with httpx2.AsyncClient(base_url=site.base, timeout=10) as anon:
            r = await anon.get("/table/sessions/")
            assert r.status_code == 303 and r.headers["location"].startswith("/table/signin?")



@pytest.mark.asyncio
async def test_the_boards_rank_versions_and_name_no_account(start_site):
    """GET /table/boards/api: the standings filed (boards.py) ranked, for a
    signed-in browser or a program token; a row names a version by its
    bot's name and number, and no account id is in the answer."""
    import boards
    with start_site(Ran()) as site:
        store = site.wiring.session_starter.queue.store
        mine = {"account": ME, "bot": "mybot", "version": 2, "sessions": 1, "hands": 1000, "net": 5000, "n": 1000,
                "sum": 5000, "sumsq": str(1000 * 400 ** 2), "tables": 10, "points": 40.0, "points_q": "40", "updated": 1.0}
        theirs = {**mine, "account": f"github:{USER_B['id']}", "bot": "other", "version": 1, "net": -2000, "sum": -2000, "points": 60.0,
                  "points_q": "60"}
        unranked = {**mine, "version": 3, "sessions": 0, "net": 99_000}  # only defenses: not on the board yet
        for st in (mine, theirs, unranked):
            await store.put(boards.STANDING, boards.version_key(st["account"], st["bot"], st["version"]), st)
        async with site.browser(USER_A) as alice:
            r = await alice.get("/table/boards/api")
            assert r.status_code == 200, r.text
            got = r.json()
            assert (got["board"], got["ranked"]) == ("bb100", 2) and set(got) == {"board", "read_at", "ranked", "standings"}
            assert [(s["rank"], s["label"], s["hands"]) for s in got["standings"]] == [(1, "mybot v2", 1000), (2, "other v1", 1000)]
            assert got["standings"][0]["bb_per_100"] == 5.0 and got["standings"][0]["se_bb_per_100"] > 0
            assert ME not in r.text and f"github:{USER_B['id']}" not in r.text and "account" not in r.text
            pts = (await alice.get("/table/boards/api?board=points")).json()
            assert [(s["label"], s["points_per_table"]) for s in pts["standings"]] == [("other v1", 6.0), ("mybot v2", 4.0)]
            assert (await alice.get("/table/boards/api?board=total")).status_code == 400
            token = (await alice.post("/table/api/token", json={"label": "boards"})).json()["token"]
        async with httpx2.AsyncClient(base_url=site.base, timeout=10) as anon:
            assert (await anon.get("/table/boards/api")).status_code == 401
            r = await anon.get("/table/boards/api", headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 200 and r.json()["ranked"] == 2


async def _balance(store):
    return (await store.get("credits", ME) or {"balance": 1000})["balance"]


REQ = "3f2b8c1e-9a47-4d0b-8e2f-6c1a5b7d9e03"


@pytest.mark.asyncio
async def test_a_request_key_starts_one_session_however_often_it_is_sent(sessionplan, pool_file, tmp_path):
    """The same key again (a retry, a second click) answers the session it
    started: one session, one plan published, one price paid. Another key
    is another session; no key is a new session every time, as before."""
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    starter = _starter(sessionplan, store, bots, pool_file(), ran)
    planned, plan = [], starter.queue.planner
    starter.queue.planner = lambda req: planned.append(req["session"]) or plan(req)
    first = await starter.start(ME, "mybot", request=REQ)
    again = await starter.start(ME, "mybot", request=REQ)
    assert again == first and first["session"] == session_start.session_id(ME, REQ)
    assert len(planned) == 1  # a plain retry is answered before any planning
    assert len(ran.requests) == 1 and await _balance(store) == 900
    other = await starter.start(ME, "mybot", request=REQ[::-1])
    plain = [await starter.start(ME, "mybot") for _ in range(2)]
    assert len({first["session"], other["session"], *(p["session"] for p in plain)}) == 4
    assert len(ran.requests) == 4 and await _balance(store) == 600
    assert (await store.get("account-sessions", ME))["ids"].count(first["session"]) == 1


@pytest.mark.asyncio
async def test_two_starts_with_one_key_at_once_file_one_session(sessionplan, pool_file, tmp_path):
    """Both get past the look before planning; the transaction files one,
    and the other finds it there: no 'already queued', no second charge."""
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    starter = _starter(sessionplan, store, bots, pool_file(), ran)
    planned, plan = [], starter.queue.planner
    starter.queue.planner = lambda req: planned.append(req["session"]) or plan(req)
    a, b = await asyncio.gather(starter.start(ME, "mybot", request=REQ), starter.start(ME, "mybot", request=REQ))
    assert len(planned) == 2  # both raced past the look before planning
    assert a["session"] == b["session"] and len(ran.requests) == 1 and await _balance(store) == 900


@pytest.mark.asyncio
async def test_a_key_names_only_its_own_accounts_session_and_only_its_start(sessionplan, pool_file, tmp_path):
    """Bob's start with Alice's key is Bob's own session. A repeat naming a
    session filed for another account, or the same key sent for another
    version, is refused (409) and charges nothing."""
    bob = f"github:{USER_B['id']}"
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    await submit(bots, bob, data=DATA, division="beginner")  # not in ME's pool: this queue plays no league
    starter = _starter(sessionplan, store, bots, pool_file(), ran)
    mine = await starter.start(ME, "mybot", request=REQ)
    his = await starter.start(bob, "mybot", request=REQ)
    assert his["session"] != mine["session"] and (await store.get("sessions", his["session"]))["owner"] == bob
    ch = (await store.get("sessions", mine["session"]))["plan"]["challenger"]  # the same challenger: only the owner differs
    seat = Seat(ch["name"], ch["module_sha"], "gs://tmg-bots/x", ch["data_sha"], {}, 1, 0, "")
    with pytest.raises(Conflict):  # Alice's id, as if Bob's key had hashed to it
        await starter.queue.add(bob, seat, starter.pool, session_id=mine["session"], repeat=True)
    await submit(bots, ME, data=DATA)  # v2 with v1's very files: another version, still not what the key started
    await submit(bots, ME, wasm=WASM + b"v3", data=DATA)
    for version in (2, 3):
        with pytest.raises(Conflict) as e:
            await starter.start(ME, "mybot", version, request=REQ)
        assert e.value.status == 409 and "different session" in str(e.value)
    assert len(ran.requests) == 2 and await _balance(store) == 900


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["short", "x" * 101, "has space in it 1234", 1234567890123456789, ""])
async def test_a_request_key_that_is_not_one_is_refused(sessionplan, pool_file, tmp_path, key):
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    with pytest.raises(QueueError) as e:
        await _starter(sessionplan, store, bots, pool_file(), ran).start(ME, "mybot", request=key)
    assert "request key" in str(e.value) and not ran.requests


@pytest.mark.asyncio
async def test_the_browser_and_the_agent_send_a_request_key(start_site):
    ran = Ran()
    with start_site(ran) as site:
        await submit(site.wiring.bots, ME, data=DATA)
        async with site.browser(USER_A) as alice:
            got = [await alice.post("/table/sessions/api/new", json={"bot": "mybot", "request": REQ}) for _ in range(2)]
            assert [r.status_code for r in got] == [200, 200] and got[0].json() == got[1].json(), got[1].text
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot", "request": "short"})
            assert r.status_code == 400 and "request key" in r.json()["error"]
        token = await site.agent_token(USER_A)
        async with ot.mcp_client(f"{site.base}/mcp", token) as mcp:
            agent = [json.loads((await mcp.call_tool("start_session", {"bot": "mybot", "request": REQ[::-1]})).content[0].text)
                     for _ in range(2)]
            assert agent[0] == agent[1] and agent[0]["state"] == "queued"
    assert len(ran.requests) == 3  # the submission's own session, the browser's and the agent's


@pytest.mark.asyncio
async def test_the_browser_and_the_agent_send_a_size(start_site):
    """size reaches the queue from both: the browser's 100,000 hands is
    queued at its price (900), the agent's then refused for that price, in
    the queue's words; a size that is not one is refused before anything is
    queued."""
    ran = Ran()
    with start_site(ran) as site:
        await submit(site.wiring.bots, ME, data=DATA)  # its own session: 100 of the day's 1,000
        async with site.browser(USER_A) as alice:
            for size in (5000, "100000", True, 100000.0):
                r = await alice.post("/table/sessions/api/new", json={"bot": "mybot", "size": size})
                assert r.status_code == 400 and "size is 10,000 or 100,000 hands" in r.json()["error"], r.text
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot", "size": 100000})
            assert r.status_code == 200, r.text
            big = await site.wiring.bots.store.get("sessions", r.json()["session"])
            assert (big["size"], big["price"]) == (100_000, 900)
        token = await site.agent_token(USER_A)
        async with ot.mcp_client(f"{site.base}/mcp", token) as mcp:
            # Not an integer, as JSON sends it: refused before anything is queued or charged.
            for size in ("10000", 10000.0, True, "100000"):
                bad = await mcp.call_tool("start_session", {"bot": "mybot", "size": size})
                assert bad.is_error and "size" in bad.content[0].text, (size, bad)
            short = json.loads((await mcp.call_tool("start_session", {"bot": "mybot", "size": 100000})).content[0].text)
            assert "costs 900 credits and you have 0" in short["error"]
    assert len(ran.requests) == 2  # the submission's own session, and the browser's
    assert len((await site.wiring.bots.store.get("account-sessions", ME))["ids"]) == 2
    assert (await site.wiring.bots.store.get("credits", ME))["balance"] == 0


@pytest.mark.asyncio
async def test_a_semver_in_two_divisions_needs_its_division(sessionplan, pool_file, tmp_path):
    """The same files submitted to two divisions are two versions with one
    semver: started by it with no division, refused (409, charging
    nothing); with a division, or a bad one refused."""
    store, ran = MemoryStore(), Ran()
    bots = _bots(store, tmp_path, RING)
    await submit(bots, ME, semver="1.0.0", division="beginner")
    await submit(bots, ME, semver="1.0.0", division="beginner")  # its session's own start: the same, nothing new
    await store.update("account-bots", ME, lambda i: {**i, "versions": [
        i["versions"][0], {**i["versions"][1], "division": "league"}]})  # one of them filed to League
    starter = _starter(sessionplan, store, bots, pool_file(), ran)
    with pytest.raises(QueueError, match="mybot 1.0.0 is a version in beginner and league: say which division") as e:
        await starter.start(ME, "mybot", "1.0.0")
    assert e.value.status == 409 and not ran.requests
    with pytest.raises(QueueError, match="division: beginner or practice or league"):
        await starter.start(ME, "mybot", "1.0.0", division="lightweight")
    with pytest.raises(QueueError, match="you have no bot 'mybot' at version 2.0.0 in beginner"):
        await starter.start(ME, "mybot", "2.0.0", division="beginner")
    started = await starter.start(ME, "mybot", "1.0.0", division="beginner")
    assert (await store.get("sessions", started["session"]))["plan"]["challenger"]["name"] == "mybot v1"
