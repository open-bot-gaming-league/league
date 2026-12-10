"""session_open.py: an open session's tables, filed one document each.

An open session (its plan has no tables of its own: session.OpenPlan) is
played in waves, each an execution of a size class's job; the scheduler
(session_scheduler.py) decides how many tables, and the session worker
(session_worker.py) files what they send. Its records and hand chunks go
in one document per table, not in the session's index, so tables
reporting every second never write one document together:

    store "session-tables"    "<session>.<table>": {claim, record, chunks, updated}
                              claim: the execution and task that files into
                              the table (the first to send anything for it);
                              another's messages are refused. record: the
                              table's latest record; chunks: its hand-log
                              cursor, as an index's (session_worker._file).
    store "session-progress"  the session's: next_table (the numbers taken so
                              far are 0 .. next_table-1), launches (each wave:
                              first, tables, ended when its execution is known
                              to have ended), stop (why it was told to stop).
                              Written by the scheduler's step.

A table's chunks are named with run (0, 0) (session_blobs.chunk_name): one
execution files into a table, so a name is never written by two. The
session's index keeps its plan, state, result and boards. Readers (the
session pages, the boards) read the index with each table's record and
chunks put in as a fixed session's index has them (composite()).

When it is done (done()): the session has been told to stop, and every
wave has either every table it started ended with its whole hand log
filed, or ended DELIVERY_GRACE ago. A wave's end is its tasks' end, not
its messages': what a task published before it died can still be on its
way, so a table not complete is taken as it stands (lost) only after the
grace. The worker then merges the tables (merge(), the same sums as the
runner's session.Merge) and files the result with the boards, in one
write with the index; from that write on, the worker refuses the
session's messages (it reads the index in each message's write), so the
result holds every record and chunk the session took.
"""

from __future__ import annotations

import datetime
import math
from collections.abc import Iterable, Mapping
from fractions import Fraction
from typing import Any

TABLES = "session-tables"
PROGRESS = "session-progress"
VERSION = 1
BIG_BLIND = 100
RUN = (0, 0)  # an open session's chunk names: one execution files each table
TERMINAL = ("done", "failed")
DELIVERY_GRACE = 60.0  # seconds past a wave's end that its tasks' last messages may still arrive


def is_open(index: Mapping[str, Any] | None) -> bool:
    """Whether the session is an open one: its plan has no tables."""
    return index is not None and int(index["plan"].get("tables", 0)) == 0


def table_key(session_id: str, table: int) -> tuple[str, str]:
    return TABLES, f"{session_id}.{table}"


def numbers(progress: Mapping[str, Any] | None) -> range:
    """Every table number the session has started."""
    return range(int((progress or {}).get("next_table", 0)))


async def tables(store, session_id: str, progress: Mapping[str, Any] | None) -> dict[int, dict]:
    """Each started table's document that exists, by number."""
    out = {}
    for t in numbers(progress):
        doc = await store.get(*table_key(session_id, t))
        if doc is not None:
            out[t] = doc
    return out


def put_in(index: Mapping[str, Any], docs: Mapping[int, Mapping[str, Any]]) -> dict:
    """The index with each table's record and chunks where a fixed
    session's index has them."""
    return {**index, "tables": {str(t): d["record"] for t, d in docs.items() if d.get("record") is not None},
            "chunks": {str(t): d["chunks"] for t, d in docs.items() if d.get("chunks")}}


async def composite(store, session_id: str, index: Mapping[str, Any]) -> dict:
    """The open session's index as a fixed one's reads (put_in), with its
    progress under "schedule" (its waves, for compute())."""
    progress = await store.get(PROGRESS, session_id)
    return {**put_in(index, await tables(store, session_id, progress)), "schedule": progress}


def complete(doc: Mapping[str, Any]) -> bool:
    """A table ended with its whole hand log filed."""
    rec = doc.get("record")
    return (rec is not None and rec.get("state") in TERMINAL
            and (doc.get("chunks") or {}).get("hands", 0) == rec.get("hands"))


def done(progress: Mapping[str, Any] | None, docs: Mapping[int, Mapping[str, Any]],
         now: float) -> tuple[list[int], list[int]] | None:
    """If the session is done at now: the tables to merge, and those of
    them that were lost (their wave ended DELIVERY_GRACE ago with their
    last record not an end); else None. Done is: told to stop, and each
    wave's tables all complete or the wave ended DELIVERY_GRACE ago. A
    table of such a wave with no record never came up (or nothing of it
    arrived), and is not merged."""
    if not progress or not progress.get("stop"):
        return None
    merged, lost = [], []
    for w in progress.get("launches", []):
        ended = w.get("ended")
        final = ended is not None and now >= ended + DELIVERY_GRACE
        for t in range(int(w["first"]), int(w["first"]) + int(w["tables"])):
            doc = docs.get(t)
            if doc is not None and complete(doc):
                merged.append(t)
            elif not final:
                return None
            elif doc is not None and doc.get("record") is not None:
                merged.append(t)
                lost.append(t)
    return sorted(merged), sorted(lost)


def epoch(s: str | None) -> float | None:
    """An RFC 3339 time (a record's, Cloud Run's) in seconds since the
    epoch, as the progress keeps its times; None if there is none."""
    if not s:
        return None
    try:
        return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _row(t: int, rec: Mapping[str, Any], wave: Mapping[str, Any] | None) -> dict:
    """Table t's times (timeline) from its newest record, beside its wave's
    launch if it was launched in one."""
    wall = rec.get("wall", {})
    times = wall.get("times", {})
    row = {"table": t, "wave": None if wave is None else wave.get("wave"),
           "execution": None if wave is None else wave.get("execution"), "launched": None if wave is None else wave.get("at")}
    for name in ("up", "loading", "ready", "hand1"):  # the runner's Wall.Times
        row[name] = epoch(times.get(name))
    row.update(hand1_end=epoch(wall.get("clock0")), ended=epoch(times.get("ended")), state=rec.get("state"),
               stop_reason=rec.get("stop_reason"), hands=rec.get("hands", 0))
    # seen: the latest its record shows it playing (its minute's start and the play since), a lower
    # bound on its end for a table whose end never came (lost); None if it has an end or no minute.
    row["seen"] = row["hand1_end"] + wall.get("elapsed_ms", 0) / 1000 \
        if row["ended"] is None and row["hand1_end"] is not None else None
    return row


def timeline(progress: Mapping[str, Any] | None, docs: Mapping[int, Mapping[str, Any]]) -> list[dict]:
    """Each table the session launched, in its wave's order, with when it
    happened, in seconds since the epoch (None: not yet, or not known):
    launched (its wave filed), up (its task started), loading (its first
    record), ready (its bots fetched and loaded), hand1 (dealt), hand1_end
    (the minute of play starts), ended (its last record); with its state,
    stop reason and hands. A table no record of which came has only its
    wave's."""
    rows = []
    for w in (progress or {}).get("launches", []):
        for t in range(int(w["first"]), int(w["first"]) + int(w["tables"])):
            rows.append(_row(t, (docs.get(t) or {}).get("record") or {}, w))
    return rows


def compute(progress: Mapping[str, Any] | None, records: Iterable[Mapping[str, Any]], queued: float | None,
            done: bool, tables: int = 0) -> dict:
    """How the session ran in the cloud, for its page (Cloud Compute) and
    its summary line, from what its records and its progress say:

        rows     timeline()'s rows, each with hz: its hands a second from
                 hand 1 to its end (None until it has ended), and seen (a
                 lower bound on an unknown end). A session played in
                 waves has a row for each table its waves launched; one
                 played as a fixed plan of tables tables, a row for each
                 of them (no record yet: no times), launched None; with
                 tables 0, a row for each record.
        start    when the session was queued (queued: True), else its first
                 launch, else its first task up, record or hand 1: the
                 panel's zero
        waves    its waves; jobs: their tasks (a task plays per_task tables).
                 None for a fixed plan, which one job plays
        runtime  seconds from the first hand 1 to the last table's end, once
                 every table has ended and every table that played has its
                 hand 1; None before, or if a table's end is unknown (a
                 lost table's never comes)
        total    seconds from queued to the last end known (its waves'
                 executions' and its tables'), once done; None before, or
                 with no queued time. total_bound: some wave's execution
                 end is unknown (or there are no waves), so total is the
                 least it was
        stop     why the scheduler stopped a session played in waves (its
                 progress's stop; session_dir.SESSION_STOPS has the
                 words), else None
        timed    whether any row has its runner's times (up, loading or
                 hand 1): a session played before the runner kept them
                 (Wall.Times) has none, and no timeline to draw"""
    recs = {int(r["table"]): r for r in records}
    launches = list((progress or {}).get("launches", []))
    rows = timeline(progress, {t: {"record": r} for t, r in recs.items()}) if launches else \
        [_row(t, recs.get(t, {}), None) for t in (range(tables) if tables else sorted(recs))]
    for r in rows:
        long = None if r["hand1"] is None or r["ended"] is None else r["ended"] - r["hand1"]
        r["hz"] = r["hands"] / long if long else None
    firsts = [r[k] for r in rows for k in ("launched", "up", "loading", "hand1") if r[k] is not None]
    start = queued if queued is not None else (min(firsts) if firsts else None)
    hand1s, ends = [r["hand1"] for r in rows if r["hand1"] is not None], [r["ended"] for r in rows]
    whole = rows and None not in ends and all(r["hand1"] is not None for r in rows if r["hands"])
    runtime = max(ends) - min(hand1s) if whole and hand1s else None
    total = None
    if done and queued is not None:
        last = [w["ended"] for w in launches if w.get("ended") is not None] + [e for e in ends if e is not None]
        total = max(last) - queued if last else None
    return {"rows": rows, "start": start, "queued": queued is not None,
            "waves": len(launches) or None,
            "jobs": sum(-(-int(w["tables"]) // max(1, int(w.get("per_task") or 1))) for w in launches) or None,
            "runtime": runtime, "total": total,
            "total_bound": total is not None and (not launches or any(w.get("ended") is None for w in launches)),
            "timed": any(r["up"] is not None or r["loading"] is not None or r["hand1"] is not None for r in rows),
            "stop": (progress or {}).get("stop")}


def merge(session_id: str, plan_sha: str, records: Iterable[Mapping[str, Any]]) -> dict:
    """The tables' last records merged, as the runner's session.Merge
    merges them (poker/arena/session/merge.go): the challenger's hands
    pooled, exact sums, and the same floats."""
    recs = sorted(records, key=lambda r: r["table"])
    if len({r["table"] for r in recs}) != len(recs):
        raise ValueError("a table merged twice")
    hands = sum(r["chal"]["hands"] for r in recs)
    net = sum(r["chal"]["net"] for r in recs)
    sumsq = sum(int(r["chal"].get("sumsq") or 0) for r in recs)
    stops: dict[str, int] = {}
    for r in recs:
        stops[r.get("stop_reason", "")] = stops.get(r.get("stop_reason", ""), 0) + 1
    table = [{"table": r["table"], "hands": r["chal"]["hands"], "net": r["chal"]["net"],
              "hz": r.get("wall", {}).get("hz", 0.0), "stop_reason": r.get("stop_reason", "")} for r in recs]
    hz = 0.0
    for t in table:
        hz += t["hz"]
    bb100 = se = 0.0
    if hands > 0:
        bb100 = net / hands
        if hands > 1:
            var = (Fraction(sumsq) - Fraction(net * net, hands)) / (hands - 1)
            se = math.sqrt(float(var) / hands)
    return {"v": VERSION, "session": session_id, "plan_sha": plan_sha, "runner": recs[0].get("runner", "") if recs else "",
            "tables": len(recs), "hands": hands, "net": net, "sumsq": str(sumsq),
            "bought": sum(r["chal"]["bought"] for r in recs), "rebuys": sum(r["chal"]["rebuys"] for r in recs),
            "bb_per_100": bb100, "se_bb_per_100": se, "net_bb": net / BIG_BLIND, "hz": hz, "stops": stops, "table": table}
