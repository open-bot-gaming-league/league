"""Checking submitted bots: the work a finalize asks for (bots.py:
Bots.finalize queues the submission; Bots.check does the work), done by a
runner apart from the server's requests. Every file of the submission is
read back and its size and sha256 compared with what was declared, the
module goes through the wasm check (and is compiled to machine code, kept
beside it for session jobs) in the check job (check_job.py), which holds no
store, and then the version is filed with its
session queued and paid for (session_queue.py), or the submission is
rejected. The coach's
program asks after it (GET .../submissions/<id>) until it is one or the
other.

One runner checks at a time: the server's own (when no OBGL_FINALIZE_JOB is
set: Finalizer.serve in the server) or the Cloud Run job's (`python
finalize.py run`, deploy/cloudrun/finalize-job.yaml), which the server
starts (jobs.py). The runner takes the queue's head under a lease on the
submission's record, renewed while it works, and files the version or
rejects the submission in one transaction that also takes it off the
queue (bots.py). A runner stopped part way loses nothing: the next one
finds the lease run out and checks it again, up to MAX_STARTS starts, after
which the submission is rejected as interrupted. A check the league's own
checker could not finish (bots.CheckUnfinished: it failed or timed out on
whether the module fits beside its data) counts as a start too, the next
not before retry_after, and its last start rejects the submission,
saying so.
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import anyio

from bots import Bots, CheckUnfinished
from jobs import held

log = logging.getLogger("obgl.finalize")

MAX_STARTS = 3


@dataclass
class Finalizer:
    bots: Bots
    lease: float = 120  # how long the head is this runner's without a renewal
    # How long a submission whose check the league could not finish
    # (CheckUnfinished) waits before its next start: a transient failure
    # does not use up its MAX_STARTS back to back. The head is held (its
    # lease, marked as a cooldown: retry_at) for that long, so kick() starts
    # no other runner; a runner draining waits it out (drain) rather than
    # exiting, so the hosted job, which nothing wakes, files it itself.
    retry_after: float = 60
    sleep: Callable[[float], Awaitable[None]] | None = None  # how drain waits (None: anyio.sleep)
    _cooling: float = field(default=0, repr=False)  # seconds the head's cooldown has left (step)

    @property
    def store(self):
        return self.bots.store

    async def step(self) -> bool:
        """Check the queue's head, or settle it: False when there is nothing
        this runner can do (the queue is empty, or another runner holds its
        head, or it is cooling down: _cooling says how long)."""
        self._cooling = 0
        queue = await self.bots.queue.submissions()
        if not queue:
            return False
        sid = queue[0]
        sub = await self.store.get("bot-submissions", sid)
        now = self.bots.clock()
        if not self.bots.pending(sub):
            await self.bots.queue.remove(sid)  # done, or its account deleted
            return True
        if held(sub, now):
            # A cooldown, not a runner at work. claim() clears retry_at; the
            # equality also covers a record claimed by a revision that did not.
            if sub.get("retry_at") == sub["lease_until"]:
                self._cooling = sub["retry_at"] - now
            return False
        if sub.get("attempts", 0) >= MAX_STARTS:
            await self.bots.reject(sid, sub, [f"the check was interrupted {sub['attempts']} times without "
                                              f"finishing: submit the bot again"])
            return True
        seen = (sub.get("lease_until"), sub.get("attempts", 0))

        def claim(s):
            # Only the record as read: another runner that claimed it first wins.
            if s is None or (s.get("lease_until"), s.get("attempts", 0)) != seen:
                return None
            # A cooldown ends with this claim: a retry_at left behind would
            # read as one under this runner's lease (step).
            out = {**s, "lease_until": now + self.lease, "attempts": seen[1] + 1}
            out.pop("retry_at", None)
            return out

        if await self.store.update("bot-submissions", sid, claim) is None:
            return True  # it changed under us: look again
        await self.bots.queue.taken()
        log.info("finalize: submission %s (%s of %s): start %d", sid, sub["name"], sub["account"], seen[1] + 1)
        unfinished: CheckUnfinished | None = None
        try:
            async with anyio.create_task_group() as tg:
                async def renew():
                    while True:
                        await anyio.sleep(self.lease / 3)
                        await self._renew(sid, self.bots.clock() + self.lease)
                tg.start_soon(renew)
                try:
                    await self.bots.check(sid)
                except CheckUnfinished as e:
                    unfinished = e
                tg.cancel_scope.cancel()
        except Exception:
            # The runner's own failure (the store or the bucket down), not the
            # submission's: it waits for the next start, and this one does not count.
            await self._release(sid, count=False)
            raise
        except BaseException:
            # Stopped: the next start checks it at once; this start counts.
            with anyio.CancelScope(shield=True):
                await self._release(sid, count=True)
            raise
        if unfinished is not None:
            # The league's checker failed on it, not the runner: this start
            # counts, so the check is tried again, and after MAX_STARTS the
            # submission is rejected, saying why (no version, no charge).
            log.warning("finalize: submission %s: start %d could not finish its check: %s", sid, seen[1] + 1, unfinished)
            if seen[1] + 1 >= MAX_STARTS:
                await self.bots.reject(sid, sub, [str(unfinished)])
            else:
                await self._release(sid, count=True, until=self.bots.clock() + self.retry_after)
            return True
        after = await self.store.get("bot-submissions", sid)  # filed or rejected, and off the queue, in one transaction
        log.info("finalize: submission %s %s%s", sid, after["state"] if after else "deleted",
                 f": {'; '.join(after['problems'])}" if after and after.get("problems") else "")
        return True

    async def drain(self, stop_after: float | None = None) -> None:
        """Check until the queue is empty (or its head is another runner's);
        a head cooling down (retry_after) is waited out, then checked again,
        unless that would run past stop_after; with stop_after, take no new
        submission after that many seconds."""
        began = time.monotonic()
        while stop_after is None or time.monotonic() - began < stop_after:
            if await self.step():
                continue
            if not self._cooling or (stop_after is not None and time.monotonic() - began + self._cooling >= stop_after):
                return
            await (self.sleep or anyio.sleep)(self._cooling)

    async def serve(self, poll: float = 30) -> None:
        """Check submissions as they are queued, for as long as it runs; looks
        at the queue when one is queued in this process, and every poll seconds."""
        while True:
            event = self.bots.queue.wake_event()
            try:
                await self.drain()
                with anyio.move_on_after(poll):
                    await event.wait()
            except anyio.get_cancelled_exc_class():
                raise
            except Exception:
                log.exception("finalize: the runner failed; trying again in %s s", poll)
                await anyio.sleep(poll)
            finally:
                self.bots.queue.forget_event(event)

    async def _renew(self, sid: str, until: float) -> None:
        await self.store.update("bot-submissions", sid,
                                lambda s: None if s is None or "lease_until" not in s else {**s, "lease_until": until})

    async def _release(self, sid: str, count: bool, until: float = 0) -> None:
        """Give the head up: its next start may be at once, or (until) not
        before then; this start counts towards MAX_STARTS, or not."""
        def change(s):
            if s is None or "lease_until" not in s:
                return None
            out = {**s, "lease_until": until, "attempts": s.get("attempts", 1) - (0 if count else 1)}
            if until:
                out["retry_at"] = until  # a cooldown: drain waits it out (step)
            return out
        await self.store.update("bot-submissions", sid, change)


def main() -> None:
    """The Cloud Run job's command: `python finalize.py run` checks every
    queued submission, one at a time, and exits when the queue is empty.

        OBGL_BOT_STORE              as the server's (bot_web.py)
        OBGL_CHECK_JOB, OBGL_CHECK_BUCKET
                                    the check job each module is checked in, and where
                                    its answers go (check_job.py): required, so no
                                    coach's module runs here, except in a development
                                    setup (bot_web.local_check_allowed), which checks
                                    here (OBGL_BOTCHECK)
        OBGL_SESSION_RUN_BUCKET, OBGL_SESSION_WAVES, OBGL_SESSION_POOL ...
                                    as the server's (session_queue.queue_from_env): each
                                    version's session is queued here, as it is filed
        OBGL_FINALIZE_STOP_AFTER    seconds after which it takes no new submission (the
                                    task's timeout less the longest check; default: none)
    """
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("run", help="check the queued submissions, then exit")
    ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    from bot_web import bots_from_env
    from oauth.store import store_from_env
    from session_queue import queue_from_env
    from session_start import session_starter_from_env

    env = os.environ
    store = store_from_env(env)
    bots = bots_from_env(env, store, env.get("OBGL_PUBLIC_URL", ""), checks=True)
    if bots is None:
        raise SystemExit("the finalize job needs OBGL_BOT_STORE")
    # Each version's session is filed with it (bots.py): the job queues it as the server would.
    bots.sessions = session_starter_from_env(env, queue_from_env(env, store), bots)
    if bots.sessions is None and env.get("OBGL_BOT_STORE", "").startswith("gcs:"):
        # A bucket is a deployed league's (a local store is a test's): there, a version is never filed free.
        raise SystemExit("the finalize job queues each version's session: set the sessions' env as the "
                         "server's (OBGL_SESSION_RUN_BUCKET and OBGL_SESSION_WAVES)")
    stop = float(env["OBGL_FINALIZE_STOP_AFTER"]) if env.get("OBGL_FINALIZE_STOP_AFTER") else None
    anyio.run(Finalizer(bots).drain, stop)


if __name__ == "__main__":
    main()
