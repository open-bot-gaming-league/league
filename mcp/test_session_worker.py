"""The validating subscriber (session_worker.Validator): the happy path,
a session's own files sent as its runner would send them, files what the
runner wrote; and each check refuses or drops the message it is for."""

from __future__ import annotations

import asyncio
import base64
import copy
import gzip
import hashlib
import json
import logging
import re
import os
import uuid
from pathlib import Path

import pytest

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


def hand_lines(t: int) -> list[bytes]:
    return (FIXTURE / "hands" / f"{t}.jsonl").read_bytes().splitlines(keepends=True)


def record(t: int) -> bytes:
    return (FIXTURE / "tables" / f"{t}.json").read_bytes()


def msg(kind, body, attempt=1, started=1000, secret=SECRET, **extra):
    a = {"v": "1", "kind": kind, "session": SID, "attempt": str(attempt), "started": str(started), "plan_sha": PLAN_SHA, "seq": "0"}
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


def everything(size=7):
    out = [msg("plan", PLAN)]
    for t in range(TABLES):
        out += chunks(t, size)
        out.append(rec(t))
    out.append(msg("result", (FIXTURE / "result.json").read_bytes()))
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
    kind = "memory"

    def __init__(self):
        self.blobs = MemoryBlobs()
        if self.kind == "memory":
            mem = MemoryStore()
            self.open = lambda: mem
        else:  # a client a call: each asyncio.run is its own event loop
            project = f"demo-obgl-{uuid.uuid4().hex[:12]}"
            self.open = lambda: FirestoreStore(project)
        run(self.open().transact([("session-secrets", SID), ("sessions", SID)], lambda got: {
            ("session-secrets", SID): {"secret": SECRET, "plan_sha": PLAN_SHA, "owner": "github:1001"},
            ("sessions", SID): {"owner": "github:1001", "state": "queued", "plan": json.loads(PLAN),
                                "plan_sha": PLAN_SHA}}))

    @property
    def v(self):
        return sw.Validator(self.open(), self.blobs, clock=lambda: 1000.0)

    def send(self, m):
        return run(self.v.handle(*m))

    def index(self):
        return run(self.open().get("sessions", SID))

    def log(self, t, run=(1, 1000)):
        c = self.index()["chunks"][str(t)]
        return b"".join(gzip.decompress(self.blobs.get(chunk_name(SID, run, t, i))) for i in range(c["next"]))


def run(c):
    return asyncio.run(c)


def test_happy_path_files_what_the_runner_wrote():
    w = World()
    assert [w.send(m).status for m in everything()] == ["filed"] * len(everything())
    ix = w.index()
    assert ix["state"] == "done" and ix["echo"] and ix["attempt"] == 1
    assert ix["result"] == json.loads((FIXTURE / "result.json").read_bytes())
    for t in range(TABLES):
        assert ix["tables"][str(t)] == json.loads(record(t))
        assert w.log(t) == (FIXTURE / "hands" / f"{t}.jsonl").read_bytes()
        assert ix["chunks"][str(t)]["got"] == {} and "broken" not in ix["chunks"][str(t)]


def test_any_order_and_redelivery_file_the_same():
    want = World()
    for m in everything():
        want.send(m)
    w = World()
    ms = everything()
    shuffled = ms[::-1] + ms  # the result first (later), every chunk backwards, then all of it again
    outcomes = [w.send(m).status for m in shuffled]
    assert outcomes[0] == "later"
    assert set(outcomes) <= {"filed", "again", "later"}
    assert w.index() == want.index() and w.blobs.objects == want.blobs.objects


@pytest.mark.parametrize("name,mutate", [
    ("other session's secret", lambda a, b: (signed("77" * 32, a, b), b)),
    ("body changed", lambda a, b: (a, b + b" ")),
    ("attribute changed", lambda a, b: ({**a, "seq": str(int(a["seq"]) + 1)}, b)),
    ("hmac dropped", lambda a, b: ({k: v for k, v in a.items() if k != "hmac"}, b)),
    ("version", lambda a, b: (signed(SECRET, {**a, "v": "2"}, b), b)),
    ("kind", lambda a, b: (signed(SECRET, {**a, "kind": "boards"}, b), b)),
    ("unknown session", lambda a, b: (signed(SECRET, {**a, "session": "other-1"}, b), b)),
    ("plan_sha", lambda a, b: (signed(SECRET, {**a, "plan_sha": "0" * 64}, b), b)),
    ("table out of the plan", lambda a, b: (signed(SECRET, {**a, "table": str(TABLES)}, b), b)),
    ("attempt 0", lambda a, b: (signed(SECRET, {**a, "attempt": "0"}, b), b)),
    ("seq not a number", lambda a, b: (signed(SECRET, {**a, "seq": "+1"}, b), b)),
])
def test_bad_record_message_is_refused(name, mutate):
    w = World()
    assert w.send(mutate(*rec(0))).status == "refused"
    assert w.index().get("tables") is None


def test_record_body_must_match_its_attributes():
    w = World()
    body = json.loads(record(0))
    for change in ({"table": 1}, {"seq": body["seq"] + 1}, {"session": "x"}, {"plan_sha": "0" * 64}, {"v": 2}):
        b = json.dumps({**body, **change}).encode()
        assert w.send(msg("record", b, table=0, seq=body["seq"])).status == "refused", change


def test_stale_record_is_dropped_and_same_seq_with_other_body_refused():
    w = World()
    body = json.loads(record(0))
    older = json.dumps({**body, "seq": 1, "hands": 5}).encode()
    assert w.send(rec(0)).status == "filed"
    assert w.send(msg("record", older, table=0, seq=1)).status == "again"
    other = json.dumps({**body, "hands": 3}).encode()
    assert w.send(msg("record", other, table=0, seq=body["seq"])).status == "refused"
    assert w.index()["tables"]["0"] == body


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
    assert w.blobs.objects == {} and w.index().get("chunks") is None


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
    assert gzip.decompress(w.blobs.get(chunk_name(SID, (1, 1000), 0, 0))) == b"".join(ls[:3])


def test_a_gap_holds_the_cursor_until_it_fills():
    w = World()
    cs = chunks(0, 5)
    w.send(cs[2])
    w.send(cs[1])
    c = w.index()["chunks"]["0"]
    assert (c["next"], c["hands"], sorted(c["got"])) == (0, 0, ["1", "2"])
    w.send(cs[0])
    c = w.index()["chunks"]["0"]
    assert (c["next"], c["hands"], c["got"]) == (3, 15, {})


def test_chunks_that_skip_hands_stop_the_cursor():
    w = World()
    ls = hand_lines(0)
    w.send(hands(0, 0, ls[:5], 1))
    w.send(hands(0, 1, ls[6:9], 7))  # hand 6 is in no chunk
    c = w.index()["chunks"]["0"]
    assert c["next"] == 1 and c["hands"] == 5 and "starts at hand 7" in c["broken"]


def test_result_waits_for_the_echo_and_every_log():
    w = World()
    result = msg("result", (FIXTURE / "result.json").read_bytes())
    for m in everything():
        if m[0]["kind"] != "plan":
            w.send(m)
    assert w.send(result).status == "later"
    w.send(msg("plan", PLAN))
    assert w.send(result).status == "filed"

    w = World()
    ms = [m for m in everything() if not (m[0]["kind"] == "hands" and m[0]["table"] == "1" and m[0]["seq"] == "2")]
    for m in ms:
        w.send(m)
    assert w.index()["result"] is None and w.send(result).status == "later"


def test_plan_echo_must_be_the_plan():
    w = World()
    assert w.send(msg("plan", PLAN + b" ")).status == "refused"
    assert w.send(msg("plan", PLAN, seq=1)).status == "refused"


def test_a_later_attempt_starts_the_tables_over_and_earlier_ones_are_dropped():
    w = World()
    for m in everything()[:5]:
        w.send(m)
    assert w.index()["chunks"]
    for m in everything(size=11):  # the run again: same hands, other chunk boundaries
        assert w.send(sw_attempt(m, 2)).status == "filed"
    ix = w.index()
    assert ix["attempt"] == 2 and ix["state"] == "done"
    for t in range(TABLES):
        assert w.log(t, run=(2, 1000)) == (FIXTURE / "hands" / f"{t}.jsonl").read_bytes()
    before, objects = copy.deepcopy(ix), dict(w.blobs.objects)
    late = everything()[5:]
    newer = json.dumps({**json.loads(record(0)), "seq": 99}).encode()
    late.append(msg("record", newer, table=0, seq=99))  # attempt 1, but a newer seq than attempt 2's
    for m in late:
        assert w.send(m) == ("again", "an earlier attempt")
    assert w.index() == before and w.blobs.objects == objects


def sw_attempt(m, attempt):
    a, b = m
    return signed(SECRET, {**a, "attempt": str(attempt)}, b), b


def test_job_record_is_filed():
    w = World()
    job = json.dumps({"start_ms": 0, "plan_pulled_ms": 900}).encode()
    assert w.send(msg("job", job)).status == "filed"
    assert w.send(msg("job", job)).status == "again"
    assert w.index()["job"] == {"start_ms": 0, "plan_pulled_ms": 900}


def test_push_endpoint():
    from starlette.testclient import TestClient

    w = World()
    client = TestClient(sw.create_app(w.v))
    a, b = rec(0)
    push = lambda a, b: {"message": {"attributes": a, "data": base64.b64encode(b).decode(), "messageId": "1"},  # noqa: E731
                         "subscription": "projects/p/subscriptions/s"}
    assert client.post("/validate", json=push(a, b)).status_code == 204
    assert client.post("/validate", json=push(a, b + b"x")).status_code == 204  # refused: taken, logged
    assert client.post("/validate", json=push(*msg("result", (FIXTURE / "result.json").read_bytes()))).status_code == 503
    assert client.post("/validate", json={"nope": 1}).status_code == 400
    assert client.post("/validate", content=b"not json").status_code == 400
    assert w.index()["tables"]["0"] == json.loads(record(0))


def test_a_done_session_stays_done_and_a_later_run_is_passed_over():
    w = World()
    for m in everything():
        w.send(m)
    done = w.index()
    assert done["state"] == "done" and done["result"] is not None
    later = [msg("plan", PLAN, attempt=2), *chunks(0, 7, attempt=2)[:1], rec(0, attempt=2)]
    for m in later:
        assert w.send(m) == ("again", "a run after the session's result")
    assert w.index() == done
    assert not [n for n in w.blobs.objects if "/2-1000/" in n]  # no chunk of it kept


def test_a_run_after_the_result_is_logged_once_at_info(caplog):
    w = World()
    for m in everything():
        w.send(m)
    with caplog.at_level("INFO", logger=sw.log.name):
        for m in [msg("plan", PLAN, attempt=2, started=7), *chunks(0, 7, attempt=2, started=7)[:2]]:
            w.send(m)
    lines = [r for r in caplog.records if "played again" in r.getMessage()]
    assert len(lines) == 1 and lines[0].levelname == "INFO"
    assert lines[0].getMessage() == f"session played again after its result: session '{SID}', attempt 2, started 7"


def test_a_later_run_plays_again_from_where_the_last_left_off():
    """A later run before any result: the session is playing, with its
    records started over. (A session given up stays failed: below.)"""
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    assert w.send(msg("plan", PLAN, attempt=2)).status == "filed"
    ix = w.index()
    assert (ix["state"], ix["attempt"], ix["tables"], ix["result"]) == ("playing", 2, {}, None)


def _result(**change):
    r = json.loads((FIXTURE / "result.json").read_bytes())
    for k, v in change.items():
        if k.startswith("table_"):
            t, field = k.split("_", 2)[1:]
            r["table"][int(t)][field] = v
        else:
            r[k] = v
    return msg("result", json.dumps(r).encode())


@pytest.mark.parametrize("change", [dict(hands=81), dict(tables=3), dict(net=1), dict(bought=1), dict(rebuys=9),
                                    dict(sumsq="1"), dict(stops={"cap": 1, "clock": 1}), dict(table_1_hands=41),
                                    dict(table_0_net=0), dict(table_0_stop_reason="clock"), dict(table_0_table=1)])
def test_a_signed_result_that_disagrees_with_the_records_is_refused(change):
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    got = w.send(_result(**change))
    assert got.status == "refused" and "disagree with the tables' records" in got.note, got
    assert w.index()["result"] is None and w.index()["state"] == "playing"
    assert w.send(everything()[-1]).status == "filed"  # the runner's own result still files


def test_a_tied_attempt_is_ordered_by_its_start():
    w = World()
    for m in everything()[:5]:
        w.send(m)
    later = [sw_run(m, 1, 2000) for m in everything(size=11)]
    for m in later:
        assert w.send(m).status == "filed"
    assert (w.index()["attempt"], w.index()["started"], w.index()["state"]) == (1, 2000, "done")
    for t in range(TABLES):
        assert w.log(t, run=(1, 2000)) == (FIXTURE / "hands" / f"{t}.jsonl").read_bytes()
    for m in everything()[5:]:  # the same attempt, started earlier: dropped
        assert w.send(m) == ("again", "an earlier attempt")
    assert w.send(sw_run(everything()[1], 1, "x")).status == "refused"


def sw_run(m, attempt, started):
    a, b = m
    return signed(SECRET, {**a, "attempt": str(attempt), "started": str(started)}, b), b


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


def test_the_result_files_the_boards_the_session_pages_read():
    """The stats filed with the result are SessionDir's for the same files."""
    from session_dir import SessionDir

    want = SessionDir(FIXTURE.parent).stats(SID)
    for size in (1, 7, 100):  # any chunking of the same hands
        w = World()
        for m in everything(size):
            w.send(m)
        assert w.index()["stats"] == want, size


def test_boards_read_from_chunks_that_moved_are_not_filed():
    """If the index's chunks move while the boards are read, they are not
    filed (the next message files them), and a result waits for them."""
    w = World()
    if w.kind != "memory":
        pytest.skip("the race is staged on the memory store's own records")
    store = w.open()
    for m in everything()[:-1]:
        if m[0]["kind"] == "record" and m[0]["table"] == "1":
            continue  # table 1 not yet complete
        run(sw.Validator(store, w.blobs).handle(*m))
    last_record = rec(1)
    real_get = w.blobs.get
    moved = []

    def get(name):  # the first chunk read: another delivery moves table 0's cursor meanwhile
        if not moved:
            store._data["sessions"][SID]["chunks"]["0"]["next"] += 1
            moved.append(name)
        return real_get(name)

    w.blobs.get = get
    assert run(sw.Validator(store, w.blobs).handle(*last_record)).status == "filed"
    assert moved and store._data["sessions"][SID].get("stats") is None
    store._data["sessions"][SID]["chunks"]["0"]["next"] -= 1
    w.blobs.get = real_get
    result = msg("result", (FIXTURE / "result.json").read_bytes())
    assert run(sw.Validator(store, w.blobs).handle(*result)).status == "filed"  # the result files the boards first
    assert store._data["sessions"][SID]["stats"] is not None


def test_boards_are_filed_when_the_run_completes_result_or_not():
    w = World()
    ms = everything()
    for m in ms[:-1]:
        w.send(m)
    ix = w.index()
    assert ix["result"] is None and "partial" not in ix["stats"]
    from session_dir import SessionDir
    assert ix["stats"] == SessionDir(FIXTURE.parent).stats(SID)


def test_the_boards_are_read_a_chunk_at_a_time(monkeypatch):
    """Each chunk is read, then its hands added, before the next is read:
    never the whole logs in memory."""
    import session_dir

    w = World()
    events = []
    real_get, real_add = w.blobs.get, session_dir.Boards.add
    w.blobs.get = lambda name: events.append("get") or real_get(name)
    monkeypatch.setattr(session_dir.Boards, "add", lambda self, h: events.append("add") or real_add(self, h))
    for m in everything(size=10):
        w.send(m)
    runs = "".join("g" if e == "get" else "a" for e in events)
    assert runs.count("g") == 8 and re.fullmatch(r"(ga+)+", runs), runs


def test_a_dead_lettered_plan_files_what_played_as_partial():
    from session_dir import SessionDir

    w = World()
    ms = [m for m in everything(size=10) if m[0]["kind"] != "result"]
    for m in ms:
        if not (m[0]["kind"] == "record" and m[0]["table"] == "1") and not (
                m[0]["kind"] == "hands" and m[0]["table"] == "1" and int(m[0]["seq"]) >= 2):
            w.send(m)
    assert w.index()["stats"] is None if "stats" in w.index() else True
    assert run(w.v.fail(SID)) is True and run(w.v.fail("other-1")) is False
    ix = w.index()
    assert ix["state"] == "failed" and ix["stats"]["partial"] is True
    assert ix["stats"]["hands"] == 40  # table 1 has no record yet: its 20 filed hands have no challenger
    full = SessionDir(FIXTURE.parent).stats(SID)
    assert ix["stats"]["hands"] < full["hands"]


OTHER = {"restarts": 1, "at": 900.0}  # another session, still the sweep's


def finish(w, way):
    """Session SID finished one way (or, "playing", not at all)."""
    if way == "result":
        for m in everything():
            w.send(m)
    elif way == "dead letter, no run begun":
        assert run(w.v.fail(SID)) is True
    elif way == "dead letter, partial boards":
        for m in [m for m in everything() if m[0]["kind"] != "result"][:-4]:
            w.send(m)
        assert run(w.v.fail(SID)) is True and w.index()["stats"]["partial"]
    else:
        for m in everything()[:-1]:
            w.send(m)


@pytest.mark.parametrize("way", ["result", "dead letter, no run begun", "dead letter, partial boards", "playing"])
def test_a_finished_session_leaves_the_open_record_and_only_it(way):
    """The sweep is run by hand: a finished session is dropped from its
    open record (one document) by what finishes it, not left for a sweep."""
    import session_sweep

    w = World()
    run(w.open().put(session_sweep.KIND, session_sweep.OPEN, {SID: {"restarts": 0, "at": 0.0}, "s-other": OTHER}))
    finish(w, way)
    left = run(w.open().get(session_sweep.KIND, session_sweep.OPEN))
    if way == "playing":
        assert w.index()["state"] == "playing" and set(left) == {SID, "s-other"}
    else:
        assert w.index()["state"] in ("done", "failed") and left == {"s-other": OTHER}


def test_a_drop_that_fails_leaves_the_finish_standing_and_a_sweep_drops_it(monkeypatch, caplog):
    import session_sweep

    w = World()
    run(w.open().put(session_sweep.KIND, session_sweep.OPEN, {SID: {"restarts": 0, "at": 0.0}}))
    store_type = type(w.open())
    real = store_type.update

    async def update(self, kind, key, change):
        if kind == session_sweep.KIND:
            raise RuntimeError("the store went away")
        return await real(self, kind, key, change)

    monkeypatch.setattr(store_type, "update", update)
    assert [w.send(m).status for m in everything()] == ["filed"] * len(everything())
    assert w.index()["state"] == "done" and SID in run(w.open().get(session_sweep.KIND, session_sweep.OPEN))
    assert f"session {SID} finished, but it was not dropped" in caplog.text
    monkeypatch.setattr(store_type, "update", real)
    counts = run(session_sweep.Sweep(w.open(), object(), w.v.fail, clock=lambda: 5000.0).run())
    assert counts["closed"] == 1 and run(w.open().get(session_sweep.KIND, session_sweep.OPEN)) == {}


def test_a_dead_letter_after_a_complete_run_keeps_its_whole_boards():
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    whole = w.index()["stats"]
    run(w.v.fail(SID))
    assert w.index()["stats"] == whole and w.index()["state"] == "failed"
    w = World()
    for m in everything():
        w.send(m)
    assert run(w.v.fail(SID)) == "finished"
    assert w.index()["state"] == "done"  # a result came: nothing to give up


def test_the_dead_letter_endpoint():
    from starlette.testclient import TestClient

    w = World()
    client = TestClient(sw.create_app(w.v))
    push = lambda attrs: {"message": {"attributes": attrs, "data": "", "messageId": "1"}}  # noqa: E731
    assert client.post("/dead", json=push({"session": SID})).status_code == 204
    assert w.index()["state"] == "failed"
    assert client.post("/dead", json=push({"session": "../x"})).status_code == 204
    assert client.post("/dead", json={"nope": 1}).status_code == 400

def test_a_result_waits_for_its_boards(monkeypatch):
    async def nothing(self, sid):
        return None

    monkeypatch.setattr(sw.Validator, "close", nothing)
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    assert w.send(everything()[-1]) == ("later", "result before its whole boards are filed")


def test_a_redelivery_files_the_boards_its_first_delivery_died_before(monkeypatch):
    w = World()
    ms = everything()[:-1]
    for m in ms[:-1]:
        w.send(m)
    real = sw.Validator.close
    calls = []

    async def dies(self, sid):
        calls.append(sid)
        if len(calls) == 1:
            raise RuntimeError("the instance went away")
        return await real(self, sid)

    monkeypatch.setattr(sw.Validator, "close", dies)
    with pytest.raises(RuntimeError):
        w.send(ms[-1])  # filed, then died before the boards: Pub/Sub delivers it again
    assert w.index().get("stats") is None
    assert w.send(ms[-1]).status == "again" and w.index()["stats"] is not None


def test_a_dead_letter_reads_past_an_expired_chunk():
    w = World()
    ms = [m for m in everything(size=10) if m[0]["kind"] != "result"
          and not (m[0]["kind"] == "record" and m[0]["table"] == "1")]
    for m in ms:
        w.send(m)
    del w.blobs.objects[chunk_name(SID, (1, 1000), 0, 2)]
    assert run(w.v.fail(SID)) is True
    assert w.index()["stats"]["partial"] is True and w.index()["stats"]["hands"] == 20


def test_a_later_run_drops_the_boards_of_the_last():
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    assert w.index()["stats"] is not None
    assert w.send(msg("plan", PLAN, attempt=2)).status == "filed"
    assert w.index()["stats"] is None


def test_a_dead_letter_before_the_last_messages_gives_way_to_whole_boards():
    """The plan's dead letter and the validating messages come on separate
    subscriptions: partial boards filed early are replaced when the run
    completes after all, and a result waits for the whole boards."""
    from session_dir import SessionDir

    w = World()
    ms = everything()
    last = [m for m in ms if m[0]["kind"] == "record" and m[0]["table"] == "1"]
    for m in ms[:-1]:
        if m not in last:
            w.send(m)
    assert run(w.v.fail(SID)) is True
    assert w.index()["stats"]["partial"] is True
    for m in last:
        assert w.send(m).status == "filed"
    assert w.send(ms[-1]).status == "filed"
    ix = w.index()
    assert ix["state"] == "done" and "partial" not in ix["stats"]
    assert ix["stats"] == SessionDir(FIXTURE.parent).stats(SID)


def test_a_result_waits_while_the_boards_are_partial(monkeypatch):
    w = World()
    ms = everything()
    for m in ms[:-1]:
        w.send(m)
    run(w.open().update("sessions", SID, lambda ix: {**ix, "stats": {**ix["stats"], "partial": True}}))

    async def nothing(self, sid):
        return None

    monkeypatch.setattr(sw.Validator, "close", nothing)
    assert w.send(ms[-1]) == ("later", "result before its whole boards are filed")


def test_partial_boards_never_replace_whole_ones():
    """fail() read the index before the whole boards were filed: its
    partial boards are then not filed over them."""
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    whole = w.index()["stats"]
    stale = {**w.index(), "stats": None}
    run(w.v._file_boards(SID, stale, partial=True))
    assert w.index()["stats"] == whole


def test_a_dead_letter_files_failed_and_its_boards_in_one_write():
    """If the chunks move while the dead letter's boards are read, nothing is
    filed for that read; it reads again, and gives up (503: delivered
    again) only if the index keeps moving."""
    w = World()
    store = w.open()
    if w.kind != "memory":
        pytest.skip("the race is staged on the memory store's own records")
    ms = [m for m in everything(size=10) if m[0]["kind"] != "result"
          and not (m[0]["kind"] == "record" and m[0]["table"] == "1")]
    v = sw.Validator(store, w.blobs)
    for m in ms:
        run(v.handle(*m))
    real_get = w.blobs.get
    moves = {"left": 1}

    def get(name):  # another delivery moves table 0's cursor while the boards are read
        if moves["left"]:
            moves["left"] -= 1
            store._data["sessions"][SID]["chunks"]["0"]["next"] += 1
        return real_get(name)

    w.blobs.get = get
    assert run(v.fail(SID)) is True  # the first read is not filed; the second matches, and files
    ix = store._data["sessions"][SID]
    assert ix["state"] == "failed" and ix["stats"]["partial"] is True

    moves["left"] = 10 ** 6  # it never stops moving
    store._data["sessions"][SID].pop("stats")
    store._data["sessions"][SID]["state"] = "playing"
    assert run(v.fail(SID)) is None
    assert store._data["sessions"][SID]["state"] == "playing" and "stats" not in store._data["sessions"][SID]


def test_a_dead_letter_for_a_run_that_completed_files_whole_boards():
    from session_dir import SessionDir

    w = World()
    for m in everything()[:-1]:
        w.send(m)
    run(w.open().update("sessions", SID, lambda ix: {**ix, "stats": None}))  # the close never got to run
    assert run(w.v.fail(SID)) is True
    ix = w.index()
    assert ix["state"] == "failed" and ix["stats"] == SessionDir(FIXTURE.parent).stats(SID)


def test_a_result_filed_while_a_dead_letter_reads_stays_done():
    w = World()
    store = w.open()
    if w.kind != "memory":
        pytest.skip("the race is staged on the memory store's own records")
    v = sw.Validator(store, w.blobs)
    ms = everything()
    for m in ms[:-1]:
        run(v.handle(*m))
    store._data["sessions"][SID]["stats"] = None  # the dead letter will build boards
    done = {**store._data["sessions"][SID]}
    real_get, hit = w.blobs.get, []

    def get(name):  # the result is filed meanwhile
        if not hit:
            hit.append(1)
            store._data["sessions"][SID].update(state="done", result={"hands": 80},
                                                stats=done.get("stats") or {"hands": 80})
        return real_get(name)

    w.blobs.get = get
    assert run(v.fail(SID)) == "finished"  # nothing given up: the sweep counts it finished
    assert store._data["sessions"][SID]["state"] == "done"


def test_a_dead_letter_with_nothing_to_build_rereads_if_a_run_began_meanwhile():
    """No run had begun when the dead letter read the index; one begins
    before it writes: it does not mark that run failed without boards."""
    w = World()
    store = w.open()
    real, staged = store.transact, []

    async def transact(keys, change):
        if not staged:  # the first attempt's plan echo lands between the read and the write
            staged.append(1)
            await real([("sessions", SID)], lambda got: {k: {**v, "attempt": 1, "started": 1000, "state": "playing", "echo": True, "tables": {}, "chunks": {}} for k, v in got.items()})
        return await real(keys, change)

    store.transact = transact
    v = sw.Validator(store, w.blobs)
    assert run(v.fail(SID)) is True
    ix = run(store.get("sessions", SID))
    assert ix["state"] == "failed" and (ix.get("stats") or {}).get("partial") is True


def test_a_session_given_up_stays_failed_when_a_later_run_turns_up(caplog):
    """fail() gave the session up (failed, partial boards); a later run's
    plan echo then arrives (a restart still starting, or a slow run that
    was dead-lettered): it is passed over, so the session does not go back
    to playing with no sweep watching it."""
    w = World()
    assert w.send(msg("plan", PLAN)).status == "filed"
    assert w.send(chunks(0, 7)[0]).status == "filed"
    assert run(w.v.fail(SID)) is True
    before = w.index()
    assert before["state"] == "failed" and before["stats"]["partial"] is True
    with caplog.at_level(logging.INFO, logger="obgl.session_worker"):
        got = w.send(msg("plan", PLAN, attempt=2, started=2000))
    assert got.status == "again" and got.note == sw.AFTER_FAILED
    assert w.send(rec(0, attempt=2, started=2000)).status == "again"
    assert w.index() == before
    assert [r.getMessage() for r in caplog.records if "played again" in r.getMessage()] == [
        f"session played again after it was given up: session '{SID}', attempt 2, started 2000"]


def test_the_sweep_gives_up_only_a_session_still_quiet_when_it_writes():
    """fail(quiet_since=...) (the sweep's give-up): a session filed into
    after quiet_since is not given up, whether that filing came before
    fail() read the index, between its read and its write (the first run's
    plan echo here), or on the boards path; without quiet_since (/dead)
    it is failed as before."""
    w = World()
    store = w.open()
    real, staged = store.transact, []

    async def transact(keys, change):
        if not staged:  # a run's plan echo is filed (updated 1000) after fail() read the index
            staged.append(1)
            assert (await w.v.handle(*msg("plan", PLAN))).status == "filed"
        return await real(keys, change)

    store.transact = transact
    assert run(sw.Validator(store, w.blobs, clock=lambda: 1000.0).fail(SID, quiet_since=500.0)) is None
    store.transact = real
    assert w.index()["state"] == "playing"
    assert run(w.v.fail(SID, quiet_since=500.0)) is None  # filed into since, seen at the read
    assert w.send(chunks(0, 7)[0]).status == "filed"
    assert run(w.v.fail(SID, quiet_since=999.0)) is None  # the boards path
    assert w.index()["state"] == "playing" and w.index().get("stats") is None
    assert run(w.v.fail(SID, quiet_since=1000.0)) is True  # quiet since its last filing
    assert w.index()["state"] == "failed"


def test_a_session_given_up_before_its_run_began_has_its_price_given_back():
    """Nothing played (no run began): failed, and its owner's price given
    back in the same write, as an open session's that never came up is.
    One whose run began (partly played, or wholly with no result), or
    whose index records no price (filed before sessions were paid for, so
    never charged), is failed with no refund."""
    import credits
    for begun in (False, "partly", "wholly", "unpriced"):
        w = World()
        store = w.open()
        owner = w.index()["owner"]
        if begun == "unpriced":  # filed before sessions were paid for: no price taken, none given back
            run(store.update("sessions", SID, lambda ix: {k: v for k, v in ix.items() if k != "price"}))
        else:
            run(store.update("sessions", SID, lambda ix: {**ix, "price": 137}))
        run(store.put(credits.KIND, owner, {"balance": 50, "day": "2026-12-16"}))
        if begun == "partly":
            assert w.send(msg("plan", PLAN)).status == "filed"
        elif begun == "wholly":  # every table's boards, and no result
            for m in everything()[:-1]:
                w.send(m)
        assert run(w.v.fail(SID)) is True
        ix, bal = w.index(), run(store.get(credits.KIND, owner))["balance"]
        if begun:
            assert ix["state"] == "failed" and "refunded" not in ix and bal == 50, begun
        else:
            assert ix["state"] == "failed" and ix["refunded"] == 137 and bal == 50 + 137
            run(w.v.fail(SID))  # a second give-up (a dead letter delivered again): given back once
            assert run(store.get(credits.KIND, owner))["balance"] == bal


def test_a_dead_letter_fails_a_session_however_recently_filed():
    w = World()
    assert w.send(msg("plan", PLAN)).status == "filed"
    assert run(w.v.fail(SID)) is True and w.index()["state"] == "failed"


def test_the_quiet_check_is_in_the_write_on_both_paths():
    """A filing that moves only `updated` (same run, same boards and
    cursors: a job message, say) between fail()'s read and its write is
    still seen: the quiet check is part of the conditional write, on the
    nothing-to-build path and on the boards path."""
    for begun in (False, True):
        w = World()
        store = w.open()
        if begun:
            assert w.send(msg("plan", PLAN)).status == "filed" and w.send(chunks(0, 7)[0]).status == "filed"
        real, staged = store.transact, []

        async def transact(keys, change, real=real, staged=staged):
            if not staged:
                staged.append(1)
                await real([("sessions", SID)], lambda got: {k: {**v, "updated": 2000.0} for k, v in got.items()})
            return await real(keys, change)

        store.transact = transact
        assert run(sw.Validator(store, w.blobs, clock=lambda: 1000.0).fail(SID, quiet_since=1500.0)) is None, begun
        assert w.index()["state"] == ("playing" if begun else "queued"), begun
def test_the_sweep_endpoint_gives_up_a_session_through_fail():
    """POST /sweep runs the sweep it was given; a session restarted to the
    limit with nothing filed is given up as a dead letter is: failed (no run began:
    no boards); without a sweep there is no /sweep."""
    from starlette.testclient import TestClient
    import session_sweep

    class Started:
        n = 0

        def start(self):
            Started.n += 1
            return "execution"

    w = World()
    v = w.v
    store = v.store
    run(store.update("sessions", SID, lambda ix: {**ix, "queued_at": 0.0}))
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"restarts": session_sweep.RESTARTS, "at": 0.0}}))
    assert TestClient(sw.create_app(v)).post("/sweep").status_code in (404, 405)
    sweep = session_sweep.Sweep(store, Started(), v.fail, clock=lambda: 10_000.0)
    client = TestClient(sw.create_app(v, sweep))
    dry = client.post("/sweep?dry_run=1")  # says what it would do, and does none of it
    assert dry.status_code == 200 and dry.json() == {"dry_run": True, "sessions": [
        {"session": SID, "action": "give_up", "quiet_s": 10_000, "restarts": session_sweep.RESTARTS}]}, dry.text
    assert w.index()["state"] != "failed" and SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    assert client.post("/sweep?dry_run=yes").status_code == 400
    got = client.post("/sweep")
    assert got.status_code == 200 and got.json() == {"restarted": 0, "given_up": 1, "closed": 0, "finished": 0, "ticked": 0}, got.text
    ix = w.index()
    assert ix["state"] == "failed" and "stats" not in ix and ix["updated"] == 1000.0 and Started.n == 0  # no run began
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
            return {"restarted": 1, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}

    client = TestClient(sw.create_app(World().v, Flaky()), raise_server_exceptions=False)
    assert client.post("/sweep").status_code == 500
    got = client.post("/sweep")
    assert got.status_code == 200 and got.json() == {"restarted": 1, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
    assert Flaky.calls == 2


def test_the_sweep_needs_the_session_job_with_a_durable_store():
    v = World().v
    assert sw.sweep_from_env({}, v) is None  # a local run on the memory store
    with pytest.raises(SystemExit, match="OBGL_SESSION_JOB"):
        sw.sweep_from_env({"OBGL_AUTH_STORE": "firestore"}, v)
    with pytest.raises(SystemExit, match="OBGL_SESSION_JOB"):
        sw.sweep_from_env({"OBGL_PUBLIC_URL": "https://x.example"}, v)
    s = sw.sweep_from_env({"OBGL_SESSION_JOB": "projects/p-12345/locations/us-central1/jobs/session"}, v)
    assert s.give_up == v.fail and s.store is v.store


def test_the_real_sweep_does_not_give_up_a_run_that_files_after_it_looked():
    """The sweep and Validator.fail together: the sweep reads a stale
    session at its restart limit; the first run's plan echo is filed
    before the give-up writes; the session stays playing and open."""
    import session_sweep

    w = World()
    v = w.v
    store = v.store
    run(store.update("sessions", SID, lambda ix: {**ix, "queued_at": 0.0}))
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"restarts": session_sweep.RESTARTS, "at": 0.0}}))

    async def give_up(sid, quiet_since):
        assert (await v.handle(*msg("plan", PLAN))).status == "filed"  # updated 1000
        return await v.fail(sid, quiet_since)

    counts = run(session_sweep.Sweep(store, object(), give_up, clock=lambda: 5000.0).run())
    assert counts["given_up"] == 0 and w.index()["state"] == "playing"
    assert SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))


def test_the_real_sweep_counts_a_result_filed_as_it_gives_up_finished():
    """The sweep and Validator.fail together: the sweep reads a stale
    session at its restart limit; its result is filed before the give-up
    reads; the session stays done, counted finished, and leaves the open
    record."""
    import session_sweep

    w = World()
    v = w.v
    store = v.store
    run(store.update("sessions", SID, lambda ix: {**ix, "queued_at": 0.0}))
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"restarts": session_sweep.RESTARTS, "at": 0.0}}))

    async def give_up(sid, quiet_since):
        await store.update("sessions", sid, lambda ix: {**ix, "state": "done", "result": {"hands": 80}, "updated": 1000.0})
        return await v.fail(sid, quiet_since)

    counts = run(session_sweep.Sweep(store, object(), give_up, clock=lambda: 5000.0).run())
    assert counts == {"restarted": 0, "given_up": 0, "closed": 0, "finished": 1, "ticked": 0}, counts
    assert w.index()["state"] == "done" and run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}


def test_the_real_sweep_counts_a_session_deleted_as_it_gives_up_closed():
    """The sweep and Validator.fail together: the session is deleted (its
    account went) after the sweep read it; fail() finds none, and the
    sweep counts it closed, not given up."""
    import session_sweep

    w = World()
    v = w.v
    store = v.store
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"restarts": session_sweep.RESTARTS, "at": 0.0}}))

    async def give_up(sid, quiet_since):
        await store.delete("sessions", sid)
        return await v.fail(sid, quiet_since)

    counts = run(session_sweep.Sweep(store, object(), give_up, clock=lambda: 5000.0).run())
    assert counts == {"restarted": 0, "given_up": 0, "closed": 1, "finished": 0, "ticked": 0}, counts
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}
