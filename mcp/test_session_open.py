"""An open session (session_open.py): its tables filed one document each,
its merge the runner's, and when it is done."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

import session_open as so
from session_blobs import chunk_name
from session_wire import signed
from test_session_worker import FIXTURE, PLAN, PLAN_SHA, SECRET, SID, TABLES, World, backend, chunks, msg, rec, run, tables_messages  # noqa: F401

MERGE = Path(__file__).resolve().parent.parent / "poker" / "arena" / "session" / "testdata" / "merge.json"
FIXED_RESULT = json.loads((FIXTURE / "result.json").read_bytes())


def test_the_merge_is_the_runners():
    fx = json.loads(MERGE.read_text())
    assert so.merge("fx", "x", fx["records"]) == fx["result"]
    assert so.merge("fx", "x", fx["records"][::-1]) == fx["result"]
    # and over the fixture session the worker's tests send, as its runner merged it
    recs = [json.loads((FIXTURE / "tables" / f"{t}.json").read_bytes()) for t in range(TABLES)]
    assert so.merge(SID, PLAN_SHA, recs) == FIXED_RESULT
    with pytest.raises(ValueError):
        so.merge("fx", "x", fx["records"] + fx["records"][:1])


def ended(t, hands=10):
    return {"record": {"state": "done", "hands": hands}, "chunks": {"next": 1, "hands": hands}}


def test_done_once_stopped_and_every_wave_ended_or_complete():
    waves = [{"first": 0, "tables": 2, "ended": None}, {"first": 2, "tables": 2, "ended": None}]
    docs = {0: ended(0), 1: ended(1), 2: ended(2), 3: {"record": {"state": "running", "hands": 5}, "chunks": {"next": 1, "hands": 5}}}
    now = 1000.0
    assert so.done({"next_table": 4, "launches": waves}, docs, now) is None  # not told to stop
    p = {"next_table": 4, "launches": waves, "stop": "target"}
    assert so.done(p, docs, now) is None  # table 3 still playing, its wave running
    docs[3] = ended(3)
    assert so.done(p, docs, now) == ([0, 1, 2, 3], [])
    docs[3] = {"record": {"state": "done", "hands": 9}, "chunks": {"next": 1, "hands": 5}}
    assert so.done(p, docs, now) is None  # its hand log not all filed
    p["launches"][1]["ended"] = 1200.0
    now = 1200.0 + so.DELIVERY_GRACE - 1
    assert so.done(p, docs, now) is None  # its wave ended, but its last messages may still come
    now += 1
    assert so.done(p, docs, now) == ([0, 1, 2, 3], [3])  # the grace past: lost, merged as its last record says
    del docs[2]
    assert so.done(p, docs, now) == ([0, 1, 3], [3])  # nothing of it arrived: not merged
    p["launches"][0]["ended"] = None
    del docs[1]
    assert so.done(p, docs, now) is None  # table 1 not heard from, its wave not ended


def test_done_waits_the_grace_for_a_wave_with_no_table_heard_from():
    p = {"next_table": 2, "stop": "budget", "launches": [{"first": 0, "tables": 2, "ended": 500.0}]}
    assert so.done(p, {}, 500.0) is None
    assert so.done(p, {}, 500.0 + so.DELIVERY_GRACE - 0.5) is None
    assert so.done(p, {}, 500.0 + so.DELIVERY_GRACE) == ([], [])

RECORD_GO = Path(__file__).resolve().parent.parent / "poker" / "arena" / "session" / "record.go"


def test_the_timeline_is_each_tables_times_beside_its_waves():
    """Each table a wave launched, in wave order: the wave's launch, and
    the times its newest record carries (the runner's Wall.Times and
    clock0), in seconds; a table no record of which came has its wave's
    only."""
    def stamp(s):
        return f"2026-12-09T12:00:{s:06.3f}Z"

    t0 = so.epoch(stamp(0))
    progress = {"launches": [{"wave": 1, "first": 0, "tables": 2, "at": t0, "execution": "e0"},
                             {"wave": 2, "first": 2, "tables": 1, "at": t0 + 40, "execution": None}]}
    times = {"up": stamp(8), "loading": stamp(8.5), "ready": stamp(20), "hand1": stamp(20.25)}
    docs = {0: {"record": {"state": "done", "stop_reason": "stopped", "hands": 900,
                           "wall": {"clock0": stamp(20.5), "times": {**times, "ended": stamp(59)}}}},
            2: {"record": {"state": "loading", "hands": 0, "wall": {"times": {"up": stamp(47), "loading": stamp(47.5)}}}}}
    rows = so.timeline(progress, docs)
    assert [(r["table"], r["wave"]) for r in rows] == [(0, 1), (1, 1), (2, 2)]
    a, b, c = rows
    # Seconds from the launch: pytest.approx's relative tolerance on epoch
    # seconds would be half an hour.
    got = [a[k] - t0 for k in ("launched", "up", "loading", "ready", "hand1", "hand1_end", "ended")]
    assert got == pytest.approx([0, 8, 8.5, 20, 20.25, 20.5, 59], abs=1e-3)
    assert a["execution"] == "e0" and a["state"] == "done" and a["stop_reason"] == "stopped" and a["hands"] == 900
    assert b["launched"] == t0 and all(b[k] is None for k in ("up", "loading", "ready", "hand1", "hand1_end", "ended", "state"))
    assert c["up"] - t0 == pytest.approx(47, abs=1e-3) and c["ready"] is None and c["ended"] is None and c["state"] == "loading"
    assert so.timeline(None, {}) == []


def test_compute_is_the_runs_numbers_and_each_tables_rate():
    """A session in two waves: jobs are its waves' tasks, runtime runs from
    the first hand 1 to the last end, total from queued to the last wave's
    end; each table's Hz is its hands over its play."""
    def stamp(s):
        return f"2026-12-09T12:{int(s) // 60:02d}:{s % 60:06.3f}Z"

    q = so.epoch(stamp(0))
    progress = {"launches": [{"wave": 1, "first": 0, "tables": 2, "per_task": 1, "at": q, "ended": q + 124},
                             {"wave": 2, "first": 2, "tables": 1, "per_task": 1, "at": q + 65, "ended": q + 126}]}

    def rec(t, up, hand1, ended, hands):
        return {"table": t, "state": "done", "hands": hands,
                "wall": {"times": {"up": stamp(up), "hand1": stamp(hand1), "ended": stamp(ended)}}}

    recs = [rec(0, 6, 18, 122, 3744), rec(1, 8, 17, 121, 4680), rec(2, 74, 84, 123, 1755)]
    c = so.compute(progress, recs, q, True)
    assert (c["waves"], c["jobs"], c["start"], c["queued"], c["timed"]) == (2, 3, q, True, True)
    assert c["runtime"] == pytest.approx(123 - 17, abs=1e-3) and c["total"] == pytest.approx(126, abs=1e-3)
    assert [round(r["hz"], 3) for r in c["rows"]] == [36.0, 45.0, 45.0]
    assert [r["launched"] - q for r in c["rows"]] == pytest.approx([0, 0, 65], abs=1e-3)
    # Two tables a task: two jobs for three tables in one wave.
    assert so.compute({"launches": [{"wave": 1, "first": 0, "tables": 3, "per_task": 2, "at": q}]}, recs, q, True)["jobs"] == 2
    # Not done: no total; a table still playing: no runtime, and its Hz is not yet known.
    playing = [*recs[:2], {**recs[2], "state": "running", "wall": {"times": {"up": stamp(74), "hand1": stamp(84)}}}]
    c = so.compute(progress, playing, q, False)
    assert c["total"] is None and c["runtime"] is None and c["rows"][2]["hz"] is None and c["rows"][0]["hz"] is not None
    # Done, but the waves' ends were never read: the last table's end.
    c = so.compute({"launches": [{**w, "ended": None} for w in progress["launches"]]}, recs, q, True)
    assert c["total"] == pytest.approx(123, abs=1e-3) and c["total_bound"]
    # The last wave's execution end not yet read, its table's end later than the first wave's: total is
    # never shorter than a table's play, and says it is the least it was.
    late = [*recs[:2], rec(2, 74, 84, 140, 1755)]
    c = so.compute({"launches": [progress["launches"][0], {**progress["launches"][1], "ended": None}]}, late, q, True)
    assert c["total"] == pytest.approx(140, abs=1e-3) and c["total"] >= c["runtime"] and c["total_bound"]
    assert not so.compute(progress, recs, q, True)["total_bound"]
    # A lost table (its end never came): no runtime, and seen, the least its play lasted.
    lost = [*recs[:2], {"table": 2, "state": "running", "hands": 100,
                        "wall": {"clock0": stamp(85), "elapsed_ms": 30_000, "times": {"up": stamp(74), "hand1": stamp(84)}}}]
    c = so.compute(progress, lost, q, True)
    assert c["runtime"] is None and c["rows"][2]["seen"] - q == pytest.approx(115, abs=1e-3) and c["rows"][0]["seen"] is None
    # Why the scheduler stopped it: its progress's stop, None until it has (and for a fixed plan).
    assert so.compute({**progress, "stop": "target"}, recs, q, True)["stop"] == "target"
    assert so.compute(progress, recs, q, True)["stop"] is None and so.compute(None, recs, None, True)["stop"] is None


def test_compute_of_a_session_from_before_the_times_or_of_a_fixed_plan():
    """Records with no Wall.Times (filed before the runner kept them) give
    rows with no times and timed False; a fixed plan (no waves) has a row
    a record, no jobs or waves, and its zero is its first time."""
    old = [{"table": 0, "state": "done", "hands": 40, "wall": {"hz": 900}}, {"table": 1, "state": "done", "hands": 40, "wall": {}}]
    c = so.compute(None, old, None, True)
    assert not c["timed"] and [r["table"] for r in c["rows"]] == [0, 1] and c["start"] is None
    assert (c["jobs"], c["waves"], c["runtime"], c["total"]) == (None, None, None, None)
    assert so.compute({"launches": [{"wave": 1, "first": 0, "tables": 2, "per_task": 1, "at": 5.0}]}, old, 1.0, True)["timed"] is False
    fixed = [{"table": 0, "state": "done", "hands": 10,
              "wall": {"times": {"loading": "2026-12-09T12:00:01Z", "hand1": "2026-12-09T12:00:02Z", "ended": "2026-12-09T12:00:12Z"}}}]
    c = so.compute(None, fixed, None, True)
    assert c["timed"] and c["start"] == so.epoch("2026-12-09T12:00:01Z") and c["rows"][0]["launched"] is None
    assert c["rows"][0]["hz"] == pytest.approx(1.0) and c["runtime"] == pytest.approx(10.0) and c["total"] is None
    # A fixed plan of two tables with one record so far: a row for each, and no runtime until both end.
    c = so.compute(None, fixed, None, False, tables=2)
    assert [r["table"] for r in c["rows"]] == [0, 1] and c["rows"][1]["ended"] is None and c["runtime"] is None
    assert so.compute(None, fixed, None, True, tables=1)["runtime"] == pytest.approx(10.0)
    # A table that played with no hand 1 time would shorten runtime: none then.
    no_hand1 = [*fixed, {"table": 1, "state": "done", "hands": 5, "wall": {"times": {"ended": "2026-12-09T12:00:20Z"}}}]
    assert so.compute(None, no_hand1, None, True, tables=2)["runtime"] is None


def test_the_timeline_reads_the_runners_names():
    """What timeline reads, by the names the runner writes them under."""
    go = RECORD_GO.read_text()
    assert '`json:"times"`' in go and '`json:"clock0,omitempty"`' in go
    for name in ("up", "loading", "ready", "hand1", "ended"):
        assert f'`json:"{name},omitempty"`' in go, name


def test_an_open_sessions_tables_are_filed_each_in_its_own_document():
    w = World()
    assert [w.send(m).status for m in tables_messages()] == ["filed"] * len(tables_messages())
    ix = w.index()
    assert "tables" not in ix and "chunks" not in ix and ix["state"] == "playing" and ix.get("result") is None
    for t in range(TABLES):
        d = w.doc(t)
        assert d["claim"] == "exec-1/0" and d["record"] == json.loads((FIXTURE / "tables" / f"{t}.json").read_bytes())
        log = b"".join(gzip.decompress(w.blobs.get(chunk_name(SID, so.RUN, t, i))) for i in range(d["chunks"]["next"]))
        assert log == (FIXTURE / "hands" / f"{t}.jsonl").read_bytes()


def test_once_told_to_stop_and_complete_the_result_is_the_merge_with_its_boards():
    w = World(stop="target")
    ms = tables_messages()
    for m in ms[:-1]:
        w.send(m)
    assert w.index().get("result") is None  # the last table's record is not in
    w.send(ms[-1])
    ix = w.index()
    assert ix["state"] == "done" and ix["result"] == FIXED_RESULT
    from session_dir import SessionDir
    assert ix["stats"] == SessionDir(FIXTURE.parent).stats(SID)  # the boards the session pages read of the same files


def test_a_closed_session_logs_its_run_and_each_tables_times(caplog):
    """Once closed, the session's run is in the logs (its documents are
    not needed to measure it): one line with its queued time, stop and
    waves, and a line a table as timeline() has it; logged once."""
    w = World(stop="target")
    with caplog.at_level("INFO", logger="obgl.session_worker"):
        for m in tables_messages():
            w.send(m)
        run(w.v.close(SID))  # closed already: nothing more
    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith(f"session {SID} ")]
    runs = [json.loads(m.split(" run ", 1)[1]) for m in said if " run " in m]
    rows = [json.loads(m.split(" table ", 1)[1]) for m in said if " table " in m]
    p = run(w.open().get(so.PROGRESS, SID))
    assert len(runs) == 1 and runs[0]["stop"] == "target" and runs[0]["closed"] == p["closed"]
    assert [(x["first"], x["ended"]) for x in runs[0]["waves"]] == [(x["first"], x.get("ended")) for x in p["launches"]]
    assert rows == json.loads(json.dumps(so.timeline(p, run(so.tables(w.open(), SID, p)))))
    assert len(rows) == TABLES


def test_the_run_line_is_the_progress_the_close_filed(caplog, monkeypatch):
    """A wave's end filed between the close's reads and its write is in
    the run line: it logs what the closing write filed, not what was read
    before it."""
    w = World(stop="target")
    ms = tables_messages()
    for m in ms[:-1]:
        w.send(m)
    p_key, cls = (so.PROGRESS, SID), type(w.open())
    plain, late = cls.transact, []

    async def transact(self, keys, change):
        if ("sessions", SID) in keys and p_key in keys and not late:  # the close: a wave's end lands first
            late.append(1)
            await plain(self, [p_key], lambda got: {p_key: {**got[p_key], "launches": [{**x, "ended": 999.0} for x in got[p_key]["launches"]]}})
        return await plain(self, keys, change)

    monkeypatch.setattr(cls, "transact", transact)
    with caplog.at_level("INFO", logger="obgl.session_worker"):
        w.send(ms[-1])
    runs = [json.loads(r.getMessage().split(" run ", 1)[1]) for r in caplog.records if f"session {SID} run " in r.getMessage()]
    assert late and len(runs) == 1 and [x["ended"] for x in runs[0]["waves"]] == [999.0] * len(runs[0]["waves"])


def test_order_and_redelivery_file_the_same():
    want = World(stop="target")
    for m in tables_messages():
        want.send(m)
    w = World(stop="target")
    ms = tables_messages()
    first = [w.send(m).status for m in ms[::-1]]
    assert set(first) <= {"filed", "again"} and w.index()["state"] == "done"
    # once its result is filed, its secret is gone, and nothing more of it is taken
    assert run(w.open().get("session-secrets", SID)) is None
    assert {w.send(m).status for m in ms} == {"refused"}
    assert w.index() == want.index() and w.tables() == want.tables() and w.blobs.objects == want.blobs.objects



def end_wave(store, at):
    key = (so.PROGRESS, SID)
    run(store.transact([key], lambda got: {key: {**got[key], "launches": [{**got[key]["launches"][0], "ended": at}]}}))


def test_a_wave_ended_is_waited_on_for_its_last_messages():
    # Its execution done is its tasks gone, not their messages in: within
    # DELIVERY_GRACE of its end, nothing is taken as it stands.
    w = World(stop="target")
    end_wave(w.open(), 1000.0 - so.DELIVERY_GRACE + 1)
    run(w.v.close(SID))
    ix = w.index()
    assert ix.get("result") is None and ix["state"] == "queued"
    assert [w.send(m).status for m in tables_messages()] == ["filed"] * len(tables_messages())
    assert w.index()["result"] == FIXED_RESULT


def test_once_closed_its_messages_are_refused_and_the_close_stands():
    # The window between the close's write and its secret's delete: the
    # index, read in each message's write, refuses them.
    w = World(stop="target")
    store = w.open()
    secret = run(store.get("session-secrets", SID))
    end_wave(store, 1000.0 - so.DELIVERY_GRACE)
    run(w.v.close(SID))
    closed = w.index()
    assert closed.get("result") is not None or closed["state"] == "failed"  # (no table played)
    run(store.put("session-secrets", SID, secret))
    assert {w.send(m).status for m in tables_messages()} == {"refused"}
    assert w.index() == closed and w.tables() == {} and not w.blobs.objects


def test_a_close_that_read_before_a_table_came_up_files_nothing(monkeypatch):
    # A record filed between the close's reads and its write (here: the
    # reads stale) is in no result: the write sees the table moved.
    w = World()
    store = w.open()
    assert w.send(rec(1, execution="exec-1/0")).status == "filed"
    key = (so.PROGRESS, SID)
    run(store.transact([key], lambda got: {key: {**got[key], "stop": "target"}}))
    end_wave(store, 1000.0 - so.DELIVERY_GRACE)

    async def stale(store, sid, progress):
        return {}

    monkeypatch.setattr(so, "tables", stale)
    run(w.v.close(SID))
    ix = w.index()
    assert ix.get("result") is None and ix["state"] != "failed" and "refunded" not in ix

def test_another_executions_messages_for_a_claimed_table_are_refused():
    w = World()
    first = chunks(0, 7, execution="exec-1/0")
    assert w.send(first[0]).status == "filed"
    other = chunks(0, 7, execution="exec-2/0")
    assert w.send(other[1]).status == "refused" and w.send(rec(0, execution="exec-2/0")).status == "refused"
    assert w.doc(0)["claim"] == "exec-1/0" and w.doc(0)["record"] is None
    assert w.blobs.get(chunk_name(SID, so.RUN, 0, 1)) is None  # nothing written under another's table
    assert w.send(rec(1, execution="exec-2/0")).status == "filed"  # a table of its own
    assert w.doc(1)["claim"] == "exec-2/0"


class Moving:
    """A store that changes table 0's document just before the close's
    write (the one that files the result), once."""

    def __init__(self, store):
        self.store, self.moved = store, False

    def __getattr__(self, name):
        return getattr(self.store, name)

    async def transact(self, keys, change):
        if ("sessions", SID) in keys and so.table_key(SID, 0) in keys and not self.moved:
            self.moved = True
            doc = await self.store.get(*so.table_key(SID, 0))
            await self.store.put(*so.table_key(SID, 0), {**doc, "updated": doc["updated"] + 1})
        return await self.store.transact(keys, change)


def test_a_table_that_moves_while_the_session_closes_puts_the_close_off():
    w = World(stop="target")
    ms = tables_messages()
    for m in ms[:-1]:
        w.send(m)
    import session_worker as sw
    moving = Moving(w.open())
    assert run(sw.Validator(moving, w.blobs, clock=lambda: 1000.0).handle(*ms[-1])).status == "filed"
    assert moving.moved and w.index().get("result") is None  # read before the move: not filed
    assert w.send(ms[-1]).status == "again"  # the next message (a redelivery) closes it
    assert w.index()["result"] == FIXED_RESULT


@pytest.mark.parametrize("why, m", [
    ("no execution", lambda: (lambda a, b: (signed(SECRET, {k: v for k, v in a.items() if k not in ("execution", "hmac")}, b), b))(*rec(0))),
    ("a table not started", lambda: msg("record", json.dumps({**json.loads((FIXTURE / "tables" / "0.json").read_bytes()),
                                                               "table": TABLES}).encode(),
                                        table=TABLES, seq=json.loads((FIXTURE / "tables" / "0.json").read_bytes())["seq"],
                                        execution="e/0")),
    ("a plan echo", lambda: msg("plan", PLAN, execution="e/0")),
    ("a result", lambda: msg("result", (FIXTURE / "result.json").read_bytes(), execution="e/0")),
])
def test_an_open_session_refuses(why, m):
    w = World()
    out = w.send(m())
    assert out.status == "refused", why
    assert w.tables() == {}
    if why in ("a plan echo", "a result"):
        assert "send only records" in out.note


def test_the_session_pages_read_an_open_sessions_tables():
    from session_store import CloudSessions
    w = World()
    ms = tables_messages()
    for m in ms[:len(ms) * 2 // 3]:
        w.send(m)
    pages = CloudSessions(w.open(), w.blobs, call=lambda f, *a: run(f(*a)))
    s = pages.session(SID)
    filed = sorted(t for t, d in w.tables().items() if d["record"])
    assert filed and [r["table"] for r in s["tables"]] == filed
    # Its run, from its progress (the waves it launched): a row for each table launched, filed or not.
    assert s["compute"]["waves"] == 1 and [r["table"] for r in s["compute"]["rows"]] == list(range(TABLES))


def test_a_tables_message_takes_the_sessions_step_and_the_sweep_takes_one_too():
    import session_run as sr
    import session_worker as sw
    from test_session_run import FakeWaves
    w = World()
    waves, now = FakeWaves(), [5000.0]
    store = w.open()

    def validator():
        return sw.Validator(w.open(), w.blobs, clock=lambda: 1000.0,
                            runner=sr.Runner(w.open(), w.blobs, waves, clock=lambda: now[0]))

    run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {
        **got[(so.PROGRESS, SID)], "step": 1, "last_step_at": 0.0, "first_hand": None, "spent": 0.0,
        "field": {"table_bytes": 1 << 30, "data_bytes": 0, "rate": 50.0},
        "launches": [{"step": 1, "size": "c4m8", "first": 0, "tables": TABLES, "per_task": TABLES, "at": 4990.0,
                      "deadline": 99999.0, "timeout_s": 900, "execution": "projects/p/locations/r/jobs/j/executions/e0",
                      "ended": None}]}}))
    ms = tables_messages()
    assert run(validator().handle(*ms[0])).status == "filed"
    assert run(w.open().get(so.PROGRESS, SID))["step"] == 2  # the message took a step
    assert run(validator().handle(*ms[1])).status == "filed"
    assert run(w.open().get(so.PROGRESS, SID))["step"] == 2  # not again inside its 5 s
    now[0] += 6
    run(validator().tick(SID))  # the sweep's
    assert run(w.open().get(so.PROGRESS, SID))["step"] == 3


def test_a_session_stopped_with_no_table_played_is_failed_and_its_price_given_back(caplog):
    caplog.set_level("INFO", logger="obgl.session_worker")
    import credits
    w = World(stop="start_failed")
    store = w.open()
    run(store.put("credits", "github:1001", {"balance": 900, "day": "2026-12-08"}))
    run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {
        **got[(so.PROGRESS, SID)], "launches": [{"first": 0, "tables": TABLES, "ended": 1000.0 - so.DELIVERY_GRACE}]}}))
    run(w.v.close(SID))
    ix = w.index()
    assert ix["state"] == "failed" and ix["refunded"] == credits.PRICE and ix.get("result") is None
    assert run(w.open().get("credits", "github:1001"))["balance"] == 900 + credits.PRICE
    assert run(w.open().get("session-secrets", SID)) is None and run(w.open().get(so.PROGRESS, SID))["closed"]
    run(w.v.close(SID))  # once
    assert run(w.open().get("credits", "github:1001"))["balance"] == 900 + credits.PRICE
    assert any(f"session {SID} run " in r.getMessage() and '"stop":"start_failed"' in r.getMessage() for r in caplog.records)


OPEN_WAYS = ["closed with its result", "stopped with no table played", "given up"]


def open_beside_another(way):
    """An open session SID made to finish `way`, with another session's
    entry beside its own in the sweep's open record: (world, its store)."""
    import session_sweep
    w = World(stop={"closed with its result": "target", "stopped with no table played": "start_failed"}.get(way))
    store = w.open()
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"at": 0.0}, "s-other": {"at": 1.0}}))
    if way == "stopped with no table played":
        run(store.put("credits", "github:1001", {"balance": 900, "day": "2026-12-08"}))
        run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {
            **got[(so.PROGRESS, SID)], "launches": [{"first": 0, "tables": TABLES, "ended": 1000.0 - so.DELIVERY_GRACE}]}}))
    elif way == "given up":
        for m in tables_messages()[:4]:
            w.send(m)
    return w, store


def finish(w, way):
    if way == "closed with its result":
        for m in tables_messages():
            w.send(m)
    elif way == "stopped with no table played":
        run(w.v.close(SID))
    else:
        assert run(w.v.fail(SID)) is True


def assert_finished_and_dropped(w, store, way):
    import session_sweep
    assert w.index()["state"] == {"closed with its result": "done"}.get(way, "failed")
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {"s-other": {"at": 1.0}}


@pytest.mark.parametrize("way", OPEN_WAYS)
def test_a_finished_open_session_leaves_the_open_record_and_only_it(way):
    """As a fixed one (test_session_worker): what finishes it drops it, not a sweep."""
    w, store = open_beside_another(way)
    finish(w, way)
    assert_finished_and_dropped(w, store, way)


@pytest.mark.parametrize("way", OPEN_WAYS)
def test_a_cleanup_that_fails_after_the_finish_still_drops_it(way, monkeypatch):
    """The finish is committed, then its secret's delete raises: the drop
    does not wait on that cleanup. The session is finished and dropped,
    and the error still reaches the caller."""
    w, store = open_beside_another(way)
    store_type = type(store)
    real = store_type.delete

    async def delete(self, kind, key):
        if kind == "session-secrets":
            raise RuntimeError("the store went away")
        return await real(self, kind, key)

    monkeypatch.setattr(store_type, "delete", delete)
    with pytest.raises(RuntimeError, match="went away"):
        finish(w, way)
    monkeypatch.setattr(store_type, "delete", real)
    assert_finished_and_dropped(w, store, way)


@pytest.mark.parametrize("way", OPEN_WAYS)
def test_a_drop_that_fails_leaves_the_finish_standing_and_a_sweep_drops_it(way, monkeypatch, caplog):
    """The finish is committed, then its drop from the open record fails:
    nothing is raised (the finish stands, logged), its entry is left, and
    the next sweep closes it."""
    import session_sweep
    w, store = open_beside_another(way)
    store_type = type(store)
    real = store_type.update

    async def update(self, kind, key, change):
        if kind == session_sweep.KIND:
            raise RuntimeError("the store went away")
        return await real(self, kind, key, change)

    monkeypatch.setattr(store_type, "update", update)
    finish(w, way)
    assert w.index()["state"] == {"closed with its result": "done"}.get(way, "failed")
    assert SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    assert f"session {SID} finished, but it was not dropped" in caplog.text
    monkeypatch.setattr(store_type, "update", real)
    counts = run(session_sweep.Sweep(store, w.v.fail, w.v.tick, clock=lambda: 1000.0).run())
    assert counts["closed"] == 2 and counts["given_up"] == counts["ticked"] == 0  # it, and s-other (no index: gone)
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}
    assert w.index()["state"] == {"closed with its result": "done"}.get(way, "failed")  # the sweep changed nothing of it


def test_a_100k_session_stopped_with_no_table_played_gets_its_900_back():
    w = World(stop="start_failed")
    store = w.open()
    run(store.put("credits", "github:1001", {"balance": 100, "day": "2026-12-08"}))
    run(store.transact([("sessions", SID)], lambda got: {("sessions", SID): {**got[("sessions", SID)], "size": 100_000, "price": 900}}))
    run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {
        **got[(so.PROGRESS, SID)], "launches": [{"first": 0, "tables": TABLES, "ended": 1000.0 - so.DELIVERY_GRACE}]}}))
    run(w.v.close(SID))
    ix = w.index()
    assert ix["state"] == "failed" and ix["refunded"] == 900
    assert run(w.open().get("credits", "github:1001"))["balance"] == 1000


def test_the_sweep_steps_an_open_session_and_gives_it_up_only_long_after(caplog):
    caplog.set_level("INFO", logger="obgl.session_worker")
    import session_sweep
    w = World()
    store = w.open()
    for m in tables_messages()[:4]:
        w.send(m)
    run(store.put("session-sweep", "open", {SID: {"at": 0}}))
    run(store.transact([("sessions", SID)], lambda got: {("sessions", SID): {**got[("sessions", SID)], "queued_at": 1000.0}}))
    ticked, now = [], [1000.0 + 60]

    async def tick(sid):
        ticked.append(sid)

    sweep = session_sweep.Sweep(store, w.v.fail, tick, clock=lambda: now[0])
    assert run(sweep.run())["ticked"] == 1 and ticked == [SID]
    now[0] = 1000.0 + session_sweep.OPEN_GIVE_UP
    assert run(sweep.run())["given_up"] == 1
    ix = w.index()
    assert ix["state"] == "failed" and ix["stats"]["partial"] and ix.get("result") is None
    assert run(w.open().get("session-secrets", SID)) is None
    assert run(store.get("session-sweep", "open")) == {}  # dropped as it was given up
    runs = [json.loads(r.getMessage().split(" run ", 1)[1]) for r in caplog.records if f"session {SID} run " in r.getMessage()]
    assert len(runs) == 1 and runs[0]["closed"] == run(store.get(so.PROGRESS, SID))["closed"]  # a given-up session logs its run too
    closed, lines = run(store.get(so.PROGRESS, SID))["closed"], len(caplog.records)
    assert run(w.v.fail(SID)) is True  # given up again (a second caller: another sweep)
    assert [r.getMessage() for r in caplog.records[lines:] if f"session {SID} " in r.getMessage()] == []  # logged nothing
    assert run(store.get(so.PROGRESS, SID))["closed"] == closed and w.index()["state"] == "failed"


def test_a_stopped_sessions_tables_send_their_last_records_and_it_closes():
    """A stop that cancelled the wave killed a table before its last
    record went out, so the session never closed. The stop is the marker
    only: the tables
    stop at it, their last records come, and the session closes, with no
    wave cancelled and no sweep."""
    import session_run as sr
    import session_worker as sw
    from test_session_run import FakeWaves
    w = World()
    waves, now = FakeWaves(), [5000.0]
    store = w.open()
    v = sw.Validator(store, w.blobs, clock=lambda: now[0], runner=sr.Runner(store, w.blobs, waves, clock=lambda: now[0]))
    run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {
        **got[(so.PROGRESS, SID)], "step": 1, "last_step_at": 0.0, "first_hand": None, "spent": 0.0, "stop": "start_failed",
        "field": {"table_bytes": 1 << 30, "data_bytes": 0, "rate": 50.0},
        "launches": [{"step": 1, "size": "c4m8", "first": 0, "tables": TABLES, "per_task": TABLES, "at": 4990.0,
                      "deadline": 99999.0, "timeout_s": 900, "execution": "projects/p/locations/r/jobs/j/executions/e0",
                      "ended": None}]}}))
    for m in tables_messages():
        now[0] += 0.5
        assert run(v.handle(*m)).status == "filed"
    assert w.blobs.get(f"sessions/{SID}/stop") == b"start_failed\n"
    ix = w.index()
    assert ix["state"] == "done" and ix["result"] == FIXED_RESULT
    assert run(w.open().get(so.PROGRESS, SID))["closed"] and run(w.open().get("session-secrets", SID)) is None
    assert waves.cancels == []
