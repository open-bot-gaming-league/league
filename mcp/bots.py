"""Submitted bots: a coach's program uploads a wasm module and, optionally,
a directory of data files; the server checks them and keeps them as a
numbered version of a named bot of the account's. Auth is the account's
program token (programs.py), on the table's API (bot_web.py has the routes).

    bot-submissions  submission id -> {account, name, semver, wasm: {size, sha256},
                     data: [{path, size, sha256}], division, size, state, created_at,
                     sessions: {sha256: upload session} while open,
                     lease_until, attempts while a runner checks it,
                     version, bot, session_id once finalized, key (a submit
                     key's sha256, when one started it), ...}
                     state: open (uploading) -> checking (queued to be checked)
                            -> finalized (a version) | rejected (problems)
                            | superseded (the account started another)
    account-bots     account id -> {versions: [{name, version, semver, content_sha256,
                     submission, created_at, wasm, data_files, data_bytes, division}],
                     open: submission id | None,
                     checking: submission id | None}
    finalize-queue   "queue" -> {submissions: [id, ...], started_at}: the
                     submissions waiting to be checked, in order

A submission declares every file's size and sha256 up front, so the caps
are checked before a byte is uploaded. Then the client
uploads each distinct file the account does not already have (bot_files.py:
files are kept by sha256, per account, so a new version with the same data
uploads only its wasm) to the upload session the server started for it,
and asks to finalize. A session is kept with the submission, so a client
run again resumes a file where the last run stopped. Finalize queues the
submission to be checked, and the client asks after it until it has an
answer: the check (Bots.check, run by finalize.py's runner apart from the
request) reads every new file back, rejects the submission if any size or
sha256 differs from what was declared or the module does not pass the wasm
check, and otherwise files the version. An account has one submission
being checked at a time. An account has at most one open submission: starting another
drops the first and its uploads, unless it declares the same files under
the same name, which picks the first up where it left off.

A submission names its division (division_pool.OPEN: Practice is not open;
League if it names none), and its version keeps it: a division is never
changed after.

A submission gives its version's number, a semver (MAJOR.MINOR.PATCH),
which the version is shown by; "version" stays the league's own count of
the name's versions. A name's semver names one set of files
(content_sha256): a submission giving a semver the name already has with
other files is refused (409), and so is its filing if one was filed while
it was checked. The same files submitted again under the name keep the
semver they were first filed with. A version filed before semvers has
none (shown unlabelled; none is guessed for it).

Every six-seat version plays a session, and is paid for as one: a
submission names its session's size (credits.SIZES; the default if it
names none), and the transaction that files the version also files its
session (session_queue: drawn by sessions, session_start.SessionStarter)
and takes its price from the account's balance; a balance short of it
files neither, and the submission is rejected, with why. Asking to
finalize is refused (402) while the balance is short of the price, so
the coach hears it before the check, and the submission stays open. A
session that does not start once filed is marked failed and its price
given back (session_queue); the version stays. A module that is not a
six-seat bot (a heads-up one, or one the check does not say) is
rejected: nothing in the league could seat it. Versions filed before
stay listed. Without sessions (none set up here: the local stack,
tests), versions are filed with no session and no charge.

How often an account submits is not limited: each version a check
files takes its session's price with it (above), so credits bound it.

A submit key (submit_keys.py: a coach's agent's, minted in the New Bot
Version dialog) submits as its account, but reads and finalizes only the
submissions it started, and only while it may submit (its hour, and no
version of its filed yet). Filing a version it submitted spends it, in
the transaction that files the version; a rejected one does not. Its
record is read in that transaction, so of two of its submissions at
most one is ever filed (the account checks one at a time besides).

Records that change together are written in one transaction
(AuthStore.transact), so none is ever seen half done: asking to finalize
(the account's record, the submission, the finalize queue), filing a
checked version (the account's versions, the submission finalized, off
the finalize queue, its session and the charge for it: session_queue.py's
part through `sessions`; and, for a League version, the Lightweight pool:
division_pool.py), and rejecting one (the
submission, the account's record, off the queue). Only the bucket's files
(bot_files.py) are outside it: they are read, promoted and removed before
the transaction, by steps that may be done again.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

import anyio
import anyio.to_thread

import credits
import division_pool
import submit_keys
from bot_check import HEADS_UP, RING, Checker, CheckFile, CheckRequest
from bot_files import BotFiles, Changed, bot_key, native_key, upload_key
from jobs import JobStarter, kick, taken
from oauth.store import AuthStore
from session_queue import Filing, NotEnoughCredits, QueueError

log = logging.getLogger("obgl.bots")

DAY = 24 * 60 * 60
FINALIZE_QUEUE = ("finalize-queue", "queue")
OPEN_FOR = 7 * DAY  # an open submission lasts as long as a Cloud Storage upload session
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
SEMVER = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
SHA256 = re.compile(r"[0-9a-f]{64}")
WASM_MAGIC = b"\0asm"
NOT_SIX_SEAT = ("the league takes six-seat bots only: build it with -tags obgl_ring (a heads-up bot, or one whose "
                "module does not say, plays nowhere in the league)")
SEMVER_HELP = "semver: the version's number, MAJOR.MINOR.PATCH (each 0-999999, no leading zeros), e.g. 1.0.3"
CHANGED = "a file was uploaded again while the league checked it: submit the bot again"
BUSY_CHECKING = "your last submission is still being checked: wait for its answer, then submit again"


# A seat holds a bot's wasm memory and its data together, this much in all
# (session.SeatMemory): on Cloud Run its data is on a disk that is memory.
SEAT_BYTES = 1 << 30


@dataclass(frozen=True)
class Limits:
    wasm_bytes: int = 64 << 20
    seat_bytes: int = SEAT_BYTES  # its data must leave it memory: less than this in all
    data_files: int = 1000
    path_bytes: int = 200


class Refused(Exception):
    """A request the rules turn down: `status` for the HTTP answer, and the
    problems, each one sentence a coach (or their agent) can act on."""

    def __init__(self, status: int, problems: list[str]):
        super().__init__("; ".join(problems))
        self.status = status
        self.problems = problems


HEADS_UP_NOTE = ("a heads-up bot: the league no longer plays heads-up tables, and sessions and the Live Table "
                  "need a bot built for six seats (a Go bot: build it with -tags obgl_ring)")


class CheckUnfinished(Exception):
    """The check could not finish for a reason of the league's (its checker
    failed or timed out), not the submission's, and nothing may be filed
    without it. The runner counts the start (finalize.py), so the check is
    tried again, and after MAX_STARTS starts the submission is rejected
    with args[0]: no version, no charge."""


def _native_key_lines(artifact: bytes) -> list[bytes]:
    """What a native artifact is for (poker/arena/native.go's header, but
    its machine code's sha256): its format, module, wasmtime and target."""
    head = artifact[:1024].split(b"\n\n", 1)[0].split(b"\n")
    return [line for line in head if not line.startswith(b"sha256 ")]


def _settled(sub: dict) -> dict:
    """A submission's record without what only an open or queued one has."""
    return {k: v for k, v in sub.items() if k not in ("expires_at", "sessions", "lease_until", "attempts")}


def _closed(index: dict | None, sid: str) -> dict:
    """The account's record with submission sid no longer its open one."""
    index = index or {"versions": [], "open": None}
    return {**index, "open": None if index.get("open") == sid else index.get("open")}


def _without(queue: dict | None, sid: str) -> dict | None:
    """The finalize queue without sid (None: it is not on it)."""
    if queue is None or sid not in queue["submissions"]:
        return None
    return {**queue, "submissions": [s for s in queue["submissions"] if s != sid]}


class Sessions(Protocol):
    """What a version's session needs of the transaction that files the
    version (session_start.SessionStarter)."""

    def submitted(self, account: str, submission: str) -> str:
        """The id of the session a submission's version plays."""
        ...

    async def prepare(self, account: str, entry: Mapping, size: int, sid: str | None = None,
                      repeat: bool = False) -> Filing:
        """The version's session, drawn and ready to file; QueueError if it is refused."""
        ...


class FinalizeQueue:
    """The submissions waiting to be checked, in the order asked
    (finalize-queue "queue": {submissions: [id, ...], started_at}), and
    the start of their runner: the finalize job (starter: jobs.py), when
    one is added or a coach asks after one (jobs.kick). No starter: a
    runner in this process (finalize.py's Finalizer.serve) is woken
    instead."""

    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time,
                 starter: JobStarter | None = None) -> None:
        self.store, self.clock, self.starter = store, clock, starter
        self._woken: list[anyio.Event] = []

    async def submissions(self) -> list[str]:
        return (await self.store.get(*FINALIZE_QUEUE) or {"submissions": []})["submissions"]

    async def remove(self, sid: str) -> None:
        await self.store.update(*FINALIZE_QUEUE, lambda q: _without(q, sid))

    async def added(self) -> None:
        """After a transaction that added one: wake this process's runner, or start the job."""
        for event in self._woken:
            event.set()
        await self.kick()

    async def taken(self) -> None:
        await taken(self.store, FINALIZE_QUEUE)

    async def kick(self) -> None:
        """Start the runner if the queue needs one (jobs.kick)."""
        if self.starter is not None:
            await kick(self.store, FINALIZE_QUEUE, "submissions", "bot-submissions", self.starter, self.clock, log,
                       "bots: a submission is to be checked")

    def wake_event(self) -> anyio.Event:
        """An event set when a submission is added (in this process)."""
        event = anyio.Event()
        self._woken.append(event)
        return event

    def forget_event(self, event: anyio.Event) -> None:
        self._woken.remove(event)


class Bots:
    def __init__(self, store: AuthStore, files: BotFiles, checker: Checker | None,
                 limits: Limits = Limits(), clock: Callable[[], float] = time.time,
                 queue: FinalizeQueue | None = None) -> None:
        """checker: what checks a submission's module (bot_check.py: in this
        process, or in the check job); None: this process checks none (a
        server whose finalize job does: it runs no coach's module).
        queue: where submissions wait to be checked (default: one in the
        store that starts no job: a runner in this process checks them)."""
        self.store, self.files, self.checker, self.limits, self.clock = store, files, checker, limits, clock
        self.queue = queue if queue is not None else FinalizeQueue(store, clock)
        # Where each six-seat version's session is drawn (session_start.SessionStarter, which reads
        # versions here, so it is set after both are made); None: versions file with no session and
        # no charge (a server with sessions off: the local stack, tests).
        self.sessions: Sessions | None = None
        self._locks: dict[str, anyio.Lock] = {}

    def _lock(self, account: str) -> anyio.Lock:
        lock = self._locks.get(account)
        if lock is None:
            lock = self._locks[account] = anyio.Lock()
        return lock

    async def _index(self, account: str) -> dict:
        return await self.store.get("account-bots", account) or {"versions": [], "open": None}

    def _manifest(self, body: Mapping) -> tuple[str, dict, list[dict]]:
        """(name, wasm, data) from a submission's JSON, or Refused with every problem in it."""
        lim, problems = self.limits, []

        def entry(e, what: str) -> dict | None:
            if not isinstance(e, Mapping) or not isinstance(e.get("size"), int) or isinstance(e.get("size"), bool) \
                    or e["size"] < 0 or not isinstance(e.get("sha256"), str) or not SHA256.fullmatch(e["sha256"]):
                problems.append(f"{what}: give its size (bytes) and sha256 (64 lowercase hex digits)")
                return None
            return {"size": e["size"], "sha256": e["sha256"]}

        name = body.get("name")
        if not isinstance(name, str) or not NAME.fullmatch(name):
            problems.append("name: 1-32 characters, lowercase letters, digits and '-', starting with a letter or digit")
        wasm = entry(body.get("wasm"), "wasm")
        if wasm is not None and wasm["size"] > lim.wasm_bytes:
            problems.append(f"wasm: {wasm['size']:,} bytes is over the {lim.wasm_bytes:,}-byte cap")
        if wasm is not None and wasm["size"] == 0:
            problems.append("wasm: the file is empty")
        raw = body.get("data", [])
        if not isinstance(raw, list):
            problems.append("data: a list of files")
            raw = []
        if len(raw) > lim.data_files:
            problems.append(f"data: {len(raw):,} files is over the {lim.data_files:,}-file cap")
        data, seen = [], set()
        for i, e in enumerate(raw[: lim.data_files]):
            path = e.get("path") if isinstance(e, Mapping) else None
            label = f"data file {path!r}" if isinstance(path, str) else f"data file {i + 1}"
            f = entry(e, label)
            if not isinstance(path, str) or not _clean_path(path) or len(path.encode()) > lim.path_bytes:
                problems.append(f"{label}: a relative path with '/' between parts (no '.', '..', empty or hidden parts), "
                                f"at most {lim.path_bytes} bytes")
            elif path in seen:
                problems.append(f"{label}: listed twice")
            seen.add(path)
            if f is not None and isinstance(path, str):
                data.append({"path": path, **f})
        for path in sorted(seen):
            parents = ["/".join(path.split("/")[:i]) for i in range(1, path.count("/") + 1)]
            if any(p in seen for p in parents):
                problems.append(f"data file {path!r}: its folder is also a file of the bot's")
        total = sum(f["size"] for f in data)
        if total >= lim.seat_bytes:
            problems.append(f"data: {total:,} bytes in all leaves the bot no memory: its memory and its data together "
                            f"are at most {lim.seat_bytes:,} bytes ({lim.seat_bytes >> 20} MiB)")
        if problems:
            raise Refused(400, problems)
        return name, wasm, sorted(data, key=lambda f: f["path"])

    # ---- the API ------------------------------------------------------------------

    async def create(self, account: str, body: Mapping, key: str | None = None) -> dict:
        """A new open submission (or the account's open one, or the one
        being checked, if it declares the same files under the same name,
        by the same caller): its status(). key: the submit key asking (its
        sha256; submit_keys.py), filed with the submission; Refused(403) if
        it may no longer submit."""
        name, wasm, data = self._manifest(body)
        semver, division, size = _semver(body), _division(body), _size(body)
        async with self._lock(account):
            if key is not None:
                why = submit_keys.unusable(await self.store.get(submit_keys.KIND, key), self.clock())
                if why:
                    raise Refused(403, [why])
            index = await self._index(account)
            taken = _taken(index, name, semver, content_sha256(wasm, data))
            if taken:
                raise Refused(409, [taken])
            for kept, state in ((index.get("checking"), "checking"), (index["open"], "open")):
                old = await self.store.get("bot-submissions", kept) if kept else None
                if old is not None and old["state"] == state and (state == "checking" or old["expires_at"] > self.clock()) \
                        and old.get("key") == key and (old["name"], old["wasm"], old["data"]) == (name, wasm, data) \
                        and division_pool.division_of(old) == division and _size_of(old) == size \
                        and old.get("semver") == semver:
                    return await self._status(kept, old)
            if index["open"]:
                await self._drop(index["open"], await self.store.get("bot-submissions", index["open"]), "superseded")
            sid = secrets.token_hex(16)
            now = int(self.clock())
            sub = {"account": account, "name": name, "wasm": wasm, "data": data, "state": "open",
                   "created_at": now, "expires_at": now + OPEN_FOR, "division": division, "size": size, "semver": semver}
            if key is not None:
                sub["key"] = key
            await self.store.put("bot-submissions", sid, sub)
            await self.store.update("account-bots", account, lambda i: {**(i or {"versions": []}), "open": sid})
            return await self._status(sid, sub)

    async def status(self, account: str, sid: str, key: str | None = None) -> dict:
        """The submission now. One being checked starts the check's runner
        if none is on it (the start when it was queued may have failed);
        one being checked but not on the finalize queue is put back on it
        first: a record left by the writer before transactions, stopped
        between marking it checking and queuing it. key: a submit key
        reads only the submissions it started."""
        async with self._lock(account):
            sub = await self._own(account, sid, key)
            if sub["state"] == "checking":
                def requeue(r):
                    q = r[FINALIZE_QUEUE] or {"submissions": []}
                    if not self.pending(r[("bot-submissions", sid)]) or sid in q["submissions"]:
                        return None
                    return {FINALIZE_QUEUE: {**q, "submissions": [*q["submissions"], sid]}}

                # A plain read first: a poll takes part in a transaction (and its
                # contention) only for a submission missing from the queue.
                if (sid not in await self.queue.submissions()
                        and await self.store.transact([("bot-submissions", sid), FINALIZE_QUEUE], requeue)):
                    await self.queue.added()
                else:
                    await self.queue.kick()
            return await self._status(sid, sub)

    async def finalize(self, account: str, sid: str, key: str | None = None) -> dict:
        """Queue the submission to be checked (finalize.py checks it: every
        file and the module, then files the version or rejects it): its
        status(), state checking. Asked again while it is checked: the same.
        Refused(409) if it is not open, or another of the account's is
        being checked; Refused(402) if its balance is short of the price of the session it
        asks for (it stays open, either way). The account's record, the submission and the queue
        are written in one transaction. key: a submit key finalizes only
        a submission it started, and only while it may submit (Refused(403)
        else), read in the same transaction."""
        async with self._lock(account):
            sub = await self._own(account, sid, key)
            if sub["state"] == "checking":
                return await self._status(sid, sub)
            index = await self._index(account)
            other = index.get("checking")
            other = other if other and other != sid else None
            keys = [("account-bots", account), ("bot-submissions", sid), FINALIZE_QUEUE, (credits.KIND, account)]
            if other:
                keys.append(("bot-submissions", other))
            if key is not None:
                keys.append((submit_keys.KIND, key))

            def ask(r):
                s = r[("bot-submissions", sid)]
                if s is None or s["account"] != account:
                    raise Refused(404, ["no such submission"])
                if s["state"] == "checking":
                    return None  # asked already (another request): nothing to do
                if s["state"] != "open":
                    raise Refused(409, [f"this submission is {s['state']}" +
                                        (f": {'; '.join(s['problems'])}" if s.get("problems") else "")])
                i = r[("account-bots", account)] or {"versions": [], "open": None}
                o = r[("bot-submissions", other)] if other else None
                if (i.get("checking") or None) not in (other, sid) or (o is not None and o["state"] == "checking"):
                    raise Refused(409, [BUSY_CHECKING])
                now = self.clock()
                why = submit_keys.unusable(r[(submit_keys.KIND, key)], now) if key is not None else None
                if why:
                    raise Refused(403, [why])
                price = credits.SIZES[_size_of(s)]
                if self.sessions is not None and credits.balance(r[(credits.KIND, account)]) < price:
                    # Read only: the version's session is paid for when it is filed (check), with the version.
                    raise Refused(402, [credits.short(r[(credits.KIND, account)], price)])
                s = {k: v for k, v in s.items() if k not in ("expires_at", "sessions")}
                s.update(state="checking", requested_at=int(now))
                q = r[FINALIZE_QUEUE] or {"submissions": []}
                return {("account-bots", account): {**_closed(i, sid), "checking": sid},
                        ("bot-submissions", sid): s,
                        FINALIZE_QUEUE: {**q, "submissions": [*(x for x in q["submissions"] if x != sid), sid]}}

            if await self.store.transact(keys, ask):
                await self.queue.added()
            return await self._status(sid, await self._own(account, sid))

    # ---- the check (finalize.py's runner calls these) ------------------------------------

    @staticmethod
    def pending(sub: dict | None) -> bool:
        """Whether a queued submission has work left: its check."""
        return sub is not None and sub["state"] == "checking"

    async def check(self, sid: str) -> None:
        """Check a queued submission (every file read back, sizes and sha256
        against what it declared, the module by the wasm check), then file
        its version, or reject it. The bucket's part (reading the files back,
        keeping them as the account's) is done first and may be done again
        by the next start; filing the version is one transaction: the
        account's versions, the submission finalized (with its session's
        id), its session queued and paid for
        (session_queue.py's records), and the submission off the finalize
        queue. Its session is drawn before (no table fits its own data:
        rejected), and started after (session_queue.Filing.finish); a
        balance short of its price rejects the submission, nothing filed."""
        sub = await self.store.get("bot-submissions", sid)
        if not self.pending(sub):
            return
        if self.checker is None:
            raise RuntimeError("this process checks no submissions (its finalize job does)")
        account = sub["account"]
        problems, request = await anyio.to_thread.run_sync(lambda: self._verify(account, sid, sub))
        if problems:
            await self.reject(sid, sub, problems)
            return
        try:
            verdict = await self.checker.run(self.files, request)
        except Changed:
            await self.reject(sid, sub, [CHANGED])
            return
        if verdict.unfinished is not None:
            raise CheckUnfinished(verdict.unfinished)
        if verdict.problems:
            await self.reject(sid, sub, list(verdict.problems))
            return
        if verdict.abi != RING:  # a heads-up bot, or one the check would not say: nothing in the league could seat it
            await self.reject(sid, sub, [NOT_SIX_SEAT])
            return
        try:
            await anyio.to_thread.run_sync(lambda: self._promote(account, request))
        except Changed:
            await self.reject(sid, sub, [CHANGED])
            return
        await anyio.to_thread.run_sync(lambda: self._keep_native(account, sid, sub, verdict.native))
        abi, memory = verdict.abi, verdict.memory
        keys = [("account-bots", account), ("bot-submissions", sid), FINALIZE_QUEUE, division_pool.KEY]
        key = sub.get("key")  # the submit key it came by, which filing it spends (submit_keys.py)
        if key is not None:
            keys.append((submit_keys.KIND, key))
        filing = None
        if self.sessions is not None:
            # Its session, drawn now (outside the transaction: it runs the planner), filed in the
            # transaction below with the version, and paid for there: no version without its session.
            drawn = self._entry(await self._index(account), sub, sid, abi, memory)
            try:
                filing = await self.sessions.prepare(account, {**drawn, "files": sub["data"]}, _size_of(sub),
                                                     self.sessions.submitted(account, sid))
            except QueueError as e:  # it could never play one (no table fits its own data): no version
                await self.reject(sid, sub, [f"its session: {e}"])
                return
            keys += filing.keys

        def file(r):
            s = r[("bot-submissions", sid)]
            if not self.pending(s):
                return None  # its account deleted, or filed by another start
            i = r[("account-bots", account)] or {"versions": [], "open": None}
            entry = self._entry(i, s, sid, abi, memory)
            # The semver it asked for, filed meanwhile with other files (as this one was checked), refuses it
            # even when its own files have a semver of their own: as if it had been filed first, at create.
            if "semver" in s and (taken := _taken(i, s["name"], s["semver"], content_sha256(s["wasm"], s["data"]))):
                raise _Taken(taken)
            if entry not in i["versions"]:
                i = {**i, "versions": [*i["versions"], entry]}
            s = {**_settled(s), "state": "finalized", "version": entry["version"],
                 "finalized_at": entry["created_at"], "bot": entry}
            writes = {}
            if filing is not None:
                if entry["version"] != drawn["version"]:
                    raise _Redraw()
                writes = filing.write(r)  # NotEnoughCredits: nothing at all is filed
                s["session_id"] = filing.sid
            writes.update({("account-bots", account): {**i, "checking": None if i.get("checking") == sid else i.get("checking")},
                           ("bot-submissions", sid): s})
            q = _without(r[FINALIZE_QUEUE], sid)
            if q is not None:
                writes[FINALIZE_QUEUE] = q
            if division_pool.division_of(entry) == division_pool.LEAGUE:
                # A League version defends from now on.
                writes[division_pool.KEY] = division_pool.entered(r[division_pool.KEY], account, entry, self.clock())
            if key is not None and (k := r[(submit_keys.KIND, key)]) is not None:  # gone: past its reading time, unspent
                if "spent_at" in k:
                    raise _KeySpent()
                writes[(submit_keys.KIND, key)] = submit_keys.spent(k, entry["version"], self.clock())
            return writes

        try:
            if not await self.store.transact(keys, file):
                return
        except NotEnoughCredits as e:
            await self.reject(sid, sub, [str(e)])
            return
        except _KeySpent:  # another version it submitted was filed first: a key files one
            await self.reject(sid, sub, [submit_keys.SPENT_AGAIN])
            return
        except _Taken as e:
            await self.reject(sid, sub, [str(e)])
            return
        except _Redraw:
            raise RuntimeError(f"submission {sid}: the account's versions changed while its session was drawn") from None
        if filing is not None:
            try:
                await filing.finish()
            except Exception:  # the session is marked failed and its price given back (session_queue); the version stays
                log.exception("submission %s: version filed, but its session %s did not start", sid, filing.sid)

    def _entry(self, index: dict, sub: dict, sid: str, abi: int | None, memory: dict) -> dict:
        """The version a submission files as: the account's version filed
        for it already, if there is one (filed by the runner before these
        transactions, stopped before it marked the submission finalized:
        the only way a checking submission has one), else the next of its
        name, made now. Its semver is the one the submission gave, unless
        a version of that name has the same files: then that version's
        (the files keep their first label). One submitted before versions
        had semvers has none."""
        entry = next((v for v in index["versions"] if v.get("submission") == sid), None)
        if entry is not None:
            return entry
        version = 1 + max((v["version"] for v in index["versions"] if v["name"] == sub["name"]), default=0)
        label = {}
        if "semver" in sub:
            content = content_sha256(sub["wasm"], sub["data"])
            first = next((v["semver"] for v in index["versions"]
                          if v["name"] == sub["name"] and v.get("content_sha256") == content), sub["semver"])
            label = {"semver": first, "content_sha256": content}
        return {"name": sub["name"], "version": version, **label, "submission": sid, "created_at": int(self.clock()),
                "wasm": sub["wasm"], "data_files": len(sub["data"]), "data_bytes": sum(f["size"] for f in sub["data"]),
                "division": division_pool.division_of(sub)} | ({"abi": abi} if abi is not None else {}) | memory

    async def reject(self, sid: str, sub: dict, problems: list[str]) -> None:
        """End a queued submission without a version: its uploads removed,
        then, in one transaction, the submission rejected, the account free
        to queue another, and the submission off the finalize queue."""
        await self._remove_uploads(sid, sub)
        account = sub["account"]

        def end(r):
            s = r[("bot-submissions", sid)]
            if not self.pending(s):
                return None  # its account deleted, or settled by another start
            i = r[("account-bots", account)]
            writes = {("bot-submissions", sid): {**_settled(s), "state": "rejected", "problems": problems}}
            if i is not None and i.get("checking") == sid:
                writes[("account-bots", account)] = {**i, "checking": None}
            q = _without(r[FINALIZE_QUEUE], sid)
            if q is not None:
                writes[FINALIZE_QUEUE] = q
            return writes

        await self.store.transact([("bot-submissions", sid), ("account-bots", account), FINALIZE_QUEUE], end)

    async def list(self, account: str) -> dict:
        """The account's versions, by name and version, each with its division
        (one filed before divisions: Beginner) and its semver (none on one
        filed before semvers), its open submission, and "latest": each
        name's highest semver (a name with none labelled is left out)."""
        index = await self._index(account)
        latest: dict[str, str] = {}
        for v in index["versions"]:
            if "semver" in v and (v["name"] not in latest or semver_key(v["semver"]) > semver_key(latest[v["name"]])):
                latest[v["name"]] = v["semver"]
        return {"bots": sorted(({**v, "division": division_pool.division_of(v)} for v in index["versions"]),
                               key=lambda v: (v["name"], v["version"])), "open": index["open"], "latest": latest}

    async def version(self, account: str, name: str, version: int | str | None = None,
                      division: str | None = None) -> dict | None:
        """The account's bot `name` at `version` (its latest if None: its
        highest semver, or its newest for a name with none; a
        semver string: the version with that semver; an int: the league's
        own number), of `division` if one is given, with its data files
        ({path, size, sha256}, as the submission declared and the check
        confirmed them) as "files"; None if it has no such version.
        The same files submitted to two divisions are two versions with
        one semver: that semver with no division is Refused (409)."""
        versions = [v for v in (await self._index(account))["versions"] if v["name"] == name
                    and (division is None or division_pool.division_of(v) == division)]
        if isinstance(version, str):
            versions, version = [v for v in versions if v.get("semver") == version], None
            divisions = sorted({division_pool.division_of(v) for v in versions})
            if len(divisions) > 1:
                raise Refused(409, [f"{name} {versions[0]['semver']} is a version in {' and '.join(divisions)}: "
                                    "say which division"])
        if version is None:  # its latest: its highest semver (newest-filed among one's), else its newest filed
            labelled = [v for v in versions if "semver" in v]
            entry = max(labelled or versions, key=lambda v: (semver_key(v["semver"]) if labelled else (), v["version"]),
                        default=None)
        else:
            entry = next((v for v in versions if v["version"] == version), None)
        if entry is None:
            return None
        sub = await self.store.get("bot-submissions", entry["submission"])
        return {**entry, "files": (sub or {}).get("data", [])}

    # ---- the steps ------------------------------------------------------------------

    async def _own(self, account: str, sid: str, key: str | None = None) -> dict:
        """The account's submission sid (a submit key's: only one it started)."""
        sub = await self.store.get("bot-submissions", sid) if re.fullmatch(r"[0-9a-f]{32}", sid) else None
        if sub is None or sub["account"] != account or key is not None and sub.get("key") != key:
            raise Refused(404, ["no such submission"])
        if sub["state"] == "open" and sub["expires_at"] <= self.clock():
            raise Refused(409, ["this submission has expired: start again"])
        return sub

    def _blobs(self, sub: dict) -> dict[str, int]:
        """sha256 -> size of every distinct file the submission names."""
        return {f["sha256"]: f["size"] for f in [sub["wasm"], *sub["data"]]}

    async def _status(self, sid: str, sub: dict) -> dict:
        """The submission as the API shows it; while it is open, for each
        file still to upload, its session (started now if it has none: call
        with the account's lock held)."""
        sessions = sub.get("sessions", {})

        def look() -> tuple[list[dict], bool]:
            out, started = [], False
            for sha, size in self._blobs(sub).items():
                if self.files.size(bot_key(sub["account"], sha)) == size:
                    continue  # the account has it, checked, from before
                key = upload_key(sub["account"], sid, sha)
                done = self.files.size(key) == size
                u = {"sha256": sha, "size": size, "done": done}
                if not done and sub["state"] == "open":
                    if sha not in sessions:
                        sessions[sha], started = self.files.start_upload(key, size), True
                    u["session"] = sessions[sha]
                out.append(u)
            return out, started

        # Only an open submission's uploads are looked at: once it is asked
        # to be checked, its files are the check's (and a coach's program
        # asks after it every few seconds).
        uploads, started = await anyio.to_thread.run_sync(look) if sub["state"] == "open" else ([], False)
        if started:
            sub["sessions"] = sessions
            await self.store.put("bot-submissions", sid, sub)
        out = {"id": sid, "name": sub["name"], "state": sub["state"], "created_at": sub["created_at"],
               "wasm": sub["wasm"], "data": sub["data"], "uploads": uploads}
        for k in ("semver", "version", "problems", "expires_at", "requested_at", "bot", "division", "size", "session_id"):
            if k in sub:
                out[k] = sub[k]
        filed_as = sub.get("bot", {}).get("semver")
        if filed_as is not None and filed_as != sub.get("semver"):
            out["note"] = (f"its files are those of {sub['name']} {filed_as}, so it is filed as {filed_as}, "
                           f"not {sub.get('semver')}: a version's files keep their first number")
        if sub.get("bot", {}).get("abi") == HEADS_UP:
            out["note"] = HEADS_UP_NOTE
        return out

    def _verify(self, account: str, sid: str, sub: dict) -> tuple[list[str], CheckRequest | None]:
        """Read back every uploaded file: sizes first, then each one's
        sha256 (the module's, and that it is a WebAssembly module, first).
        The problems, or [] and the check's request, which names each
        upload at the generation its size was read at, so bytes written to
        it since (another upload session) are not what is checked or kept.
        Nothing here runs the module."""
        try:
            return self._verify_pinned(account, sid, sub)
        except Changed:
            return [CHANGED], None

    def _verify_pinned(self, account: str, sid: str, sub: dict) -> tuple[list[str], CheckRequest | None]:
        names = {sub["wasm"]["sha256"]: "wasm"}
        for f in sub["data"]:
            names.setdefault(f["sha256"], f"data file {f['path']!r}")
        where, todo, problems = {}, [], []  # where: sha256 -> (key, generation); todo: the uploads, (sha256, key, generation)
        for sha, size in self._blobs(sub).items():
            if self.files.size(bot_key(account, sha)) == size:
                where[sha] = (bot_key(account, sha), None)
                continue
            key = upload_key(account, sid, sha)
            got = self.files.stat(key)
            if got is None:
                problems.append(f"{names[sha]}: not uploaded")
            elif got[0] != size:
                problems.append(f"{names[sha]}: {got[0]:,} bytes uploaded, {size:,} declared")
            else:
                todo.append((sha, key, got[1]))
                where[sha] = (key, got[1])
        if problems:
            return problems, None
        wasm_sha = sub["wasm"]["sha256"]
        module = b"".join(self.files.read(*where[wasm_sha]))
        if hashlib.sha256(module).hexdigest() != wasm_sha:
            return ["wasm: its sha256 is not the one declared (the file changed, or the upload was damaged)"], None
        if not module.startswith(WASM_MAGIC):
            return ["wasm: not a WebAssembly module (it does not start with \\0asm)"], None
        for sha, key, generation in todo:
            if sha == wasm_sha:
                continue
            h = hashlib.sha256()
            for piece in self.files.read(key, generation):
                h.update(piece)
            if h.hexdigest() != sha:
                problems.append(f"{names[sha]}: its sha256 is not the one declared (the file changed, or the upload was damaged)")
        if problems:
            return problems, None
        request = CheckRequest(sid, sub.get("attempts", 0), CheckFile(*where[wasm_sha], wasm_sha, sub["wasm"]["size"]),
                               tuple(CheckFile(*where[f["sha256"]], f["sha256"], f["size"], f["path"]) for f in sub["data"]))
        return [], request

    def _promote(self, account: str, request: CheckRequest) -> None:
        """Keep a checked submission's uploads as the account's (bot_key), each at its generation as read back."""
        uploads = {f.sha256: f for f in (request.module, *request.data) if f.generation is not None}
        for f in uploads.values():  # each distinct file once (two data files can be the same bytes)
            self.files.promote(f.key, bot_key(account, f.sha256), f.generation)

    def _keep_native(self, account: str, sid: str, sub: dict, artifact: bytes | None) -> None:
        """Keep a checked module's native artifact at native_key, beside
        the module: a session job then loads the coach's bot from it rather
        than compiling it (several seconds on one vCPU). Only the league
        writes there. An artifact already there is kept if it is the one
        this check made (its header, the module's sha and the wasmtime and
        target, says so), and replaced if not (made by an older wasmtime):
        so resubmitting the same module after an upgrade refreshes it. None
        (no artifact made) keeps nothing, and the version is filed all the
        same: its sessions compile it."""
        if artifact is None:
            return
        key = native_key(account, sub["wasm"]["sha256"])
        try:
            if self.files.size(key) is not None:
                if _native_key_lines(b"".join(self.files.read(key))) == _native_key_lines(artifact):
                    return  # made when this module was checked before, by this wasmtime
                log.info("submission %s: its native artifact was made by another wasmtime or for another target; made again", sid)
                self.files.delete(key)
            if self.files.create(key, artifact):
                log.info("submission %s: native artifact made, %d KiB", sid, len(artifact) >> 10)
        except Exception:
            log.exception("submission %s: its native artifact was not kept; its sessions compile it", sid)

    async def _drop(self, sid: str, sub: dict | None, state: str) -> None:
        """End an open submission: its uploads removed, its record kept as `state`."""
        if sub is None:
            return
        await self._remove_uploads(sid, sub)
        sub = _settled(sub)
        sub["state"] = state
        await self.store.put("bot-submissions", sid, sub)

    async def _remove_uploads(self, sid: str, sub: dict) -> None:
        def remove() -> None:
            for sha in self._blobs(sub):
                self.files.delete(upload_key(sub["account"], sid, sha))
        await anyio.to_thread.run_sync(remove)


def _division(body: Mapping) -> str:
    """The division a submission asks for (division_pool.OPEN; League if it
    names none), or Refused."""
    division = body.get("division", division_pool.LEAGUE)
    if division == division_pool.PRACTICE:
        raise Refused(400, [division_pool.NOT_OPEN])
    if division not in division_pool.OPEN:
        raise Refused(400, ["division: " + " or ".join(division_pool.OPEN)])
    return division


def _semver(body: Mapping) -> str:
    """The semver a submission gives (MAJOR.MINOR.PATCH), or Refused."""
    semver = body.get("semver")
    if not isinstance(semver, str) or not SEMVER.fullmatch(semver):
        raise Refused(400, [SEMVER_HELP])
    return semver


def label_of(entry: Mapping) -> str:
    """A version as a coach knows it: "name 1.0.3", or "name v3" for one
    filed before semvers (the league's own number)."""
    return f"{entry['name']} {entry['semver']}" if "semver" in entry else f"{entry['name']} v{entry['version']}"


def semver_key(semver: str) -> tuple[int, int, int]:
    """A semver's order: (major, minor, patch)."""
    major, minor, patch = (int(p) for p in semver.split("."))
    return major, minor, patch


def content_sha256(wasm: Mapping, data: list[Mapping]) -> str:
    """One sha256 for a version's files: its wasm's and each data file's
    path and sha256 (in path order). Equal for the same files, whatever
    else the submission says."""
    h = hashlib.sha256(("wasm " + wasm["sha256"] + "\n").encode())
    for f in sorted(data, key=lambda f: f["path"]):
        h.update(f"data {f['sha256']} {f['path']}\n".encode())
    return h.hexdigest()


def _taken(index: Mapping, name: str, semver: str, content: str) -> str | None:
    """Why name+semver can't be filed with these files (another version of
    that name and semver has other files), or None."""
    if any(v["name"] == name and v.get("semver") == semver and v.get("content_sha256") != content
           for v in index["versions"]):
        return (f"{name} {semver} is already a version of yours with other files: give this one a new number "
                f"(your versions: GET /table/api/bots)")
    return None


def _size(body: Mapping) -> int:
    """The size of the session a submission asks for (credits.SIZES: the
    hands it aims for; the default if it names none), or Refused. A JSON
    integer only: not "10000", not 10000.0, not true."""
    size = body.get("size", credits.DEFAULT_SIZE)
    if type(size) is not int or size not in credits.SIZES:
        raise Refused(400, ["size: the hands its session aims for, " + " or ".join(str(n) for n in credits.SIZES)])
    return size


def _size_of(sub: Mapping) -> int:
    """A submission's session size: as it asked, or the default (one made before submissions had sizes)."""
    return sub.get("size", credits.DEFAULT_SIZE)


class _KeySpent(Exception):
    """The submit key a submission came by already filed a version."""


class _Taken(Exception):
    """Another version of the name and semver, with other files, was filed while this one was checked."""


class _Redraw(Exception):
    """The account's versions changed between drawing a version's session and filing it."""


def _clean_path(path: str) -> bool:
    parts = path.split("/")
    return all(p and p not in (".", "..") and not p.startswith(".") and "\\" not in p and "\0" not in p for p in parts)
