"""session_start.py: a signed-in coach starts a session for one of their
bots, from the browser (POST /table/sessions/api/new) or their agent (the
start_session tool), against the house pool; the plan is drawn by the real
sessionplan. The route's Pub/Sub case runs against an emulator
(PUBSUB_EMULATOR_HOST) and skips without one.
"""

import asyncio
import base64
import dataclasses
import json
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import oauth_testing as ot
from bot_files import LocalFiles, native_key
from bots import HEADS_UP, RING, Bots, Limits
from conftest import USER_A, USER_B, Wiring, _site
from oauth.store import MemoryStore
from session_queue import Conflict, GoPlanner, PubSubTopic, QueueError, Seat, SessionQueue, data_sha
import session_run
import session_start
from session_start import SessionStarter, load_pool, staging, session_starter_from_env
from test_bots import WASM, submit as _submit
from test_session_queue import Published, sessionplan  # noqa: F401  (the fixture)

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
    """test_bots.submit, a Beginner version unless said: these starters run
    no scheduler, so a Practice or League version is refused (Lightweight
    sessions are run in waves); test_division_pool starts those."""
    return await _submit(*args, division=division, **kw)

def _bots(store, tmp_path, said):
    return Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), lambda wasm: said, Limits(per_hour=0))


async def _filed_before(store, tmp_path, abi="absent"):
    """A version filed before the league took six-seat bots only: as one
    filed now, its ABI rewritten (abi) or left out ("absent": before
    versions had one)."""
    await submit(_bots(store, tmp_path, RING), ME)

    def old(entry):
        entry = {k: v for k, v in entry.items() if k != "abi"}
        return entry if abi == "absent" else {**entry, "abi": abi}
    await store.update("account-bots", ME, lambda i: {**i, "versions": [old(v) for v in i["versions"]]})


def _starter(sessionplan, store, bots, pool, publisher, memory=8 << 30):
    q = SessionQueue(store, GoPlanner(sessionplan), publisher, memory=memory)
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
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    started = await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot")
    assert started["state"] == "queued" and started["tables"] == 5  # 8 GiB holds 5 tables of this pool
    msg = json.loads(pub.messages[0][0])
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
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    bots.precompile = lambda wasm: b"native " + wasm
    await submit(bots, ME, data=DATA)
    await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot")
    msg = json.loads(pub.messages[0][0])
    sha = msg["plan"]["challenger"]["module_sha"]
    assert msg["native"] == {sha: f"gs://tmg-bots/{native_key(ME, sha)}"}


@pytest.mark.asyncio
async def test_a_failed_look_for_the_artifact_queues_the_session_without_it(sessionplan, pool_file, tmp_path, caplog):
    """The artifact only makes the start faster: if whether it is there
    cannot be read, the session is queued without it (the job compiles the
    bot), and that is logged."""
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    bots.precompile = lambda wasm: b"native " + wasm
    await submit(bots, ME, data=DATA)
    size = bots.files.size
    bots.files.size = lambda key: (_ for _ in ()).throw(OSError("storage said 503")) if key.endswith(".native") else size(key)
    started = await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot")
    assert started["state"] == "queued" and json.loads(pub.messages[0][0])["native"] == {}
    assert any("could not be read; queued without it" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_only_the_challenger_has_an_artifact_of_the_leagues(sessionplan, pool_file, tmp_path):
    store = MemoryStore()
    pool = load_pool(pool_file(), "tmg-bots")
    me = dataclasses.replace(pool[0], name="mine", native_url="gs://tmg-bots/bots/x/y.native")
    q = SessionQueue(store, GoPlanner(sessionplan), Published(), memory=8 << 30)
    with pytest.raises(QueueError, match="only the challenger"):
        await q.add(ME, pool[1], [me, *pool[2:]])
    with pytest.raises(QueueError, match="only the challenger"):
        await q.add(ME, dataclasses.replace(me, native_url="https://elsewhere/y.native"), pool[1:])


@pytest.mark.asyncio
@pytest.mark.parametrize("measured, tables, reserved", [(44 << 20, 8, 256 << 20), (300 << 20, 7, 600 << 20), (900 << 20, 5, (1 << 30) - 1018),
                                                        ("it stopped in the check (trap: x)", 5, (1 << 30) - 1018), (None, 5, (1 << 30) - 1018)])
async def test_a_version_measured_at_its_check_packs_more_tables(sessionplan, pool_file, tmp_path, measured, tables, reserved):
    """A version whose memory was measured when it was checked is reserved
    from its peak (twice it, at least 256 MiB), so the 8 GiB job holds more
    of its tables; one not measured (it has no peak, or versions are not
    measured here), or whose twice would pass it, has all a seat (1 GiB)
    leaves beside its 1,018 bytes of data, and 5 tables. The
    measurement is given the module and its data as files in a folder."""
    seen = []

    def measure(wasm, folder):
        seen.append((wasm, {os.path.relpath(os.path.join(d, f), folder): open(os.path.join(d, f), "rb").read()
                            for d, _, fs in os.walk(folder) for f in fs}))
        return measured

    store, pub = MemoryStore(), Published()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), lambda wasm: 2, Limits(per_hour=0),
                measure=None if measured is None else measure)
    await submit(bots, ME, data=DATA)
    v = (await bots.list(ME))["bots"][0]
    started = await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot")
    plan = json.loads(pub.messages[0][0])["plan"]
    assert started["tables"] == plan["tables"] == tables and plan["challenger"]["memory_bytes"] == reserved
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
    store, pub = MemoryStore(), Published()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), lambda wasm: 2, Limits(per_hour=0),
                measure=lambda wasm, folder: 200 << 20)
    await submit(bots, ME, data=DATA)
    starter = _starter(sessionplan, store, bots, pool_file(), pub)
    await starter.start(ME, "mybot")
    me = json.loads(pub.messages[-1][0])["plan"]["challenger"]
    assert me["memory_bytes"] == 400 << 20 and me["data_sha"]
    key = session_run.peak_key(me)
    await store.put(session_run.PEAKS, key, {"peak_bytes": 300 << 20, "outgrowths": 1, "at": 1.0})
    await starter.start(ME, "mybot")
    assert json.loads(pub.messages[-1][0])["plan"]["challenger"]["memory_bytes"] == 600 << 20  # twice the peak seen
    await store.put(session_run.PEAKS, key, {"peak_bytes": 150 << 20, "outgrowths": 2, "at": 2.0})
    await starter.start(ME, "mybot")
    assert json.loads(pub.messages[-1][0])["plan"]["challenger"]["memory_bytes"] == 400 << 20  # its own peak, the higher


@pytest.mark.asyncio
@pytest.mark.parametrize("bot, version, why", [("nobot", None, "no bot 'nobot'"), ("mybot", 2, "at version 2"),
                                               ("", None, "name one of your bots"), ("mybot", "1", "name one of your bots")])
async def test_a_bot_it_cannot_find_is_refused(sessionplan, pool_file, tmp_path, bot, version, why):
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME)
    with pytest.raises(QueueError, match=why):
        await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, bot, version)
    assert not pub.messages



@pytest.mark.asyncio
@pytest.mark.parametrize("division", ["practice", "league"])
async def test_without_waves_a_practice_or_league_version_is_refused_with_why(sessionplan, pool_file, tmp_path, division):
    """A Practice or League version plays a Lightweight session, which only
    a session run in waves can seat: a server that runs none (a fixed plan)
    refuses it before drawing anyone, saying so, whether or not another
    coach has a League bot; nothing is charged or published."""
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, division=division)
    with pytest.raises(QueueError, match=f"mybot v1 is a {division.capitalize()} version.*only Beginner sessions.*submit it again as beginner"):
        await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot")
    import credits
    assert not pub.messages and await store.get(credits.KIND, ME) is None

@pytest.mark.asyncio
async def test_a_heads_up_bot_is_refused_with_why(sessionplan, pool_file, tmp_path):
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 1)
    await _filed_before(store, tmp_path, HEADS_UP)
    with pytest.raises(QueueError, match="mybot v1 is a heads-up bot.*obgl_ring"):
        await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot")
    assert not pub.messages and not await store.get("account-sessions", ME)


@pytest.mark.asyncio
@pytest.mark.parametrize("abi, queued", [(2, True), (1, False), (None, False), ("not a bot now", False), (3, False)])
async def test_a_version_filed_before_versions_had_an_abi_is_checked_now(sessionplan, pool_file, tmp_path, abi, queued):
    """Its module is checked when a session is asked for, the ABI filed on
    the version, and the session queued only for a confirmed six-seat bot:
    a heads-up bot, a check that says no version or fails the module now,
    or another version is refused, with nothing filed."""
    store, pub = MemoryStore(), Published()
    await _filed_before(store, tmp_path)  # the check said no version, as an older one
    assert "abi" not in (await _bots(store, tmp_path, None).list(ME))["bots"][0]
    bots = _bots(store, tmp_path, abi)
    starter = _starter(sessionplan, store, bots, pool_file(), pub)
    if queued:
        await starter.start(ME, "mybot")
    else:
        with pytest.raises(QueueError, match="heads-up" if abi == 1 else "could not confirm"):
            await starter.start(ME, "mybot")
    assert (await bots.list(ME))["bots"][0].get("abi") == (abi if isinstance(abi, int) else None)
    assert len(pub.messages) == int(queued) and len((await store.get("account-sessions", ME) or {}).get("ids", [])) == int(queued)
    if not queued:  # asked again: the filed answer is used, the module not checked again
        bots.wasm_check = lambda wasm: pytest.fail("checked again")
        with pytest.raises(QueueError):
            await starter.start(ME, "mybot")


@pytest.mark.asyncio
async def test_a_pool_without_peaks_refuses_every_session_cleanly(sessionplan, pool_file, tmp_path):
    """With no peak a defender reserves the whole seat (1 GiB), so a table
    is six seats: 8 GiB holds one, as a seat's size is chosen to, and 6 GiB
    none: sessionplan refuses, and nothing is filed or sent."""
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME)
    with pytest.raises(QueueError, match="table"):
        await _starter(sessionplan, store, bots, pool_file(peaks=False), pub, memory=6 << 30).start(ME, "mybot")
    assert not pub.messages and not await store.get("account-sessions", ME)
    store = MemoryStore()
    bots = _bots(store, tmp_path / "eight", 2)
    await submit(bots, ME)
    started = await _starter(sessionplan, store, bots, pool_file(peaks=False), pub).start(ME, "mybot")
    assert started["state"] == "queued" and started["tables"] == 1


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
    the store (the hand-log bucket in memory), plans published to `pub`
    (a list, or the emulator's topic if given), Alice with a six-seat bot."""
    import session_blobs

    def make(publisher):
        monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
        monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
        monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())
        store = MemoryStore()

        def wiring(base, store):
            bots = _bots(store, tmp_path, 2)
            return Wiring(bots, session_starter=_starter(sessionplan, store, bots, pool_file(), publisher))
        return _site(serve_asgi, free_port, store, wiring)
    return make


@pytest.mark.asyncio
async def test_the_browser_starts_a_session(start_site):
    pub = Published()
    with start_site(pub) as site:
        async with site.browser(USER_A) as alice:
            await submit(site.wiring.bots, ME, data=DATA)
            assert len(pub.messages) == 1  # the submission's own session (bots.py): this is a second
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 200, r.text
            sid = r.json()["session"]
            assert r.json()["url"] == f"/table/sessions/{sid}" and len(pub.messages) == 2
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
            assert len(pub.messages) == 2 and len((await site.wiring.bots.store.get("account-sessions", ME))["ids"]) == 2
        async with site.browser(USER_B) as bob:  # Bob has no bot called mybot: Alice's is not his
            r = await bob.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 400 and "no bot" in r.json()["error"]
        async with httpx2.AsyncClient(base_url=site.base, timeout=10) as anon:
            assert (await anon.post("/table/sessions/api/new", json={"bot": "mybot"})).status_code == 401
        assert len(pub.messages) == 2


@pytest.mark.asyncio
async def test_a_start_that_fails_unexpectedly_does_not_say_try_again(start_site, monkeypatch):
    """A failed POST may have queued the session before it failed: its 500
    says to look at the sessions first, never to try again (a second
    start would spend a second session's credits)."""
    import session_start

    async def fails(self, account, bot, version, request, size):
        raise RuntimeError("after the queue")

    monkeypatch.setattr(session_start.SessionStarter, "start", fails)
    with start_site(Published()) as site:
        async with site.browser(USER_A) as alice:
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 500 and "look at your sessions" in r.json()["error"], r.text
            assert "try again" not in r.json()["error"]


@pytest.mark.asyncio
async def test_the_agent_starts_a_session(start_site):
    pub = Published()
    with start_site(pub) as site:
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
    assert len(pub.messages) == 2  # the submission's own session, and the agent's


@pytest.mark.asyncio
async def test_the_route_queues_a_plan_on_the_emulator(start_site):
    host = os.environ.get("PUBSUB_EMULATOR_HOST")
    if not host:
        pytest.skip("PUBSUB_EMULATOR_HOST not set (deploy/local/emulators.sh)")
    import requests

    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "demo-obgl")
    name = f"plans-{uuid.uuid4().hex[:12]}"
    ps = f"http://{host}/v1/projects/{project}"
    assert requests.put(f"{ps}/topics/{name}", timeout=10).ok
    assert requests.put(f"{ps}/subscriptions/{name}", json={"topic": f"projects/{project}/topics/{name}"}, timeout=10).ok
    with start_site(PubSubTopic(f"projects/{project}/topics/{name}", emulator=host)) as site:
        async with site.browser(USER_A) as alice:
            await submit(site.wiring.bots, ME, data=DATA)
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot"})
            assert r.status_code == 200, r.text
    got = requests.post(f"{ps}/subscriptions/{name}:pull", json={"maxMessages": 3}, timeout=30).json()["receivedMessages"]
    assert len(got) == 2  # the submission's own session, and the route's
    m = next(g["message"] for g in got if g["message"]["attributes"]["session"] == r.json()["session"])
    msg = json.loads(base64.b64decode(m["data"]))
    assert m["attributes"]["session"] == r.json()["session"] == msg["plan"]["session"]
    assert msg["plan"]["challenger"]["name"] == "mybot v1" and sorted(msg["data"][msg["plan"]["challenger"]["data_sha"]]) == sorted(DATA)


@pytest.mark.asyncio
async def test_the_session_pages_see_a_signed_in_coach(start_site):
    """The sign-in cookies are the whole site's (Path=/): the session pages
    and their API know the coach, and a browser not signed in is sent to sign in."""
    with start_site(Published()) as site:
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



async def _balance(store):
    return (await store.get("credits", ME) or {"balance": 1000})["balance"]


REQ = "3f2b8c1e-9a47-4d0b-8e2f-6c1a5b7d9e03"


@pytest.mark.asyncio
async def test_a_request_key_starts_one_session_however_often_it_is_sent(sessionplan, pool_file, tmp_path):
    """The same key again (a retry, a second click) answers the session it
    started: one session, one plan published, one price paid. Another key
    is another session; no key is a new session every time, as before."""
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    starter = _starter(sessionplan, store, bots, pool_file(), pub)
    planned, plan = [], starter.queue.planner
    starter.queue.planner = lambda req: planned.append(req["session"]) or plan(req)
    first = await starter.start(ME, "mybot", request=REQ)
    again = await starter.start(ME, "mybot", request=REQ)
    assert again == first and first["session"] == session_start.session_id(ME, REQ)
    assert len(planned) == 1  # a plain retry is answered before any planning
    assert len(pub.messages) == 1 and await _balance(store) == 900
    other = await starter.start(ME, "mybot", request=REQ[::-1])
    plain = [await starter.start(ME, "mybot") for _ in range(2)]
    assert len({first["session"], other["session"], *(p["session"] for p in plain)}) == 4
    assert len(pub.messages) == 4 and await _balance(store) == 600
    assert (await store.get("account-sessions", ME))["ids"].count(first["session"]) == 1


@pytest.mark.asyncio
async def test_two_starts_with_one_key_at_once_file_one_session(sessionplan, pool_file, tmp_path):
    """Both get past the look before planning; the transaction files one,
    and the other finds it there: no 'already queued', no second charge."""
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    starter = _starter(sessionplan, store, bots, pool_file(), pub)
    planned, plan = [], starter.queue.planner
    starter.queue.planner = lambda req: planned.append(req["session"]) or plan(req)
    a, b = await asyncio.gather(starter.start(ME, "mybot", request=REQ), starter.start(ME, "mybot", request=REQ))
    assert len(planned) == 2  # both raced past the look before planning
    assert a["session"] == b["session"] and len(pub.messages) == 1 and await _balance(store) == 900


@pytest.mark.asyncio
async def test_a_key_names_only_its_own_accounts_session_and_only_its_start(sessionplan, pool_file, tmp_path):
    """Bob's start with Alice's key is Bob's own session. A repeat naming a
    session filed for another account, or the same key sent for another
    version, is refused (409) and charges nothing."""
    bob = f"github:{USER_B['id']}"
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    await submit(bots, bob, data=DATA, division="beginner")  # not in ME's pool: this queue plays no league
    starter = _starter(sessionplan, store, bots, pool_file(), pub)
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
    assert len(pub.messages) == 2 and await _balance(store) == 900


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["short", "x" * 101, "has space in it 1234", 1234567890123456789, ""])
async def test_a_request_key_that_is_not_one_is_refused(sessionplan, pool_file, tmp_path, key):
    store, pub = MemoryStore(), Published()
    bots = _bots(store, tmp_path, 2)
    await submit(bots, ME, data=DATA)
    with pytest.raises(QueueError) as e:
        await _starter(sessionplan, store, bots, pool_file(), pub).start(ME, "mybot", request=key)
    assert "request key" in str(e.value) and not pub.messages


@pytest.mark.asyncio
async def test_the_browser_and_the_agent_send_a_request_key(start_site):
    pub = Published()
    with start_site(pub) as site:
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
    assert len(pub.messages) == 3  # the submission's own session, the browser's and the agent's


@pytest.mark.asyncio
async def test_the_browser_and_the_agent_send_a_size(start_site):
    """size reaches the queue from both: this site's queue has no runner,
    so 100,000 hands is refused by the queue, in its words; a size that is
    not one is refused before anything is queued."""
    pub = Published()
    with start_site(pub) as site:
        await submit(site.wiring.bots, ME, data=DATA)
        async with site.browser(USER_A) as alice:
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot", "size": 100000})
            assert r.status_code == 400 and "in waves" in r.json()["error"], r.text
            for size in (5000, "100000", True, 100000.0):
                r = await alice.post("/table/sessions/api/new", json={"bot": "mybot", "size": size})
                assert r.status_code == 400 and "size is 10,000 or 100,000 hands" in r.json()["error"], r.text
            r = await alice.post("/table/sessions/api/new", json={"bot": "mybot", "size": 10000})
            assert r.status_code == 200, r.text
        token = await site.agent_token(USER_A)
        async with ot.mcp_client(f"{site.base}/mcp", token) as mcp:
            big = json.loads((await mcp.call_tool("start_session", {"bot": "mybot", "size": 100000})).content[0].text)
            assert "in waves" in big["error"]
            # Not an integer, as JSON sends it: refused before anything is queued or charged.
            for size in ("10000", 10000.0, True, "100000"):
                bad = await mcp.call_tool("start_session", {"bot": "mybot", "size": size})
                assert bad.is_error and "size" in bad.content[0].text, (size, bad)
            ok = json.loads((await mcp.call_tool("start_session", {"bot": "mybot", "size": 10000})).content[0].text)
            assert ok["state"] == "queued"
    assert len(pub.messages) == 3  # the submission's own session too
    assert len((await site.wiring.bots.store.get("account-sessions", ME))["ids"]) == 3
    assert (await site.wiring.bots.store.get("credits", ME))["balance"] == 700
