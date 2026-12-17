"""session_sweep.py: a session with nothing filed for STALE seconds is
restarted (one more execution of the session job), at most RESTARTS
times, then given up; a session done, failed or gone leaves the open
record; another sweep's restart is not repeated."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from oauth.store import MemoryStore
from session_sweep import KIND, OPEN, RESTARTS, STALE, Sweep, opened, sweep_from_env


class Started:
    def __init__(self):
        self.n = 0

    def start(self):
        self.n += 1
        return f"execution {self.n}"


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


async def queued(store, sid, at, state="queued", **ix):
    await store.put("sessions", sid, {"owner": "github:1", "state": state, "plan": {"tables": 1}, "plan_sha": "0" * 64,
                                      "queued_at": at, **ix})
    await store.update(KIND, OPEN, lambda r: opened(r, sid, at))


def sweep(store, clock, given=None):
    job = Started()
    gave = given if given is not None else []

    async def give_up(sid, quiet_since):
        # As the worker's fail(sid, quiet_since): nothing filed after
        # quiet_since, or it answers None and leaves the session be.
        gave.append((sid, quiet_since))
        ix = await store.get("sessions", sid)
        if max(ix.get("queued_at", 0), ix.get("updated", 0)) > quiet_since:
            return None
        await store.update("sessions", sid, lambda ix: {**ix, "state": "failed"})
        return True

    return Sweep(store, job, give_up, clock=clock), job, gave


@pytest.mark.asyncio
async def test_a_killed_run_is_restarted_once_a_stale_period():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    s, job, gave = sweep(store, clock)
    assert await s.run() == {"restarted": 0, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}  # fresh: left alone
    clock.t += STALE
    assert (await s.run())["restarted"] == 1 and job.n == 1
    assert (await s.run())["restarted"] == 0 and job.n == 1  # counted from the restart
    # The run comes and files: no restart while it files.
    await store.update("sessions", "s-1", lambda ix: {**ix, "state": "playing", "attempt": 1, "updated": clock.t + STALE - 1})
    clock.t += STALE
    assert (await s.run())["restarted"] == 0 and job.n == 1
    # It finishes: dropped from the open record.
    await store.update("sessions", "s-1", lambda ix: {**ix, "state": "done"})
    assert (await s.run())["closed"] == 1 and await store.get(KIND, OPEN) == {}
    assert gave == []


@pytest.mark.asyncio
async def test_a_session_that_never_files_is_given_up_after_its_restarts():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    s, job, gave = sweep(store, clock)
    for n in range(RESTARTS):
        clock.t += STALE
        assert await s.run() == {"restarted": 1, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
    assert job.n == RESTARTS and gave == []
    clock.t += STALE
    assert await s.run() == {"restarted": 0, "given_up": 1, "closed": 0, "finished": 0, "ticked": 0}
    assert gave == [("s-1", clock.t - STALE)] and job.n == RESTARTS and await store.get(KIND, OPEN) == {}
    assert (await store.get("sessions", "s-1"))["state"] == "failed"


@pytest.mark.asyncio
async def test_a_stale_session_with_no_job_to_start_is_given_up_at_once():
    """No session job (fixed sessions are no longer run): a session quiet
    for STALE is given up then, with no restarts, not logged forever."""
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    gave = []
    s, _, _ = sweep(store, clock, gave)
    s.starter = None
    clock.t += STALE - 1
    assert await s.run() == {"restarted": 0, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
    clock.t += 1
    assert (await s.look())[0]["action"] == "give_up"
    assert await s.run() == {"restarted": 0, "given_up": 1, "closed": 0, "finished": 0, "ticked": 0}
    assert gave == [("s-1", 1000.0)] and (await store.get("sessions", "s-1"))["state"] == "failed"
    assert await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_a_give_up_that_finds_the_index_moving_is_tried_again():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"restarts": RESTARTS, "at": clock.t}})
    answers = [None, True]

    async def give_up(sid, quiet_since):
        return answers.pop(0)

    s = Sweep(store, Started(), give_up, clock=clock)
    clock.t += STALE
    assert (await s.run())["given_up"] == 0 and "s-1" in await store.get(KIND, OPEN)
    assert (await s.run())["given_up"] == 1 and await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_a_run_that_files_after_the_sweep_looked_is_not_given_up():
    # The sweep reads the index stale, then the run's first record lands
    # before the give-up writes: the session stays open and is not failed.
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"restarts": RESTARTS, "at": clock.t}})
    clock.t += STALE
    s, job, gave = sweep(store, clock)
    inner = s.give_up

    async def files_first(sid, quiet_since):
        await store.update("sessions", sid, lambda ix: {**ix, "state": "playing", "attempt": 1, "updated": clock.t})
        return await inner(sid, quiet_since)

    s.give_up = files_first
    assert await s.run() == {"restarted": 0, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
    assert (await store.get("sessions", "s-1"))["state"] == "playing" and "s-1" in await store.get(KIND, OPEN)
    assert gave == [("s-1", clock.t - STALE)]


@pytest.mark.asyncio
async def test_a_result_filed_as_it_gives_up_counts_finished():
    # fail() answers "finished": the result came meanwhile, nothing was
    # given up; the session leaves the open record all the same.
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"restarts": RESTARTS, "at": clock.t}})

    async def give_up(sid, quiet_since):
        return "finished"

    s = Sweep(store, Started(), give_up, clock=clock)
    clock.t += STALE
    assert await s.run() == {"restarted": 0, "given_up": 0, "closed": 0, "finished": 1, "ticked": 0}
    assert await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_a_session_gone_as_it_gives_up_counts_closed():
    # fail() answers False: the session went after the sweep read it.
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"restarts": RESTARTS, "at": clock.t}})

    async def give_up(sid, quiet_since):
        return False

    s = Sweep(store, Started(), give_up, clock=clock)
    clock.t += STALE
    assert await s.run() == {"restarted": 0, "given_up": 0, "closed": 1, "finished": 0, "ticked": 0}
    assert await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_failed_gone_and_done_sessions_leave():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-done", clock.t, state="done")
    await queued(store, "s-failed", clock.t, state="failed")
    await queued(store, "s-gone", clock.t)
    await store.delete("sessions", "s-gone")  # its account was deleted
    await queued(store, "s-open", clock.t)
    s, job, _ = sweep(store, clock)
    assert (await s.run())["closed"] == 3 and list(await store.get(KIND, OPEN)) == ["s-open"] and job.n == 0


@pytest.mark.asyncio
async def test_two_sweeps_restart_once():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    clock.t += STALE
    s, job, _ = sweep(store, clock)
    entry = (await store.get(KIND, OPEN))["s-1"]
    assert await s._claim("s-1", entry, clock.t) and not await s._claim("s-1", entry, clock.t)
    assert (await store.get(KIND, OPEN))["s-1"] == {"restarts": 1, "at": clock.t}


@pytest.mark.asyncio
async def test_a_dry_run_says_what_a_sweep_would_do_and_does_none_of_it():
    """look(): each session a sweep would close, restart or give up, with
    how long it has been quiet; nothing is started, claimed, dropped or
    given up, so the sweep after it does all of it."""
    store, clock = MemoryStore(), Clock()
    s, job, gave = sweep(store, clock)
    await queued(store, "s-done", clock.t, state="done")
    await queued(store, "s-fresh", clock.t)
    await queued(store, "s-quiet", clock.t)
    await queued(store, "s-spent", clock.t)
    await store.update(KIND, OPEN, lambda r: {**r, "s-spent": {"restarts": RESTARTS, "at": clock.t}})
    await store.put("sessions", "s-fresh", {**await store.get("sessions", "s-fresh"), "updated": clock.t + STALE})
    clock.t += STALE + 5
    before = (await store.get(KIND, OPEN), {sid: await store.get("sessions", sid) for sid in ("s-done", "s-quiet", "s-spent")})
    assert await s.look() == [
        {"session": "s-done", "action": "close", "quiet_s": None, "restarts": 0},
        {"session": "s-quiet", "action": "restart", "quiet_s": STALE + 5, "restarts": 0},
        {"session": "s-spent", "action": "give_up", "quiet_s": STALE + 5, "restarts": RESTARTS},
    ]
    after = (await store.get(KIND, OPEN), {sid: await store.get("sessions", sid) for sid in ("s-done", "s-quiet", "s-spent")})
    assert after == before and job.n == 0 and gave == []
    assert await s.run() == {"restarted": 1, "given_up": 1, "closed": 1, "finished": 0, "ticked": 0}


def test_env():
    store = MemoryStore()

    async def give_up(sid, quiet_since):
        return True

    with pytest.raises(ValueError, match="OBGL_SESSION_JOB"):
        sweep_from_env({}, store, give_up)
    assert sweep_from_env({"OBGL_SESSION_JOB": "projects/p/locations/r/jobs/j"}, store, give_up).restarts == RESTARTS
