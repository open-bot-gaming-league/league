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
task reads every 2 s: each table stops after its hand in play and
publishes its last record, which closes the session. Waves are not
cancelled (a cancel kills a task before its last record goes out); a
task that never reads the marker stops at its deadline. A wave has
ended (Launch.ended) only on evidence that its tasks are gone: its
execution's completion (completionTime), or,
for a wave whose execution is not known (its start got no answer, or an
answer that leaves it unknown whether it ran: a 5xx, 408, 429), the
latest its tasks can last (latest_end: its deadline plus the execution's
task timeout, which counts from each task's start; an estimate, that
assumes each task started by its deadline). A wave whose start the API
refused (RunApiError.refused) never started, and ended then. Never on
silence; a wave known, whose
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

A table that ends on an outgrowth (a seat outgrew its memory reservation,
its last record says so) is replaced like any ended one, under new
numbers. The step that sees it raises the reservation of each bot that
outgrew, to RAISE times the most it was seen to use, at most a seat's
limit (from what that table was seated with, never below an earlier
raise); the field's table size follows, and every wave filed from then on
gives its tasks the raised reservations (OBGL_SESSION_MEMORY). In the same
write it files each such bot's peak (max-only) and outgrowth count in
bot-peaks, which the next session's reservations start from
(session_start). A challenger that outgrew a whole seat can't be seated:
the session stops, "outgrown".

    store "session-progress"  {step, last_step_at, next_table, first_hand,
                               field, spent, stop, stop_at, memory: {
                               challenger, seat, bots, raised}, outgrown
                               (tables counted), launches: [
                               {step, wave, size, first, tables, per_task,
                                at, deadline, timeout_s, execution, ended,
                                raised}], trace: [{step, at, do, why,
                                hands, played, rate, measured, by_end,
                                spent, wave, tables, size, first, stop}],
                               trace_dropped}

A wave's number (wave) counts the session's waves from 1; step is the
step that filed it, which counts every step. The trace (trace()) is
each step's decision until the stop, bounded (TRACE_MAX); with each
table's record's times (the runner's Wall.Times: its task up, loading,
bots ready, hand 1, end) and its wave's at, it is the session's
timeline (session_open.timeline).
    store "bot-peaks"         "<module sha>.<data sha, - if none>":
                              {peak_bytes, outgrowths, at}: numbers about a
                              module, no account's
"""

from __future__ import annotations

import copy
import json
import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

import anyio.to_thread

import credits
import session_jobs
import session_open
import session_scheduler as ss
from jobs import RunApiError

log = logging.getLogger("obgl.sessions")

STEP_EVERY = 5.0  # seconds between a session's steps
DEADLINE_MARGIN = 60.0  # a task's timeout past its deadline: a hand in play, a late task's fetch
WAVE_TRIES = 3  # a wave's filing after its Run API call, at most (_wave)
WAVE_PAUSE = 1.0  # s: the pause before its second try; twice that before the third
RESERVE = 2.0  # budgets the waves' deadlines may hold together, if the worker stops stepping
# Hands a second a table is predicted to play before one is measured:
# the beginner five and Perch played 44.7 a table, pooled over 11 tables
# in 4 measured sessions (each table's whole-run rate 36.5-50.3).
PREDICTED_RATE = 45.0
RATE_AFTER = 5.0  # seconds of a table's play before its rate counts
CLASSES = {c.name: c for c in ss.CLASSES}


class Waves(Protocol):
    def run(self, job: str, env: Mapping[str, str], tasks: int, timeout_s: int) -> str | None: ...
    def execution(self, name: str) -> dict: ...


class RunBucket(Protocol):
    def put_once(self, name: str, data: bytes) -> bool: ...
    def create(self, name: str, data: bytes) -> bool: ...


PEAKS = "bot-peaks"  # store kind: {peak_bytes, outgrowths, at} by bot (peak_key), max-only
MEMORY = "memory_bytes"  # an Entrant's reservation in a plan as Go writes it (session.Entrant)
TRACE_MAX = 200  # trace entries a session keeps (trace): its steps until its stop, one every STEP_EVERY or more
RAISE = 1.1  # a bot that outgrew its reservation gets this much more than it was seen to use


def memory_of(plan: Mapping[str, Any]) -> dict:
    """The plan's reservations, as the session's progress keeps them:
    {challenger, seat (what a seat holds), full: {name: bytes}, bots:
    {name: bytes}, raised: {}}. A seat holds a bot's memory and its data
    together, so a bot's whole seat (full) is the seat less its data. A
    bot with no reservation (0 or none) is seated with its whole seat
    (session.Entrant), and counted so."""
    seat = int(plan["limits"][MEMORY])
    entrants = [plan["challenger"], *plan["pool"]]
    full = {e["name"]: seat - int(e.get("data_bytes") or 0) for e in entrants}
    bots = {e["name"]: int(e.get(MEMORY) or 0) or full[e["name"]] for e in entrants}
    return {"challenger": plan["challenger"]["name"], "seat": seat, "full": full, "bots": bots, "raised": {}}


def whole_seat(m: Mapping[str, Any], name: str) -> int:
    """The most memory bot name can be given (memory_of's full; a session
    kept from before it says the seat)."""
    return int((m.get("full") or {}).get(name, m["seat"]))


def ran_with(m: Mapping[str, Any], launches: Sequence[Mapping[str, Any]], t: int) -> dict:
    """The reservations table t was seated with: the plan's, raised by its
    wave's (each wave keeps those it was filed with)."""
    for w in launches:
        if w["first"] <= t < w["first"] + w["tables"]:
            return {**m["bots"], **(w.get("raised") or {})}
    return dict(m["bots"])


def table_bytes(m: Mapping[str, Any]) -> int:
    """What a table needs, with the reservations as they are now: the
    challenger's and the five largest of the pool's (a pool of fewer
    draws with repeats)."""
    now = {**m["bots"], **m["raised"]}
    pool = sorted((v for k, v in now.items() if k != m["challenger"]), reverse=True)
    defenders = pool[:5] if len(pool) >= 5 else pool[:1] * 5  # with repeats, any chair may draw the largest
    return now[m["challenger"]] + sum(defenders)


def field_of(plan: Mapping[str, Any], data: Mapping[str, int], rate: float = PREDICTED_RATE) -> ss.Field:
    """What a table of the plan's needs (table_bytes), and the bots' data
    (data: bytes by data sha, every bot's): a task holds the challenger's
    and the data of the defenders its tables seat (ss.Field.data), grouped
    by coach: a table seats one version of a coach (session.DrawLeague).
    A data file two coaches (or a coach and a house bot) share is in each
    one's group, since a table may seat either; the challenger's is its own."""
    own = plan["challenger"].get("data_sha")
    groups: dict[str, set[str]] = {}
    for i, e in enumerate(plan["pool"]):
        if e.get("data_sha") and e["data_sha"] != own:
            groups.setdefault(e.get("account") or f"house {i}", set()).add(e["data_sha"])
    return ss.Field(table_bytes=table_bytes(memory_of(plan)), data_bytes=sum(data.values()), rate=rate,
                    defender_data=tuple(tuple(sorted((data[s] for s in g), reverse=True)) for g in groups.values()),
                    own_data=data[own] if own else 0)


def outgrown(docs: Mapping[int, Mapping[str, Any]]) -> dict[int, list[dict]]:
    """The tables whose last record ended them on an outgrowth, each with
    the entries that outgrew their seats."""
    out = {}
    for t, d in docs.items():
        r = d.get("record") or {}
        if r.get("state") in session_open.TERMINAL and r.get("stop_reason") == "outgrowth":
            out[t] = [e for e in r.get("entries", []) if e.get("outgrew")]
    return out


def peak_key(e: Mapping[str, Any]) -> str:
    """A bot's bot-peaks document: its module's sha and its data's ("-": none)."""
    return f"{e['module_sha']}.{e.get('data_sha') or '-'}"


def raise_for(m: dict, entries: Sequence[Mapping[str, Any]], ran: Mapping[str, int]) -> list[str]:
    """Raise m's reservations for the entries that outgrew the reservations
    their table ran with (ran): RAISE times the most each was seen to use,
    or its reservation there if that is more, at most a seat's limit, and
    never below what m has already raised it to (an older table's report
    may come after a newer raise). The names of those that outgrew a whole
    seat (they can't be given more)."""
    full = []
    for e in entries:
        name = e["name"]
        whole = whole_seat(m, name)
        was = ran.get(name, whole)
        if was >= whole:
            full.append(name)
            continue
        now = m["raised"].get(name, m["bots"].get(name, whole))
        m["raised"][name] = max(now, min(whole, math.ceil(RAISE * max(int(e.get(MEMORY) or 0), was))))
    return full


def field_from(d: Mapping[str, Any]) -> ss.Field:
    """The field as progress keeps it (defender_data: a {"data": [bytes]} a
    group, Firestore keeping no array in an array); one kept before
    defender_data has every bot's data on each task."""
    return ss.Field(table_bytes=int(d["table_bytes"]), data_bytes=int(d["data_bytes"]), rate=float(d["rate"]),
                    defender_data=tuple(tuple(int(x) for x in g["data"]) for g in d.get("defender_data", ())),
                    own_data=int(d.get("own_data", 0)))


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
    return {"step": step, "wave": len(progress.get("launches", [])) + 1, "size": l.size.name, "first": l.first,
            "tables": l.tables, "per_task": l.per_task, "at": l.at,
            "deadline": deadline, "timeout_s": int(deadline - l.at + DEADLINE_MARGIN), "execution": None, "ended": None,
            "raised": dict(progress.get("memory", {}).get("raised", {}))}


def _wave_of(w: Mapping[str, Any]) -> dict:
    """A trace entry's account of the wave w filed."""
    return {"wave": w["wave"], "tables": w["tables"], "size": w["size"], "first": w["first"]}


def _seen(d: ss.Decision) -> dict:
    """What the scheduler decided from (ss.Decision), for the trace."""
    out = {"why": d.why, "hands": d.hands, "spent": round(d.spent, 6)}
    if d.played is not None:
        out["played"] = round(d.played, 1)
    if d.rate is not None:
        out.update(rate=round(d.rate, 2), measured=d.measured)
    if d.by_end is not None:
        out["by_end"] = int(d.by_end)
    return out


def trace(p: dict, entry: dict) -> dict | None:
    """Add a step's decision to the session's trace (progress "trace"), in
    place: every step until the stop, so the trace says when each wave was
    launched and why, the rate the scheduler went by and why it stopped.
    At most TRACE_MAX entries: past them a step that only waited, or held
    a wave back (which a session out of budget does every step), is
    counted in trace_dropped, not kept; a launch or a stop always is.
    Returns the entry kept (None: dropped), which the step also logs."""
    entry = {**entry, "at": round(entry["at"], 3)}
    p.setdefault("trace", [])
    p.setdefault("trace_dropped", 0)  # a session filed before the trace was kept has neither
    if len(p["trace"]) >= TRACE_MAX and entry["do"] in ("wait", "held"):
        p["trace_dropped"] += 1
        return None
    p["trace"].append(entry)
    return entry


def played_of(record: Mapping[str, Any]) -> float:
    """A table's seconds of play since hand 1 (wall.elapsed_ms), with its
    replacements' pauses left out; 0, no rate yet, before RATE_AFTER. The
    scheduler projects its rate over wall time: the two differ only by
    those pauses (replace_ms was 0 on every measured staging table)."""
    seconds = record.get("wall", {}).get("elapsed_ms", 0) / 1000
    return seconds if seconds >= RATE_AFTER else 0.0


def rate_of(record: Mapping[str, Any]) -> float:
    """A table's hands a second over its whole play so far: its hands
    since hand 1 over played_of(); 0 before RATE_AFTER. Not the record's
    hz: over its 5 s window a table's rate swings by 10-15%, enough to
    launch tables a session doesn't need."""
    seconds = played_of(record)
    return max(record.get("hands", 0) - 1, 0) / seconds if seconds else 0.0


def snapshot(progress: Mapping[str, Any], docs: Mapping[int, Mapping[str, Any]], now: float) -> ss.Snapshot:
    """The scheduler's view: each table as its latest record has it, heard
    when its document was last written; the first hand, the earliest any
    table's hand 1 ended."""
    tables, firsts = {}, []
    for t, d in docs.items():
        r = d.get("record")
        if r is None:
            continue
        clock0 = session_open.epoch(r.get("wall", {}).get("clock0"))
        if clock0 is not None:
            firsts.append(clock0)
        tables[t] = ss.Table(hands=r.get("hands", 0), rate=rate_of(r), played=played_of(r),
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

    def first(self, plan: Mapping[str, Any], data: Mapping[str, int], now: float, size: int = credits.DEFAULT_SIZE) -> dict | None:
        """The progress an open session of `size` hands begins with, its
        first wave decided; None if not one table of it fits a class within
        its budget: the runner's budget (a default-size session's) in
        proportion to the size's price (credits.SIZES). data: the bots'
        data, bytes by data sha."""
        f = field_of(plan, data)
        target = {"hands": size, "budget": self.budget * credits.SIZES[size] / credits.PRICE}
        l = ss.first_wave(f, now, target["budget"], size)
        if l is None:
            return None
        p = {"step": 1, "last_step_at": now, "next_table": l.tables, "first_hand": None, "spent": 0.0, "stop": None, "size": target,
             "field": {"table_bytes": f.table_bytes, "data_bytes": f.data_bytes, "rate": f.rate,
                       "defender_data": [{"data": list(g)} for g in f.defender_data], "own_data": f.own_data},
             "memory": memory_of(plan), "outgrown": []}
        w = launch_dict(p, l, 1, target["budget"])
        if w is None:
            return None
        p["launches"] = [w]
        trace(p, {"step": 1, "at": now, "do": "launch", "why": "first", "hands": 0, "rate": f.rate, "measured": False,
                  **_wave_of(w)})
        return p

    def size_of(self, progress: Mapping[str, Any]) -> dict:
        """The session's hands and budget, as its progress began with them;
        a default-size session's for one begun before sessions had sizes."""
        return progress.get("size") or {"hands": ss.HANDS_MIN, "budget": self.budget}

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
               "OBGL_SESSION_PER_TASK": str(d["per_task"]), "OBGL_SESSION_DEADLINE": str(int(d["deadline"])),
               "OBGL_SESSION_MEMORY": json.dumps(d.get("raised") or {}, sort_keys=True)}
        assert set(env) == set(session_jobs.WAVE_ENV)
        tasks = launch_of(d).tasks
        try:
            name = await anyio.to_thread.run_sync(self.waves.run, session_jobs.job_name(size), env, tasks, d["timeout_s"])
        except RunApiError as e:
            if e.refused:
                log.error("session %s: wave %d (%d tables, %s) refused: %s", sid, d["wave"], d["tables"], size.name, e)
                await self._wave(sid, d["step"], ended=self.clock())
                return
            log.error("session %s: wave %d (%d tables, %s): its start may have run (%s); it ends at %.0f",
                      sid, d["wave"], d["tables"], size.name, e, latest_end(d))
            return
        except Exception:
            log.exception("session %s: wave %d (%d tables, %s): no answer from its start; it ends at %.0f",
                          sid, d["wave"], d["tables"], size.name, latest_end(d))
            return
        log.info("session %s: wave %d, %d tables of %s in %d tasks: %s", sid, d["wave"], d["tables"], size.name, tasks, name)
        if name is not None:
            await self._wave(sid, d["step"], execution=name)

    async def _wave(self, sid: str, step: int, **fields: Any) -> None:
        """File fields on the wave launched at step, each only if not yet
        set. It follows a call to the Run API that has been made (its
        execution's name, or that it was refused), which is never made
        again: so a write that fails is tried again (it repeats safely),
        WAVE_TRIES in all, and then logged with what it would have filed,
        not raised. A wave whose name is lost ends at its latest_end."""
        for attempt in range(1, WAVE_TRIES + 1):
            try:
                return await self._file_wave(sid, step, fields)
            except Exception:
                if attempt == WAVE_TRIES:
                    log.exception("session %s: wave of step %d: %s not filed after %d tries; it ends at its latest end",
                                  sid, step, json.dumps(fields, sort_keys=True), WAVE_TRIES)
                    return
                log.warning("session %s: wave of step %d: filing %s failed (try %d of %d)",
                            sid, step, sorted(fields), attempt, WAVE_TRIES, exc_info=True)
                await anyio.sleep(WAVE_PAUSE * attempt)

    async def _file_wave(self, sid: str, step: int, fields: Mapping[str, Any]) -> None:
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
        session (its stop marker)."""
        key = (session_open.PROGRESS, sid)
        now = self.clock()
        progress = await self.store.get(*key)
        if progress is None or progress.get("closed") or (not force and now < progress.get("last_step_at", 0) + STEP_EVERY):
            return
        ended = await self._ended(progress, now)
        docs = await session_open.tables(self.store, sid, progress)
        grown = {t: es for t, es in outgrown(docs).items() if t not in progress.get("outgrown", [])}
        peaks = sorted({(PEAKS, peak_key(e)) for es in grown.values() for e in es})
        decided: list[tuple[str, Any]] = []
        traced: list[dict] = []  # the trace entries this step kept, logged once its write is in

        def change(got):
            decided.clear()
            traced.clear()
            p = got[key]
            if p is None or (not force and now < p.get("last_step_at", 0) + STEP_EVERY):
                return None
            p = copy.deepcopy(p)
            for w in p["launches"]:
                if w.get("ended") is None and w["step"] in ended:
                    w["ended"] = ended[w["step"]]
            out = {key: p}
            if "memory" in p:
                full = self._outgrown(p, grown, got, out, now)
                for name in sorted(full - {p["memory"]["challenger"]}):
                    log.warning("session %s: %s outgrew a whole seat; each table it is drawn to will end on it", sid, name)
                if p["memory"]["challenger"] in full and not p.get("stop"):
                    p["stop"], p["stop_at"] = "outgrown", now
                    decided.append(("stop", "outgrown"))
                    traced.append(trace(p, {"step": p["step"] + 1, "at": now, "do": "stop", "why": "outgrown", "stop": "outgrown"}))
            snap = snapshot(p, docs, now)
            p["first_hand"] = snap.first_hand
            if not p.get("stop"):
                target = self.size_of(p)
                d = ss.step(snap, field_from(p["field"]), p["next_table"], target["budget"], target["hands"])
                p["spent"] = d.spent
                w = None if d.launch is None else launch_dict(p, d.launch, p["step"] + 1, target["budget"])
                entry = {"step": p["step"] + 1, "at": now, "do": "wait", **_seen(d)}
                if w is not None:
                    p["launches"].append(w)
                    p["next_table"] += d.launch.tables
                    decided.append(("launch", w))
                    entry.update(do="launch", **_wave_of(w))
                elif d.launch is not None:
                    decided.append(("held", d.launch.tables))
                    entry.update(do="held", tables=d.launch.tables, size=d.launch.size.name)
                if d.stop is not None:
                    p["stop"], p["stop_at"] = d.stop, now
                    decided.append(("stop", d.stop))
                    entry.update(do="stop", stop=d.stop)
                traced.append(trace(p, entry))
            p["step"] += 1
            p["last_step_at"] = now
            return out

        await self.store.transact([key, *peaks], change)
        for e in traced:
            if e is not None:
                log.info("session %s trace %s", sid, json.dumps(e, separators=(",", ":"), sort_keys=True))
        for what, x in decided:
            if what == "launch":
                await self.launch(sid, x)
            elif what == "held":
                log.info("session %s: a wave of %d tables not started: the waves' deadlines hold %g budgets", sid, x, RESERVE)
            else:
                log.info("session %s: stopped (%s)", sid, x)
        await self._stopping(sid)

    @staticmethod
    def _outgrown(p: dict, grown: Mapping[int, list[dict]], got: Mapping, out: dict, now: float) -> set[str]:
        """For each table not yet counted that ended on an outgrowth: the
        reservations of the bots that outgrew raised (raise_for), and each
        bot's peak (max-only) and outgrowth count filed in bot-peaks, in
        out, the step's write. The names of those that outgrew a whole seat."""
        full: set[str] = set()
        for t, entries in sorted(grown.items()):
            if t in p["outgrown"]:
                continue
            p["outgrown"].append(t)
            full.update(raise_for(p["memory"], entries, ran_with(p["memory"], p["launches"], t)))
            for e in entries:
                k = (PEAKS, peak_key(e))
                was = out.get(k) or got[k] or {"peak_bytes": 0, "outgrowths": 0}
                out[k] = {"peak_bytes": max(int(was["peak_bytes"]), int(e.get(MEMORY) or 0)),
                          "outgrowths": int(was["outgrowths"]) + 1, "at": now}
            log.info("table %d outgrew: %s; reservations now %s", t, ", ".join(e["name"] for e in entries), p["memory"]["raised"])
        p["field"]["table_bytes"] = table_bytes(p["memory"])
        return full

    async def _ended(self, progress: Mapping[str, Any], now: float) -> dict[int, float]:
        """When each wave not yet known to have ended did, by its step, from
        the evidence: its execution's completion, or, for one not known (or
        whose read fails), its latest_end past. An execution read and not
        complete is running, past its latest_end too: its cost stays held
        (the sweep gives the session up at OPEN_GIVE_UP)."""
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
                    done = session_open.epoch(ex.get("completionTime"))
                    if done is not None:
                        out[w["step"]] = done
                    continue  # read, and not complete: running, however late
            if now >= latest_end(w):
                if w.get("execution"):
                    log.warning("session wave %s: no completion read by its latest end; taken as ended", w["execution"])
                out[w["step"]] = latest_end(w)
        return out

    async def _stopping(self, sid: str) -> None:
        """A stopped session: its stop marker written, once. What fails is
        tried again at the next step."""
        key = (session_open.PROGRESS, sid)
        p = await self.store.get(*key)
        if p is None or not p.get("stop") or p.get("marked") is not None:
            return
        try:
            # Create-only: a marker already there (an earlier step's, or
            # another worker's) is the marker, whatever it says; the
            # worker's account has no read of the bucket.
            await anyio.to_thread.run_sync(self.bucket.create, f"sessions/{sid}/stop", f"{p['stop']}\n".encode())
        except Exception:
            log.exception("session %s: its stop marker was not written", sid)
            return
        await self.store.transact([key], lambda got: None if got[key] is None else {key: {**got[key], "marked": self.clock()}})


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
