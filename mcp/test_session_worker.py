"""The validating subscriber (session_worker.Validator): a session run in
waves (its secret says open), its tables' messages sent as its wave tasks
send them, files what they wrote; each check refuses or drops the message
it is for. A session published for one job to play (the path before
waves: World(open=False)) takes no message, and the sweep gives it up
(fail()). test_session_open.py has the sessions' steps and closes."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import re
import os
import uuid
from pathlib import Path

import pytest

import session_open as so
import session_worker as sw
from oauth.store import FirestoreStore, MemoryStore
from session_blobs import MemoryBlobs, chunk_name
from session_wire import signed

FIXTURE = Path(__file__).parent / "testdata" / "sessions" / "fixture-1"
SID = "fixture-1"
SECRET = "5e" * 32
PLAN = (FIXTURE / "plan.json").read_bytes()
PLAN_SHA = hashlib.sha256(PLAN).hexdigest()
TABLES = json.loads(PLAN)["tables"]
EXECUTION = "exec-1/0"  # the wave task that claims the tables, unless a message says otherwise


def hand_lines(t: int) -> list[bytes]:
    return (FIXTURE / "hands" / f"{t}.jsonl").read_bytes().splitlines(keepends=True)


def record(t: int) -> bytes:
    return (FIXTURE / "tables" / f"{t}.json").read_bytes()


def msg(kind, body, attempt=1, started=1000, secret=SECRET, **extra):
    a = {"v": "1", "kind": kind, "session": SID, "attempt": str(attempt), "started": str(started), "plan_sha": PLAN_SHA,
         "seq": "0", "execution": EXECUTION}
    a.update({k: str(v) for k, v in extra.items()})
    return signed(secret, a, body), body


def hands(t, chunk, lines, first, **kw):
    return msg("hands", gzip.compress(b"".join(lines), mtime=0), table=t, seq=chunk, first=first,
               lines=len(lines), **kw)


def chunks(t, size, **kw):
    ls = hand_lines(t)
    return [hands(t, i, ls[k:k + size], k + 1, **kw) for i, k in enumerate(range(0, len(ls), size))]


def rec(t, **kw):
    return msg("record", record(t), table=t, seq=json.loads(record(t))["seq"], **kw)


def tables_messages(execution=EXECUTION, size=7):
    """Every table's chunks and last record, as its wave task sends them."""
    out = []
    for t in range(TABLES):
        out += chunks(t, size, execution=execution)
        out.append(rec(t, execution=execution))
    return out


EMULATOR = os.environ.get("FIRESTORE_EMULATOR_HOST")


@pytest.fixture(autouse=True, params=["memory", "firestore"])
def backend(request, monkeypatch):
    """Every test on the memory store, and on Firestore when an emulator is
    named (FIRESTORE_EMULATOR_HOST; otherwise those cases skip)."""
    if request.param == "firestore" and not EMULATOR:
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    monkeypatch.setattr(World, "kind", request.param)


class World:
    """The fixture session, queued: an open one (run in waves) unless
    open=False, one published for a job to play (the path before waves:
    its secret not open, its plan with tables, no progress). An open one's
    plan has no tables (table null, as sessionplan files one), and its
    progress has started its tables in one wave (stop: the scheduler's)."""

    kind = "memory"

    def __init__(self, stop=None, open=True):
        self.blobs = MemoryBlobs()
        if self.kind == "memory":
            mem = MemoryStore()
            self.open = lambda: mem
        else:  # a client a call: each asyncio.run is its own event loop
            project = f"demo-obgl-{uuid.uuid4().hex[:12]}"
            self.open = lambda: FirestoreStore(project)
        secret = {"secret": SECRET, "plan_sha": PLAN_SHA, "owner": "github:1001"}
        index = {"owner": "github:1001", "state": "queued", "plan": json.loads(PLAN), "plan_sha": PLAN_SHA}
        writes = {("session-secrets", SID): secret, ("sessions", SID): index}
        if open:
            secret["open"] = True
            index["plan"] = {**index["plan"], "tables": 0, "table": None}  # as Go writes an open plan (OpenPlan)
            writes[(so.PROGRESS, SID)] = {"next_table": TABLES, "launches": [{"first": 0, "tables": TABLES, "ended": None}],
                                         "stop": stop}
        run(self.open().transact(list(writes), lambda got: writes))

    @property
    def v(self):
        return sw.Validator(self.open(), self.blobs, clock=lambda: 1000.0)

    def send(self, m):
        return run(self.v.handle(*m))

    def index(self):
        return run(self.open().get("sessions", SID))

    def doc(self, t):
        return run(self.open().get(*so.table_key(SID, t)))

    def tables(self):
        return {t: self.doc(t) for t in range(TABLES) if self.doc(t) is not None}

    def log(self, t):
        c = self.doc(t)["chunks"]
        return b"".join(gzip.decompress(self.blobs.get(chunk_name(SID, so.RUN, t, i))) for i in range(c["next"]))


def run(c):
    return asyncio.run(c)


def test_happy_path_files_what_the_tables_wrote():
    w = World()
    assert [w.send(m).status for m in tables_messages()] == ["filed"] * len(tables_messages())
    for t in range(TABLES):
        d = w.doc(t)
        assert d["record"] == json.loads(record(t)) and d["claim"] == EXECUTION
        assert w.log(t) == (FIXTURE / "hands" / f"{t}.jsonl").read_bytes()
        assert d["chunks"]["got"] == {} and "broken" not in d["chunks"]


def test_any_order_and_redelivery_file_the_same():
    want = World()
    for m in tables_messages():
        want.send(m)
    w = World()
    ms = tables_messages()
    outcomes = [w.send(m).status for m in ms[::-1] + ms]  # every chunk backwards, then all of it again
    assert set(outcomes) <= {"filed", "again"}
    assert w.tables() == want.tables() and w.blobs.objects == want.blobs.objects


@pytest.mark.parametrize("name,mutate", [
    ("other session's secret", lambda a, b: (signed("77" * 32, a, b), b)),
    ("body changed", lambda a, b: (a, b + b" ")),
    ("attribute changed", lambda a, b: ({**a, "seq": str(int(a["seq"]) + 1)}, b)),
    ("hmac dropped", lambda a, b: ({k: v for k, v in a.items() if k != "hmac"}, b)),
    ("version", lambda a, b: (signed(SECRET, {**a, "v": "2"}, b), b)),
    ("kind", lambda a, b: (signed(SECRET, {**a, "kind": "boards"}, b), b)),
    ("unknown session", lambda a, b: (signed(SECRET, {**a, "session": "other-1"}, b), b)),
    ("plan_sha", lambda a, b: (signed(SECRET, {**a, "plan_sha": "0" * 64}, b), b)),
    ("table not one the session started", lambda a, b: (signed(SECRET, {**a, "table": str(TABLES)}, b), b)),
    ("attempt 0", lambda a, b: (signed(SECRET, {**a, "attempt": "0"}, b), b)),
    ("seq not a number", lambda a, b: (signed(SECRET, {**a, "seq": "+1"}, b), b)),
])
def test_bad_record_message_is_refused(name, mutate):
    w = World()
    assert w.send(mutate(*rec(0))).status == "refused"
    assert w.tables() == {}


def test_record_body_must_match_its_attributes():
    w = World()
    body = json.loads(record(0))
    for change in ({"table": 1}, {"seq": body["seq"] + 1}, {"session": "x"}, {"plan_sha": "0" * 64}, {"v": 2}):
        b = json.dumps({**body, **change}).encode()
        assert w.send(msg("record", b, table=0, seq=body["seq"])).status == "refused", change
    assert w.tables() == {}


def test_stale_record_is_dropped_and_same_seq_with_other_body_refused():
    w = World()
    body = json.loads(record(0))
    older = json.dumps({**body, "seq": 1, "hands": 5}).encode()
    assert w.send(rec(0)).status == "filed"
    assert w.send(msg("record", older, table=0, seq=1)).status == "again"
    other = json.dumps({**body, "hands": 3}).encode()
    assert w.send(msg("record", other, table=0, seq=body["seq"])).status == "refused"
    assert w.doc(0)["record"] == body


def test_bad_hands_chunks_are_refused():
    w = World()
    ls = hand_lines(0)
    cases = {
        "lines attribute too many": msg("hands", gzip.compress(b"".join(ls[:3])), table=0, seq=0, first=1, lines=4),
        "numbered from the wrong hand": hands(0, 0, ls[:3], 2),
        "another table's lines": hands(1, 0, hand_lines(0)[:3], 1),
        "not gzip": msg("hands", b"".join(ls[:3]), table=0, seq=0, first=1, lines=3),
        "no final newline": msg("hands", gzip.compress(b"".join(ls[:3]).rstrip(b"\n")), table=0, seq=0,
                                first=1, lines=3),
        "two gzip streams": msg("hands", gzip.compress(b"".join(ls[:2])) + gzip.compress(ls[2]), table=0,
                                seq=0, first=1, lines=2),
        "junk after the stream": msg("hands", gzip.compress(b"".join(ls[:2])) + b"x", table=0, seq=0, first=1,
                                     lines=2),
        "cut short": msg("hands", gzip.compress(b"".join(ls[:2]))[:-6], table=0, seq=0, first=1, lines=2),
    }
    for name, m in cases.items():
        assert w.send(m).status == "refused", name
    for name in ("two gzip streams", "junk after the stream", "cut short"):
        assert w.send(cases[name]).note == "hands: not one whole gzip stream", name
    assert w.blobs.objects == {} and w.tables() == {}


def test_chunk_too_big_unzipped_is_refused(monkeypatch):
    monkeypatch.setattr(sw, "MAX_CHUNK_BYTES", 1000)
    w = World()
    assert w.send(hands(0, 0, hand_lines(0)[:5], 1)) == ("refused", "hands: too big unzipped")


def test_same_chunk_with_other_bytes_is_refused_not_overwritten():
    w = World()
    ls = hand_lines(0)
    assert w.send(hands(0, 0, ls[:3], 1)).status == "filed"
    assert w.send(hands(0, 0, ls[:3], 1)).status == "again"
    assert w.send(hands(0, 0, ls[:4], 1)).status == "refused"
    assert gzip.decompress(w.blobs.get(chunk_name(SID, so.RUN, 0, 0))) == b"".join(ls[:3])


def test_a_gap_holds_the_cursor_until_it_fills():
    w = World()
    cs = chunks(0, 5)
    w.send(cs[2])
    w.send(cs[1])
    c = w.doc(0)["chunks"]
    assert (c["next"], c["hands"], sorted(c["got"])) == (0, 0, ["1", "2"])
    w.send(cs[0])
    c = w.doc(0)["chunks"]
    assert (c["next"], c["hands"], c["got"]) == (3, 15, {})


def test_chunks_that_skip_hands_stop_the_cursor():
    w = World()
    ls = hand_lines(0)
    w.send(hands(0, 0, ls[:5], 1))
    w.send(hands(0, 1, ls[6:9], 7))  # hand 6 is in no chunk
    c = w.doc(0)["chunks"]
    assert c["next"] == 1 and c["hands"] == 5 and "starts at hand 7" in c["broken"]


@pytest.mark.parametrize("kind", ["record", "hands", "plan", "result", "job"])
def test_a_session_published_for_a_job_takes_no_message(kind, caplog):
    """No job plays one now: whatever comes for it, signed with its own
    secret, is refused and logged, and nothing is filed."""
    w = World(open=False)
    m = {"record": lambda: rec(0), "hands": lambda: chunks(0, 7)[0], "plan": lambda: msg("plan", PLAN),
         "result": lambda: msg("result", (FIXTURE / "result.json").read_bytes()),
         "job": lambda: msg("job", b'{"start_ms": 0}')}[kind]()
    assert w.send(m) == ("refused", "not a session run in waves")
    assert "not a session run in waves" in caplog.text
    assert w.index()["state"] == "queued" and w.blobs.objects == {} and w.tables() == {}


def test_push_endpoint():
    from starlette.testclient import TestClient

    w = World()
    client = TestClient(sw.create_app(w.v))
    a, b = rec(0)
    push = lambda a, b: {"message": {"attributes": a, "data": base64.b64encode(b).decode(), "messageId": "1"},  # noqa: E731
                         "subscription": "projects/p/subscriptions/s"}
    assert client.post("/validate", json=push(a, b)).status_code == 204
    assert client.post("/validate", json=push(a, b + b"x")).status_code == 204  # refused: taken, logged
    assert client.post("/validate", json=push(*msg("result", (FIXTURE / "result.json").read_bytes()))).status_code == 204
    assert client.post("/validate", json={"nope": 1}).status_code == 400
    assert client.post("/validate", content=b"not json").status_code == 400
    assert w.doc(0)["record"] == json.loads(record(0))


def test_the_dead_letter_endpoint_takes_a_plan_and_touches_nothing(caplog):
    """POST /dead (the plans' dead-letter subscription, until it is
    deleted): any delivery is taken (204) and logged, and nothing is read
    or written: a session of that path still open is the sweep's to give up."""
    from starlette.testclient import TestClient

    class Untouchable:
        def __getattr__(self, name):
            raise AssertionError(f"the store was used: {name}")

    client = TestClient(sw.create_app(sw.Validator(Untouchable(), Untouchable())))
    push = {"message": {"attributes": {"session": SID}, "data": base64.b64encode(PLAN).decode(), "messageId": "1"},
            "subscription": "projects/p/subscriptions/sessions-plan-dead"}
    for body in (push, {"nope": 1}):
        assert client.post("/dead", json=body).status_code == 204
    assert client.post("/dead", content=b"not json").status_code == 204
    assert f"a dead-lettered plan (session '{SID}') taken and not acted on" in caplog.text
    assert "the sweep gives up any session of them left open" in caplog.text


def test_the_result_files_the_boards_the_session_pages_read():
    """The stats filed with the result are SessionDir's for the same files."""
    from session_dir import SessionDir

    want = SessionDir(FIXTURE.parent).stats(SID)
    for size in (1, 7, 100):  # any chunking of the same hands
        w = World(stop="target")
        for m in tables_messages(size=size):
            w.send(m)
        assert w.index()["state"] == "done" and w.index()["stats"] == want, size


def test_the_boards_are_read_a_chunk_at_a_time(monkeypatch):
    """Each chunk is read, then its hands added, before the next is read:
    never the whole logs in memory."""
    import session_dir

    w = World(stop="target")
    events = []
    real_get, real_add = w.blobs.get, session_dir.Boards.add
    w.blobs.get = lambda name: events.append("get") or real_get(name)
    monkeypatch.setattr(session_dir.Boards, "add", lambda self, h: events.append("add") or real_add(self, h))
    for m in tables_messages(size=10):
        w.send(m)
    runs = "".join("g" if e == "get" else "a" for e in events)
    assert w.index()["state"] == "done" and runs.count("g") == 8 and re.fullmatch(r"(ga+)+", runs), runs


def test_a_give_up_reads_past_an_expired_chunk():
    """A session given up files boards of what its tables' chunks hold,
    marked partial: a chunk gone (the logs' 14 days) ends its table's log."""
    w = World()
    for m in tables_messages(size=10):
        if not (m[0]["kind"] == "record" and m[0]["table"] == "1"):
            w.send(m)
    del w.blobs.objects[chunk_name(SID, so.RUN, 0, 2)]
    assert run(w.v.fail(SID)) is True
    assert w.index()["stats"]["partial"] is True and w.index()["stats"]["hands"] == 20


def test_hmac_matches_the_runners_vector():
    """Go's TestSignVector (the runner's PubSubSink): the same key, attributes
    and body give the same hmac."""
    from session_wire import mac
    attrs = {"v": "1", "kind": "record", "session": "s-1", "plan_sha": "ab12", "table": "3", "seq": "7",
             "attempt": "1", "started": "1764970000123456789", "hmac": "ignored"}
    assert mac("k3y", attrs, b'{"seq":7}\n') == "d30ef4d5f9026e3a22489d49be2b61f1c584c186fca83958a789900341753555"


def test_gcs_blobs_write_once():
    """GcsBlobs on a stub bucket: a create-only write; a name already taken
    is compared, never written over."""
    from google.api_core.exceptions import NotFound, PreconditionFailed

    from session_blobs import Differs, GcsBlobs

    class Blob:
        def __init__(self, objects, name):
            self.objects, self.name = objects, name

        def upload_from_string(self, data, content_type, if_generation_match):
            assert if_generation_match == 0
            if self.name in self.objects:
                raise PreconditionFailed("taken")
            self.objects[self.name] = data

        def download_as_bytes(self, raw_download):
            assert raw_download
            if self.name not in self.objects:
                raise NotFound("none")
            return self.objects[self.name]

    class Bucket:
        objects: dict = {}

        def blob(self, name):
            return Blob(self.objects, name)

    class Client:
        def bucket(self, name):
            return Bucket()

    g = GcsBlobs("b", client=Client())
    assert g.get("x") is None
    assert g.put_once("x", b"1") is True
    assert g.put_once("x", b"1") is False
    with pytest.raises(Differs):
        g.put_once("x", b"2")
    assert g.get("x") == b"1"


# A session published for one job to play (the path before waves): no job
# plays one now, so one still open is given up by the sweep (fail()).

def legacy(price=137, **ix):
    """World(open=False), its index with a price taken (None: none
    recorded, as one filed before sessions were paid for) and ix."""
    w = World(open=False)
    run(w.open().update("sessions", SID, lambda i: {**{k: v for k, v in i.items() if k != "price"},
                                                     **({"price": price} if price is not None else {}), **ix}))
    return w


def test_a_session_published_for_a_job_given_up_has_its_price_given_back_if_its_run_never_began():
    """Nothing played (no run began): failed, and the price its index
    records given back in the same write, once. One whose run began (an
    attempt filed, before waves), or whose index records no price (filed
    before sessions were paid for, so never charged), is failed with no
    refund."""
    import credits
    for begun in (False, "begun", "unpriced"):
        w = legacy(price=None if begun == "unpriced" else 137, **({"attempt": 1, "state": "playing"} if begun == "begun" else {}))
        store = w.open()
        run(store.put(credits.KIND, "github:1001", {"balance": 50, "day": "2026-12-16"}))
        assert run(w.v.fail(SID)) is True
        ix, bal = w.index(), run(store.get(credits.KIND, "github:1001"))["balance"]
        if begun:
            assert ix["state"] == "failed" and "refunded" not in ix and bal == 50, begun
        else:
            assert ix["state"] == "failed" and ix["refunded"] == 137 and bal == 50 + 137 and ix["updated"] == 1000.0
        again = sw.Validator(store, w.blobs, clock=lambda: 3000.0)
        assert run(again.fail(SID)) is True  # given up again (a second sweep): nothing written, nothing more given back
        assert run(store.get(credits.KIND, "github:1001"))["balance"] == bal and w.index() == ix, begun


def test_a_give_up_whose_account_balance_was_deleted_gives_nothing_back():
    import credits
    w = legacy()
    assert run(w.v.fail(SID)) is True
    assert w.index()["state"] == "failed" and "refunded" not in w.index()
    assert run(w.open().get(credits.KIND, "github:1001")) is None


def test_the_sweep_gives_up_only_a_session_still_quiet_when_it_writes():
    """fail(quiet_since=...) (the sweep's give-up): a session moved after
    quiet_since is not given up, whether it moved before fail() read the
    index or between its read and its write: the quiet check is in the
    write."""
    w = legacy()
    store = w.open()
    real, staged = store.transact, []

    async def transact(keys, change):
        if not staged:  # the index moves (updated 2000) after fail() read it
            staged.append(1)
            await real([("sessions", SID)], lambda got: {k: {**v, "updated": 2000.0} for k, v in got.items()})
        return await real(keys, change)

    store.transact = transact
    assert run(sw.Validator(store, w.blobs, clock=lambda: 1000.0).fail(SID, quiet_since=1500.0)) is None
    store.transact = real
    assert w.index()["state"] == "queued"
    assert run(w.v.fail(SID, quiet_since=1999.0)) is None  # moved since, seen at the read
    assert w.index()["state"] == "queued" and "refunded" not in w.index()
    assert run(w.v.fail(SID, quiet_since=2000.0)) is True  # quiet since it last moved
    assert w.index()["state"] == "failed"


def test_a_result_or_a_session_gone_is_not_given_up():
    w = legacy(result={"hands": 80}, state="done")
    assert run(w.v.fail(SID)) == "finished" and w.index()["state"] == "done"
    run(w.open().delete("sessions", SID))
    assert run(w.v.fail(SID)) is False


def test_the_sweep_endpoint_gives_up_a_session_through_fail():
    """POST /sweep runs the sweep it was given; a session published for a
    job, quiet a stale period, is given up (no run began: its price
    back); without a sweep there is no /sweep."""
    from starlette.testclient import TestClient
    import session_sweep

    w = legacy(queued_at=0.0)
    v = w.v
    store = v.store
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"at": 0.0}}))
    assert TestClient(sw.create_app(v)).post("/sweep").status_code in (404, 405)
    sweep = session_sweep.Sweep(store, v.fail, v.tick, clock=lambda: 10_000.0)
    client = TestClient(sw.create_app(v, sweep))
    dry = client.post("/sweep?dry_run=1")  # says what it would do, and does none of it
    assert dry.status_code == 200 and dry.json() == {"dry_run": True, "sessions": [
        {"session": SID, "action": "give_up", "quiet_s": 10_000}]}, dry.text
    assert w.index()["state"] != "failed" and SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    assert client.post("/sweep?dry_run=yes").status_code == 400
    got = client.post("/sweep")
    assert got.status_code == 200 and got.json() == {"given_up": 1, "closed": 0, "finished": 0, "ticked": 0}, got.text
    ix = w.index()
    assert ix["state"] == "failed" and "stats" not in ix and ix["updated"] == 1000.0
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}


def test_a_sweep_that_raises_answers_500_and_the_next_call_sweeps_again():
    """A call gets a 500 when the sweep raises; the next call runs a whole
    sweep of the current state."""
    from starlette.testclient import TestClient

    class Flaky:
        calls = 0

        async def run(self):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise RuntimeError("the store is away")
            return {"given_up": 1, "closed": 0, "finished": 0, "ticked": 0}

    client = TestClient(sw.create_app(World().v, Flaky()), raise_server_exceptions=False)
    assert client.post("/sweep").status_code == 500
    got = client.post("/sweep")
    assert got.status_code == 200 and got.json() == {"given_up": 1, "closed": 0, "finished": 0, "ticked": 0}
    assert Flaky.calls == 2


def test_the_sweep_needs_sessions_run_in_waves_with_a_durable_store():
    w = World()
    v = w.v
    assert sw.sweep_from_env({}, v) is None  # a local run on the memory store
    for env in ({"OBGL_AUTH_STORE": "firestore"}, {"OBGL_PUBLIC_URL": "https://x.example"}):
        with pytest.raises(SystemExit, match="needs sessions run in waves"):
            sw.sweep_from_env(env, v)
    stepped = sw.Validator(v.store, w.blobs, runner=object())
    s = sw.sweep_from_env({"OBGL_AUTH_STORE": "firestore"}, stepped)
    assert s.give_up == stepped.fail and s.tick == stepped.tick and s.store is v.store
    with pytest.raises(SystemExit, match="OBGL_SESSION_JOB is set, but no session job is started"):
        sw.sweep_from_env({"OBGL_SESSION_JOB": "projects/p-12345/locations/us-central1/jobs/session"}, stepped)


def _sweep_giving_up(w, give_up):
    """The sweep, at 5000, over the legacy session w (queued at 0)."""
    import session_sweep

    store = w.open()
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"at": 0.0}}))
    return run(session_sweep.Sweep(store, give_up, w.v.tick, clock=lambda: 5000.0).run())


def test_the_real_sweep_does_not_give_up_a_session_that_moves_after_it_looked():
    """The sweep and Validator.fail together: the sweep reads a stale
    session; it moves before the give-up writes; it stays queued and open."""
    import session_sweep

    w = legacy(queued_at=0.0)
    v = w.v

    async def give_up(sid, quiet_since):
        await v.store.update("sessions", sid, lambda ix: {**ix, "updated": 4000.0})
        return await v.fail(sid, quiet_since)

    assert _sweep_giving_up(w, give_up)["given_up"] == 0 and w.index()["state"] == "queued"
    assert SID in run(w.open().get(session_sweep.KIND, session_sweep.OPEN))


def test_the_real_sweep_counts_a_result_filed_as_it_gives_up_finished():
    """The sweep and Validator.fail together: a result is filed before
    the give-up reads; the session stays done, counted finished, and
    leaves the open record."""
    import session_sweep

    w = legacy(queued_at=0.0)
    v = w.v

    async def give_up(sid, quiet_since):
        await v.store.update("sessions", sid, lambda ix: {**ix, "state": "done", "result": {"hands": 80}, "updated": 1000.0})
        return await v.fail(sid, quiet_since)

    assert _sweep_giving_up(w, give_up) == {"given_up": 0, "closed": 0, "finished": 1, "ticked": 0}
    assert w.index()["state"] == "done" and run(w.open().get(session_sweep.KIND, session_sweep.OPEN)) == {}


def test_the_real_sweep_counts_a_session_deleted_as_it_gives_up_closed():
    """The sweep and Validator.fail together: the session is deleted (its
    account went) after the sweep read it; fail() finds none, and the
    sweep counts it closed, not given up."""
    import session_sweep

    w = legacy(queued_at=0.0)
    v = w.v

    async def give_up(sid, quiet_since):
        await v.store.delete("sessions", sid)
        return await v.fail(sid, quiet_since)

    assert _sweep_giving_up(w, give_up) == {"given_up": 0, "closed": 1, "finished": 0, "ticked": 0}
    assert run(w.open().get(session_sweep.KIND, session_sweep.OPEN)) == {}
