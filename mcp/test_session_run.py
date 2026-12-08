"""session_run.py: an open session's waves started, stepped and stopped,
against a fake Run API and a clock the test moves."""

from __future__ import annotations

import asyncio
import datetime
import json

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
        self.runs, self.cancels, self.reads, self.done, self.fail = [], [], [], {}, None

    def run(self, job, env, tasks, timeout_s):
        if self.fail is not None:
            raise self.fail
        name = f"projects/p/locations/r/jobs/{job}/executions/e{len(self.runs)}"
        self.runs.append({"job": job, "env": dict(env), "tasks": tasks, "timeout_s": timeout_s, "name": name})
        return name

    def execution(self, name):
        self.reads.append(name)
        return {"name": name, "completionTime": self.done.get(name)}

    def cancel(self, name):
        self.cancels.append(name)


PLAN = {"session": SID, "tables": 0, "challenger": {"name": "Mine", "memory": GIB // 2},
        "pool": [{"name": f"F{i}", "memory": 64 << 20} for i in range(5)]}


def world(rate=50.0, budget=ss.BUDGET_USD):
    store, bucket, waves, clock = MemoryStore(), MemoryBlobs(), FakeWaves(), Clock()
    r = sr.Runner(store, bucket, waves, clock=clock, budget=budget)
    p = r.first(PLAN, 0, clock())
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
            "table": t, "state": state, "hands": hands, "wall": {"hz": hz, "clock0": iso(first_hand)}},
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
    assert waves.cancels == [] and not bucket.objects  # not stopped: nothing cancelled, no marker
    second = p["launches"][1]
    assert second["first"] == n0 and p["next_table"] == n0 + second["tables"]


def test_a_stop_writes_the_marker_and_cancels_each_running_wave_once():
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    n = progress(store)["next_table"]
    clock.t += 200
    report(store, clock, range(n), hands=ss.HANDS_MIN // n + 1, hz=100.0, first_hand=clock.t - 70)
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["stop"] == "target" and bucket.objects[f"sessions/{SID}/stop"] == b"target\n"
    assert waves.cancels == [waves.runs[0]["name"]] and p["launches"][0]["cancelled_at"] == clock()
    # a cancel asked for is not the wave ended
    assert p["launches"][0]["ended"] is None
    clock.t += 6
    asyncio.run(r.step(SID))
    assert waves.cancels == [waves.runs[0]["name"]] and progress(store)["launches"][0]["ended"] is None
    # its execution completed: ended then, and not before
    waves.done[waves.runs[0]["name"]] = iso(clock.t - 2)
    clock.t += 6
    asyncio.run(r.step(SID))
    assert progress(store)["launches"][0]["ended"] == pytest.approx(clock.t - 8)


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
    assert progress(store)["launches"][0]["ended"] == pytest.approx(clock.t - 7)


def test_a_known_wave_read_and_not_complete_has_not_ended_however_late():
    # The API says it is running: its cost stays held and a stop cancels it.
    r, store, bucket, waves, clock = world()
    w = progress(store)["launches"][0]
    asyncio.run(r.launch(SID, w))
    clock.t = sr.latest_end(w) + 600
    asyncio.run(r.step(SID, force=True))
    p = progress(store)
    assert p["launches"][0]["ended"] is None and p["spent"] > 0
    asyncio.run(store.transact([(so.PROGRESS, SID)], lambda got: {(so.PROGRESS, SID): {**got[(so.PROGRESS, SID)], "stop": "budget"}}))
    asyncio.run(r.step(SID, force=True))
    assert waves.cancels == [waves.runs[0]["name"]] and progress(store)["launches"][0]["ended"] is None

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


def test_a_refused_wave_ended_and_a_session_that_never_played_stops_start_failed():
    r, store, bucket, waves, clock = world()
    waves.fail = RunApiError(403, "denied")
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    assert progress(store)["launches"][0]["ended"] == clock()
    clock.t += 6
    asyncio.run(r.step(SID))
    p = progress(store)
    assert p["stop"] == "start_failed" and f"sessions/{SID}/stop" in bucket.objects and waves.cancels == []


def test_tables_that_never_come_up_stop_the_session_and_cancel_their_wave():
    r, store, bucket, waves, clock = world()
    asyncio.run(r.launch(SID, progress(store)["launches"][0]))
    clock.t += ss.START_LOST_AFTER + 1
    asyncio.run(r.step(SID))
    assert progress(store)["stop"] == "start_failed" and waves.cancels == [waves.runs[0]["name"]]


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
    assert p["first_hand"] == pytest.approx(clock.t - 5) and p["spent"] > 0


def test_a_closed_session_takes_no_more_steps():
    r, store, bucket, waves, clock = world()
    asyncio.run(store.put(so.PROGRESS, SID, {**progress(store), "closed": clock()}))
    clock.t += 100
    asyncio.run(r.step(SID, force=True))
    assert progress(store)["step"] == 1


def test_the_field_reserves_the_challenger_and_the_five_largest_defenders():
    f = sr.field_of({"challenger": {"memory": 100}, "pool": [{"memory": m} for m in (1, 50, 7, 9, 3, 40)]}, 5)
    assert f.table_bytes == 100 + 50 + 40 + 9 + 7 + 3 and f.data_bytes == 5
    f = sr.field_of({"challenger": {"memory": 100}, "pool": [{"memory": 10}, {"memory": 30}]}, 0)
    assert f.table_bytes == 100 + 30 * 5  # a pool of two draws with repeats: the largest, five times
