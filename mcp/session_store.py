"""The session pages' store in the cloud: the session worker's filings
(session_worker.py) read back for session_web.py, as SessionDir reads a
session directory. Both give the pages the same rows, sessions and boards
(SessionStore, below).

    store "account-sessions"  an account's session ids, newest first, and
                              each one's queued_at (queued: by id)
    store "sessions"          a session's index: plan, its tables' latest
                              records, chunk cursors, result, and once done
                              its boards ("stats")
    hand-log bucket           the run's chunks (session_blobs.chunk_name),
                              kept 14 days

A done session's boards were filed with its result, so its report outlives
its hand logs. A session still playing has its boards built here, on the
web server, from its chunks: only on its owner's live view (the pages poll
about once a second), incrementally (a session's boards are kept, and a
read adds only the chunks filed since; a read with no new chunks does no
work), for a few sessions at once (the least recently read are let go),
and up to LIVE_MAX_BYTES of chunks a session: past that the live boards
stay as of the last chunk under it, marked "partial", until the result
brings the whole boards.

The store is async and the pages' handlers run in worker threads, so the
store is called through `call` (anyio.from_thread.run by default).
"""

from __future__ import annotations

import collections
import gzip
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Protocol

import anyio.from_thread

from oauth.store import AuthStore
import session_open
from session_blobs import Blobs, chunk_name
from session_dir import _ID, VERSION, Boards, _state, progress, started_iso, summary_row, table_progress

ACCOUNTS = "account-sessions"
SESSIONS = "sessions"
LIVE_MAX_BYTES = 32 << 20  # a live session's chunks read, gzipped (a whole 100,000-hand session is ~9 MiB)
LIVE_KEPT = 16  # sessions whose live boards are kept between reads


class SessionStore(Protocol):
    def owned(self, account: str) -> tuple[list[str], dict[str, float]]: ...
    def session(self, session_id: str) -> dict | None: ...
    def summary(self, session_id: str) -> dict | None: ...
    def read(self, session_id: str) -> tuple[dict, dict] | None: ...
    def stats(self, session_id: str, points: int = 120, focus: str | None = None) -> dict | None: ...
    def download(self, session_id: str) -> Iterator[bytes] | None: ...


class Expired(Exception):
    """The session's hand logs are gone (the bucket keeps them 14 days)."""


class CloudSessions:
    def __init__(self, store: AuthStore, blobs: Blobs, call: Callable[..., Any] = anyio.from_thread.run,
                 clock: Callable[[], float] = time.time) -> None:
        self.store, self.blobs, self.call, self.clock = store, blobs, call, clock
        self._lock = threading.Lock()  # the cache's dicts only; never held while chunks are read
        self._live: collections.OrderedDict[tuple[str, str | None], _Live] = collections.OrderedDict()  # by (session, focus)
        self._reading: dict[tuple[str, str | None], list] = {}  # (session, focus) -> [lock, readers holding or waiting]; gone at 0

    def _index(self, session_id: str) -> dict | None:
        if not _ID.match(session_id):
            return None
        ix = self.call(self.store.get, SESSIONS, session_id)
        if session_open.is_open(ix):  # its tables' records and chunks are in their own documents
            ix = self.call(session_open.composite, self.store, session_id, ix)
        return ix

    def owned(self, account: str) -> tuple[list[str], dict[str, float]]:
        """The account's session ids (its own, and those its versions
        defend in), the newest first, and when each was queued; a session
        filed before its list kept the time has none."""
        rec = self.call(self.store.get, ACCOUNTS, account) or {}
        return list(rec.get("ids", [])), dict(rec.get("queued", {}))

    def session(self, session_id: str) -> dict | None:
        ix = self._index(session_id)
        return None if ix is None else _view(session_id, ix, self.clock())

    def summary(self, session_id: str) -> dict | None:
        got = self.read(session_id)
        return None if got is None else got[1]

    def read(self, session_id: str) -> tuple[dict, dict] | None:
        """The session and its row in the list, from one read of its index."""
        ix = self._index(session_id)
        if ix is None:
            return None
        if ix.get("stats") is not None:
            boards = ix["stats"]
        else:  # the list builds no boards: a live session's are what its view last built
            with self._lock:
                kept = self._live.get((session_id, None))
                boards = kept.out[1] if kept is not None and kept.out is not None and kept.run == _run(ix) else None  # not a past attempt's
        s = _view(session_id, ix, self.clock())
        return s, summary_row(s, boards)

    def stats(self, session_id: str, points: int = 120, focus: str | None = None) -> dict | None:
        """The session's boards from the challenger's seat (the index keeps
        them once done), or from focus's (a defender's name in the plan):
        those are read from the hand logs, kept as a live session's are."""
        ix = self._index(session_id)
        if ix is None:
            return None
        key = (session_id, focus)
        if ix.get("stats") is not None and focus is None:
            with self._lock:
                self._live.pop(key, None)
            return ix["stats"]
        with self._lock:
            entry = self._reading.setdefault(key, [threading.Lock(), 0])
            entry[1] += 1
        try:
            with entry[0]:  # one read of a session's chunks at a time; other sessions' views go on meanwhile
                with self._lock:
                    kept = self._live.pop(key, None)
                if kept is None or kept.run != _run(ix):
                    kept = _Live(_run(ix), focus)
                out = kept.read(session_id, ix, self.blobs, points)  # if it raises, kept is let go: it may hold part of a read
                with self._lock:
                    self._live[key] = kept
                    while len(self._live) > LIVE_KEPT:
                        self._live.popitem(last=False)
                return out
        finally:  # the lock lives while anyone holds or waits for it, whatever the cache evicts
            with self._lock:
                entry[1] -= 1
                if entry[1] == 0:
                    del self._reading[key]

    def download(self, session_id: str) -> Iterator[bytes] | None:
        """The run's hand logs as one .jsonl.gz: its chunks (each a gzip
        stream; joined, one gzip file), a table after another. None if
        there is no such session; raises Expired if they are gone (its first
        or last chunk: they expire together, by age). A chunk that goes
        missing while the file streams raises, which cuts the response off
        short of its end rather than ending a shorter valid file."""
        ix = self._index(session_id)
        if ix is None:
            return None
        run = _run(ix)
        names = [chunk_name(session_id, run, int(t), c)
                 for t in sorted(ix.get("chunks", {}), key=int) for c in range(ix["chunks"][t]["next"])]
        if names and (self.blobs.get(names[0]) is None or self.blobs.get(names[-1]) is None):
            raise Expired(session_id)

        def chunks() -> Iterator[bytes]:
            for name in names:
                body = self.blobs.get(name)
                if body is None:
                    raise Expired(f"{session_id}: {name} went missing while the hand logs were read")
                yield body

        return chunks()


def _run(ix: Mapping[str, Any]) -> tuple[int, int]:
    return ix.get("attempt", 0), ix.get("started", 0)


def _view(session_id: str, ix: dict, now: float) -> dict:
    """The index as SessionDir.session() gives a session."""
    plan = ix["plan"]
    tables = [r for _, r in sorted(ix.get("tables", {}).items(), key=lambda kv: int(kv[0])) if r.get("v") == VERSION]
    result = ix.get("result")
    state = "failed" if ix.get("state") == "failed" and result is None else \
        _state(plan, tables, result, ix.get("updated", 0.0), now)  # failed: given up, no result will come
    started = started_iso(ix.get("queued_at", 0))
    return {"id": session_id, "plan": plan, "tables": tables, "result": result,
            "state": state, "started": started,
            "progress": progress(plan, tables), "table_progress": [table_progress(plan, r) for r in tables],
            "compute": session_open.compute(ix.get("schedule"), tables, ix.get("queued_at"), state == "done",
                                            int(plan.get("tables", 0)))}


class _Live:
    """One playing session's boards, and how many of each table's chunks
    they have read."""

    def __init__(self, run: tuple[int, int], focus: str | None = None) -> None:
        self.run = run
        self.boards = Boards([], focus)
        self.at: dict[int, int] = {}
        self.bytes = 0
        self.partial = False
        self.expired = False
        self.out: tuple[tuple, dict] | None = None

    def read(self, session_id: str, ix: dict, blobs: Blobs, points: int) -> dict:
        self.boards.records(list(ix.get("tables", {}).values()))
        for t, c in sorted(ix.get("chunks", {}).items(), key=lambda kv: int(kv[0])):
            t = int(t)
            if not self.boards.knows(t):
                continue  # no record yet says who the challenger is there
            at = self.at.get(t, 0)
            while at < c["next"] and not self.partial:
                body = blobs.get(chunk_name(session_id, self.run, t, at))
                if body is None or self.bytes + len(body) > LIVE_MAX_BYTES:
                    self.partial = True
                    self.expired = self.expired or body is None  # a chunk the index lists, gone: the logs' 14 days are up
                    break
                self.bytes += len(body)
                for line in gzip.decompress(body).splitlines():
                    self.boards.add(json.loads(line))
                at += 1
            self.at[t] = at
        key = (tuple(sorted(self.at.items())), points, self.partial)
        if self.out is None or self.out[0] != key:
            out = self.boards.done(points)
            if self.partial:
                out["partial"] = True
            if self.expired:
                out["expired"] = True
            self.out = (key, out)
        return self.out[1]


def from_env(env: Mapping[str, str], store: AuthStore) -> CloudSessions | None:
    """The cloud session pages when OBGL_SESSION_HANDS_BUCKET names the
    hand-log bucket (read with the server's own credentials); None if unset."""
    bucket = env.get("OBGL_SESSION_HANDS_BUCKET", "")
    if not bucket:
        return None
    from session_blobs import GcsBlobs

    return CloudSessions(store, GcsBlobs(bucket))
