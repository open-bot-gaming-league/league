"""session_queue.py: SessionQueue.add() draws the plan with the real
sessionplan, files the session's secret, index, progress and its owner's
list in one transaction, writes its run request to the run bucket and
starts its first wave; the env guard. The Firestore cases run against an
emulator (FIRESTORE_EMULATOR_HOST) and skip without.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from oauth.store import FirestoreStore, MemoryStore
import credits
from session_queue import GoPlanner, NotEnoughCredits, QueueError, Seat, SessionQueue, data_sha, queue_from_env

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARENA = os.path.join(REPO, "poker", "arena")
A, B, C = "a" * 64, "b" * 64, "c" * 64
ME = "github:1001"

pytestmark = pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")


@pytest.fixture(scope="module")
def sessionplan(tmp_path_factory):
    out = str(tmp_path_factory.mktemp("tools") / "sessionplan")
    built = subprocess.run(["go", "build", "-o", out, "./session/cmd/sessionplan"], cwd=ARENA, capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    return out


def go_sha(sessionplan, plan: bytes) -> str:
    """The sha the session job signs a plan with (sessionplan -sha)."""
    done = subprocess.run([sessionplan, "-sha"], input=plan, capture_output=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return done.stdout.decode().strip()


CFILES = {"config.json": "gs://bots/bots/github:1001/" + B, "w/weights.bin": "gs://bots/bots/github:1001/" + A}
MINE = Seat("Mine & Ünïcode", A, "gs://bots/bots/github:1001/a.wasm", C, CFILES, data_bytes=600)
POOL = [Seat("Badger", B, "gs://house/ring/tgen.wasm", C, CFILES, data_bytes=600, peak_bytes=40 << 20),
        Seat("Orca", A, "gs://bots/bots/github:1001/a.wasm", peak_bytes=100 << 20)]


from test_session_run import FakeWaves  # noqa: E402
import session_open  # noqa: E402
import session_run  # noqa: E402
from session_blobs import MemoryBlobs  # noqa: E402


class Bucket(MemoryBlobs):
    """The run bucket. fail: raise it instead of writing; before: run it
    first, with the object's name."""

    def __init__(self, fail=None, before=None):
        super().__init__()
        self.fail, self.before = fail, before

    def put_once(self, name, data):
        if self.before:
            self.before(name)
        if self.fail:
            raise self.fail
        return super().put_once(name, data)


class Ran:
    """Where a queue's sessions go: the run bucket and the waves started.
    requests: each session's run request, in the order they were filed."""

    def __init__(self, bucket=None, waves=None):
        self.bucket, self.waves = bucket or Bucket(), waves or FakeWaves()

    def runner(self, store, **kw):
        return session_run.Runner(store, self.bucket, self.waves, **kw)

    @property
    def requests(self):
        return [json.loads(v) for k, v in self.bucket.objects.items() if k.endswith("/request.json")]


def queue(sessionplan, store=None, bucket=None, waves=None, planner=None, budget=session_run.ss.BUDGET_USD):
    store = store or MemoryStore()
    runner = Ran(bucket, waves).runner(store, clock=lambda: 1.0e9, budget=budget)
    return SessionQueue(store, planner or GoPlanner(sessionplan), runner, clock=lambda: 1.0e9, secret=lambda: "5" * 64)


def request(bucket, sid):
    """The run request the session's waves read."""
    return json.loads(bucket.objects[f"sessions/{sid}/request.json"])


@pytest.mark.asyncio
async def test_add_files_the_session_its_run_request_and_starts_its_first_wave(sessionplan):
    store, bucket, waves = MemoryStore(), Bucket(), FakeWaves()
    q = queue(sessionplan, store, bucket, waves)
    ix = await q.add(ME, MINE, POOL, session_id="s-1", seed=77)
    sha = ix["plan_sha"]
    assert ix["state"] == "queued" and ix["owner"] == ME and ix["queued_at"] == 1.0e9 and ix["plan"]["tables"] == 0
    assert await store.get("sessions", "s-1") == ix
    assert await store.get("session-secrets", "s-1") == {"secret": "5" * 64, "plan_sha": sha, "owner": ME, "open": True}
    assert await store.get("account-sessions", ME) == {"ids": ["s-1"], "queued": {"s-1": 1.0e9}}  # each one's queued_at
    assert await store.get("session-sweep", "open") == {"s-1": {"at": 1.0e9}}  # for the sweep
    m = request(bucket, "s-1")
    assert m["v"] == 1 and m["plan"] == ix["plan"] and m["plan_sha"] == sha and bucket.objects["sessions/s-1/secret"] == b"5" * 64
    assert m["modules"] == {A: "gs://bots/bots/github:1001/a.wasm", B: "gs://house/ring/tgen.wasm"}
    assert m["data"] == {C: CFILES}
    # The plan as the request carries it (Python's encoding: "&" and the
    # name's letters escaped otherwise than Go's) has the sha the waves
    # check it with, which is the sha filed.
    assert m["plan"]["challenger"]["name"] == "Mine & Ünïcode"
    assert go_sha(sessionplan, json.dumps(m["plan"]).encode()) == sha
    assert hashlib.sha256(json.dumps(m["plan"]).encode()).hexdigest() != sha  # the bytes differ; the sha is Go's
    p = await store.get(session_open.PROGRESS, "s-1")
    assert len(waves.runs) == 1 and p["launches"][0]["execution"] == waves.runs[0]["name"]
    assert waves.runs[0]["env"]["OBGL_SESSION_ID"] == "s-1" and p["next_table"] == p["launches"][0]["tables"]
    assert p["field"]["data_bytes"] == 600  # one data sha, counted once
    assert await store.get("credits", ME) == {"balance": 900, "day": "2001-09-08"}  # 1.0e9 is that day, Pacific
    await q.add(ME, MINE, POOL, session_id="s-2")
    mine = await store.get("account-sessions", ME)
    assert mine["ids"] == ["s-2", "s-1"] and set(mine["queued"]) == {"s-1", "s-2"} and len(waves.runs) == 2
    assert (await store.get("credits", ME))["balance"] == 800


@pytest.mark.asyncio
async def test_a_balance_short_of_the_price_files_nothing(sessionplan):
    store, bucket, waves = MemoryStore(), Bucket(), FakeWaves()
    await store.put("credits", ME, {"balance": 40, "day": "2001-09-08"})
    q = queue(sessionplan, store, bucket, waves)
    with pytest.raises(NotEnoughCredits) as e:
        await q.add(ME, MINE, POOL, session_id="s-1")
    assert str(e.value) == ("A session costs 100 credits and you have 40. "
                            "You get 1,000 free credits each day you log in to the league's site (Pacific time).")
    assert isinstance(e.value, QueueError)
    for kind, key in (("sessions", "s-1"), ("session-secrets", "s-1"), ("account-sessions", ME), ("session-sweep", "open")):
        assert await store.get(kind, key) is None, kind
    assert await store.get("credits", ME) == {"balance": 40, "day": "2001-09-08"}
    assert bucket.objects == {} and waves.runs == []
    # Exactly the price is enough, and leaves nothing.
    await store.put("credits", ME, {"balance": 100, "day": "2001-09-08"})
    await q.add(ME, MINE, POOL, session_id="s-1")
    assert await store.get("credits", ME) == {"balance": 0, "day": "2001-09-08"}


@pytest.mark.asyncio
async def test_a_spent_balance_stays_spent_past_midnight_pacific(sessionplan):
    """No top-up at midnight: only a log in adds credits (credits.Credits.visit)."""
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 0, "day": "2001-09-07"})
    with pytest.raises(NotEnoughCredits):
        await queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-1")
    assert await store.get("credits", ME) == {"balance": 0, "day": "2001-09-07"}


@pytest.mark.asyncio
async def test_a_session_refused_costs_nothing(sessionplan):
    store = MemoryStore()
    q = queue(sessionplan, store)
    await q.add(ME, MINE, POOL, session_id="s-1")
    with pytest.raises(QueueError, match="already queued"):
        await q.add(ME, MINE, POOL, session_id="s-1")
    with pytest.raises(QueueError):
        await q.add(ME, Seat("Mine", A, "https://x/a.wasm"), POOL, session_id="s-2")
    assert (await store.get("credits", ME))["balance"] == 900


@pytest.mark.asyncio
async def test_two_sessions_at_once_with_the_price_of_one(sessionplan):
    """The charge is in the queue's transaction: of two adds that both read
    a balance of one price, exactly one is filed."""
    import anyio

    store = MemoryStore()
    await store.put("credits", ME, {"balance": 150, "day": "2001-09-08"})
    q, out = queue(sessionplan, store), {}

    async def add(sid):
        try:
            out[sid] = await q.add(ME, MINE, POOL, session_id=sid)
        except NotEnoughCredits as e:
            out[sid] = e

    async with anyio.create_task_group() as tg:
        tg.start_soon(add, "s-1")
        tg.start_soon(add, "s-2")
    assert sorted(type(v).__name__ for v in out.values()) == ["NotEnoughCredits", "dict"]
    assert [v.status for v in out.values() if isinstance(v, NotEnoughCredits)] == [402]
    assert await store.get("credits", ME) == {"balance": 50, "day": "2001-09-08"}
    assert len((await store.get("account-sessions", ME))["ids"]) == 1


@pytest.mark.asyncio
async def test_an_id_is_queued_once(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    q = queue(sessionplan, store, waves=waves)
    first = await q.add(ME, MINE, POOL, session_id="s-1")
    with pytest.raises(QueueError, match="already queued"):
        await q.add("github:2", MINE, POOL, session_id="s-1")
    assert len(waves.runs) == 1 and await store.get("sessions", "s-1") == first
    assert await store.get("account-sessions", "github:2") is None


@pytest.mark.asyncio
async def test_a_made_id(sessionplan):
    store = MemoryStore()
    ix = await queue(sessionplan, store).add(ME, MINE, POOL)
    sid = ix["plan"]["session"]
    assert sid.startswith("s-") and (await store.get("account-sessions", ME))["ids"] == [sid]


@pytest.mark.asyncio
@pytest.mark.parametrize("seat, why", [
    (Seat("M", "A" * 64, "gs://bkt/m.wasm"), "module"),
    (Seat("M", A, "https://example.com/m.wasm"), "module"),
    (Seat("M", A, "gs://bkt/m.wasm", C), "both or neither"),
    (Seat("M", A, "gs://bkt/m.wasm", "", {"a": "gs://bkt/a"}), "both or neither"),
    (Seat("M", A, "gs://bkt/m.wasm", "C" * 64, {"a": "gs://bkt/a"}), "both or neither"),
    (Seat("M", A, "gs://bkt/m.wasm", C, {"../a": "gs://bkt/a"}), "inside its folder"),
    (Seat("M", A, "gs://bkt/m.wasm", C, {"/a": "gs://bkt/a"}), "inside its folder"),
    (Seat("M", A, "gs://bkt/m.wasm", C, {"a//b": "gs://bkt/a"}), "inside its folder"),
    (Seat("M", A, "gs://bkt/m.wasm", C, {"a\\b": "gs://bkt/a"}), "inside its folder"),
    (Seat("M", A, "gs://bkt/m.wasm", C, {"a": "https://x/a"}), "inside its folder"),
])
async def test_a_seat_the_job_cannot_fetch_is_refused(sessionplan, seat, why):
    asked = []
    store, waves = MemoryStore(), FakeWaves()
    q = queue(sessionplan, store, waves=waves, planner=lambda r: asked.append(r))
    with pytest.raises(QueueError, match=why):
        await q.add(ME, seat, [Seat("O", A, "gs://bkt/o.wasm")], session_id="s-1")
    assert not asked and not waves.runs and await store.get("sessions", "s-1") is None


@pytest.mark.asyncio
async def test_one_data_sha_with_two_sets_of_files_is_refused(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    q = queue(sessionplan, store, waves=waves, planner=lambda r: pytest.fail("planned"))
    other = Seat("O", A, "gs://bkt/o.wasm", C, {"b": "gs://bkt/b"})
    with pytest.raises(QueueError, match="two different sets of files"):
        await q.add(ME, Seat("M", A, "gs://bkt/o.wasm", C, {"a": "gs://bkt/a"}), [other], session_id="s-1")
    assert not waves.runs and await store.get("sessions", "s-1") is None


@pytest.mark.asyncio
async def test_the_same_bytes_kept_in_two_places_are_fetched_from_the_house(sessionplan):
    """A coach's module or data identical to a house bot's is the same sha
    at another place: it is fetched from the house's copy, not refused.
    The same module with other data is two seats that share one module."""
    store, bucket = MemoryStore(), Bucket()
    q = queue(sessionplan, store, bucket)
    house = Seat("Badger", B, "gs://bots/house/" + B, C, {"a": "gs://bots/house/x"}, data_bytes=600, peak_bytes=40 << 20)
    same = Seat("Mine", B, f"gs://bots/bots/{ME}/" + B, C, {"a": f"gs://bots/bots/{ME}/x"}, data_bytes=600)
    other_data = Seat("Mine", B, f"gs://bots/bots/{ME}/" + B, A, {"w": f"gs://bots/bots/{ME}/w"}, data_bytes=600)
    for i, mine in enumerate((same, other_data)):
        await q.add(ME, mine, [house], session_id=f"s-{i}")
        m = request(bucket, f"s-{i}")
        assert m["modules"] == {B: "gs://bots/house/" + B}
        assert m["data"][C] == {"a": "gs://bots/house/x"} and (mine is same or m["data"][A] == mine.data_files)


@pytest.mark.asyncio
async def test_a_plan_refused_files_nothing(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    with pytest.raises(QueueError, match="session id"):
        await queue(sessionplan, store, waves=waves).add(ME, MINE, POOL, session_id="../x")
    assert not waves.runs and await store.get("account-sessions", ME) is None


@pytest.mark.asyncio
async def test_a_refund_and_the_failed_mark_are_one_write(sessionplan):
    """The refund is in the failed mark's transaction: a store that fails
    that transaction leaves neither (the session queued, its price paid)."""

    class Failing(MemoryStore):
        n = 0

        async def transact(self, keys, change):
            Failing.n += 1
            if Failing.n == 2:  # the first files the session; the second marks it failed
                raise RuntimeError("the store went away")
            return await super().transact(keys, change)

    store = Failing()
    with pytest.raises(RuntimeError, match="went away"):
        await queue(sessionplan, store, Bucket(fail=OSError("503"))).add(ME, MINE, POOL, session_id="s-1")
    assert (await store.get("sessions", "s-1"))["state"] == "queued" and (await store.get("credits", ME))["balance"] == 900


@pytest.mark.asyncio
async def test_a_session_given_up_meanwhile_is_not_given_up_again(sessionplan):
    """Something else gave the session up (and its price back) while its run
    request was being written, which then failed: it is not failed, nor
    refunded, a second time."""
    store = MemoryStore()

    def given_up(name):
        async def go():
            await store.update("sessions", "s-1", lambda ix: {**ix, "state": "failed", "refunded": 100})
            await store.update("credits", ME, lambda c: {**c, "balance": c["balance"] + 100})
        import anyio.from_thread
        anyio.from_thread.run(go)

    with pytest.raises(RuntimeError, match="run request was not filed"):
        await queue(sessionplan, store, Bucket(fail=OSError("503"), before=given_up)).add(ME, MINE, POOL, session_id="s-1")
    assert (await store.get("credits", ME))["balance"] == 1000


@pytest.mark.asyncio
async def test_a_refusal_while_the_account_is_deleted_brings_no_balance_back(sessionplan):
    """The account's balance is deleted between the charge and the failed
    write of the run request: the session is failed with no refund, and no
    balance comes back."""
    store = MemoryStore()

    def deleted(name):
        async def go():
            await store.delete("credits", ME)
        import anyio.from_thread
        anyio.from_thread.run(go)

    with pytest.raises(RuntimeError, match="run request was not filed"):
        await queue(sessionplan, store, Bucket(fail=OSError("503"), before=deleted)).add(ME, MINE, POOL, session_id="s-1")
    ix = await store.get("sessions", "s-1")
    assert ix["state"] == "failed" and "refunded" not in ix and await store.get("credits", ME) is None


def test_env_guard(sessionplan, monkeypatch):
    import session_blobs
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket, **kw: MemoryBlobs())
    store = MemoryStore()
    base = {"OBGL_SESSIONPLAN": sessionplan, "OBGL_SESSION_RUN_BUCKET": "run", "OBGL_SESSION_WAVES": "projects/p/locations/r"}
    assert queue_from_env({}, store) is None
    q = queue_from_env(base, store)
    assert q.runner is not None
    with pytest.raises(ValueError, match="both"):
        queue_from_env({**base, "OBGL_SESSION_WAVES": ""}, store)
    with pytest.raises(ValueError, match="OBGL_SESSIONPLAN"):
        queue_from_env({**base, "OBGL_SESSIONPLAN": ""}, store)
    with pytest.raises(ValueError, match="sign-in"):
        queue_from_env(base, None)
    # A service still set for sessions published to a topic for one job is
    # refused, with or without the waves' env: that path is gone.
    for old in ({"OBGL_SESSION_PLANS_TOPIC": "projects/demo-obgl/topics/plans"},
                {"OBGL_SESSION_JOB": "projects/p/locations/r/jobs/j"}):
        for env in (old, {**base, **old}):
            with pytest.raises(ValueError, match="no longer published to a topic"):
                queue_from_env(env, store)
    assert queue_from_env({**base, "OBGL_SESSION_MEMORY": "8589934592"}, store) is not None  # a wave's, not refused


@pytest.mark.asyncio
async def test_on_the_firestore_emulator(sessionplan):
    """The records filed on Firestore (deploy/local/emulators.sh), and the
    charge in add's transaction there."""
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    store, bucket = FirestoreStore(f"demo-obgl-{uuid.uuid4().hex[:12]}"), Bucket()
    q = queue(sessionplan, store, bucket)
    ix = await q.add(ME, MINE, POOL, session_id="s-emu")
    assert await store.get("sessions", "s-emu") == ix
    secret = await store.get("session-secrets", "s-emu")
    assert bucket.objects["sessions/s-emu/secret"] == secret["secret"].encode()
    m = request(bucket, "s-emu")
    assert go_sha(sessionplan, json.dumps(m["plan"]).encode()) == ix["plan_sha"] == secret["plan_sha"]
    assert (await store.get(session_open.PROGRESS, "s-emu"))["launches"][0]["execution"] is not None
    with pytest.raises(QueueError, match="already queued"):
        await q.add(ME, MINE, POOL, session_id="s-emu")
    # The charge, on Firestore: in the transaction, and a short balance refused with nothing filed.
    assert (await store.get("credits", ME))["balance"] == 900
    await store.put("credits", ME, {"balance": 99, "day": credits.day(time.time())})
    with pytest.raises(NotEnoughCredits):
        await q.add(ME, MINE, POOL, session_id="s-emu-2")
    assert await store.get("sessions", "s-emu-2") is None and await store.get("credits", ME) == {"balance": 99, "day": credits.day(time.time())}


@pytest.mark.asyncio
async def test_an_open_record_past_firestores_document_limit_refuses_every_start(sessionplan):
    """Why the open record has to stay small (session_sweep.drop): it is one
    document, and a record Firestore will not hold refuses add's whole
    transaction, so no session starts and nothing is charged."""
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    from google.api_core.exceptions import InvalidArgument

    limit = 1048487  # bytes in a string value, the record's encoding (oauth/store.py)
    store = FirestoreStore(f"demo-obgl-{uuid.uuid4().hex[:12]}")
    entry = len(json.dumps({"s-0000000000000000": {"at": 1.0e9}}, separators=(",", ":"))) - 1
    full = {f"s-{i:016x}": {"at": 1.0e9} for i in range((limit - 2) // entry)}  # as many as it holds
    size = lambda r: len(json.dumps(r, separators=(",", ":")))  # noqa: E731
    while limit - size(full) < 30:  # room for the padding entry below
        full.popitem()
    pad = limit - size(full) - len(',"":{"at":1000000000.0}') - 8
    full["p" * pad] = {"at": 1.0e9}
    # Within 8 bytes of the limit: any new entry (',"s-new":{"at":<a number>}', 17 bytes and more) is past it.
    assert 0 <= limit - size(full) <= 8, limit - size(full)
    await store.put("session-sweep", "open", full)
    await store.put("credits", ME, {"balance": 1000, "day": credits.day(1.0e9)})
    with pytest.raises(InvalidArgument, match="longer than 1048487 bytes"):
        await queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-new")
    assert await store.get("sessions", "s-new") is None and (await store.get("credits", ME))["balance"] == 1000
    await store.put("session-sweep", "open", dict(list(full.items())[1:]))  # one finished and dropped: room again
    await queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-new")
    assert (await store.get("credits", ME))["balance"] == 900


@pytest.mark.asyncio
async def test_the_planner_is_asked_for_an_open_plan_with_each_seats_data_and_peak(sessionplan):
    """The request: open, its tables and hands left to the scheduler, each
    seat as the house or the coach has it (data and peak)."""
    asked = []
    planner = GoPlanner(sessionplan)
    ix = await queue(sessionplan, planner=lambda r: asked.append(r) or planner(r)).add(ME, MINE, POOL, session_id="s-1", seed=7)
    r, = asked
    assert (r["open"], r["tables"], r["hands"], r["memory_bytes"], r["seed"]) == (True, 0, 0, 0, "7")
    assert r["pool"][0] == {"name": "Badger", "module_sha": B, "peak_bytes": 40 << 20, "data_sha": C, "data_bytes": 600}
    assert r["challenger"] == {"name": "Mine & Ünïcode", "module_sha": A, "peak_bytes": 0, "data_sha": C, "data_bytes": 600}
    assert ix["plan"]["tables"] == 0


def test_data_sha_is_the_go_sha_from_the_files_declared():
    """session.DataSHA's own pinned vector (plan_test.go pinnedDataSHA), made
    from the files' paths, sizes and sha256s alone, in any order."""
    files = [{"path": "w/b.bin", "size": 2, "sha256": hashlib.sha256(b"bb").hexdigest()},
             {"path": "a.txt", "size": 1, "sha256": hashlib.sha256(b"a").hexdigest()}]
    assert data_sha(files) == data_sha(files[::-1]) == "dfad5795336da9726f4f86fd7294eb5eb4115d171610951513ef2714e9a691c1"


@pytest.mark.asyncio
async def test_an_open_session_whose_files_are_not_filed_is_failed_and_refunded(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    await store.put("credits", ME, {"balance": 1000, "day": "2026-12-08"})
    with pytest.raises(RuntimeError, match="run request was not filed"):
        await queue(sessionplan, store, Bucket(fail=OSError("503")), waves).add(ME, MINE, POOL, session_id="s-o")
    ix = await store.get("sessions", "s-o")
    assert ix["state"] == "failed" and ix["updated"] == 1.0e9 and ix["refunded"] == credits.PRICE and waves.runs == []
    assert (await store.get("credits", ME))["balance"] == 1000
    assert await store.get("session-sweep", "open") == {}  # failed: no longer the sweep's


@pytest.mark.asyncio
async def test_an_open_session_its_budget_can_not_play_is_refused_before_it_is_paid_for(sessionplan):
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 1000, "day": "2026-12-08"})
    with pytest.raises(QueueError, match="fits"):
        await queue(sessionplan, store, budget=1e-6).add(ME, MINE, POOL, session_id="s-o")
    assert await store.get("sessions", "s-o") is None and (await store.get("credits", ME))["balance"] == 1000


@pytest.mark.asyncio
async def test_a_100k_session_pays_900_and_aims_for_100k_on_more_tables(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    small = await queue(sessionplan, store, waves=waves).add(ME, MINE, POOL, session_id="s-s")
    assert (await store.get("credits", ME))["balance"] == 900 and small["size"] == 10_000 and small["price"] == 100
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    ix = await queue(sessionplan, store, waves=waves).add(ME, MINE, POOL, session_id="s-b", size=100_000)
    assert ix["size"] == 100_000 and ix["price"] == 900 and (await store.get("credits", ME))["balance"] == 100
    big, little = await store.get(session_open.PROGRESS, "s-b"), await store.get(session_open.PROGRESS, "s-s")
    assert big["size"] == {"hands": 100_000, "budget": pytest.approx(0.9)}
    assert little["size"] == {"hands": 10_000, "budget": pytest.approx(session_run.ss.BUDGET_USD)}
    rate = big["field"]["rate"]
    want = min(session_run.ss.need(100_000, rate, session_run.ss.AIM), session_run.ss.TABLES_MAX)
    assert big["launches"][0]["tables"] == want > little["launches"][0]["tables"]


@pytest.mark.asyncio
async def test_a_100k_session_short_of_900_is_refused_and_one_not_filed_gets_its_900_back(sessionplan):
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 500, "day": "2001-09-08"})
    with pytest.raises(NotEnoughCredits, match="A session costs 900 credits and you have 500"):
        await queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-b", size=100_000)
    assert await store.get("sessions", "s-b") is None and (await store.get("credits", ME))["balance"] == 500
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    with pytest.raises(RuntimeError, match="run request was not filed"):
        await queue(sessionplan, store, Bucket(fail=OSError("503"))).add(ME, MINE, POOL, session_id="s-b", size=100_000)
    ix = await store.get("sessions", "s-b")
    assert ix["state"] == "failed" and ix["refunded"] == 900 and (await store.get("credits", ME))["balance"] == 1000


@pytest.mark.asyncio
async def test_a_repeated_request_of_another_size_is_refused_and_charges_nothing(sessionplan):
    from session_queue import Conflict
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    q = queue(sessionplan, store)
    first = await q.add(ME, MINE, POOL, session_id="s-r", repeat=True)
    with pytest.raises(Conflict) as e:
        await q.add(ME, MINE, POOL, session_id="s-r", repeat=True, size=100_000)
    assert e.value.status == 409 and (await store.get("credits", ME))["balance"] == 900
    assert await q.add(ME, MINE, POOL, session_id="s-r", repeat=True) == first
    # One filed before sessions had sizes is of the default.
    old = {k: v for k, v in first.items() if k not in ("size", "price")}
    await store.put("sessions", "s-old", old)
    assert await q.add(ME, MINE, POOL, session_id="s-old", repeat=True) == old
    with pytest.raises(Conflict):
        await q.add(ME, MINE, POOL, session_id="s-old", repeat=True, size=100_000)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [0, 5_000, 1_000_000, True, "100000", 100_000.0])
async def test_a_size_that_is_not_one_is_refused(sessionplan, size):
    store = MemoryStore()
    with pytest.raises(QueueError, match="10,000 or 100,000 hands"):
        await queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-x", size=size)
    assert await store.get("sessions", "s-x") is None


def test_the_default_size_is_the_schedulers_target_and_its_price_its_budget():
    assert credits.SIZES[credits.DEFAULT_SIZE] == credits.PRICE and credits.DEFAULT_SIZE == session_run.ss.HANDS_MIN
    assert session_run.ss.BUDGET_USD == pytest.approx(credits.PRICE / 1000)
