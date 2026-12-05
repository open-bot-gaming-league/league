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
        return sw.Validator(self.open(), self.blobs)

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
    """A later run before any result: the session is playing (from queued
    or any state an earlier run left), with its records started over."""
    w = World()
    for m in everything()[:-1]:
        w.send(m)
    run(w.open().update("sessions", SID, lambda ix: {**ix, "state": "failed"}))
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
