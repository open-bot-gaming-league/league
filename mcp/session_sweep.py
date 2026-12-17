"""session_sweep.py: restart sessions left without a run, and give up on
the ones that never get one.

A session is queued with its plan message published and one execution of
the session job started (session_queue.py). Its run may still never
come: the job may fail to start, the execution may die before it files
anything, a publish whose outcome was unknown may not have landed. The
sweep (POST /sweep on the session worker) looks at each session not yet
done or failed and, if nothing has been filed for it for STALE seconds
(its index's updated, or its queued_at, or the sweep's own last restart
of it), starts one more execution of the session job, which takes any
plan waiting. After RESTARTS restarts with still nothing filed, it gives
the session up (at once, with no session job configured to start: one
can never be restarted): give_up(session id, quiet since), the session worker's
fail() (state failed, with the boards of whatever was filed, marked
partial), as a dead-lettered plan is. quiet since is the time the sweep
found nothing filed after; fail() checks it inside its own write, so a
run that files after the sweep looked is not given up (fail() answers
None, and the next sweep looks again), and one whose result was filed
meanwhile is finished, not given up (fail() answers "finished"); one
gone meanwhile is closed (fail() answers False), as one gone at the
first read is.

    store "session-sweep" "open"   {session id: {"restarts": n, "at": unix s}}
                                   the sessions not yet done or failed:
                                   added by SessionQueue.add, dropped by
                                   whatever finishes one (drop()), and here
                                   (a sweep's close: one whose drop failed,
                                   or that is gone)

An open session (session_open.py) is not restarted: its waves are the
scheduler's (session_run.py). The sweep takes a step for it each time
(tick: the session worker's), so a session whose tables send nothing
still decides that they never came up, and gives it up only once
OPEN_GIVE_UP has passed since it was queued, long after any of its
tables could be running.

look() is the same reading with nothing done: what a sweep would do now
(POST /sweep?dry_run=1).

The env (sweep_from_env): OBGL_SESSION_JOB, the session job the sweep
starts (projects/.../locations/.../jobs/...); required unless sessions
run in waves.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import jobs
import session_open
from oauth.store import AuthStore

log = logging.getLogger("obgl.sessions")

KIND, OPEN = "session-sweep", "open"
SESSIONS = "sessions"
STALE = 10 * 60  # seconds with nothing filed before a session is restarted
RESTARTS = 3  # restarts before a session is given up
# An open session not closed this long after it was queued is given up:
# long after every wave's deadline (session_run), so nothing of it runs.
OPEN_GIVE_UP = 30 * 60


def opened(record: dict | None, sid: str, now: float) -> dict:
    """The open record with session `sid` added: what SessionQueue.add
    files with the session."""
    return {**(record or {}), sid: {"restarts": 0, "at": now}}


def _without(sid: str) -> Callable[[dict | None], dict | None]:
    return lambda r: {k: v for k, v in r.items() if k != sid} if r and sid in r else None


async def drop(store: AuthStore, sid: str) -> None:
    """Session `sid` is done or failed: it leaves the open record. Called by
    whatever finishes a session, once its finish is committed, so that the
    record (one document) does not wait for a sweep to shrink: sweeps are
    run by hand, and a record past the store's document limit would refuse
    every SessionQueue.add. Best-effort: a failure is logged, never
    raised, so the finish stands, and the next sweep's close drops it."""
    try:
        await store.update(KIND, OPEN, _without(sid))
    except Exception:
        log.exception("session %s finished, but it was not dropped from the open sessions (a sweep will)", sid)


class Sweep:
    def __init__(self, store: AuthStore, starter: jobs.JobStarter | None, give_up: Callable[[str, float], Awaitable[Any]],
                 clock: Callable[[], float] = time.time, stale: float = STALE, restarts: int = RESTARTS,
                 tick: Callable[[str], Awaitable[Any]] | None = None) -> None:
        self.store, self.starter, self.give_up, self.tick = store, starter, give_up, tick
        self.clock, self.stale, self.restarts = clock, stale, restarts

    async def look(self) -> list[dict]:
        """What a sweep would do now, doing none of it: for each open session
        it would act on, {session, action, quiet_s, restarts}: action
        "close" (done, failed or gone; quiet_s None), "restart" or "give_up". run() acts
        on the same reading; between the two, a session can move on."""
        now = self.clock()
        return [{"session": sid, "action": action, "quiet_s": int(now - last) if last is not None else None,
                 "restarts": entry.get("restarts", 0)}
                for sid, entry, action, last in await self._decide(now)]

    async def _decide(self, now: float) -> list[tuple[str, dict, str, float | None]]:
        """(session id, its open entry, action, when it was last heard of)
        for each open session to act on, in id order (None for one to
        close). Reads only."""
        out = []
        for sid, entry in sorted(((await self.store.get(KIND, OPEN)) or {}).items()):
            index = await self.store.get(SESSIONS, sid)
            if index is None or index.get("state") in ("done", "failed"):
                out.append((sid, entry, "close", None))
                continue
            if session_open.is_open(index):
                # Its own step decides when its tables are done; the sweep
                # takes one for it each time (a session none of whose
                # tables sends anything still steps), and gives it up only
                # long after every wave's deadline.
                old = now - index.get("queued_at", 0) >= OPEN_GIVE_UP
                out.append((sid, entry, "give_up" if old else "tick", index.get("updated", index.get("queued_at", 0))))
                continue
            last = max(index.get("queued_at", 0), index.get("updated", 0), entry.get("at", 0))
            if now - last < self.stale:
                continue
            # With no session job to start (fixed sessions are no longer run), one quiet this long is given
            # up at once: restarting it is not possible, and waiting would keep it, and its price, forever.
            done_trying = self.starter is None or entry.get("restarts", 0) >= self.restarts
            out.append((sid, entry, "give_up" if done_trying else "restart", last))
        return out

    async def run(self) -> dict[str, int]:
        """One sweep: how many sessions it restarted, gave up, found done,
        failed or gone (closed) and found finished as it gave up (each of
        the last three dropped from the open record)."""
        counts = {"restarted": 0, "given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
        now = self.clock()
        for sid, entry, action, last in await self._decide(now):
            if action == "tick":
                if self.tick is not None:
                    await self.tick(sid)
                    counts["ticked"] += 1
                continue
            if action == "close":
                await self._drop(sid)
                counts["closed"] += 1
            elif action == "give_up":
                gone = await self.give_up(sid, last)
                if gone is None:  # the index kept moving: it is filing after all; look again next sweep
                    continue
                await self._drop(sid)
                if gone is False:  # the session went meanwhile: closed, as one gone at the first read is
                    counts["closed"] += 1
                elif gone == "finished":  # its result was filed meanwhile: nothing was given up
                    counts["finished"] += 1
                else:
                    log.warning("session %s given up after %d restarts with nothing filed for %d s", sid,
                                entry.get("restarts", 0), int(now - last))
                    counts["given_up"] += 1
            elif await self._claim(sid, entry, now):  # else another sweep took it
                counts["restarted"] += 1
                await jobs.start(self.starter, log, f"session {sid} restarted ({entry.get('restarts', 0) + 1} of {self.restarts}), "
                                                    f"nothing filed for {int(now - last)} s")
        return counts

    async def _claim(self, sid: str, entry: dict, now: float) -> bool:
        """Count a restart of sid, if its entry is still as read."""
        claimed = []

        def change(record):
            claimed.clear()
            if not record or record.get(sid) != entry:
                return None
            claimed.append(True)
            return {**record, sid: {"restarts": entry.get("restarts", 0) + 1, "at": now}}

        await self.store.update(KIND, OPEN, change)
        return bool(claimed)

    async def _drop(self, sid: str) -> None:
        await self.store.update(KIND, OPEN, _without(sid))


def sweep_from_env(env: Mapping[str, str], store: AuthStore, give_up: Callable[[str, float], Awaitable[Any]],
                   tick: Callable[[str], Awaitable[Any]] | None = None) -> Sweep:
    """The sweep the env names: OBGL_SESSION_JOB, the session job it
    restarts, is required unless sessions are open ones (tick: their step)."""
    starter = jobs.starter_from_env(env, "OBGL_SESSION_JOB")
    if starter is None and tick is None:
        raise ValueError("the session sweep needs OBGL_SESSION_JOB: the session job it starts")
    return Sweep(store, starter, give_up, tick=tick)
