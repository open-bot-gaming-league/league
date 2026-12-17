"""session_sweep.py: a session published for a job (the path before
waves: no job plays one now) with nothing filed for STALE seconds is given
up; a session done, failed or gone leaves the open record; a give-up that
finds the session moving leaves it be. (Open sessions' ticks and give-up:
test_session_open.py.)"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from oauth.store import MemoryStore
from session_sweep import KIND, OPEN, STALE, Sweep, opened


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


async def queued(store, sid, at, state="queued", **ix):
    await store.put("sessions", sid, {"owner": "github:1", "state": state, "plan": {"tables": 1}, "plan_sha": "0" * 64,
                                      "queued_at": at, **ix})
    await store.update(KIND, OPEN, lambda r: opened(r, sid, at))


async def untouched(sid):
    raise AssertionError(f"{sid} ticked: only an open session is")


def sweep(store, clock, given=None):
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

    return Sweep(store, give_up, untouched, clock=clock), gave


@pytest.mark.asyncio
async def test_a_session_quiet_a_stale_period_is_given_up_then():
    """A session published for a job: none plays it now, so once nothing
    has moved it for STALE it is given up, and leaves the open record;
    one that moved is given up only STALE after it moved."""
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await queued(store, "s-2", clock.t)
    s, gave = sweep(store, clock)
    nothing = {"given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
    assert await s.run() == nothing  # fresh: left alone
    await store.update("sessions", "s-2", lambda ix: {**ix, "updated": clock.t + 60})
    clock.t += STALE - 1
    assert await s.run() == nothing and gave == []
    clock.t += 1
    assert await s.run() == {**nothing, "given_up": 1}
    assert gave == [("s-1", 1000.0)] and (await store.get("sessions", "s-1"))["state"] == "failed"
    assert list(await store.get(KIND, OPEN)) == ["s-2"]
    clock.t += 60
    assert await s.run() == {**nothing, "given_up": 1} and gave[-1] == ("s-2", 1060.0)
    assert await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_an_entry_a_previous_revision_wrote_is_read_the_same():
    """The open record as the revision before wrote it ({"restarts", "at"}):
    its restarts are not read; a session quiet since its "at" is given up."""
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", 0.0)
    await store.put(KIND, OPEN, {"s-1": {"restarts": 2, "at": clock.t}})
    s, gave = sweep(store, clock)
    clock.t += STALE - 1
    assert (await s.run())["given_up"] == 0
    clock.t += 1
    assert (await s.run())["given_up"] == 1 and gave == [("s-1", 1000.0)]


@pytest.mark.asyncio
async def test_a_give_up_that_finds_the_index_moving_is_tried_again():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"at": clock.t}})
    answers = [None, True]

    async def give_up(sid, quiet_since):
        return answers.pop(0)

    s = Sweep(store, give_up, untouched, clock=clock)
    clock.t += STALE
    assert (await s.run())["given_up"] == 0 and "s-1" in await store.get(KIND, OPEN)
    assert (await s.run())["given_up"] == 1 and await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_a_run_that_files_after_the_sweep_looked_is_not_given_up():
    # The sweep reads the index stale, then the run's first record lands
    # before the give-up writes: the session stays open and is not failed.
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"at": clock.t}})
    clock.t += STALE
    s, gave = sweep(store, clock)
    inner = s.give_up

    async def files_first(sid, quiet_since):
        await store.update("sessions", sid, lambda ix: {**ix, "state": "playing", "attempt": 1, "updated": clock.t})
        return await inner(sid, quiet_since)

    s.give_up = files_first
    assert await s.run() == {"given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
    assert (await store.get("sessions", "s-1"))["state"] == "playing" and "s-1" in await store.get(KIND, OPEN)
    assert gave == [("s-1", clock.t - STALE)]


@pytest.mark.asyncio
async def test_a_result_filed_as_it_gives_up_counts_finished():
    # fail() answers "finished": the result came meanwhile, nothing was
    # given up; the session leaves the open record all the same.
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"at": clock.t}})

    async def give_up(sid, quiet_since):
        return "finished"

    s = Sweep(store, give_up, untouched, clock=clock)
    clock.t += STALE
    assert await s.run() == {"given_up": 0, "closed": 0, "finished": 1, "ticked": 0}
    assert await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_a_session_gone_as_it_gives_up_counts_closed():
    # fail() answers False: the session went after the sweep read it.
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-1", clock.t)
    await store.update(KIND, OPEN, lambda r: {"s-1": {"at": clock.t}})

    async def give_up(sid, quiet_since):
        return False

    s = Sweep(store, give_up, untouched, clock=clock)
    clock.t += STALE
    assert await s.run() == {"given_up": 0, "closed": 1, "finished": 0, "ticked": 0}
    assert await store.get(KIND, OPEN) == {}


@pytest.mark.asyncio
async def test_failed_gone_and_done_sessions_leave():
    store, clock = MemoryStore(), Clock()
    await queued(store, "s-done", clock.t, state="done")
    await queued(store, "s-failed", clock.t, state="failed")
    await queued(store, "s-gone", clock.t)
    await store.delete("sessions", "s-gone")  # its account was deleted
    await queued(store, "s-open", clock.t)
    s, gave = sweep(store, clock)
    assert (await s.run())["closed"] == 3 and list(await store.get(KIND, OPEN)) == ["s-open"] and gave == []


@pytest.mark.asyncio
async def test_a_dry_run_says_what_a_sweep_would_do_and_does_none_of_it():
    """look(): each session a sweep would close or give up, with how long
    it has been quiet; nothing is dropped or given up, so the sweep after
    it does all of it."""
    store, clock = MemoryStore(), Clock()
    s, gave = sweep(store, clock)
    await queued(store, "s-done", clock.t, state="done")
    await queued(store, "s-fresh", clock.t)
    await queued(store, "s-quiet", clock.t)
    await store.put("sessions", "s-fresh", {**await store.get("sessions", "s-fresh"), "updated": clock.t + STALE})
    clock.t += STALE + 5
    before = (await store.get(KIND, OPEN), {sid: await store.get("sessions", sid) for sid in ("s-done", "s-quiet")})
    assert await s.look() == [
        {"session": "s-done", "action": "close", "quiet_s": None},
        {"session": "s-quiet", "action": "give_up", "quiet_s": STALE + 5},
    ]
    after = (await store.get(KIND, OPEN), {sid: await store.get("sessions", sid) for sid in ("s-done", "s-quiet")})
    assert after == before and gave == []
    assert await s.run() == {"given_up": 1, "closed": 1, "finished": 0, "ticked": 0}
