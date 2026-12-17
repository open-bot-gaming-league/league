"""The session worker: a private service of its own (not the web server),
fed by Pub/Sub push subscriptions on the session-records topic. Its first
job is the validating subscriber: every message a session's wave tasks
publish is checked here before anything of it is filed.

What it checks, in order (session_wire.py has the message):
  - the message's version and kind, and that the session is one we queued
    (its secret is in the store: session-secrets, written by SessionQueue);
  - the hmac, with that session's secret, and the plan_sha against the one
    stored with the secret;
  - that the session is run in waves (its secret says open), and the
    message one its tables send: a record or a hand chunk;
  - the body against its attributes: a record names the same session,
    table and seq; a hands chunk unzips to exactly `lines` hand lines,
    numbered from `first`, of this session and table;
  - against what is filed (_handle_open): the table is one the session
    has started, held by the execution that claimed it, and the session
    not closed; a record older than the table's latest, or a chunk already
    filed, is a redelivery (taken, changes nothing), and the same seq or
    chunk with other bytes is refused.

What it files: hand chunks as objects (session_blobs.py), and each table's
latest record and chunk cursor (the chunks filed and how many hands they
hold without a gap) in its own document (session_open.py). Each message
then steps the session (tick: session_run's scheduler, and close()), and
once its tables are done the close files its result and its after-action
boards (session_dir.Boards over the whole hand logs) with its index, so
they outlive the logs' 14 days.

A session the sweep gives up (session_sweep.py: fail()) is marked failed:
an open one with boards of what its tables' chunks hold, marked partial; one
published for a job to play (the path before waves, which no job plays
now) alone, its price given back if its run never began.

An answer to Pub/Sub: 204 takes the message, refused ones included (they
are logged; delivering them again would not change them); anything that
fails (the store, the bucket) is a 500, and Pub/Sub delivers it again.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import gzip
import re
import time
import zlib
from collections.abc import Callable, Mapping
from typing import Any, Literal, NamedTuple

import anyio.to_thread

from oauth.store import AuthStore
from session_blobs import Blobs, Differs, chunk_name
import credits
import session_open
import session_run
import session_sweep
from session_dir import Boards
from session_wire import KINDS, VERSION, verify

log = logging.getLogger("obgl.session_worker")

SESSIONS = "sessions"
SECRETS = "session-secrets"
MAX_CHUNK_BYTES = 8 << 20  # a hands chunk, unzipped: the runner splits at 8 MiB of lines before gzip (MaxChunk)
STATS_POINTS = 120  # the chips lines' length, as the session pages read them (SessionDir.stats)
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")  # session_dir's



def _log_run(sid: str, index: Mapping[str, Any], progress: Mapping[str, Any], docs: Mapping[int, Mapping[str, Any]],
             closed: float) -> None:
    """Log how a session played in waves ran, once it is closed (done,
    stopped with no table played, or given up), from its documents as the
    closing write filed them: a line
    with its queued time, stop, waves and first decision, then a line a table with its
    times (session_open.timeline). With the step's trace lines (session_run)
    that is its whole timeline in the logs, read without its documents.
    Times are seconds since the epoch."""
    waves = [{k: w.get(k) for k in ("wave", "step", "execution", "size", "first", "tables", "per_task", "at", "ended", "deadline")}
             for w in progress.get("launches", [])]
    run = {"queued_at": index.get("queued_at"), "stop": progress.get("stop"), "stop_at": progress.get("stop_at"),
           "closed": closed, "trace_dropped": progress.get("trace_dropped", 0), "waves": waves,
           "first": (progress.get("trace") or [None])[0]}  # the first wave's decision, made before the session had an id
    dump = lambda x: json.dumps(x, separators=(",", ":"), sort_keys=True)  # noqa: E731
    log.info("session %s run %s", sid, dump(run))
    for row in session_open.timeline(progress, docs):
        log.info("session %s table %s", sid, dump(row))

class Outcome(NamedTuple):
    status: str  # "filed" | "again" (a redelivery: nothing to do) | "refused"
    note: str = ""


class _Stop(Exception):
    """An outcome decided inside a store transaction (which then files nothing)."""

    def __init__(self, outcome: Outcome) -> None:
        super().__init__(outcome.note)
        self.outcome = outcome


def _refuse(note: str) -> _Stop:
    return _Stop(Outcome("refused", note))


def _int(attrs: Mapping[str, str], name: str, lo: int, digits: int = 9) -> int:
    v = attrs.get(name, "")
    if not re.fullmatch(r"0|[1-9][0-9]{0,%d}" % (digits - 1), v) or int(v) < lo:
        raise _refuse(f"attribute {name}={v!r}")
    return int(v)


def _json(body: bytes, what: str) -> dict:
    try:
        v = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise _refuse(f"{what}: not JSON") from None
    if not isinstance(v, dict):
        raise _refuse(f"{what}: not an object")
    return v


def _hand_lines(body: bytes, session_id: str, table: int, first: int, lines: int) -> None:
    """Check a hands chunk's body: gzip of `lines` hand lines of this session
    and table, numbered first, first+1, ..."""
    try:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        raw = d.decompress(body, MAX_CHUNK_BYTES + 1)
        if len(raw) > MAX_CHUNK_BYTES or d.unconsumed_tail:
            raise _refuse("hands: too big unzipped")
        if not d.eof or d.unused_data:
            raise _refuse("hands: not one whole gzip stream")
    except zlib.error:
        raise _refuse("hands: not gzip") from None
    if not raw.endswith(b"\n"):
        raise _refuse("hands: the last line has no newline")
    got = raw.split(b"\n")[:-1]
    if len(got) != lines:
        raise _refuse(f"hands: {len(got)} lines, the attributes say {lines}")
    for i, line in enumerate(got):
        h = _json(line, f"hands line {i}")
        if h.get("session") != session_id or h.get("table") != table or h.get("hand") != first + i:
            raise _refuse(f"hands line {i}: not hand {first + i} of this session's table {table}")


def _moved(sid: str, progress: Mapping[str, Any] | None, docs: Mapping[int, Mapping[str, Any]]):
    """Whether, in a write, any table of the session (every number it has
    started, one with no document as well) differs from docs as read: a
    message filed between the read and the write. The close's write then
    files nothing (session_open.py)."""
    def moved(got) -> bool:
        return any(got[session_open.table_key(sid, t)] != docs.get(t) for t in session_open.numbers(progress))
    return moved


class Validator:
    def __init__(self, store: AuthStore, blobs: Blobs, clock: Callable[[], float] = time.time, runner: Any = None) -> None:
        self.store = store
        self.blobs = blobs
        self.clock = clock
        self.runner = runner  # session_run.Runner: an open session's step, on its tables' messages

    async def handle(self, attrs: Mapping[str, Any], body: bytes) -> Outcome:
        try:
            outcome = await self._handle({str(k): str(v) for k, v in attrs.items()}, body)
        except _Stop as stop:
            outcome = stop.outcome
            if outcome.status == "refused":
                log.warning("session message refused: %s (session %r, kind %r)", outcome.note,
                            attrs.get("session"), attrs.get("kind"))
        if outcome.status in ("filed", "again") and attrs.get("kind") in ("record", "hands"):
            await self.tick(str(attrs["session"]))  # a redelivery too: its first delivery may have died here
        return outcome

    async def tick(self, sid: str) -> None:
        """An open session's step (a no-op for any other), then close()."""
        if self.runner is not None:
            await self.runner.step(sid)
        await self.close(sid)

    async def _handle(self, a: dict[str, str], body: bytes) -> Outcome:
        if a.get("v") != VERSION:
            raise _refuse(f"version {a.get('v')!r}")
        kind = a.get("kind", "")
        if kind not in KINDS:
            raise _refuse(f"kind {kind!r}")
        sid = a.get("session", "")
        if not _ID.match(sid):
            raise _refuse("session id")
        secret = await self.store.get(SECRETS, sid)
        if secret is None:
            raise _refuse("no such session")
        if not verify(secret["secret"], a, body):
            raise _refuse("hmac")
        if a.get("plan_sha") != secret["plan_sha"]:
            raise _refuse("plan_sha")
        if not secret.get("open"):
            # A session published for one job to play (the path before waves): none is run now, and
            # one still open is the sweep's to give up (session_sweep).
            raise _refuse("not a session run in waves")
        if kind not in ("record", "hands"):
            raise _refuse(f"{kind}: an open session's tables send only records and hand logs")
        run = (_int(a, "attempt", 1), _int(a, "started", 0, digits=20))
        seq = _int(a, "seq", 0)
        table = _int(a, "table", 0)
        if kind == "record":
            item: Any = _json(body, "record")
            if (item.get("v") != int(VERSION) or item.get("session") != sid or item.get("table") != table
                    or item.get("seq") != seq or item.get("plan_sha") != secret["plan_sha"]):
                raise _refuse("record: its body and attributes disagree")
        else:
            first, lines = _int(a, "first", 1), _int(a, "lines", 1)
            _hand_lines(body, sid, table, first, lines)
            item = [first, lines]
        return await self._handle_open(a, kind, sid, run, table, seq, item, body)

    async def _handle_open(self, a: dict[str, str], kind: str, sid: str, run: tuple[int, int], table: int,
                           seq: int, item: Any, body: bytes) -> Outcome:
        """File a message of an open session (session_open.py) into its
        table's document: only records and hand chunks, of a table the
        session has started, from the execution that claimed the table,
        until its result is filed or it is given up: the index is read in
        the same write, and the close writes it in its own, so the result
        holds every message taken (session_open.py)."""
        execution = a.get("execution", "")
        if not execution:
            raise _refuse("an open session's message without its execution")
        progress = await self.store.get(session_open.PROGRESS, sid)
        if table not in session_open.numbers(progress):  # read after the launch that made the record committed
            raise _refuse(f"table {table}: not one the session has started")
        key, ix_key = session_open.table_key(sid, table), (SESSIONS, sid)

        def closed(ix: dict | None) -> None:
            if ix is None or ix.get("result") is not None or ix.get("state") == "failed":
                raise _refuse(f"{kind} of table {table}: the session is closed (its result filed or given up)")

        def new() -> dict:
            return {"claim": execution, "run": list(run), "record": None, "chunks": {"next": 0, "hands": 0, "got": {}}}

        def claimed(doc: dict | None) -> dict:
            doc = doc or new()
            if doc["claim"] != execution:
                raise _refuse(f"table {table} is another execution's ({doc['claim']})")
            return doc

        if kind == "hands":
            # The claim before the object, so that no object is written
            # under a table another execution holds, or of a closed session.
            closed(await self.store.get(*ix_key))
            doc = await self.store.get(*key)
            if doc is None:
                await self.store.transact([key], lambda got: None if got[key] is not None else {key: new()})
                doc = await self.store.get(*key)
            claimed(doc)
            try:
                await anyio.to_thread.run_sync(self.blobs.put_once, chunk_name(sid, session_open.RUN, table, seq), body)
            except Differs:
                raise _refuse(f"hands: chunk {seq} of table {table} is already filed with other bytes") from None
        now = self.clock()

        def change(got):
            closed(got[ix_key])
            doc = claimed(got[key])
            pseudo = {"tables": {} if doc["record"] is None else {str(table): doc["record"]},
                      "chunks": {str(table): doc["chunks"]}}
            note = _file(pseudo, kind, table, seq, item)
            if note:
                raise _Stop(note)
            return {key: {**doc, "record": pseudo["tables"].get(str(table)), "chunks": pseudo["chunks"][str(table)],
                          "updated": now}}

        await self.store.transact([key, ix_key], change)
        return Outcome("filed")

    async def close(self, sid: str) -> None:
        """An open session's close (_close_open), once it is done; a no-op
        for any other session (one published for a job: the sweep gives it
        up) and for one gone."""
        index = await self.store.get(SESSIONS, sid)
        if session_open.is_open(index):
            await self._close_open(sid, index)

    async def _close_open(self, sid: str, index: dict) -> None:
        """An open session: playing once a table has filed, and, once it
        is done (session_open.done), its tables merged into its result and
        its boards, filed in one write with its state done. The write is
        made only if no table it merged has moved since it was read."""
        if index.get("result") is not None or index.get("state") == "failed":
            return
        progress = await self.store.get(session_open.PROGRESS, sid)
        docs = await session_open.tables(self.store, sid, progress)
        ix_key = (SESSIONS, sid)
        if index.get("state") == "queued" and any(d.get("record") is not None for d in docs.values()):
            await self.store.transact([ix_key], lambda got: {ix_key: {**got[ix_key], "state": "playing"}}
                                      if got[ix_key] is not None and got[ix_key].get("state") == "queued" else None)
        ended = session_open.done(progress, docs, self.clock())
        if ended is None:
            return
        merged, lost = ended
        if not merged:
            await self._close_unplayed(sid, progress, docs)
            return
        part = {t: docs[t] for t in merged}
        comp = session_open.put_in(index, part)
        cursors = {str(t): d["chunks"]["next"] for t, d in part.items()}
        stats = await anyio.to_thread.run_sync(_boards, self.blobs, sid, session_open.RUN, comp, cursors, False)
        result = session_open.merge(sid, index["plan_sha"], [d["record"] for d in part.values()])
        if lost:
            result["lost"] = lost
        p_key = (session_open.PROGRESS, sid)
        keys = [ix_key, p_key] + [session_open.table_key(sid, t) for t in session_open.numbers(progress)]
        moved = _moved(sid, progress, docs)
        now = self.clock()

        def change(got):
            ix = got[ix_key]
            if ix is None or ix.get("result") is not None or ix.get("state") == "failed" or got[p_key] is None:
                return None
            if moved(got):
                return None  # a table moved, or one came up: the next message or sweep closes it
            return {ix_key: {**ix, "stats": stats, "result": result, "state": "done", "updated": now},
                    p_key: {**got[p_key], "closed": now}}

        filed = await self.store.transact(keys, change)
        if filed:
            await session_sweep.drop(self.store, sid)  # first: it never raises, and needs nothing below
            _log_run(sid, filed[ix_key], filed[p_key], docs, now)  # as committed, not as read before
            await self.store.delete(SECRETS, sid)  # nothing more of it is taken

    async def _close_unplayed(self, sid: str, progress: dict, docs: Mapping[int, Mapping[str, Any]]) -> None:
        """An open session that stopped with no table played (its waves
        never came up): failed, with no result, and its owner's price
        given back, in one write; its secret then deleted."""
        ix_key, p_key = (SESSIONS, sid), (session_open.PROGRESS, sid)
        index = await self.store.get(*ix_key)
        if index is None:
            return
        c_key = (credits.KIND, index["owner"])
        t_keys = [session_open.table_key(sid, t) for t in session_open.numbers(progress)]
        moved = _moved(sid, progress, docs)
        now = self.clock()

        def change(got):
            ix = got[ix_key]
            if ix is None or ix.get("result") is not None or ix.get("state") == "failed" or got[p_key] is None:
                return None
            if moved(got):
                return None  # a table came up meanwhile: the next message or sweep closes it
            out = {ix_key: {**ix, "state": "failed", "updated": now}, p_key: {**got[p_key], "closed": now}}
            back = credits.refunded(got[c_key], credits.paid(ix))
            if back is not None:  # else the balance was deleted (the account is going): no refund
                out[ix_key]["refunded"] = credits.paid(ix)
                out[c_key] = back
            return out

        filed = await self.store.transact([ix_key, p_key, c_key] + t_keys, change)
        if filed:
            await session_sweep.drop(self.store, sid)  # first: it never raises, and needs nothing below
            log.warning("session %s stopped with no table played (%s); its price given back", sid, filed[p_key].get("stop"))
            _log_run(sid, filed[ix_key], filed[p_key], docs, now)
            await self.store.delete(SECRETS, sid)

    async def fail(self, sid: str, quiet_since: float | None = None) -> bool | Literal["finished"] | None:
        """The session is given up (the sweep found nothing filed for it):
        an open one as _fail_open says; one published for a job to play (the
        path before waves, none run now) failed, in one write, and if its run
        never began and its index records the price taken for it, that price
        given back, once. True when given up; "finished" if a result is filed
        (nothing was given up); False if there is no such session; None if
        the index moved meanwhile. With quiet_since (the sweep's), only a
        session with nothing filed after it (its queued_at and updated) is
        given up, checked in the same write: one filed into since is None,
        and stays as it is."""
        def quiet(ix: dict) -> bool:
            return quiet_since is None or max(ix.get("queued_at", 0), ix.get("updated", 0)) <= quiet_since

        index = await self.store.get(SESSIONS, sid)
        if index is None:
            return False
        if index.get("result") is not None:
            return "finished"  # a result came after all: nothing given up
        if session_open.is_open(index):
            return await self._fail_open(sid, index)
        key, c_key = (SESSIONS, sid), (credits.KIND, index["owner"])
        outcome = []

        def mark(got):
            outcome.clear()
            ix = got[key]
            if ix is None:
                outcome.append(False)
                return None
            if ix.get("result") is not None:
                outcome.append("finished")
                return None
            if ix.get("state") == "failed":
                outcome.append(True)  # given up already: nothing to file, or give back, again
                return None
            if not quiet(ix):
                return None  # filed into since the sweep looked: not given up
            outcome.append(True)
            out = {key: {**ix, "state": "failed", "updated": self.clock()}}
            if not ix.get("attempt") and not ix.get("refunded") and ix.get("price"):
                # Its run never began: nothing played, so its owner's price is given back, as an
                # open session's that never came up is (_close_unplayed). Only a price the index
                # records was taken: an index with none may be from before sessions were paid for,
                # never charged.
                back = credits.refunded(got[c_key], ix["price"])
                if back is not None:  # else the balance was deleted (the account is going)
                    out[key]["refunded"] = ix["price"]
                    out[c_key] = back
            return out

        await self.store.transact([key, c_key], mark)  # the sweep, its caller, drops it from the open record
        return outcome[0] if outcome else None

    async def _fail_open(self, sid: str, index: dict) -> bool | Literal["finished"] | None:
        """An open session given up (it would not close: session_sweep gives
        it OPEN_GIVE_UP, long past every wave's deadline): failed, with the
        boards of what its tables' chunks hold, marked partial, and no
        result; its secret then deleted. None if a table moved meanwhile."""
        progress = await self.store.get(session_open.PROGRESS, sid)
        docs = await session_open.tables(self.store, sid, progress)
        comp = session_open.put_in(index, docs)
        cursors = {str(t): d["chunks"]["next"] for t, d in docs.items() if d.get("record") is not None}
        stats = await anyio.to_thread.run_sync(_boards, self.blobs, sid, session_open.RUN, comp, cursors, True)
        ix_key, p_key = (SESSIONS, sid), (session_open.PROGRESS, sid)
        keys = [ix_key, p_key] + [session_open.table_key(sid, t) for t in session_open.numbers(progress)]
        moved = _moved(sid, progress, docs)
        now, outcome = self.clock(), []

        def change(got):
            outcome.clear()
            ix = got[ix_key]
            if ix is None:
                outcome.append(False)
                return None
            if ix.get("result") is not None:
                outcome.append("finished")
                return None
            if ix.get("state") == "failed":
                outcome.append(True)  # given up already, by another call: nothing to file or log again
                return None
            if moved(got):
                return None
            outcome.append(True)
            out = {ix_key: {**ix, "state": "failed", "stats": stats, "updated": now}}
            if got[p_key] is not None:
                out[p_key] = {**got[p_key], "closed": now}
            return out

        filed = await self.store.transact(keys, change)
        if outcome == [True]:
            await session_sweep.drop(self.store, sid)  # first: it never raises, and needs nothing below
            if filed.get(p_key) is not None:
                _log_run(sid, filed[ix_key], filed[p_key], docs, now)
            await self.store.delete(SECRETS, sid)
        return outcome[0] if outcome else None



def _boards(blobs: Blobs, sid: str, run: tuple[int, int], index: dict, cursors: dict[str, int], partial: bool) -> dict:
    """The boards of the index's records and the chunks before each
    table's cursor (read one at a time, never joined): a chunk missing
    ends its table's log if partial, else raises."""
    boards = Boards([r for r in index.get("tables", {}).values() if r.get("v") == int(VERSION)])
    for t, n in sorted(cursors.items(), key=lambda kv: int(kv[0])):
        for c in range(n):
            body = blobs.get(chunk_name(sid, run, int(t), c))
            if body is None:
                if partial:
                    break
                raise RuntimeError(f"session {sid}: hand-log chunk {t}/{c} is missing")
            for line in gzip.decompress(body).splitlines():
                boards.add(json.loads(line))
    out = boards.done(STATS_POINTS)
    if partial:
        out["partial"] = True
    return out


def _file(doc: dict, kind: str, table: int, seq: int, item: Any) -> Outcome | None:
    """File one record or hand chunk into a table's {tables, chunks} (in
    place); an Outcome instead when there is nothing to file."""
    if kind == "record":
        have = doc["tables"].get(str(table))
        if have is not None and have["seq"] >= seq:
            if have["seq"] == seq and have != item:
                return Outcome("refused", f"record {seq} of table {table}: filed with another body")
            return Outcome("again", "record")
        doc["tables"][str(table)] = item
        return None
    c = doc["chunks"].setdefault(str(table), {"next": 0, "hands": 0, "got": {}})
    if seq < c["next"] or str(seq) in c["got"]:
        same = seq < c["next"] or c["got"][str(seq)] == item
        return Outcome("again" if same else "refused", f"chunk {seq} of table {table}")
    c["got"][str(seq)] = item
    while not c.get("broken") and str(c["next"]) in c["got"]:
        first, lines = c["got"][str(c["next"])]
        if first != c["hands"] + 1:
            c["broken"] = f"chunk {c['next']} starts at hand {first}, after hand {c['hands']}"
            break
        del c["got"][str(c["next"])]
        c["next"] += 1
        c["hands"] += lines
    return None


def push_message(payload: Any) -> tuple[dict, bytes] | None:
    """A Pub/Sub push request's message: (attributes, data), or None if the
    request is not one."""
    if not isinstance(payload, dict) or not isinstance(payload.get("message"), dict):
        return None
    m = payload["message"]
    attrs = m.get("attributes") or {}
    if not isinstance(attrs, dict):
        return None
    try:
        data = base64.b64decode(m.get("data") or "", validate=True)
    except (binascii.Error, ValueError, TypeError):
        return None
    return attrs, data


def create_app(validator: Validator, sweep: Any = None):
    """The worker's web app: POST /validate takes the validating
    subscription's pushes, POST /dead the plans' dead-letter subscription's
    (taken and logged only: see dead), and POST /sweep (if `sweep`, a session_sweep.Sweep) a call to sweep
    the sessions left with nothing filed. It is reached only through Cloud Run's own
    check (a private service: the push subscription's account alone may
    invoke it, with an OIDC token Cloud Run verifies), and what it files
    is checked by each message's hmac, not by who delivered it."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, Response
    from starlette.routing import Route

    async def dead(request: Request) -> Response:
        """The plans' dead-letter subscription, kept until it is deleted: a
        plan of the path before waves, which no job plays any more. Its
        delivery is taken (204) and logged, and nothing is done with it: a
        session of that path still open is the sweep's to give up."""
        try:
            got = push_message(await request.json())
        except ValueError:
            got = None
        sid = got[0].get("session") if got else None
        log.warning("session worker: a dead-lettered plan (session %r) taken and not acted on: plans are no longer "
                    "published, and the sweep gives up any session of them left open", sid)
        return Response(status_code=204)

    async def validate(request: Request) -> Response:
        try:
            got = push_message(await request.json())
        except ValueError:
            got = None
        if got is None:
            log.warning("session worker: not a Pub/Sub push")
            return Response(status_code=400)
        outcome = await validator.handle(*got)
        return Response(status_code=204)

    async def swept(request: Request) -> Response:
        """One sweep (session_sweep.py); the body, if any, is not read. Its
        counts are the answer; a sweep that raises answers 500 (sessions
        it handled before the failure stay handled), and the next call
        sweeps the current state. With ?dry_run=1 it does nothing and
        answers what it would do: {"dry_run": true, "sessions": [...]}
        (Sweep.look)."""
        dry = request.query_params.get("dry_run")
        if dry not in (None, "1"):
            return JSONResponse({"error": "dry_run is 1, or not given"}, status_code=400)
        if dry:
            return JSONResponse({"dry_run": True, "sessions": await sweep.look()})
        counts = await sweep.run()
        if any(counts.values()):
            log.info("session sweep: %s", counts)
        return JSONResponse(counts)

    routes = [Route("/validate", validate, methods=["POST"]), Route("/dead", dead, methods=["POST"])]
    if sweep is not None:
        routes.append(Route("/sweep", swept, methods=["POST"]))
    return Starlette(routes=routes)


def sweep_from_env(env: Mapping[str, str], validator: Validator) -> Any:
    """The sweep (session_sweep.py) for POST /sweep: it steps the open
    sessions (Validator.tick) and gives up the ones that never close
    (Validator.fail). It needs sessions run in waves; without them, only
    a local run with the memory store has no sweep. OBGL_SESSION_JOB (the
    job sessions were once published for) is refused."""
    if env.get("OBGL_SESSION_JOB"):
        raise SystemExit("session worker: OBGL_SESSION_JOB is set, but no session job is started any more: "
                         "sessions run in waves (OBGL_SESSION_RUN_BUCKET, OBGL_SESSION_WAVES)")
    if validator.runner is not None:
        from session_sweep import Sweep

        return Sweep(validator.store, validator.fail, validator.tick)
    if env.get("OBGL_AUTH_STORE", "memory") == "memory" and not env.get("OBGL_PUBLIC_URL"):
        return None
    raise SystemExit("session worker: a durable store needs sessions run in waves (OBGL_SESSION_RUN_BUCKET and "
                     "OBGL_SESSION_WAVES): the sweep steps them")


def from_env(env: Mapping[str, str]) -> Validator:
    """OBGL_AUTH_STORE as the web server's (oauth/store.py), and
    OBGL_SESSION_HANDS_BUCKET, the hand-log bucket; OBGL_SESSION_RUN_BUCKET
    and OBGL_SESSION_WAVES for open sessions' steps (session_run.py); with the memory store
    the hand logs may be kept in memory too (OBGL_SESSION_HANDS_BUCKET
    unset), for a local run. Any other half-set configuration refuses to
    start."""
    from oauth.store import store_from_env
    from session_blobs import GcsBlobs, MemoryBlobs

    store = store_from_env(env)
    runner = session_run.runner_from_env(env, store)
    bucket = env.get("OBGL_SESSION_HANDS_BUCKET", "")
    if bucket:
        return Validator(store, GcsBlobs(bucket), runner=runner)
    if runner is not None:
        raise SystemExit("session worker: open sessions (OBGL_SESSION_RUN_BUCKET) need OBGL_SESSION_HANDS_BUCKET")
    if env.get("OBGL_AUTH_STORE", "memory") == "memory" and not env.get("OBGL_PUBLIC_URL"):
        return Validator(store, MemoryBlobs())
    raise SystemExit("session worker: OBGL_SESSION_HANDS_BUCKET is required with a durable store")


if __name__ == "__main__":
    import os

    import uvicorn

    logging.basicConfig(level=logging.INFO)
    validator = from_env(os.environ)
    uvicorn.run(create_app(validator, sweep_from_env(os.environ, validator)), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
