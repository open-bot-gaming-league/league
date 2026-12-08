"""session_run.py: run an open session's tables in waves.

The queue begins an open session (begin): it files the run request and
the secret in the run bucket, where every task reads them, and starts
the first wave. From then on the session worker takes a step for the
session on its tables' records (step), at most one every STEP_EVERY
seconds: the scheduler (session_scheduler.step) decides from the tables'
latest records whether to start another wave or to stop, and the step
files that in the session's progress (session_open.PROGRESS) in one
transaction, so two steps racing decide once. Only the step that filed a
wave starts its execution, after the write, and then files the
execution's name; nothing starts a wave a second time.

A stop is the marker sessions/<id>/stop in the run bucket, which every
task reads every 2 s, and a cancel of each wave's execution. A wave has
ended (Launch.ended) only on evidence that its tasks are gone: its
execution's completion (completionTime: a cancel confirmed is one), or,
for a wave whose execution is not known (its start got no answer, or an
answer that leaves it unknown whether it ran: a 5xx, 408, 429), the
latest its tasks can last (latest_end: its deadline plus the execution's
task timeout, which counts from each task's start; an estimate, that
assumes each task started by its deadline). A wave whose start the API
refused (RunApiError.refused) never started, and ended then. Never on
silence, and never on a cancel asked for alone; a wave known, whose
execution can't be read, ends at latest_end too, so a session closes.
One read and not complete has not ended, however late.

Each wave's tasks get a deadline (OBGL_SESSION_DEADLINE): WALL_MAX after
the session's first hand (or after its tables can have started, before
one), no later than the whole budget would last that wave alone, and no
later than RESERVE budgets less what the session's other waves cost to
their own ends (or deadlines). So a session whose worker stops stepping
still stops, and spends at most RESERVE budgets (a wave whose first
BILLED_MIN does not fit is not started); the worker's step holds it to
the budget.

    store "session-progress"  {step, last_step_at, next_table, first_hand,
                               field, spent, stop, stop_at, launches: [
                               {step, size, first, tables, per_task, at,
                                deadline, timeout_s, execution, ended,
                                cancelled_at}]}
"""

from __future__ import annotations

import copy
import datetime
import json
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

import anyio.to_thread

import session_jobs
import session_open
import session_scheduler as ss
from jobs import RunApiError

log = logging.getLogger("obgl.sessions")

STEP_EVERY = 5.0  # seconds between a session's steps
DEADLINE_MARGIN = 60.0  # a task's timeout past its deadline: a hand in play, a late task's fetch
RESERVE = 2.0  # budgets the waves' deadlines may hold together, if the worker stops stepping
PREDICTED_RATE = 50.0  # hands a second a table is predicted to play before one is measured (chunk 7 tunes it)
CLASSES = {c.name: c for c in ss.CLASSES}


class Waves(Protocol):
    def run(self, job: str, env: Mapping[str, str], tasks: int, timeout_s: int) -> str | None: ...
    def execution(self, name: str) -> dict: ...
    def cancel(self, name: str) -> None: ...


class RunBucket(Protocol):
    def put_once(self, name: str, data: bytes) -> bool: ...


def field_of(plan: Mapping[str, Any], data_bytes: int, rate: float = PREDICTED_RATE) -> ss.Field:
    """What a table of the plan's needs: the challenger's reservation and
    the five largest of the pool's (a pool of fewer draws with repeats),
    and every bot's data on each task's disk."""
    pool = sorted((int(e.get("memory") or 0) for e in plan["pool"]), reverse=True)
    defenders = pool[:5] if len(pool) >= 5 else pool[:1] * 5  # with repeats, any chair may draw the largest
    return ss.Field(table_bytes=int(plan["challenger"].get("memory") or 0) + sum(defenders), data_bytes=data_bytes, rate=rate)


def field_from(d: Mapping[str, Any]) -> ss.Field:
    return ss.Field(table_bytes=int(d["table_bytes"]), data_bytes=int(d["data_bytes"]), rate=float(d["rate"]))


def launch_of(d: Mapping[str, Any]) -> ss.Launch:
    return ss.Launch(CLASSES[d["size"]], d["first"], d["tables"], d["per_task"], d["at"], d.get("ended"))


def _deadline(progress: Mapping[str, Any], l: ss.Launch, budget: float) -> float | None:
    first = progress.get("first_hand")
    wall = (first if first is not None else l.at + ss.START_LOST_AFTER) + ss.WALL_MAX + ss.STOP_AFTER
    others = sum(launch_of(w).cost(w["ended"] if w.get("ended") is not None else w["deadline"])
                 for w in progress.get("launches", []))
    usd = min(budget, RESERVE * budget - others)
    if usd < l.cost(l.at):
        return None  # not even its first BILLED_MIN fits what the other waves leave
    return min(wall, l.at + max(ss.BILLED_MIN, usd / (l.tasks * l.size.usd_per_s)))


def latest_end(w: Mapping[str, Any]) -> float:
    """The latest the wave w's tasks can last, if each started by its
    deadline: the execution's task timeout counts from a task's start."""
    return w["deadline"] + w["timeout_s"]


def launch_dict(progress: Mapping[str, Any], l: ss.Launch, step: int, budget: float) -> dict | None:
    """The wave l as filed, with its deadline; None if the other waves'
    deadlines leave it no room (RESERVE)."""
    deadline = _deadline(progress, l, budget)
    if deadline is None:
        return None
    return {"step": step, "size": l.size.name, "first": l.first, "tables": l.tables, "per_task": l.per_task, "at": l.at,
            "deadline": deadline, "timeout_s": int(deadline - l.at + DEADLINE_MARGIN), "execution": None, "ended": None}


def _time(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def snapshot(progress: Mapping[str, Any], docs: Mapping[int, Mapping[str, Any]], now: float) -> ss.Snapshot:
    """The scheduler's view: each table as its latest record has it, heard
    when its document was last written; the first hand, the earliest any
    table's hand 1 ended."""
    tables, firsts = {}, []
    for t, d in docs.items():
        r = d.get("record")
        if r is None:
            continue
        clock0 = _time(r.get("wall", {}).get("clock0"))
        if clock0 is not None:
            firsts.append(clock0)
        tables[t] = ss.Table(hands=r.get("hands", 0), rate=float(r.get("wall", {}).get("hz", 0.0)),
                             playing=clock0 is not None or r.get("state") == "running",
                             ended=r.get("state") in session_open.TERMINAL, heard=d.get("updated"))
    first = progress.get("first_hand")
    if firsts:
        first = min(firsts) if first is None else min(first, *firsts)
    return ss.Snapshot(now=now, first_hand=first, launches=tuple(launch_of(d) for d in progress.get("launches", [])),
                       tables=tables)


class Runner:
    def __init__(self, store, bucket: RunBucket, waves: Waves, clock: Callable[[], float] = time.time,
                 budget: float = ss.BUDGET_USD) -> None:
        self.store, self.bucket, self.waves, self.clock, self.budget = store, bucket, waves, clock, budget

    # The queue's side.

    def first(self, plan: Mapping[str, Any], data_bytes: int, now: float) -> dict | None:
        """The progress an open session begins with, its first wave decided;
        None if not one table of it fits a class within the budget."""
        f = field_of(plan, data_bytes)
        l = ss.first_wave(f, now, self.budget)
        if l is None:
            return None
        p = {"step": 1, "last_step_at": now, "next_table": l.tables, "first_hand": None, "spent": 0.0, "stop": None,
             "field": {"table_bytes": f.table_bytes, "data_bytes": f.data_bytes, "rate": f.rate}}
        w = launch_dict(p, l, 1, self.budget)
        if w is None:
            return None
        p["launches"] = [w]
        return p

    async def files(self, sid: str, request: bytes, secret: str) -> None:
        """The run request and the secret, where every task reads them."""
        await anyio.to_thread.run_sync(self.bucket.put_once, f"sessions/{sid}/request.json", request)
        await anyio.to_thread.run_sync(self.bucket.put_once, f"sessions/{sid}/secret", secret.encode())

    async def launch(self, sid: str, d: Mapping[str, Any]) -> None:
        """Start the wave d's execution, and file its name, or that it
        never started (the API refused it: RunApiError.refused). An answer
        that never came, or one that leaves it unknown whether it started,
        leaves the wave as it is: never started again, it ends at its
        latest_end."""
        size = CLASSES[d["size"]]
        env = {"OBGL_SESSION_ID": sid, "OBGL_SESSION_FIRST": str(d["first"]), "OBGL_SESSION_TABLES": str(d["tables"]),
               "OBGL_SESSION_PER_TASK": str(d["per_task"]), "OBGL_SESSION_DEADLINE": str(int(d["deadline"]))}
        assert set(env) == set(session_jobs.WAVE_ENV)
        tasks = launch_of(d).tasks
        try:
            name = await anyio.to_thread.run_sync(self.waves.run, session_jobs.job_name(size), env, tasks, d["timeout_s"])
        except RunApiError as e:
            if e.refused:
                log.error("session %s: wave %d (%d tables, %s) refused: %s", sid, d["step"], d["tables"], size.name, e)
                await self._wave(sid, d["step"], ended=self.clock())
                return
            log.error("session %s: wave %d (%d tables, %s): its start may have run (%s); it ends at %.0f",
                      sid, d["step"], d["tables"], size.name, e, latest_end(d))
            return
        except Exception:
            log.exception("session %s: wave %d (%d tables, %s): no answer from its start; it ends at %.0f",
                          sid, d["step"], d["tables"], size.name, latest_end(d))
            return
        log.info("session %s: wave %d, %d tables of %s in %d tasks: %s", sid, d["step"], d["tables"], size.name, tasks, name)
        if name is not None:
            await self._wave(sid, d["step"], execution=name)

    async def _wave(self, sid: str, step: int, **fields: Any) -> None:
        key = (session_open.PROGRESS, sid)

        def change(got):
            p = got[key]
            if p is None:
                return None
            for w in p["launches"]:
                if w["step"] == step:
                    w.update({k: v for k, v in fields.items() if w.get(k) is None})
            return {key: p}

        await self.store.transact([key], change)

    # The worker's side.

    async def step(self, sid: str, force: bool = False) -> None:
        """One step for the session, unless one was taken in the last
        STEP_EVERY seconds (force: whatever the time). It files which
        waves have ended, and, until the session is stopped, what the
        scheduler decides; then starts the wave decided, or stops the
        session; and asks every running wave of a stopped session to
        cancel, once."""
        key = (session_open.PROGRESS, sid)
        now = self.clock()
        progress = await self.store.get(*key)
        if progress is None or progress.get("closed") or (not force and now < progress.get("last_step_at", 0) + STEP_EVERY):
            return
        ended = await self._ended(progress, now)
        docs = await session_open.tables(self.store, sid, progress)
        decided: list[tuple[str, Any]] = []

        def change(got):
            decided.clear()
            p = got[key]
            if p is None or (not force and now < p.get("last_step_at", 0) + STEP_EVERY):
                return None
            p = copy.deepcopy(p)
            for w in p["launches"]:
                if w.get("ended") is None and w["step"] in ended:
                    w["ended"] = ended[w["step"]]
            snap = snapshot(p, docs, now)
            p["first_hand"] = snap.first_hand
            if not p.get("stop"):
                d = ss.step(snap, field_from(p["field"]), p["next_table"], self.budget)
                p["spent"] = d.spent
                w = None if d.launch is None else launch_dict(p, d.launch, p["step"] + 1, self.budget)
                if w is not None:
                    p["launches"].append(w)
                    p["next_table"] += d.launch.tables
                    decided.append(("launch", w))
                elif d.launch is not None:
                    decided.append(("held", d.launch.tables))
                if d.stop is not None:
                    p["stop"], p["stop_at"] = d.stop, now
                    decided.append(("stop", d.stop))
            p["step"] += 1
            p["last_step_at"] = now
            return {key: p}

        await self.store.transact([key], change)
        for what, x in decided:
            if what == "launch":
                await self.launch(sid, x)
            elif what == "held":
                log.info("session %s: a wave of %d tables not started: the waves' deadlines hold %g budgets", sid, x, RESERVE)
            else:
                log.info("session %s: stopped (%s)", sid, x)
        await self._stopping(sid)

    async def _ended(self, progress: Mapping[str, Any], now: float) -> dict[int, float]:
        """When each wave not yet known to have ended did, by its step, from
        the evidence: its execution's completion, or, for one not known (or
        whose read fails), its latest_end past. An execution read and not
        complete is running, past its latest_end too: its cost stays held
        and a stop still cancels it (the sweep gives the session up at
        OPEN_GIVE_UP)."""
        out = {}
        for w in progress.get("launches", []):
            if w.get("ended") is not None:
                continue
            if w.get("execution"):
                try:
                    ex = await anyio.to_thread.run_sync(self.waves.execution, w["execution"])
                except Exception:
                    log.exception("session wave %s could not be read", w["execution"])
                else:
                    done = _time(ex.get("completionTime"))
                    if done is not None:
                        out[w["step"]] = done
                    continue  # read, and not complete: running, however late
            if now >= latest_end(w):
                if w.get("execution"):
                    log.warning("session wave %s: no completion read by its latest end; taken as ended", w["execution"])
                out[w["step"]] = latest_end(w)
        return out

    async def _stopping(self, sid: str) -> None:
        """A stopped session: its stop marker written, and its running waves
        asked to cancel, each once. What fails is tried again at the next
        step."""
        key = (session_open.PROGRESS, sid)
        p = await self.store.get(*key)
        if p is None or not p.get("stop"):
            return
        if p.get("marked") is None:
            try:
                await anyio.to_thread.run_sync(self.bucket.put_once, f"sessions/{sid}/stop", f"{p['stop']}\n".encode())
            except Exception:
                log.exception("session %s: its stop marker was not written", sid)
            else:
                await self.store.transact([key], lambda got: None if got[key] is None else {key: {**got[key], "marked": self.clock()}})
        for w in p["launches"]:
            if w.get("ended") is None and w.get("execution") and w.get("cancelled_at") is None:
                try:
                    await anyio.to_thread.run_sync(self.waves.cancel, w["execution"])
                except Exception:
                    log.exception("session %s: wave %s not cancelled; it stops at the marker or its deadline",
                                  sid, w["execution"])
                    continue
                await self._wave(sid, w["step"], cancelled_at=self.clock())


def runner_from_env(env: Mapping[str, str], store) -> Runner | None:
    """The runner OBGL_SESSION_RUN_BUCKET and OBGL_SESSION_WAVES name (both
    or neither), with this process's own credentials; None if neither."""
    bucket, parent = env.get("OBGL_SESSION_RUN_BUCKET", ""), env.get("OBGL_SESSION_WAVES", "")
    if not bucket and not parent:
        return None
    if not bucket or not parent:
        raise ValueError("open sessions need both OBGL_SESSION_RUN_BUCKET (the run bucket) and OBGL_SESSION_WAVES "
                         "(projects/<project>/locations/<region> of the wave jobs)")
    from jobs import CloudRunWaves
    from session_blobs import GcsBlobs

    return Runner(store, GcsBlobs(bucket, content_type="application/octet-stream"), CloudRunWaves(parent))
