"""The session worker: a private service of its own (not the web server),
fed by Pub/Sub push subscriptions on the session-records topic. Its first
job is the validating subscriber: every message a session runner
publishes is checked here before anything of it is filed.

What it checks, in order (session_wire.py has the message):
  - the message's version and kind, and that the session is one we queued
    (its secret is in the store: session-secrets, written by SessionQueue);
  - the hmac, with that session's secret, and the plan_sha against the one
    stored with the secret;
  - the body against its attributes: a record names the same session,
    table and seq; a hands chunk unzips to exactly `lines` hand lines,
    numbered from `first`, of this session and table; a plan echo hashes to
    plan_sha;
  - against what is filed: the table is one of the plan's; a record older
    than the table's latest, or a chunk already filed, is a redelivery
    (taken, changes nothing), and the same seq or chunk with other bytes is
    refused; a message of an earlier attempt than the latest is dropped, and
    a later attempt starts the session's tables over (a run that died is
    played again from its start).

What it files: hand chunks as objects (session_blobs.py), and in the store
the session's index (kind "sessions", one record a session, made queued by
SessionQueue): its latest record per table, each table's chunk cursor (the
chunks filed and how many hands they hold without a gap), the plan echo,
the result and the job record. A result is taken only after the plan echo
and once every table's log is complete (its last record says done or failed,
and the chunks without a gap hold as many hands as that record counts);
before that it is left for Pub/Sub to deliver again.

An answer to Pub/Sub: 204 takes the message, refused ones included (they
are logged; delivering them again would not change them); 503 leaves it to
be delivered again later; anything that fails (the store, the bucket) is a
500 and the same.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import zlib
from collections.abc import Mapping
from typing import Any, NamedTuple

import anyio.to_thread

from oauth.store import AuthStore
from session_blobs import Blobs, Differs, chunk_name
from session_wire import KINDS, VERSION, verify

log = logging.getLogger("obgl.session_worker")

SESSIONS = "sessions"
SECRETS = "session-secrets"
MAX_CHUNK_BYTES = 8 << 20  # a hands chunk, unzipped: the runner splits at 8 MiB of lines before gzip (MaxChunk)
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")  # session_dir's


class Outcome(NamedTuple):
    status: str  # "filed" | "again" (a redelivery: nothing to do) | "refused" | "later"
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


class Validator:
    def __init__(self, store: AuthStore, blobs: Blobs) -> None:
        self.store = store
        self.blobs = blobs

    async def handle(self, attrs: Mapping[str, Any], body: bytes) -> Outcome:
        try:
            outcome = await self._handle({str(k): str(v) for k, v in attrs.items()}, body)
        except _Stop as stop:
            outcome = stop.outcome
            if outcome.status == "refused":
                log.warning("session message refused: %s (session %r, kind %r)", outcome.note,
                            attrs.get("session"), attrs.get("kind"))
        if outcome.note == AFTER_RESULT and attrs.get("kind") == "plan":
            # Once a run (its plan echo): a whole session played again after
            # its result, from a lost ack or two executions of one plan.
            log.info("session played again after its result: session %r, attempt %s, started %s",
                     attrs.get("session"), attrs.get("attempt"), attrs.get("started"))
        return outcome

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
        run = (_int(a, "attempt", 1), _int(a, "started", 0, digits=20))
        seq = _int(a, "seq", 0)
        table = _int(a, "table", 0) if kind in ("record", "hands") else None
        if kind in ("plan", "result", "job") and seq != 0:
            raise _refuse(f"{kind} with seq {seq}")

        if kind == "plan":
            if hashlib.sha256(body).hexdigest() != secret["plan_sha"]:
                raise _refuse("plan echo: not the plan")
            item: Any = True
        elif kind == "record":
            item = _json(body, "record")
            if (item.get("v") != int(VERSION) or item.get("session") != sid or item.get("table") != table
                    or item.get("seq") != seq or item.get("plan_sha") != secret["plan_sha"]):
                raise _refuse("record: its body and attributes disagree")
        elif kind == "hands":
            first, lines = _int(a, "first", 1), _int(a, "lines", 1)
            _hand_lines(body, sid, table, first, lines)
            item = [first, lines]
        elif kind == "result":
            item = _json(body, "result")
            if item.get("v") != int(VERSION) or item.get("session") != sid or item.get("plan_sha") != secret["plan_sha"]:
                raise _refuse("result: its body and attributes disagree")
        else:
            item = _json(body, "job")

        key = (SESSIONS, sid)
        if kind == "hands":
            # Only for a table and attempt the index would take; then the
            # object first: a crash between the two leaves an object the
            # redelivery finds already there (same bytes), and files the index.
            index = await self.store.get(*key)
            _check_table(index, table)
            passed = _superseded(index, run)
            if passed:
                return Outcome("again", passed)
            try:
                await anyio.to_thread.run_sync(self.blobs.put_once, chunk_name(sid, run, table, seq), body)
            except Differs:
                raise _refuse(f"hands: chunk {seq} of table {table} is already filed with other bytes") from None

        def change(got):
            index = got[key]
            _check_table(index, table)
            passed = _superseded(index, run)
            if passed:
                raise _Stop(Outcome("again", passed))
            index = _attempt(index, run)
            note = _file(index, kind, table, seq, item)
            if note:
                raise _Stop(note)
            return {key: index}

        await self.store.transact([key], change)
        return Outcome("filed")


def _check_table(index: dict | None, table: int | None) -> None:
    if index is None:
        raise _refuse("the session has no index")
    if table is not None and not 0 <= table < int(index["plan"]["tables"]):
        raise _refuse(f"table {table}: not one of the plan's")


def _run(index: dict) -> tuple[int, int]:
    """The run the index holds: (attempt, started); (0, 0) before any."""
    return index.get("attempt", 0), index.get("started", 0)


AFTER_RESULT = "a run after the session's result"


def _superseded(index: dict, run: tuple[int, int]) -> str | None:
    """Why a message of this run is not filed, or None if it may be: an
    earlier run than the index holds, or a later one once the session has
    its result (a done session stays done: its plan's redelivery, before
    the runner's ack, runs it again, and that run is passed over)."""
    have = _run(index)
    if run < have:
        return "an earlier attempt"
    if run > have and index.get("result") is not None:
        return AFTER_RESULT
    return None


def _attempt(index: dict, run: tuple[int, int]) -> dict:
    """The index as this run sees it (not _superseded): for a later run,
    its tables, chunks, echo and job started over, and the session playing.
    Runs are ordered by (attempt, started): the attempt counts redeliveries,
    and the start time breaks a tie if two executions were handed one count."""
    if run > _run(index):
        index.update(attempt=run[0], started=run[1], echo=False, tables={}, chunks={}, result=None, job=None,
                     state="playing")
    if index.get("state") == "queued":
        index["state"] = "playing"
    return index


def _disagrees(index: dict, result: dict) -> str | None:
    """Where a result disagrees with the tables' last records it merges
    (as the runner's Merge sums them), or None: a signed result is the
    runner's word, and its numbers must still be the records'."""
    tables = int(index["plan"]["tables"])
    recs = [index["tables"][str(t)] for t in range(tables)]
    chal = [r.get("chal") or {} for r in recs]
    stops: dict[str, int] = {}
    for r in recs:
        stops[r.get("stop_reason", "")] = stops.get(r.get("stop_reason", ""), 0) + 1
    want = {"tables": tables, "hands": sum(c.get("hands", 0) for c in chal), "net": sum(c.get("net", 0) for c in chal),
            "bought": sum(c.get("bought", 0) for c in chal), "rebuys": sum(c.get("rebuys", 0) for c in chal),
            "sumsq": str(sum(int(c.get("sumsq") or 0) for c in chal)), "stops": stops,
            "table": [(t, c.get("hands", 0), c.get("net", 0), r.get("stop_reason", "")) for t, (r, c) in enumerate(zip(recs, chal))]}
    got = {k: result.get(k) for k in want}
    got["table"] = [(e.get("table"), e.get("hands"), e.get("net"), e.get("stop_reason")) for e in result.get("table") or []]
    bad = [k for k in want if got[k] != want[k]]
    return f"result: its {', '.join(bad)} disagree with the tables' records" if bad else None


def _complete(index: dict, t: int) -> bool:
    rec = index["tables"].get(str(t))
    return (rec is not None and rec.get("state") in ("done", "failed")
            and index["chunks"].get(str(t), {}).get("hands", 0) == rec.get("hands"))


def _file(index: dict, kind: str, table: int | None, seq: int, item: Any) -> Outcome | None:
    """File one message into the index (in place); an Outcome instead when
    there is nothing to file."""
    if kind == "plan":
        if index["echo"]:
            return Outcome("again", "plan echo")
        index["echo"] = True
    elif kind == "record":
        have = index["tables"].get(str(table))
        if have is not None and have["seq"] >= seq:
            if have["seq"] == seq and have != item:
                return Outcome("refused", f"record {seq} of table {table}: filed with another body")
            return Outcome("again", "record")
        index["tables"][str(table)] = item
    elif kind == "hands":
        c = index["chunks"].setdefault(str(table), {"next": 0, "hands": 0, "got": {}})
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
    elif kind == "result":
        if index.get("result") is not None:
            return Outcome("again" if index["result"] == item else "refused", "result")
        if not index["echo"]:
            return Outcome("later", "result before the plan echo")
        waiting = [t for t in range(int(index["plan"]["tables"])) if not _complete(index, t)]
        if waiting:
            return Outcome("later", f"result before tables {waiting} are complete")
        bad = _disagrees(index, item)
        if bad:
            return Outcome("refused", bad)
        index["result"] = item
        index["state"] = "done"
    else:
        if index.get("job") == item:
            return Outcome("again", "job")
        index["job"] = item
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


def create_app(validator: Validator):
    """The worker's web app: POST /validate takes the validating
    subscription's pushes. It is reached only through Cloud Run's own
    check (a private service: the push subscription's account alone may
    invoke it, with an OIDC token Cloud Run verifies), and what it files
    is checked by each message's hmac, not by who delivered it."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import Response
    from starlette.routing import Route

    async def validate(request: Request) -> Response:
        try:
            got = push_message(await request.json())
        except ValueError:
            got = None
        if got is None:
            log.warning("session worker: not a Pub/Sub push")
            return Response(status_code=400)
        outcome = await validator.handle(*got)
        return Response(status_code=503 if outcome.status == "later" else 204)

    return Starlette(routes=[Route("/validate", validate, methods=["POST"])])


def from_env(env: Mapping[str, str]) -> Validator:
    """OBGL_AUTH_STORE as the web server's (oauth/store.py), and
    OBGL_SESSION_HANDS_BUCKET, the hand-log bucket; with the memory store
    the hand logs may be kept in memory too (OBGL_SESSION_HANDS_BUCKET
    unset), for a local run. Any other half-set configuration refuses to
    start."""
    from oauth.store import store_from_env
    from session_blobs import GcsBlobs, MemoryBlobs

    store = store_from_env(env)
    bucket = env.get("OBGL_SESSION_HANDS_BUCKET", "")
    if bucket:
        return Validator(store, GcsBlobs(bucket))
    if env.get("OBGL_AUTH_STORE", "memory") == "memory" and not env.get("OBGL_PUBLIC_URL"):
        return Validator(store, MemoryBlobs())
    raise SystemExit("session worker: OBGL_SESSION_HANDS_BUCKET is required with a durable store")


if __name__ == "__main__":
    import os

    import uvicorn

    logging.basicConfig(level=logging.INFO)
    uvicorn.run(create_app(from_env(os.environ)), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
