"""session_queue.py: SessionQueue.add() draws the plan with the real
sessionplan, files the session's secret, index and its owner's list in one
transaction, publishes the plan message and starts the job; the env guard.
The Pub/Sub case runs against an emulator (PUBSUB_EMULATOR_HOST) and the
Firestore case against one (FIRESTORE_EMULATOR_HOST); each skips without.
"""

import base64
import hashlib
import json
import logging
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
from session_queue import GoPlanner, NotEnoughCredits, PubSubTopic, QueueError, Refused, Seat, SessionQueue, data_sha, queue_from_env

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARENA = os.path.join(REPO, "poker", "arena")
A, B, C = "a" * 64, "b" * 64, "c" * 64
ME = "github:1001"
MEM = str(16 << 30)  # OBGL_SESSION_MEMORY in these tests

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


class Published:
    """fail: raise it instead of publishing; before: run it first (as a
    worker filing into the session while the publish is in flight)."""

    def __init__(self, fail=None, before=None):
        self.messages, self.fail, self.before = [], fail, before

    def publish(self, data, attributes):
        if self.before:
            self.before(json.loads(data)["plan"]["session"])
        if self.fail:
            raise self.fail
        self.messages.append((data, dict(attributes)))
        return str(len(self.messages))


class Started:
    def __init__(self, fail=False):
        self.n, self.fail = 0, fail

    def start(self):
        if self.fail:
            raise RuntimeError("no job")
        self.n += 1
        return f"execution {self.n}"


CFILES = {"config.json": "gs://bots/bots/github:1001/" + B, "w/weights.bin": "gs://bots/bots/github:1001/" + A}
MINE = Seat("Mine & Ünïcode", A, "gs://bots/bots/github:1001/a.wasm", C, CFILES, data_bytes=600)
POOL = [Seat("Badger", B, "gs://house/ring/tgen.wasm", C, CFILES, data_bytes=600, peak_bytes=40 << 20),
        Seat("Orca", A, "gs://bots/bots/github:1001/a.wasm", peak_bytes=100 << 20)]


def queue(sessionplan, store=None, publisher=None, starter=None, planner=None):
    return SessionQueue(store or MemoryStore(), planner or GoPlanner(sessionplan), publisher or Published(), starter,
                        clock=lambda: 1.0e9, secret=lambda: "5" * 64)


@pytest.mark.asyncio
async def test_add_files_publishes_and_starts(sessionplan):
    store, pub, job = MemoryStore(), Published(), Started()
    q = queue(sessionplan, store, pub, job)
    ix = await q.add(ME, MINE, POOL, tables=3, session_id="s-1", hands=40, seed=77)
    sha = ix["plan_sha"]
    assert ix["state"] == "queued" and ix["owner"] == ME and ix["queued_at"] == 1.0e9 and ix["plan"]["hand_cap"] == 40
    assert await store.get("sessions", "s-1") == ix
    assert await store.get("session-secrets", "s-1") == {"secret": "5" * 64, "plan_sha": sha, "owner": ME}
    assert await store.get("account-sessions", ME) == {"ids": ["s-1"], "queued": {"s-1": 1.0e9}}  # each one's queued_at
    assert await store.get("session-sweep", "open") == {"s-1": {"restarts": 0, "at": 1.0e9}}  # for the sweep
    (data, attrs), = pub.messages
    m = json.loads(data)
    assert attrs == {"session": "s-1", "plan_sha": sha}
    assert m["v"] == 1 and m["secret"] == "5" * 64 and m["plan"] == ix["plan"]
    assert m["modules"] == {A: "gs://bots/bots/github:1001/a.wasm", B: "gs://house/ring/tgen.wasm"}
    assert m["data"] == {C: CFILES}
    # The plan as the message carries it (Python's encoding: "&" and the
    # name's letters escaped otherwise than Go's) has the sha the job signs
    # with, which is the sha filed.
    assert m["plan"]["challenger"]["name"] == "Mine & Ünïcode"
    assert go_sha(sessionplan, json.dumps(m["plan"]).encode()) == sha
    assert hashlib.sha256(json.dumps(m["plan"]).encode()).hexdigest() != sha  # the bytes differ; the sha is Go's
    assert job.n == 1
    assert await store.get("credits", ME) == {"balance": 900, "day": "2001-09-08"}  # 1.0e9 is that day, Pacific
    await q.add(ME, MINE, POOL, tables=1, session_id="s-2")
    mine = await store.get("account-sessions", ME)
    assert mine["ids"] == ["s-2", "s-1"] and set(mine["queued"]) == {"s-1", "s-2"} and job.n == 2
    assert (await store.get("credits", ME))["balance"] == 800


@pytest.mark.asyncio
async def test_a_balance_short_of_the_price_files_nothing(sessionplan):
    store, pub, job = MemoryStore(), Published(), Started()
    await store.put("credits", ME, {"balance": 40, "day": "2001-09-08"})
    q = queue(sessionplan, store, pub, job)
    with pytest.raises(NotEnoughCredits) as e:
        await q.add(ME, MINE, POOL, tables=1, session_id="s-1")
    assert str(e.value) == ("A session costs 100 credits and you have 40. "
                            "You get 1,000 free credits each day you log in to the league's site (Pacific time).")
    assert isinstance(e.value, QueueError)
    for kind, key in (("sessions", "s-1"), ("session-secrets", "s-1"), ("account-sessions", ME), ("session-sweep", "open")):
        assert await store.get(kind, key) is None, kind
    assert await store.get("credits", ME) == {"balance": 40, "day": "2001-09-08"}
    assert pub.messages == [] and job.n == 0
    # Exactly the price is enough, and leaves nothing.
    await store.put("credits", ME, {"balance": 100, "day": "2001-09-08"})
    await q.add(ME, MINE, POOL, tables=1, session_id="s-1")
    assert await store.get("credits", ME) == {"balance": 0, "day": "2001-09-08"}


@pytest.mark.asyncio
async def test_a_spent_balance_stays_spent_past_midnight_pacific(sessionplan):
    """No top-up at midnight: only a log in adds credits (credits.Credits.visit)."""
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 0, "day": "2001-09-07"})
    with pytest.raises(NotEnoughCredits):
        await queue(sessionplan, store).add(ME, MINE, POOL, tables=1, session_id="s-1")
    assert await store.get("credits", ME) == {"balance": 0, "day": "2001-09-07"}


@pytest.mark.asyncio
async def test_a_session_refused_costs_nothing(sessionplan):
    store = MemoryStore()
    q = queue(sessionplan, store)
    await q.add(ME, MINE, POOL, tables=1, session_id="s-1")
    with pytest.raises(QueueError, match="already queued"):
        await q.add(ME, MINE, POOL, tables=1, session_id="s-1")
    with pytest.raises(QueueError):
        await q.add(ME, Seat("Mine", A, "https://x/a.wasm"), POOL, tables=1, session_id="s-2")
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
            out[sid] = await q.add(ME, MINE, POOL, tables=1, session_id=sid)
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
    store, pub = MemoryStore(), Published()
    q = queue(sessionplan, store, pub)
    first = await q.add(ME, MINE, POOL, tables=1, session_id="s-1")
    with pytest.raises(QueueError, match="already queued"):
        await q.add("github:2", MINE, POOL, tables=2, session_id="s-1")
    assert len(pub.messages) == 1 and await store.get("sessions", "s-1") == first
    assert await store.get("account-sessions", "github:2") is None


@pytest.mark.asyncio
async def test_a_made_id(sessionplan):
    store = MemoryStore()
    ix = await queue(sessionplan, store).add(ME, MINE, POOL, tables=1)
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
    store, pub = MemoryStore(), Published()
    q = queue(sessionplan, store, pub, planner=lambda r: asked.append(r))
    with pytest.raises(QueueError, match=why):
        await q.add(ME, seat, [Seat("O", A, "gs://bkt/o.wasm")], tables=1, session_id="s-1")
    assert not asked and not pub.messages and await store.get("sessions", "s-1") is None


@pytest.mark.asyncio
async def test_one_data_sha_with_two_sets_of_files_is_refused(sessionplan):
    store, pub = MemoryStore(), Published()
    q = queue(sessionplan, store, pub, planner=lambda r: pytest.fail("planned"))
    other = Seat("O", A, "gs://bkt/o.wasm", C, {"b": "gs://bkt/b"})
    with pytest.raises(QueueError, match="two different sets of files"):
        await q.add(ME, Seat("M", A, "gs://bkt/o.wasm", C, {"a": "gs://bkt/a"}), [other], tables=1, session_id="s-1")
    assert not pub.messages and await store.get("sessions", "s-1") is None


@pytest.mark.asyncio
async def test_the_same_bytes_kept_in_two_places_are_fetched_from_the_house(sessionplan):
    """A coach's module or data identical to a house bot's is the same sha
    at another place: it is fetched from the house's copy, not refused.
    The same module with other data is two seats that share one module."""
    store, pub = MemoryStore(), Published()
    q = queue(sessionplan, store, pub)
    house = Seat("Badger", B, "gs://bots/house/" + B, C, {"a": "gs://bots/house/x"}, data_bytes=600, peak_bytes=40 << 20)
    same = Seat("Mine", B, f"gs://bots/bots/{ME}/" + B, C, {"a": f"gs://bots/bots/{ME}/x"}, data_bytes=600)
    other_data = Seat("Mine", B, f"gs://bots/bots/{ME}/" + B, A, {"w": f"gs://bots/bots/{ME}/w"}, data_bytes=600)
    for i, mine in enumerate((same, other_data)):
        await q.add(ME, mine, [house], tables=1, session_id=f"s-{i}")
        m = json.loads(pub.messages[-1][0])
        assert m["modules"] == {B: "gs://bots/house/" + B}
        assert m["data"][C] == {"a": "gs://bots/house/x"} and (mine is same or m["data"][A] == mine.data_files)


@pytest.mark.asyncio
@pytest.mark.parametrize("kw, why", [({"tables": 0}, "tables"), ({"tables": 1, "session_id": "../x"}, "session id"),
                                     ({"tables": 1, "hands": -1}, "hands")])
async def test_a_plan_refused_files_nothing(sessionplan, kw, why):
    store, pub = MemoryStore(), Published()
    with pytest.raises(QueueError, match=why):
        await queue(sessionplan, store, pub).add(ME, MINE, POOL, **kw)
    assert not pub.messages and await store.get("account-sessions", ME) is None


@pytest.mark.asyncio
async def test_refused_is_failed(sessionplan):
    store, job = MemoryStore(), Started()
    with pytest.raises(RuntimeError, match="not published"):
        await queue(sessionplan, store, Published(fail=Refused("HTTP 404")), job).add(ME, MINE, POOL, tables=1, session_id="s-1")
    ix = await store.get("sessions", "s-1")
    assert ix["state"] == "failed" and ix["updated"] == 1.0e9 and job.n == 0
    # It never ran: its price is back, filed with the failed mark.
    assert ix["refunded"] == 100 and await store.get("credits", ME) == {"balance": 1000, "day": "2001-09-08"}
    assert await store.get("session-sweep", "open") == {}  # failed: no longer the sweep's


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
        await queue(sessionplan, store, Published(fail=Refused("HTTP 404"))).add(ME, MINE, POOL, tables=1, session_id="s-1")
    assert (await store.get("sessions", "s-1"))["state"] == "queued" and (await store.get("credits", ME))["balance"] == 900


@pytest.mark.asyncio
async def test_a_refusal_while_the_account_is_deleted_brings_no_balance_back(sessionplan):
    """The account's balance is deleted between the charge and the refused
    publish: the session is failed with no refund, and no balance comes back."""
    store = MemoryStore()

    def deleted(sid):
        async def go():
            await store.delete("credits", ME)
        import anyio.from_thread
        anyio.from_thread.run(go)

    with pytest.raises(RuntimeError, match="not published"):
        await queue(sessionplan, store, Published(fail=Refused("HTTP 404"), before=deleted)).add(ME, MINE, POOL, tables=1, session_id="s-1")
    ix = await store.get("sessions", "s-1")
    assert ix["state"] == "failed" and "refunded" not in ix and await store.get("credits", ME) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [TimeoutError("read timed out"), RuntimeError("HTTP 503")])
async def test_an_unknown_publish_stays_queued_and_starts_the_job(sessionplan, fail, caplog):
    store, job = MemoryStore(), Started()
    with caplog.at_level(logging.INFO, logger="obgl.sessions"):
        ix = await queue(sessionplan, store, Published(fail=fail), job).add(ME, MINE, POOL, tables=1, session_id="s-1")
    assert ix["state"] == "queued" and (await store.get("sessions", "s-1"))["state"] == "queued" and job.n == 1
    assert "whether its plan was published is not known" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [TimeoutError("read timed out"), Refused("HTTP 400")])
async def test_a_failed_publish_leaves_a_run_alone(sessionplan, fail):
    """The publish delivered and a run filed into the session (here, to
    done) before the publisher gave up: the session is the run's."""
    store = MemoryStore()

    def ran(sid):
        async def done():
            await store.update("sessions", sid, lambda ix: {**ix, "state": "done", "result": {"hands": 10}})
        import anyio.from_thread
        anyio.from_thread.run(done)

    q = queue(sessionplan, store, Published(fail=fail, before=ran))
    try:
        await q.add(ME, MINE, POOL, tables=1, session_id="s-1")
    except RuntimeError:
        assert isinstance(fail, Refused)
    ix = await store.get("sessions", "s-1")
    assert ix["state"] == "done" and ix["result"] == {"hands": 10} and "updated" not in ix
    assert "refunded" not in ix and (await store.get("credits", ME))["balance"] == 900  # it ran: no refund


class Answer:
    def __init__(self, status, text="{}"):
        self.status_code, self.text = status, text

    def json(self):
        return json.loads(self.text)


class Session:
    def __init__(self, answer):
        self.answer = answer

    def post(self, url, json, timeout):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("answer, refused", [(Answer(403, "denied"), True), (Answer(404, "no topic"), True),
                                             (Answer(429, "slow down"), False), (Answer(503, "unavailable"), False),
                                             (TimeoutError("timed out"), False),
                                             (Answer(200, "{}"), False)])
def test_publish_says_refused_only_when_pubsub_said_no(answer, refused):
    topic = PubSubTopic("projects/demo-obgl/topics/plans", session=Session(answer))
    with pytest.raises(Exception) as e:
        topic.publish(b"x", {"session": "s-1"})
    assert isinstance(e.value, Refused) == refused
    ok = PubSubTopic("projects/demo-obgl/topics/plans", session=Session(Answer(200, '{"messageIds": ["7"]}')))
    assert ok.publish(b"x", {}) == "7"


@pytest.mark.asyncio
async def test_a_job_that_does_not_start_leaves_it_queued(sessionplan, caplog):
    store, pub = MemoryStore(), Published()
    with caplog.at_level(logging.INFO, logger="obgl.sessions"):
        ix = await queue(sessionplan, store, pub, Started(fail=True)).add(ME, MINE, POOL, tables=1, session_id="s-1")
    assert ix["state"] == "queued" and len(pub.messages) == 1
    assert "session s-1 queued, but its runner did not start" in caplog.text


def test_env_guard(sessionplan):
    store = MemoryStore()
    topic = "projects/demo-obgl/topics/sessions-plan"
    assert queue_from_env({}, store) is None
    for env, why in [({"OBGL_SESSION_JOB": "projects/p/locations/r/jobs/j"}, "OBGL_SESSION_PLANS_TOPIC is not"),
                     ({"OBGL_SESSION_PLANS_TOPIC": topic}, "OBGL_SESSIONPLAN"),
                     ({"OBGL_SESSION_PLANS_TOPIC": "sessions-plan", "OBGL_SESSIONPLAN": sessionplan}, "projects/<project>/topics"),
                     ({"OBGL_SESSION_PLANS_TOPIC": topic, "OBGL_SESSIONPLAN": sessionplan}, "OBGL_SESSION_MEMORY"),
                     ({"OBGL_SESSION_PLANS_TOPIC": topic, "OBGL_SESSIONPLAN": sessionplan, "OBGL_SESSION_MEMORY": MEM,
                       "OBGL_SESSION_JOB": "j"}, "OBGL_SESSION_JOB")]:
        with pytest.raises(ValueError, match=why):
            queue_from_env(env, store)
    with pytest.raises(ValueError, match="sign-in"):
        queue_from_env({"OBGL_SESSION_PLANS_TOPIC": topic, "OBGL_SESSIONPLAN": sessionplan}, None)
    q = queue_from_env({"OBGL_SESSION_PLANS_TOPIC": topic, "OBGL_SESSIONPLAN": sessionplan, "OBGL_SESSION_MEMORY": MEM,
                        "PUBSUB_EMULATOR_HOST": "127.0.0.1:1"}, store)
    assert q.starter is None and q.publisher.base == "http://127.0.0.1:1/v1"


@pytest.mark.asyncio
async def test_on_the_emulators(sessionplan):
    """Firestore and Pub/Sub emulators (deploy/local/emulators.sh): the
    records filed and the message as the job would pull it."""
    host, fs = os.environ.get("PUBSUB_EMULATOR_HOST"), os.environ.get("FIRESTORE_EMULATOR_HOST")
    if not host or not fs:
        pytest.skip("PUBSUB_EMULATOR_HOST and FIRESTORE_EMULATOR_HOST not both set (deploy/local/emulators.sh)")
    import requests

    project = os.environ.get("GOOGLE_CLOUD_PROJECT", "demo-obgl")
    name = f"plans-{uuid.uuid4().hex[:12]}"
    ps = f"http://{host}/v1/projects/{project}"
    assert requests.put(f"{ps}/topics/{name}", timeout=10).ok
    assert requests.put(f"{ps}/subscriptions/{name}", json={"topic": f"projects/{project}/topics/{name}"}, timeout=10).ok
    store = FirestoreStore(f"demo-obgl-{uuid.uuid4().hex[:12]}")
    q = queue_from_env({"OBGL_SESSION_PLANS_TOPIC": f"projects/{project}/topics/{name}", "OBGL_SESSIONPLAN": sessionplan,
                        "OBGL_SESSION_MEMORY": MEM, "PUBSUB_EMULATOR_HOST": host}, store)
    ix = await q.add(ME, MINE, POOL, tables=2, session_id="s-emu")
    assert await store.get("sessions", "s-emu") == ix
    secret = await store.get("session-secrets", "s-emu")
    got = requests.post(f"{ps}/subscriptions/{name}:pull", json={"maxMessages": 2}, timeout=30).json()["receivedMessages"]
    assert len(got) == 1
    msg = got[0]["message"]
    assert msg["attributes"] == {"session": "s-emu", "plan_sha": ix["plan_sha"]}
    m = json.loads(base64.b64decode(msg["data"]))
    assert m["secret"] == secret["secret"] and go_sha(sessionplan, json.dumps(m["plan"]).encode()) == ix["plan_sha"]
    with pytest.raises(QueueError, match="already queued"):
        await q.add(ME, MINE, POOL, tables=2, session_id="s-emu")
    # The charge, on Firestore: in the transaction, and a short balance refused with nothing filed.
    assert (await store.get("credits", ME))["balance"] == 900
    await store.put("credits", ME, {"balance": 99, "day": credits.day(time.time())})
    with pytest.raises(NotEnoughCredits):
        await q.add(ME, MINE, POOL, tables=2, session_id="s-emu-2")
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
    entry = len(json.dumps({"s-0000000000000000": {"restarts": 0, "at": 1.0e9}}, separators=(",", ":"))) - 1
    full = {f"s-{i:016x}": {"restarts": 0, "at": 1.0e9} for i in range((limit - 2) // entry)}  # as many as it holds
    await store.put("session-sweep", "open", full)
    await store.put("credits", ME, {"balance": 1000, "day": credits.day(1.0e9)})
    with pytest.raises(InvalidArgument, match="longer than 1048487 bytes"):
        await queue(sessionplan, store).add(ME, MINE, POOL, tables=1, session_id="s-new")
    assert await store.get("sessions", "s-new") is None and (await store.get("credits", ME))["balance"] == 1000
    await store.put("session-sweep", "open", dict(list(full.items())[1:]))  # one finished and dropped: room again
    await queue(sessionplan, store).add(ME, MINE, POOL, tables=1, session_id="s-new")
    assert (await store.get("credits", ME))["balance"] == 900


@pytest.mark.asyncio
async def test_the_tables_are_what_the_job_holds(sessionplan):
    """The planner is asked for the job's memory and each seat's data and
    peak; the plan has as many tables as fit, each seat with its limit."""
    asked = []
    planner = GoPlanner(sessionplan)
    q = SessionQueue(MemoryStore(), lambda r: asked.append(r) or planner(r), Published(), memory=8 << 30)
    ix = await q.add(ME, MINE, POOL, session_id="s-1")
    assert asked[0]["memory_bytes"] == 8 << 30 and asked[0]["tables"] == 8
    assert asked[0]["pool"][0] == {"name": "Badger", "module_sha": B, "peak_bytes": 40 << 20, "data_sha": C, "data_bytes": 600}
    plan = ix["plan"]
    # Mine, never measured, has all a seat (1 GiB) leaves beside its 600 bytes of data; Orca's 100 MiB peak
    # reserves 150 MiB: in 8 GiB less the job's own 1 GiB and the data (one sha), 4 tables
    seat = 1 << 30
    assert plan["tables"] == ((7 << 30) - 600) // ((seat - 600) + 5 * (150 << 20)) == 4
    assert [e["memory_bytes"] for e in [plan["challenger"], *plan["pool"]]] == [seat - 600, 64 << 20, 150 << 20]
    assert [e.get("data_bytes") for e in [plan["challenger"], *plan["pool"]]] == [600, 600, None]
    unmeasured = [POOL[0], Seat("New", B, "gs://house/ring/tgen.wasm")]
    ix = await q.add(ME, MINE, unmeasured, session_id="s-2")
    assert ix["plan"]["tables"] == 1 and ix["plan"]["pool"][1]["memory_bytes"] == seat
    with pytest.raises(QueueError, match="one table needs"):
        await SessionQueue(MemoryStore(), planner, Published(), memory=6 << 30).add(ME, MINE, unmeasured, session_id="s-3")


def test_env_memory(sessionplan):
    base = {"OBGL_SESSION_PLANS_TOPIC": "projects/demo-obgl/topics/plans", "OBGL_SESSIONPLAN": sessionplan}
    assert queue_from_env(base | {"OBGL_SESSION_MEMORY": str(8 << 30)}, MemoryStore()).memory == 8 << 30
    for bad in ("", "16G", "0", "-1"):  # required: a forgotten one would plan tables the job cannot hold
        with pytest.raises(ValueError, match="OBGL_SESSION_MEMORY"):
            queue_from_env(base | {"OBGL_SESSION_MEMORY": bad}, MemoryStore())


def test_data_sha_is_the_go_sha_from_the_files_declared():
    """session.DataSHA's own pinned vector (plan_test.go pinnedDataSHA), made
    from the files' paths, sizes and sha256s alone, in any order."""
    files = [{"path": "w/b.bin", "size": 2, "sha256": hashlib.sha256(b"bb").hexdigest()},
             {"path": "a.txt", "size": 1, "sha256": hashlib.sha256(b"a").hexdigest()}]
    assert data_sha(files) == data_sha(files[::-1]) == "dfad5795336da9726f4f86fd7294eb5eb4115d171610951513ef2714e9a691c1"


# Open sessions: run in waves (session_run.py).

from test_session_run import FakeWaves  # noqa: E402
import session_open  # noqa: E402
import session_run  # noqa: E402
from session_blobs import MemoryBlobs  # noqa: E402


class Bucket(MemoryBlobs):
    def __init__(self, fail=None):
        super().__init__()
        self.fail = fail

    def put_once(self, name, data):
        if self.fail:
            raise self.fail
        return super().put_once(name, data)


def open_queue(sessionplan, store, bucket=None, waves=None, budget=session_run.ss.BUDGET_USD):
    runner = session_run.Runner(store, bucket or Bucket(), waves or FakeWaves(), clock=lambda: 1.0e9, budget=budget)
    return SessionQueue(store, GoPlanner(sessionplan), None, clock=lambda: 1.0e9, secret=lambda: "5" * 64, runner=runner)


@pytest.mark.asyncio
async def test_an_open_session_files_its_run_request_and_starts_its_first_wave(sessionplan):
    store, bucket, waves = MemoryStore(), Bucket(), FakeWaves()
    await store.put("credits", ME, {"balance": 1000, "day": "2026-12-08"})
    ix = await open_queue(sessionplan, store, bucket, waves).add(ME, MINE, POOL, session_id="s-o")
    assert ix["plan"]["tables"] == 0 and ix["state"] == "queued"
    secret = await store.get("session-secrets", "s-o")
    assert secret["open"] is True and secret["secret"] == "5" * 64
    req = json.loads(bucket.objects["sessions/s-o/request.json"])
    assert req["plan"] == ix["plan"] and req["plan_sha"] == ix["plan_sha"] == go_sha(sessionplan, json.dumps(req["plan"]).encode())
    assert bucket.objects["sessions/s-o/secret"] == b"5" * 64
    assert set(req["modules"]) == {A, B} and set(req["data"]) == {C}
    p = await store.get(session_open.PROGRESS, "s-o")
    assert len(waves.runs) == 1 and p["launches"][0]["execution"] == waves.runs[0]["name"]
    assert waves.runs[0]["env"]["OBGL_SESSION_ID"] == "s-o" and p["next_table"] == p["launches"][0]["tables"]
    assert p["field"]["data_bytes"] == 600  # one data sha, counted once
    assert (await store.get("credits", ME))["balance"] == 1000 - credits.PRICE


@pytest.mark.asyncio
async def test_an_open_session_whose_files_are_not_filed_is_failed_and_refunded(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    await store.put("credits", ME, {"balance": 1000, "day": "2026-12-08"})
    with pytest.raises(RuntimeError, match="run request was not filed"):
        await open_queue(sessionplan, store, Bucket(fail=OSError("503")), waves).add(ME, MINE, POOL, session_id="s-o")
    ix = await store.get("sessions", "s-o")
    assert ix["state"] == "failed" and ix["refunded"] == credits.PRICE and waves.runs == []
    assert (await store.get("credits", ME))["balance"] == 1000
    assert await store.get("session-sweep", "open") == {}  # failed: no longer the sweep's


@pytest.mark.asyncio
async def test_an_open_session_its_budget_can_not_play_is_refused_before_it_is_paid_for(sessionplan):
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 1000, "day": "2026-12-08"})
    with pytest.raises(QueueError, match="fits"):
        await open_queue(sessionplan, store, budget=1e-6).add(ME, MINE, POOL, session_id="s-o")
    assert await store.get("sessions", "s-o") is None and (await store.get("credits", ME))["balance"] == 1000


def test_open_env(sessionplan, monkeypatch):
    import session_blobs
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket, **kw: MemoryBlobs())
    store = MemoryStore()
    base = {"OBGL_SESSIONPLAN": sessionplan, "OBGL_SESSION_RUN_BUCKET": "run", "OBGL_SESSION_WAVES": "projects/p/locations/r"}
    q = queue_from_env(base, store)
    assert q.runner is not None and q.publisher is None
    with pytest.raises(ValueError, match="both"):
        queue_from_env({**base, "OBGL_SESSION_WAVES": ""}, store)
    with pytest.raises(ValueError, match="not both"):
        queue_from_env({**base, "OBGL_SESSION_PLANS_TOPIC": "projects/demo-obgl/topics/plans"}, store)


@pytest.mark.asyncio
async def test_a_100k_session_pays_900_and_aims_for_100k_on_more_tables(sessionplan):
    store, waves = MemoryStore(), FakeWaves()
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    small = await open_queue(sessionplan, store, waves=waves).add(ME, MINE, POOL, session_id="s-s")
    assert (await store.get("credits", ME))["balance"] == 900 and small["size"] == 10_000 and small["price"] == 100
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    ix = await open_queue(sessionplan, store, waves=waves).add(ME, MINE, POOL, session_id="s-b", size=100_000)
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
        await open_queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-b", size=100_000)
    assert await store.get("sessions", "s-b") is None and (await store.get("credits", ME))["balance"] == 500
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    with pytest.raises(RuntimeError, match="run request was not filed"):
        await open_queue(sessionplan, store, Bucket(fail=OSError("503"))).add(ME, MINE, POOL, session_id="s-b", size=100_000)
    ix = await store.get("sessions", "s-b")
    assert ix["state"] == "failed" and ix["refunded"] == 900 and (await store.get("credits", ME))["balance"] == 1000


@pytest.mark.asyncio
async def test_a_repeated_request_of_another_size_is_refused_and_charges_nothing(sessionplan):
    from session_queue import Conflict
    store = MemoryStore()
    await store.put("credits", ME, {"balance": 1000, "day": "2001-09-08"})
    q = open_queue(sessionplan, store)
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
        await open_queue(sessionplan, store).add(ME, MINE, POOL, session_id="s-x", size=size)
    assert await store.get("sessions", "s-x") is None


@pytest.mark.asyncio
async def test_a_100k_session_is_refused_where_sessions_are_not_run_in_waves(sessionplan):
    store, pub = MemoryStore(), Published()
    with pytest.raises(QueueError, match="in waves"):
        await queue(sessionplan, store, pub, Started()).add(ME, MINE, POOL, session_id="s-x", size=100_000)
    assert await store.get("sessions", "s-x") is None and not pub.messages


def test_the_default_size_is_the_schedulers_target_and_its_price_its_budget():
    assert credits.SIZES[credits.DEFAULT_SIZE] == credits.PRICE and credits.DEFAULT_SIZE == session_run.ss.HANDS_MIN
    assert session_run.ss.BUDGET_USD == pytest.approx(credits.PRICE / 1000)
