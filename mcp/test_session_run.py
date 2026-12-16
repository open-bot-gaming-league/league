"""session_run.py: an open session's waves started, stepped and stopped,
against a fake Run API and a clock the test moves."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import math
import re
from pathlib import Path

import pytest

import session_jobs
import session_open as so
import session_run as sr
import session_scheduler as ss
from jobs import RunApiError
from oauth.store import MemoryStore
from session_blobs import MemoryBlobs

SID = "s-open"
GIB = ss.GIB


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class FakeWaves:
    def __init__(self):
        self.runs, self.reads, self.done, self.fail, self.cancels = [], [], {}, None, []

    def run(self, job, env, tasks, timeout_s):
        if self.fail is not None:
            raise self.fail
        name = f"projects/p/locations/r/jobs/{job}/executions/e{len(self.runs)}"
        self.runs.append({"job": job, "env": dict(env), "tasks": tasks, "timeout_s": timeout_s, "name": name})
        return name

    def execution(self, name):
        self.reads.append(name)
        return {"name": name, "completionTime": self.done.get(name)}

    def cancel(self, name):  # not in Waves: a stop must never cancel (a cancel kills a table's last record)
        self.cancels.append(name)


SEAT = GIB  # a seat's memory limit
PLAN = {"session": SID, "tables": 0, "limits": {"memory_bytes": SEAT},
        "challenger": {"name": "Mine", "module_sha": "c" * 64, "memory_bytes": GIB // 2},
        "pool": [{"name": f"F{i}", "module_sha": f"{i}" * 64, "memory_bytes": 64 << 20} for i in range(5)]}


def world(rate=50.0, budget=ss.BUDGET_USD, size=ss.HANDS_MIN):
    store, bucket, waves, clock = MemoryStore(), MemoryBlobs(), FakeWaves(), Clock()
    r = sr.Runner(store, bucket, waves, clock=clock, budget=budget)
    p = r.first(PLAN, {}, clock(), size)
    p["field"]["rate"] = rate
    asyncio.run(store.put(so.PROGRESS, SID, p))
    return r, store, bucket, waves, clock


def progress(store):
    return asyncio.run(store.get(so.PROGRESS, SID))


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.UTC).isoformat().replace("+00:00", "Z")


def report(store, clock, tables, hands, hz, first_hand, state="running"):
    """Each table's latest record: hands so far, its rate, hand 1 ended at first_hand."""
    for t in tables:
        asyncio.run(store.put(*so.table_key(SID, t), {"claim": "e", "record": {
            "table": t, "state": state, "hands": hands,
            "wall": {"hz": hz, "clock0": iso(first_hand), "elapsed_ms": max(0, round((clock() - first_hand) * 1000))}},
            "chunks": {"next": 0, "hands": 0, "got": {}}, "updated": clock()}))


def test_the_first_wave_fits_the_field_and_starts_with_its_deadline():
    r, store, bucket, waves, clock = world()
    p = progress(store)
    w = p["launches"][0]
    assert p["next_table"] == w["tables"] >= 1 and w["first"] == 0 and w["execution"] is None
    asyncio.run(r.launch(SID, w))
    run = waves.runs[0]
    assert run["job"] == session_jobs.job_name(sr.CLASSES[w["size"]])
    assert set(run["env"]) == set(session_jobs.WAVE_ENV) and run["env"]["OBGL_SESSION_ID"] == SID
    assert int(run["env"]["OBGL_SESSION_TABLES"]) == w["tables"] and run["tasks"] == sr.launch_of(w).tasks
    deadline = int(run["env"]["OBGL_SESSION_DEADLINE"])
    # no later than WALL_MAX after the latest its first hand can come
    assert deadline <= clock() + ss.START_LOST_AFTER + ss.WALL_MAX + ss.STOP_AFTER
    assert run["timeout_s"] >= deadline - clock()
    assert progress(store)["launches"][0]["execution"] == run["name"]


def test_a_wave_alone_can_not_spend_past_the_budget_by_its_deadline():
    r, store, *_ = world()
    w = progress(store)["launches"][0]
    l = sr.launch_of(w)
    assert l.cost(w["deadline"]) <= ss.BUDGET_USD + 1e-9 or w["deadline"] - l.at <= ss.BILLED_MIN


def test_steps_are_one_every_five_seconds_however_many_records_ask():
    r, store, bucket, waves, clock = world(rate=1.0)  # a slow field: the step will want more tables
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    n0 = progress(store)["next_table"]
    clock.t += ss.MEASURE_AFTER + ss.START_S
    report(store, clock, range(n0), hands=30, hz=1.0, first_hand=clock.t - ss.MEASURE_AFTER - 1)

    async def many():
        await asyncio.gather(*(r.step(SID) for _ in range(20)))

    asyncio.run(many())
    p = progress(store)
    assert p["step"] == 2 and len(p["launches"]) == 2 and len(waves.runs) == 2
    clock.t += 1
    asyncio.run(many())
    assert progress(store)["step"] == 2 and len(waves.runs) == 2  # inside the 5 s: no step
    assert not bucket.objects  # not stopped: no marker
    second = p["launches"][1]
    assert second["first"] == n0 and p["next_table"] == n0 + second["tables"]


def test_a_stop_writes_the_marker_once_and_cancels_nothing():
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    n = progress(store)["next_table"]
    clock.t += 200
    report(store, clock, range(n), hands=ss.HANDS_MIN // n + 1, hz=100.0, first_hand=clock.t - 70)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["stop"] == "target" and bucket.objects[f"sessions/{SID}/stop"] == b"target\n"
    assert waves.cancels == [] and p["launches"][0]["ended"] is None and p["marked"] == clock()
    del bucket.objects[f"sessions/{SID}/stop"]
    clock.t += 6
    asyncio.run(r.step(SID))
    assert f"sessions/{SID}/stop" not in bucket.objects  # marked: not written again
    assert progress(store)["launches"][0]["ended"] is None  # its tables stop at the marker; it ends on completion
    # its execution completed: ended then, and not before
    waves.done[waves.runs[0]["name"]] = iso(clock.t - 2)
    clock.t += 6
    asyncio.run(r.step(SID))
    # Times are epoch seconds: pytest.approx compares them absolutely (abs=), as its
    # relative default allows ~1 s at the fake clock and ~30 min at a real epoch.
    assert progress(store)["launches"][0]["ended"] == pytest.approx(clock.t - 8, abs=1e-3)


def test_a_wave_with_no_word_ends_only_past_its_deadline():
    r, store, bucket, waves, clock = world()
    waves.fail = TimeoutError("no answer")
    w = progress(store)["launches"][0]
    asyncio.run(r.launch(SID, w))
    assert progress(store)["launches"][0]["execution"] is None and progress(store)["launches"][0]["ended"] is None
    clock.t = sr.latest_end(w) - 1
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] is None
    clock.t += 1
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] == sr.latest_end(w) >= w["deadline"] + w["timeout_s"]
    assert len(waves.runs) == 0  # never started again


@pytest.mark.parametrize("status", [500, 502, 503, 504, 408, 429])
def test_a_start_answered_with_an_error_that_may_have_run_is_held_like_no_answer(status):
    # A 5xx may come after the execution was made: its cost stays held, its
    # tables stay the session's, and it is never started again.
    r, store, bucket, waves, clock = world()
    waves.fail = RunApiError(status, "unavailable")
    w = progress(store)["launches"][0]
    asyncio.run(r.launch(SID, w))
    assert progress(store)["launches"][0]["ended"] is None
    clock.t += 6
    waves.fail = None
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["launches"][0]["ended"] is None and len(waves.runs) == 0
    assert p["spent"] > 0  # its cost counted while it may run
    clock.t = sr.latest_end(w)
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] == sr.latest_end(w)


@pytest.mark.parametrize("status", sorted(__import__("jobs").REFUSED))
def test_a_definite_refusal_ends_the_wave_at_once(status):
    r, store, bucket, waves, clock = world()
    waves.fail = RunApiError(status, "no")
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    assert progress(store)["launches"][0]["ended"] == clock()


class Failing(MemoryStore):
    """A store whose next `fail` transactions raise before writing."""

    def __init__(self, fail):
        super().__init__()
        self.fail, self.tries = fail, 0

    async def transact(self, keys, change):
        self.tries += 1
        if self.fail:
            self.fail -= 1
            raise RuntimeError("the store failed (a test)")
        return await super().transact(keys, change)


def failing_world(fail, monkeypatch):
    monkeypatch.setattr(sr, "WAVE_PAUSE", 0)
    r, store, bucket, waves, clock = world()
    w = progress(store)["launches"][0]
    r.store = Failing(fail)
    r.store._data = store._data  # the same records, behind a failing transact
    return r, w, waves


def test_a_started_waves_name_is_filed_on_a_later_try_when_the_store_fails(monkeypatch):
    r, w, waves = failing_world(sr.WAVE_TRIES - 1, monkeypatch)
    asyncio.run(r.launch(SID, w))
    got = asyncio.run(r.store.get(so.PROGRESS, SID))["launches"][0]
    assert got["execution"] == waves.runs[0]["name"] and r.store.tries == sr.WAVE_TRIES


def test_a_started_waves_name_never_filed_is_logged_and_not_raised(monkeypatch, caplog):
    r, w, waves = failing_world(sr.WAVE_TRIES, monkeypatch)
    asyncio.run(r.launch(SID, w))  # no raise: the wave has started, and is never started again
    got = asyncio.run(r.store.get(so.PROGRESS, SID))["launches"][0]
    assert got["execution"] is None and r.store.tries == sr.WAVE_TRIES and len(waves.runs) == 1
    errors = [x for x in caplog.records if x.levelname == "ERROR"]
    assert len(errors) == 1 and waves.runs[0]["name"] in errors[0].getMessage()


def test_a_known_wave_ends_on_its_completion_not_its_deadline():
    # Its task timeout counts from each task's start: a task that started
    # late can outlive deadline + DEADLINE_MARGIN. Its completion says when.
    r, store, bucket, waves, clock = world()
    w = progress(store)["launches"][0]
    asyncio.run(r.launch(SID, w))
    clock.t = w["deadline"] + sr.DEADLINE_MARGIN + 5
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] is None
    waves.done[waves.runs[0]["name"]] = iso(clock.t - 1)
    clock.t += 6
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] == pytest.approx(clock.t - 7, abs=1e-3)


def test_a_known_wave_read_and_not_complete_has_not_ended_however_late():
    # The API says it is running: its cost stays held, stopped or not.
    r, store, bucket, waves, clock = world()
    w = progress(store)["launches"][0]
    asyncio.run(r.launch(SID, w))
    clock.t = sr.latest_end(w) + 600
    asyncio.run(r.step(SID, force=True))
    p = progress(store)
    assert p["launches"][0]["ended"] is None and p["spent"] > 0
    asyncio.run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {**got[(so.PROGRESS, SID)], "stop": "budget"}}))
    asyncio.run(r.step(SID, force=True))
    p = progress(store)
    assert p["launches"][0]["ended"] is None and p["spent"] > 0

def test_a_known_wave_whose_completion_is_never_read_ends_at_its_latest_end():
    r, store, bucket, waves, clock = world()
    w = progress(store)["launches"][0]
    asyncio.run(r.launch(SID, w))

    def unreadable(name):
        raise TimeoutError("no answer")

    waves.execution = unreadable
    clock.t = sr.latest_end(w) - 1
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] is None
    clock.t += 1
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["launches"][0]["ended"] == sr.latest_end(w)


def test_the_waves_deadlines_hold_at_most_reserve_budgets_together():
    # With no worker stepping, every wave runs to its deadline: together
    # they cost at most RESERVE budgets; a wave that would pass it is not filed.
    budget = 0.01  # less than a wave costs to its wall: the budget sets the deadlines
    r, store, bucket, waves, clock = world(rate=1.0, budget=budget)
    p = progress(store)
    first = sr.launch_of(p["launches"][0])
    held = 0
    for i in range(6):
        l = ss.Launch(first.size, p["next_table"], first.tables, first.per_task, clock() + i, None)
        w = sr.launch_dict(p, l, p["step"] + 1 + i, budget)
        if w is None:
            held += 1
            continue
        p["launches"].append(w)
        p["next_table"] += l.tables
    costs = [sr.launch_of(w).cost(w["deadline"]) for w in p["launches"]]
    assert sum(costs) <= sr.RESERVE * budget + 1e-9
    assert costs[0] == pytest.approx(budget) and held >= 1
    # a wave ended gives back what its deadline held
    p["launches"][0]["ended"] = first.at + ss.BILLED_MIN
    l = ss.Launch(first.size, p["next_table"], first.tables, first.per_task, clock() + 10, None)
    assert sr.launch_dict(p, l, 99, budget) is not None


def test_a_step_files_no_wave_the_reserve_can_not_hold(monkeypatch):
    r, store, bucket, waves, clock = world(rate=1.0)
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    n0 = progress(store)["next_table"]
    clock.t += ss.MEASURE_AFTER + ss.START_S
    report(store, clock, range(n0), hands=30, hz=1.0, first_hand=clock.t - ss.MEASURE_AFTER - 1)
    monkeypatch.setattr(sr, "RESERVE", 0.0)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["step"] == 2 and len(p["launches"]) == 1 and len(waves.runs) == 1 and p["next_table"] == n0


def outgrew(store, clock, t, *entries):
    """Table t's last record: ended on an outgrowth, entries (name, memory) outgrown."""
    asyncio.run(store.put(*so.table_key(SID, t), {"claim": "e", "record": {
        "table": t, "state": "done", "stop_reason": "outgrowth", "hands": 3, "wall": {"hz": 1.0, "clock0": iso(clock() - 30)},
        "entries": [{"name": n, "module_sha": m, "memory_bytes": b, "outgrew": True} for n, m, b in entries]},
        "chunks": {"next": 0, "hands": 0, "got": {}}, "updated": clock()}))


def test_the_plan_memory_key_is_gos():
    src = (Path(__file__).parent.parent / "poker/arena/session/plan.go").read_text()
    assert re.search(r'Memory uint64 `json:"' + sr.MEMORY + r',omitempty"`', src)


def test_an_outgrown_challenger_is_raised_its_peak_filed_and_its_next_wave_told():
    r, store, bucket, waves, clock = world(rate=1.0, budget=1.0)
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    assert waves.runs[0]["env"]["OBGL_SESSION_MEMORY"] == "{}"
    before = progress(store)["field"]["table_bytes"]
    clock.t += ss.START_S + 5
    outgrew(store, clock, 0, ("Mine", "c" * 64, GIB // 2 + 5))
    asyncio.run(r.step(SID, force=True))
    p = progress(store)
    want = math.ceil(sr.RAISE * (GIB // 2 + 5))
    assert p["memory"]["raised"] == {"Mine": want} and p["outgrown"] == [0]
    assert p["field"]["table_bytes"] == before - GIB // 2 + want
    peak = asyncio.run(store.get(sr.PEAKS, "c" * 64 + ".-"))
    assert peak["peak_bytes"] == GIB // 2 + 5 and peak["outgrowths"] == 1
    clock.t += 6
    asyncio.run(r.step(SID))  # counted once
    assert asyncio.run(store.get(sr.PEAKS, "c" * 64 + ".-"))["outgrowths"] == 1 and progress(store)["outgrown"] == [0]
    # a later outgrowth seen using less keeps the higher peak, and counts
    asyncio.run(store.put(sr.PEAKS, "c" * 64 + ".-", {"peak_bytes": GIB, "outgrowths": 1, "at": 1.0}))
    clock.t += 6
    outgrew(store, clock, 1, ("Mine", "c" * 64, GIB // 2))
    asyncio.run(r.step(SID, force=True))
    peak = asyncio.run(store.get(sr.PEAKS, "c" * 64 + ".-"))
    assert peak["peak_bytes"] == GIB and peak["outgrowths"] == 2 and progress(store)["outgrown"] == [0, 1]
    # a wave filed from now on carries the raised reservation to its tasks
    p = progress(store)
    l = sr.launch_of(p["launches"][0])
    w = sr.launch_dict(p, ss.Launch(l.size, p["next_table"], 1, 1, clock(), None), p["step"] + 1, 1.0)
    asyncio.run(r.launch(SID, w))
    assert json.loads(waves.runs[-1]["env"]["OBGL_SESSION_MEMORY"]) == p["memory"]["raised"]
    assert p["memory"]["raised"]["Mine"] == want  # table 1 ran with the plan's: its report raises it no further


def test_a_table_already_counted_in_the_write_is_not_counted_again():
    # Two steps that both read it before either wrote: the write's own copy decides.
    p = {"memory": sr.memory_of(PLAN), "outgrown": [3], "field": {"table_bytes": 0}, "launches": []}
    out, got = {}, {(sr.PEAKS, "c" * 64 + ".-"): None}
    sr.Runner._outgrown(p, {3: [{"name": "Mine", "module_sha": "c" * 64, "memory_bytes": GIB}]}, got, out, 1.0)
    assert out == {} and p["memory"]["raised"] == {} and p["outgrown"] == [3]


def test_reservations_rise_from_what_the_table_ran_with_and_stop_at_a_seat():
    m = sr.memory_of(PLAN)
    base = dict(m["bots"])
    assert sr.raise_for(m, [{"name": "F1", "memory_bytes": 10}], base) == [] and m["raised"]["F1"] == math.ceil(sr.RAISE * (64 << 20))
    once = m["raised"]["F1"]
    # a table seated with the raised reservation raises it again
    assert sr.raise_for(m, [{"name": "F1", "memory_bytes": 10}], {**base, "F1": once}) == []
    assert m["raised"]["F1"] == math.ceil(sr.RAISE * once)
    # a late report from a table seated before the raise never lowers it
    assert sr.raise_for(m, [{"name": "F1", "memory_bytes": 10}], base) == [] and m["raised"]["F1"] == math.ceil(sr.RAISE * once)
    assert sr.raise_for(m, [{"name": "Mine", "memory_bytes": SEAT - 1}], base) == [] and m["raised"]["Mine"] == SEAT
    # what stops it is outgrowing a whole seat, not a raise to one
    assert sr.raise_for(m, [{"name": "Mine", "memory_bytes": SEAT}], base) == []
    assert sr.raise_for(m, [{"name": "Mine", "memory_bytes": SEAT}], {**base, "Mine": SEAT}) == ["Mine"]


def test_a_bot_with_data_has_the_seat_less_its_data():
    # A seat holds memory and data together: Mine's 300 MiB of data leave it
    # SEAT - 300 MiB, the most a raise gives it, and outgrowing that is a whole seat.
    data = 300 << 20
    plan = {**PLAN, "challenger": {**PLAN["challenger"], "data_bytes": data}}
    m = sr.memory_of(plan)
    assert m["full"]["Mine"] == SEAT - data and m["full"]["F0"] == SEAT
    base = dict(m["bots"])
    assert sr.raise_for(m, [{"name": "Mine", "memory_bytes": SEAT - data - 1}], base) == []
    assert m["raised"]["Mine"] == SEAT - data
    assert sr.raise_for(m, [{"name": "Mine", "memory_bytes": SEAT - data}], {**base, "Mine": SEAT - data}) == ["Mine"]
    # never reserved: seated with its whole seat, and counted so
    unreserved = {**plan, "challenger": {k: v for k, v in plan["challenger"].items() if k != "memory_bytes"}}
    assert sr.memory_of(unreserved)["bots"]["Mine"] == SEAT - data
    # a session's progress kept before the plan said data has no full: its seat stands
    old = {k: v for k, v in sr.memory_of(PLAN).items() if k != "full"}
    assert sr.raise_for(old, [{"name": "Mine", "memory_bytes": SEAT}], {**base, "Mine": SEAT}) == ["Mine"]


def test_many_tables_of_one_wave_outgrowing_raise_once():
    """Ten tables seated with the same reservation, outgrowing at it in one
    step, are one measurement: one RAISE, no stop, ten counted."""
    p = {"memory": sr.memory_of(PLAN), "outgrown": [], "field": {"table_bytes": 0},
         "launches": [{"first": 0, "tables": 10, "raised": {}}]}
    grown = {t: [{"name": "Mine", "module_sha": "c" * 64, "memory_bytes": GIB // 2}] for t in range(10)}
    out = {}
    full = sr.Runner._outgrown(p, grown, {(sr.PEAKS, "c" * 64 + ".-"): None}, out, 1.0)
    assert full == set() and p["memory"]["raised"] == {"Mine": math.ceil(sr.RAISE * (GIB // 2))}
    assert out[(sr.PEAKS, "c" * 64 + ".-")]["outgrowths"] == 10

def test_no_reservation_is_a_whole_seat():
    plan = {**PLAN, "challenger": {"name": "Mine", "module_sha": "c" * 64},
            "pool": [{"name": "F0", "module_sha": "0" * 64, "memory_bytes": 0}] + PLAN["pool"][1:]}
    m = sr.memory_of(plan)
    assert m["bots"]["Mine"] == SEAT and m["bots"]["F0"] == SEAT
    assert sr.table_bytes(m) == SEAT + SEAT + 4 * (64 << 20)


def test_outgrowths_from_tables_seated_below_a_seat_never_stop_the_session():
    """Two tables of the first wave outgrow 0.95 of a seat in one step,
    and later one of a wave filed before that: the first raises the reservation to a whole seat,
    and none of them ran with one, so none stops the session. A table of
    a wave filed after, seated with the whole seat, that outgrows it does."""
    r, store, bucket, waves, clock = world(rate=1.0, budget=1.0)
    first = progress(store)["launches"][0]
    assert first["tables"] == 2
    asyncio.run(r.launch(SID, first))
    # a second wave filed before any outgrowth: seated with the plan's
    p = progress(store)
    l = sr.launch_of(first)
    old = sr.launch_dict(p, ss.Launch(l.size, p["next_table"], 1, 1, clock(), None), p["step"] + 1, 1.0)
    assert old["raised"] == {}
    key = (so.PROGRESS, SID)
    asyncio.run(store.transact([key], lambda got: {key: {**got[key], "launches": got[key]["launches"] + [old],
                                                         "next_table": got[key]["next_table"] + 1}}))
    clock.t += ss.START_S + 5
    near = SEAT * 95 // 100
    outgrew(store, clock, 0, ("Mine", "c" * 64, near))
    outgrew(store, clock, 1, ("Mine", "c" * 64, near))
    asyncio.run(r.step(SID, force=True))
    p = progress(store)
    assert not p.get("stop") and p["memory"]["raised"] == {"Mine": SEAT} and sorted(p["outgrown"]) == [0, 1]
    clock.t += 6
    outgrew(store, clock, old["first"], ("Mine", "c" * 64, near))
    asyncio.run(r.step(SID, force=True))
    p = progress(store)
    assert not p.get("stop") and p["memory"]["raised"] == {"Mine": SEAT}
    assert asyncio.run(store.get(sr.PEAKS, "c" * 64 + ".-"))["outgrowths"] == 3
    w = sr.launch_dict(p, ss.Launch(l.size, p["next_table"], 1, 1, clock(), None), p["step"] + 1, 1.0)
    assert w["raised"] == {"Mine": SEAT}
    asyncio.run(store.transact([key], lambda got: {key: {**got[key], "launches": got[key]["launches"] + [w],
                                                         "next_table": got[key]["next_table"] + 1}}))
    clock.t += 6
    outgrew(store, clock, w["first"], ("Mine", "c" * 64, SEAT))
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] == "outgrown"


def loading(store, clock, tables, state="loading", seq=1):
    """Each table's record before its first hand, heard now: a task's
    loading record (before it fetches), or the runner's hand1 record
    (seated, dealing hand 1)."""
    for t in tables:
        asyncio.run(store.put(*so.table_key(SID, t), {"claim": "e", "record": {"table": t, "state": state, "hands": 0,
                    "seq": seq, "wall": {"hz": 0.0}}, "chunks": {"next": 0, "hands": 0, "got": {}}, "updated": clock()}))


def test_a_first_wave_not_heard_from_61_s_after_launch_is_still_starting():
    """A step 61 s after the launch, before any record came (the tasks
    were fetching their bots), must not stop the session start_failed."""
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    clock.t += 61
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] is None and f"sessions/{SID}/stop" not in bucket.objects


def test_a_table_not_yet_playing_heard_lately_is_alive_past_the_start_window():
    r, store, bucket, waves, clock = world()
    tables = range(progress(store)["launches"][0]["tables"])
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    clock.t += 140
    loading(store, clock, tables)
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] is None
    # Past the window, seated and dealing hand 1 (the runner's record after
    # its load), heard now. Nothing is heard during a fetch: a fetch past
    # START_LOST_AFTER is lost, whatever this rule says.
    clock.t += ss.START_LOST_AFTER - 140 + 5
    loading(store, clock, tables, state="hand1", seq=2)
    clock.t += ss.LOST_AFTER - 1
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] is None
    clock.t += 2  # and now silent past LOST_AFTER
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] == "start_failed"


def test_a_start_never_heard_from_stops_at_the_start_window():
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    clock.t += ss.START_LOST_AFTER
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] is None
    clock.t += 1
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["stop"] == "start_failed" and bucket.objects[f"sessions/{SID}/stop"] == b"start_failed\n"


class NoReads(MemoryBlobs):
    """The worker's grant on the run bucket: create, never read."""

    def get(self, name):
        raise PermissionError("403: no storage.objects.get")


def test_a_stop_marker_already_there_is_the_marker():
    r, store, _, waves, clock = world()
    bucket = NoReads()
    r.bucket = bucket
    bucket.objects[f"sessions/{SID}/stop"] = b"budget\n"  # an earlier writer's
    key = (so.PROGRESS, SID)
    asyncio.run(store.transact([key], lambda got: {key: {**got[key], "stop": "start_failed"}}))
    asyncio.run(r._stopping(SID))
    assert progress(store)["marked"] is not None and bucket.objects[f"sessions/{SID}/stop"] == b"budget\n"



def test_a_refused_wave_ended_and_a_session_that_never_played_stops_start_failed():
    r, store, bucket, waves, clock = world()
    waves.fail = RunApiError(403, "denied")
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    assert progress(store)["launches"][0]["ended"] == clock()
    clock.t += 6
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["stop"] == "start_failed" and f"sessions/{SID}/stop" in bucket.objects


def test_tables_that_never_come_up_stop_the_session():
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    clock.t += ss.START_LOST_AFTER + 1
    asyncio.run(r.step(SID))
    assert progress(store)["stop"] == "start_failed" and f"sessions/{SID}/stop" in bucket.objects and waves.cancels == []


def test_a_wave_whose_start_timed_out_is_never_started_again_and_is_replaced_under_new_numbers():
    # A budget that pays for a replacement while the timed-out wave's own
    # cost is still held (it may be running: it is ended only by evidence).
    r, store, bucket, waves, clock = world(rate=1.0, budget=1.0)
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    n0 = progress(store)["next_table"]
    t0 = clock.t
    clock.t += ss.START_S
    report(store, clock, range(n0), hands=1, hz=1.0, first_hand=clock.t)
    clock.t = t0 + ss.START_S + ss.MEASURE_AFTER + 1
    report(store, clock, range(n0), hands=30, hz=1.0, first_hand=t0 + ss.START_S)
    waves.fail = TimeoutError("no answer")
    asyncio.run(r.step(SID))
    second = progress(store)["launches"][1]
    assert second["execution"] is None and second["ended"] is None
    waves.fail = None
    clock.t += ss.START_LOST_AFTER + 1
    report(store, clock, range(n0), hands=90, hz=1.0, first_hand=t0 + ss.START_S)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert len(p["launches"]) == 3 and p["launches"][2]["first"] == second["first"] + second["tables"]
    assert len(waves.runs) == 2  # the first wave and the replacement: the timed-out one never again


def test_the_step_files_the_first_hand_and_the_spend():
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    clock.t += 40
    report(store, clock, [0], hands=10, hz=50.0, first_hand=clock.t - 5)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["first_hand"] == pytest.approx(clock.t - 5, abs=1e-3) and p["spent"] > 0


def test_the_trace_says_each_steps_decision_and_numbers_the_waves(caplog):
    """The trace: the first wave (wave 1, step 1), each step's wait while
    the tables start, the second wave once the measured rate falls short,
    numbered 2 whatever step filed it, and the stop; then nothing more. The
    log names waves by that number."""
    caplog.set_level("INFO", logger="obgl.sessions")
    r, store, bucket, waves, clock = world(rate=1.0)
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    n0 = progress(store)["next_table"]
    t0 = clock.t
    for _ in range(3):  # starting: nothing played yet
        clock.t += sr.STEP_EVERY
        loading(store, clock, range(n0))
        asyncio.run(r.step(SID))
    clock.t = t0 + ss.START_S + ss.MEASURE_AFTER + 1
    report(store, clock, range(n0), hands=32, hz=1.0, first_hand=t0 + ss.START_S)  # 31 hands since hand 1 in 31 s
    asyncio.run(r.step(SID))
    asyncio.run(r.launch(SID, progress(store)["launches"][1]))
    clock.t += sr.STEP_EVERY
    report(store, clock, range(n0), hands=ss.HANDS_MIN, hz=1.0, first_hand=clock.t - ss.WALL_MIN - 1)
    asyncio.run(r.step(SID))
    p = progress(store)
    tr = p["trace"]
    assert [(e["step"], e["do"], e["why"]) for e in tr] == [
        (1, "launch", "first"), (2, "wait", "starting"), (3, "wait", "starting"), (4, "wait", "starting"),
        (5, "launch", "short"), (6, "stop", "target")]
    assert tr[0]["wave"] == 1 and tr[0]["tables"] == n0 and tr[0]["rate"] == sr.PREDICTED_RATE and not tr[0]["measured"]
    assert "played" not in tr[1] and tr[1]["hands"] == 0
    second = p["launches"][1]
    assert second["wave"] == 2 and second["step"] == 5 and tr[4]["wave"] == 2 and tr[4]["first"] == n0
    assert tr[4]["measured"] and tr[4]["rate"] == 1.0 and tr[4]["by_end"] < ss.HANDS_MIN and tr[4]["played"] > 0
    assert tr[5]["stop"] == "target" and tr[5]["hands"] == ss.HANDS_MIN * n0 and tr[5]["at"] == clock.t
    assert p["trace_dropped"] == 0
    clock.t += sr.STEP_EVERY
    asyncio.run(r.step(SID))
    assert len(progress(store)["trace"]) == 6  # stopped: no more decisions
    said = [m.getMessage() for m in caplog.records if ": wave " in m.getMessage()]
    assert any(f": wave 2, {second['tables']} tables" in m for m in said) and not any(": wave 5" in m for m in said)
    # Each step's kept entry is logged as it is kept (the first wave's, made before the session had an id, is in its run line).
    logged = [json.loads(m.getMessage().split(" trace ", 1)[1]) for m in caplog.records if f"session {SID} trace " in m.getMessage()]
    assert logged == tr[1:]


def test_the_trace_is_bounded_and_keeps_every_launch_and_stop():
    """Past TRACE_MAX entries a step that only waited or held a wave back
    is counted, not kept; a launch or stop is kept whatever the count. A session's progress with
    a whole trace stays small (its size is measured here)."""
    r, store, *_ = world()
    p = progress(store)
    full = {"step": 9, "at": 1_000_000.123, "do": "wait", "why": "on_course", "hands": 123456, "spent": 0.123456,
            "played": 123.4, "rate": 123.45, "measured": True, "by_end": 123456}
    room = sr.TRACE_MAX - len(p["trace"])  # the first wave's entry is in already
    kept = [sr.trace(p, {**full, "step": i + 2}) for i in range(sr.TRACE_MAX + 50)]
    assert all(kept[:room]) and not any(kept[room:])  # a dropped entry is not given back, so not logged
    sr.trace(p, {**full, "do": "held", "why": "short", "tables": 4, "size": "c2m4"})
    sr.trace(p, {**full, "do": "launch", "why": "short", "wave": 9, "tables": 32, "size": "c8m32", "first": 999})
    sr.trace(p, {**full, "do": "stop", "why": "budget", "stop": "budget"})
    assert len(p["trace"]) == sr.TRACE_MAX + 2 and p["trace_dropped"] == 52
    assert [e["do"] for e in p["trace"][-2:]] == ["launch", "stop"]
    size = len(json.dumps(p))
    assert size < 64 << 10, size  # a Firestore document holds 1 MiB


def test_a_session_filed_before_the_trace_steps_on():
    r, store, bucket, waves, clock = world()
    p = progress(store)
    del p["trace"], p["trace_dropped"]
    asyncio.run(store.put(so.PROGRESS, SID, p))
    clock.t += sr.STEP_EVERY
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["step"] == 2 and [e["why"] for e in p["trace"]] == ["starting"]


def test_a_closed_session_takes_no_more_steps():
    r, store, bucket, waves, clock = world()
    asyncio.run(store.put(so.PROGRESS, SID, {**progress(store), "closed": clock()}))
    clock.t += 100
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["step"] == 1


def test_the_field_reserves_the_challenger_and_the_five_largest_defenders():
    p = lambda c, pool: {"limits": {"memory_bytes": 1000}, "challenger": {"name": "C", "memory_bytes": c},  # noqa: E731
                         "pool": [{"name": f"P{i}", "memory_bytes": m} for i, m in enumerate(pool)]}
    f = sr.field_of(p(100, (1, 50, 7, 9, 3, 40)), {"d": 5})
    assert f.table_bytes == 100 + 50 + 40 + 9 + 7 + 3 and f.data_bytes == 5
    f = sr.field_of(p(100, (10, 30)), {})
    assert f.table_bytes == 100 + 30 * 5  # a pool of two draws with repeats: the largest, five times


# Two measured sessions of the beginner five and Perch at the step that
# launched their wave 2 (seconds from queued): when each table's hand 1
# ended, the step's hands split between the tables by their whole-run
# rates, and the 5 s hz both tables' records gave. In hindsight the first
# needed a third table (its two would have had ~9,380 hands by AIM); the
# second didn't (~10,070).
REPLAYS = {
    "needed": {"at": 56.2, "hand1": [19.9, 26.7], "hands": [1641, 1114], "hz": 38.29},
    "not needed": {"at": 44.0, "hand1": [11.1, 15.0], "hands": [1618, 1098], "hz": 38.37},
}


def replay(case, hz=False):
    c = REPLAYS[case]
    docs = {t: {"record": {"table": t, "state": "running", "hands": h, "wall": {
        "hz": c["hz"], "clock0": iso(h1), "elapsed_ms": round((c["at"] - h1) * 1000)}}, "updated": c["at"]}
        for t, (h1, h) in enumerate(zip(c["hand1"], c["hands"]))}
    wave = {"wave": 1, "size": "c1m2", "first": 0, "tables": 2, "per_task": 1, "at": 0.0, "deadline": 460.0}
    s = sr.snapshot({"launches": [wave], "first_hand": min(c["hand1"])}, docs, c["at"])
    if hz:  # as the scheduler read it before: each record's 5 s hz
        s = dataclasses.replace(s, tables={t: dataclasses.replace(x, rate=c["hz"]) for t, x in s.tables.items()})
    f = ss.Field(table_bytes=1_051_131_904, data_bytes=181_765_463, rate=sr.PREDICTED_RATE)
    return ss.step(s, f, 2)


def test_a_tables_rate_is_its_whole_play_so_far_not_its_5_s_hz():
    """The 5 s hz launched a third table in both sessions; the whole-run
    rate launches it only where it was needed."""
    assert replay("needed", hz=True).launch is not None and replay("not needed", hz=True).launch is not None
    d = replay("not needed")
    assert d.launch is None and d.why == "on_course" and d.measured and 43 < d.rate < 45
    d = replay("needed")
    assert d.launch is not None and d.launch.tables == 1 and d.why == "short" and 41 < d.rate < 43


def test_a_rate_waits_for_RATE_AFTER_of_the_tables_play():
    rec = {"hands": 40, "wall": {"hz": 50.0, "elapsed_ms": round(sr.RATE_AFTER * 1000) - 1}}
    assert sr.rate_of(rec) == 0.0  # too soon to count
    assert sr.rate_of({**rec, "wall": {"elapsed_ms": 10_000}}) == 3.9  # hands since hand 1: 39 in 10 s
    assert sr.rate_of({"hands": 7}) == 0.0  # a record with no play time yet


def test_a_100k_session_steps_to_100k_hands_on_its_own_budget():
    """Its progress carries its size: 10,000 hands is no stop for it, its
    waves are sized for 100,000 and held to 9 times a 10K session's budget;
    it stops when its hands are in (the cap, which its target is)."""
    r, store, bucket, waves, clock = world(rate=45.0, size=100_000)
    p = progress(store)
    assert p["size"] == {"hands": 100_000, "budget": pytest.approx(9 * ss.BUDGET_USD)}
    first = p["launches"][0]
    assert first["tables"] == ss.need(100_000, 45.0, ss.AIM) and sr.launch_of(first).cost(first["deadline"]) > ss.BUDGET_USD
    asyncio.run(r.launch(SID, first))
    n = p["next_table"]
    clock.t += ss.START_S + 70
    report(store, clock, range(n), hands=45 * 70, hz=45.0, first_hand=clock.t - 70)  # past 10,000 hands, 70 s in
    asyncio.run(r.step(SID))
    p = progress(store)
    assert n * 45 * 70 > ss.HANDS_MIN and not p.get("stop") and p["trace"][-1]["why"] == "on_course"
    clock.t += 60
    report(store, clock, range(n), hands=100_000 // n + 1, hz=45.0, first_hand=clock.t - 130)
    asyncio.run(r.step(SID))
    assert progress(store)["stop"] == "hands_max"


def test_a_session_begun_before_sizes_steps_as_a_10k_one():
    r, store, bucket, waves, clock = world()
    p = progress(store)
    del p["size"]
    asyncio.run(store.put(so.PROGRESS, SID, p))
    assert r.size_of(p) == {"hands": ss.HANDS_MIN, "budget": ss.BUDGET_USD}
    asyncio.run(r.launch(SID, p["launches"][0]))
    n = p["next_table"]
    clock.t += 200
    report(store, clock, range(n), hands=ss.HANDS_MIN // n + 1, hz=100.0, first_hand=clock.t - 70)
    asyncio.run(r.step(SID))
    assert progress(store)["stop"] == "target"


def test_a_100k_session_on_a_slow_field_spends_past_a_10k_budget_without_stopping():
    """Its steps go by its own budget: at 10 hands a second it gets a
    second wave and plays on past what a 10K session may spend, until the
    wall, never stopping for the budget."""
    r, store, bucket, waves, clock = world(rate=45.0, size=100_000)
    p = progress(store)
    asyncio.run(r.launch(SID, p["launches"][0]))
    clock.t += ss.START_S + 40
    first_hand = clock.t - 40
    report(store, clock, range(p["next_table"]), hands=400, hz=10.0, first_hand=first_hand)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert len(p["launches"]) == 2 and not p.get("stop")
    asyncio.run(r.launch(SID, p["launches"][1]))
    clock.t += 200
    report(store, clock, range(p["next_table"]), hands=2400, hz=10.0, first_hand=first_hand)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["spent"] > ss.BUDGET_USD and not p.get("stop")
    clock.t += ss.WALL_MAX
    asyncio.run(r.step(SID))
    assert progress(store)["stop"] == "wall_max"
