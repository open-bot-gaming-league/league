"""session_sweep.py: step the open sessions, and give up the ones that
never close.

The sweep (POST /sweep on the session worker) looks at each session not
yet done or failed:

- An open session (session_open.py, run in waves) gets a step each time
  (tick: the session worker's), so a session whose tables send nothing
  still decides that they never came up; it is given up only once
  OPEN_GIVE_UP has passed since it was queued, long after any of its
  tables could be running.
- A session published for one job to play (the path before waves: no job
  plays one now) is given up once nothing has been filed for it for
  STALE seconds (its index's updated, or its queued_at).

Giving up is give_up(session id, quiet since), the session worker's
fail(). quiet since is the time the sweep found nothing filed after;
fail() checks it inside its own write, so a session filed into after the
sweep looked is not given up (fail() answers None, and the next sweep
looks again), and one whose result was filed meanwhile is finished, not
given up (fail() answers "finished"); one gone meanwhile is closed (fail()
answers False), as one gone at the first read is.

    store "session-sweep" "open"   {session id: {"at": unix s}}
                                   the sessions not yet done or failed:
                                   added by SessionQueue.add, dropped by
                                   whatever finishes one (drop()), and here
                                   (a sweep's close: one whose drop failed,
                                   or that is gone). A done session leaves
                                   it only once its boards are filed
                                   (boards.board): a sweep files them for
                                   one whose finish could not.

look() is the same reading with nothing done: what a sweep would do now
(POST /sweep?dry_run=1).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

import boards
import session_open
from oauth.store import AuthStore

log = logging.getLogger("obgl.sessions")

KIND, OPEN = "session-sweep", "open"
SESSIONS = "sessions"
STALE = 10 * 60  # seconds with nothing filed before a session published for a job is given up
# An open session not closed this long after it was queued is given up:
# long after every wave's deadline (session_run), so nothing of it runs.
OPEN_GIVE_UP = 30 * 60


def opened(record: dict | None, sid: str, now: float) -> dict:
    """The open record with session `sid` added: what SessionQueue.add
    files with the session."""
    return {**(record or {}), sid: {"at": now}}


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
    def __init__(self, store: AuthStore, give_up: Callable[[str, float], Awaitable[Any]],
                 tick: Callable[[str], Awaitable[Any]], clock: Callable[[], float] = time.time,
                 stale: float = STALE) -> None:
        self.store, self.give_up, self.tick, self.clock, self.stale = store, give_up, tick, clock, stale

    async def look(self) -> list[dict]:
        """What a sweep would do now, doing none of it: for each open session
        it would act on, {session, action, quiet_s}: action "close" (done,
        failed or gone; quiet_s None), "tick" or "give_up". run() acts on
        the same reading; between the two, a session can move on."""
        now = self.clock()
        return [{"session": sid, "action": action, "quiet_s": int(now - last) if last is not None else None}
                for sid, action, last in await self._decide(now)]

    async def _decide(self, now: float) -> list[tuple[str, str, float | None]]:
        """(session id, action, when it was last heard of) for each open
        session to act on, in id order (None for one to close). Reads only."""
        out = []
        for sid, entry in sorted(((await self.store.get(KIND, OPEN)) or {}).items()):
            index = await self.store.get(SESSIONS, sid)
            if index is None or index.get("state") in ("done", "failed"):
                out.append((sid, "close", None))
                continue
            if session_open.is_open(index):
                # Its own step decides when its tables are done; the sweep
                # takes one for it each time (a session none of whose
                # tables sends anything still steps), and gives it up only
                # long after every wave's deadline.
                old = now - index.get("queued_at", 0) >= OPEN_GIVE_UP
                out.append((sid, "give_up" if old else "tick", index.get("updated", index.get("queued_at", 0))))
                continue
            # One published for a job: no job plays it now, so once it is quiet it is given up.
            last = max(index.get("queued_at", 0), index.get("updated", 0), entry.get("at", 0))
            if now - last >= self.stale:
                out.append((sid, "give_up", last))
        return out

    async def run(self) -> dict[str, int]:
        """One sweep: how many sessions it stepped (ticked), gave up, found
        done, failed or gone (closed) and found finished as it gave up (each
        of the last three dropped from the open record)."""
        counts = {"given_up": 0, "closed": 0, "finished": 0, "ticked": 0}
        now = self.clock()
        for sid, action, last in await self._decide(now):
            if action == "tick":
                await self.tick(sid)
                counts["ticked"] += 1
            elif action == "close":
                if not await boards.board(self.store, sid):  # a done session's boards first; failed: next sweep
                    continue
                await self._drop(sid)
                counts["closed"] += 1
            else:
                gone = await self.give_up(sid, last)
                if gone is None:  # the index kept moving: it is filing after all; look again next sweep
                    continue
                if gone == "finished" and not await boards.board(self.store, sid):
                    continue  # its boards are not filed: the next sweep closes it
                await self._drop(sid)
                if gone is False:  # the session went meanwhile: closed, as one gone at the first read is
                    counts["closed"] += 1
                elif gone == "finished":  # its result was filed meanwhile: nothing was given up
                    counts["finished"] += 1
                else:
                    log.warning("session %s given up: nothing filed for %d s", sid, int(now - last))
                    counts["given_up"] += 1
        return counts

    async def _drop(self, sid: str) -> None:
        await self.store.update(KIND, OPEN, _without(sid))

