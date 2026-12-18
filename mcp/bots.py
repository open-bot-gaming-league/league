"""Submitted bots: a coach's program uploads a wasm module and, optionally,
a directory of data files; the server checks them and keeps them as a
numbered version of a named bot of the account's. Auth is the account's
program token (programs.py), on the table's API (bot_web.py has the routes).

    bot-submissions  submission id -> {account, name, wasm: {size, sha256},
                     data: [{path, size, sha256}], division, size, state, created_at,
                     sessions: {sha256: upload session} while open,
                     lease_until, attempts while a runner checks it,
                     version, bot, session_id once finalized, key (a submit
                     key's sha256, when one started it), ...}
                     state: open (uploading) -> checking (queued to be checked)
                            -> finalized (a version) | rejected (problems)
                            | superseded (the account started another)
    account-bots     account id -> {versions: [{name, version, submission,
                     created_at, wasm, data_files, data_bytes, division}], open: submission id | None,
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

A submission names its division (division_pool.DIVISIONS; League if it names
none), and its version keeps it: a division is never changed after.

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

A submit key (submit_keys.py: a coach's agent's, minted on the New Bot
Version page) submits as its account, but reads and finalizes only the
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
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

import anyio
import anyio.to_thread

import credits
import division_pool
import submit_keys
from bot_files import BotFiles, Changed, bot_key, native_key, upload_key
from jobs import JobStarter, kick, taken
from oauth.store import AuthStore
from session_queue import Filing, NotEnoughCredits, QueueError

log = logging.getLogger("obgl.bots")

DAY = 24 * 60 * 60
FINALIZE_QUEUE = ("finalize-queue", "queue")
OPEN_FOR = 7 * DAY  # an open submission lasts as long as a Cloud Storage upload session
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
SHA256 = re.compile(r"[0-9a-f]{64}")
WASM_MAGIC = b"\0asm"
NOT_SIX_SEAT = ("the league takes six-seat bots only: build it with -tags obgl_ring (a heads-up bot, or one whose "
                "module does not say, plays nowhere in the league)")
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


# The wasm check: a str is why the module cannot run as a bot; an int, the
# ABI version of one that can (1 heads-up only, 2 at a ring table too);
# None, one that can, its version not said.
WasmCheck = Callable[[bytes], "str | int | None"]
HEADS_UP = 1  # the ABI version of a heads-up bot (abi.VersionHeadsUp)
RING = 2  # the ABI version of a bot that plays at a ring table (abi.Version)
HEADS_UP_NOTE = ("a heads-up bot: the league no longer plays heads-up tables, and sessions and the Live Table "
                  "need a bot built for six seats (a Go bot: build it with -tags obgl_ring)")


# The memory measurement: a module and its data's folder (None: no data)
# -> the most memory it used at the check's table (bytes), or why it has
# no measurement (str); BotRefused for a module that would not start.
Measure = Callable[[bytes, "str | None"], "int | str"]
# A bot whose data is larger than this is not measured: its data is staged
# on the checker's disk, which on Cloud Run is memory.
MEASURE_DATA_MAX = 128 << 20
# Whether a module can start beside its data, by its size (GoBotCheck.fits):
# BotRefused if its module starts with more memory than the data leaves.
# Every six-seat bot is asked, before (and apart from) its measurement.
# botcheck compiles the module and runs none of it: no data staged, no
# ABI preflight (the ordinary check has done that), no table.
Fits = Callable[[bytes, int], None]
# botcheck -data-bytes's exit when the module does not fit (its own code,
# so no other failure is taken for that refusal).
FITS_NOT = 3


class BotRefused(Exception):
    """A module that passed the load-time check but cannot be seated: it
    would not start (botcheck's measurement, exit 1). args[0] is botcheck's
    reason, every line of it."""


# Why a submission is rejected when the league could not check, MAX_STARTS
# times (finalize.py), whether its module fits beside its data: the league's
# failure, not the bot's (not TooLittleMemory, which says it does not fit).
FIT_UNCHECKED = "the league could not check whether its module fits beside its data: submit it again"


class CheckUnfinished(Exception):
    """The check could not finish for a reason of the league's (its checker
    failed or timed out), not the submission's, and nothing may be filed
    without it. The runner counts the start (finalize.py), so the check is
    tried again, and after MAX_STARTS starts the submission is rejected
    with args[0]: no version, no charge."""


class GoBotCheck:
    """The wasm check as the arena does it: `botcheck` (poker/arena/cmd/botcheck)
    reads the module on stdin and exits 0 if it can run as a bot, saying its
    ABI version on stdout ("abi 2"), 1 with the
    reason on stderr if not. Any other ending is the checker's own failure,
    raised rather than blamed on the module.
    house (botcheck's -house specs) and native (its -native) are what
    measure() measures against; with no house, measure() is not set up."""

    def __init__(self, command: str, timeout: float = 120, house: Sequence[str] = (), native: str = "") -> None:
        self.command, self.timeout, self.house, self.native = command, timeout, list(house), native

    def measure(self, wasm: bytes, data: str | None) -> int | str:
        """The module's memory at botcheck's table against the house bots,
        with its data (a folder): its peak in bytes, or why it has none.
        BotRefused if the module would not start there; RuntimeError if
        botcheck could not measure."""
        if not self.house:
            raise RuntimeError("no house bots to measure against")
        args = [self.command] + [a for spec in self.house for a in ("-house", spec)]
        args += (["-native", self.native] if self.native else []) + (["-data", data] if data else []) + ["-"]
        done = subprocess.run(args, input=wasm, capture_output=True, timeout=self.timeout)
        if done.returncode == 1 and done.stderr.strip():
            raise BotRefused(done.stderr.decode(errors="replace").strip())
        lines = done.stdout.decode(errors="replace").splitlines()
        said = re.fullmatch(r"memory (\d+)|memory unmeasured: (.+)", lines[1]) if done.returncode == 0 and len(lines) == 2 else None
        if said is None:
            reason = done.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"botcheck could not measure (exit {done.returncode}): {reason[-500:]}")
        return int(said.group(1)) if said.group(1) else said.group(2)

    def fits(self, wasm: bytes, data_bytes: int) -> None:
        """BotRefused if the module, a six-seat bot the ordinary check has
        passed, starts with more memory than data_bytes of data leave it
        (botcheck -data-bytes, exit 3: it compiles the module and runs none
        of it); None if it fits (exit 0). Anything else, a timeout included,
        is botcheck's failure, not the bot's: RuntimeError (or
        subprocess.TimeoutExpired), which the caller does not take for a
        refusal."""
        done = subprocess.run([self.command, "-data-bytes", str(data_bytes), "-"], input=wasm,
                              capture_output=True, timeout=self.timeout)
        if done.returncode == FITS_NOT and done.stderr.strip():
            raise BotRefused(done.stderr.decode(errors="replace").strip())
        if done.returncode != 0:
            reason = done.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"botcheck -data-bytes failed (exit {done.returncode}): {reason[-500:]}")

    def precompile(self, wasm: bytes) -> bytes:
        """The module's native artifact (botcheck -precompile), for a module
        the check passes; RuntimeError if botcheck did not make one."""
        with tempfile.TemporaryDirectory(prefix="obgl-native-") as folder:
            out = os.path.join(folder, "bot.native")
            done = subprocess.run([self.command, "-precompile", out, "-"], input=wasm, capture_output=True, timeout=self.timeout)
            if done.returncode != 0 or not os.path.exists(out):
                reason = done.stderr.decode(errors="replace").strip()
                raise RuntimeError(f"botcheck -precompile failed (exit {done.returncode}): {reason[-500:]}")
            with open(out, "rb") as f:
                return f.read()

    def __call__(self, wasm: bytes) -> str | int | None:
        done = subprocess.run([self.command, "-"], input=wasm, capture_output=True, timeout=self.timeout)
        if done.returncode == 0:
            said = re.fullmatch(r"abi (\d+)\s*", done.stdout.decode(errors="replace"))
            return int(said.group(1)) if said else None
        reason = done.stderr.decode(errors="replace").strip()
        if done.returncode == 1 and reason:
            return reason
        raise RuntimeError(f"botcheck failed (exit {done.returncode}): {reason[-500:]}")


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
    def __init__(self, store: AuthStore, files: BotFiles, check: WasmCheck,
                 limits: Limits = Limits(), clock: Callable[[], float] = time.time,
                 queue: FinalizeQueue | None = None, measure: Measure | None = None,
                 precompile: Callable[[bytes], bytes] | None = None, fits: Fits | None = None) -> None:
        """queue: where submissions wait to be checked (default: one in the
        store that starts no job: a runner in this process checks them).
        measure: how a checked module's memory is measured (GoBotCheck.measure);
        None: versions are not measured.
        fits: how every checked six-seat module, measured or not, is checked
        against the memory its data leaves, before its measurement
        (GoBotCheck.fits); None: it is not.
        precompile: how a checked six-seat module is compiled to its native
        artifact (GoBotCheck.precompile), kept at native_key for session
        jobs; None: none is made, and sessions compile the coach's module."""
        self.store, self.files, self.wasm_check, self.limits, self.clock = store, files, check, limits, clock
        self.measure, self.precompile, self.fits = measure, precompile, fits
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
        division, size = _division(body), _size(body)
        async with self._lock(account):
            if key is not None:
                why = submit_keys.unusable(await self.store.get(submit_keys.KIND, key), self.clock())
                if why:
                    raise Refused(403, [why])
            index = await self._index(account)
            for kept, state in ((index.get("checking"), "checking"), (index["open"], "open")):
                old = await self.store.get("bot-submissions", kept) if kept else None
                if old is not None and old["state"] == state and (state == "checking" or old["expires_at"] > self.clock()) \
                        and old.get("key") == key and (old["name"], old["wasm"], old["data"]) == (name, wasm, data) \
                        and division_pool.division_of(old) == division and _size_of(old) == size:
                    return await self._status(kept, old)
            if index["open"]:
                await self._drop(index["open"], await self.store.get("bot-submissions", index["open"]), "superseded")
            sid = secrets.token_hex(16)
            now = int(self.clock())
            sub = {"account": account, "name": name, "wasm": wasm, "data": data, "state": "open",
                   "created_at": now, "expires_at": now + OPEN_FOR, "division": division, "size": size}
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
        account = sub["account"]
        problems, abi = await anyio.to_thread.run_sync(lambda: self._verify(account, sid, sub))
        if problems:
            await self.reject(sid, sub, problems)
            return
        if abi != RING:  # a heads-up bot, or one the check would not say: nothing in the league could seat it
            await self.reject(sid, sub, [NOT_SIX_SEAT])
            return
        unfit = await anyio.to_thread.run_sync(lambda: self._fit(account, sid, sub))
        if unfit:
            await self.reject(sid, sub, unfit)
            return
        memory = await anyio.to_thread.run_sync(lambda: self._memory(account, sid, sub))
        if "refused" in memory:
            await self.reject(sid, sub, memory["refused"])
            return
        await anyio.to_thread.run_sync(lambda: self._native(account, sid, sub))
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
        name, made now."""
        entry = next((v for v in index["versions"] if v.get("submission") == sid), None)
        if entry is not None:
            return entry
        version = 1 + max((v["version"] for v in index["versions"] if v["name"] == sub["name"]), default=0)
        return {"name": sub["name"], "version": version, "submission": sid, "created_at": int(self.clock()),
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
        (one filed before divisions: Beginner), and its open submission."""
        index = await self._index(account)
        return {"bots": sorted(({**v, "division": division_pool.division_of(v)} for v in index["versions"]),
                               key=lambda v: (v["name"], v["version"])), "open": index["open"]}

    async def version(self, account: str, name: str, version: int | None = None) -> dict | None:
        """The account's bot `name` at `version` (its newest if None), with
        its data files ({path, size, sha256}, as the submission declared and
        the check confirmed them) as "files"; None if it has no such version."""
        versions = [v for v in (await self._index(account))["versions"] if v["name"] == name]
        entry = max(versions, key=lambda v: v["version"], default=None) if version is None else \
            next((v for v in versions if v["version"] == version), None)
        if entry is None:
            return None
        sub = await self.store.get("bot-submissions", entry["submission"])
        return {**entry, "files": (sub or {}).get("data", [])}

    async def abi(self, account: str, entry: Mapping) -> int | None:
        """The ABI version of a version's module: as filed, or, for a version
        filed before versions said it, from the wasm check run on its module
        now, then filed on the version. None if the check does not say (or
        refuses the module now), and that None is filed too, so the check
        runs once per version."""
        if "abi" in entry:
            return entry["abi"]
        sha = entry["wasm"]["sha256"]
        checked = await anyio.to_thread.run_sync(
            lambda: self.wasm_check(b"".join(self.files.read(bot_key(account, sha)))))
        if not isinstance(checked, int):
            checked = None  # filed too: the check is run once per version, not on every ask

        def learned(index):
            versions = [{**v, "abi": checked} if v.get("submission") == entry["submission"] else v
                        for v in (index or {}).get("versions", [])]
            return {**index, "versions": versions} if index and versions != index.get("versions") else None

        await self.store.update("account-bots", account, learned)
        return checked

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
        for k in ("version", "problems", "expires_at", "requested_at", "bot", "division", "size", "session_id"):
            if k in sub:
                out[k] = sub[k]
        if sub.get("bot", {}).get("abi") == HEADS_UP:
            out["note"] = HEADS_UP_NOTE
        return out

    def _verify(self, account: str, sid: str, sub: dict) -> tuple[list[str], int | None]:
        """Read back every uploaded file (sizes first, then the module, then
        the data); promote them if all is well. The problems, or [], and the
        module's ABI version if the check said it. Each
        upload is read and promoted as the generation its size was checked
        at, so bytes written to it since (another upload session) are not
        what is kept."""
        try:
            return self._verify_pinned(account, sid, sub)
        except Changed:
            return ["a file was uploaded again while the league checked it: submit the bot again"], None

    def _verify_pinned(self, account: str, sid: str, sub: dict) -> tuple[list[str], int | None]:
        names = {sub["wasm"]["sha256"]: "wasm"}
        for f in sub["data"]:
            names.setdefault(f["sha256"], f"data file {f['path']!r}")
        todo, problems = [], []  # todo: (sha256, upload key, generation)
        for sha, size in self._blobs(sub).items():
            if self.files.size(bot_key(account, sha)) == size:
                continue
            key = upload_key(account, sid, sha)
            got = self.files.stat(key)
            if got is None:
                problems.append(f"{names[sha]}: not uploaded")
            elif got[0] != size:
                problems.append(f"{names[sha]}: {got[0]:,} bytes uploaded, {size:,} declared")
            else:
                todo.append((sha, key, got[1]))
        if problems:
            return problems, None
        wasm_sha = sub["wasm"]["sha256"]
        upload = next((t for t in todo if t[0] == wasm_sha), None)
        module = b"".join(self.files.read(upload[1], upload[2]) if upload else self.files.read(bot_key(account, wasm_sha)))
        if hashlib.sha256(module).hexdigest() != wasm_sha:
            return ["wasm: its sha256 is not the one declared (the file changed, or the upload was damaged)"], None
        if not module.startswith(WASM_MAGIC):
            return ["wasm: not a WebAssembly module (it does not start with \\0asm)"], None
        checked = self.wasm_check(module)
        if isinstance(checked, str):
            return [f"wasm: {checked}"], None
        abi = checked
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
        for sha, key, generation in todo:
            self.files.promote(key, bot_key(account, sha), generation)
        return [], abi

    def _fit(self, account: str, sid: str, sub: dict) -> list[str]:
        """Whether a checked six-seat submission's module can start beside its
        data (fits), every bot, measured or not: [] if it can (or fits is not
        wired), its problems if not. CheckUnfinished if the league could not
        say (the checker failed or timed out): nothing is filed without it."""
        if self.fits is None:
            return []
        module = b"".join(self.files.read(bot_key(account, sub["wasm"]["sha256"])))
        try:
            self.fits(module, sum(f["size"] for f in sub["data"]))
        except BotRefused as refused:
            log.info("submission %s: refused at the check (its module starts with more memory than its data leaves)", sid)
            return str(refused).splitlines()
        except Exception as e:
            log.warning("submission %s: whether its module fits beside its data could not be checked: %r", sid, e)
            raise CheckUnfinished(FIT_UNCHECKED) from e
        return []

    def _memory(self, account: str, sid: str, sub: dict) -> dict:
        """A checked submission's memory, for its version: {"memory_bytes":
        its peak at the check's table}, or {"memory_unmeasured": why not}
        (each logged, so how often bots go unmeasured can be counted); {}
        where versions are not measured; {"refused": problems} for a bot
        that would not start, which gets no version. Its files are the account's by now:
        the module is read from there, and its data staged in a folder. A bot
        whose data is too big to stage is not measured (_fit has checked it
        fits beside its data, as it has every bot)."""
        if self.measure is None:
            return {}
        data = sub["data"]
        size = sum(f["size"] for f in data)
        why: int | str
        if size > MEASURE_DATA_MAX:
            why = f"its data, {size >> 20} MiB, is more than the {MEASURE_DATA_MAX >> 20} MiB a check stages"
        else:
            try:
                module = b"".join(self.files.read(bot_key(account, sub["wasm"]["sha256"])))
                with tempfile.TemporaryDirectory(prefix="obgl-measure-") as folder:
                    for f in data:
                        path = os.path.join(folder, *f["path"].split("/"))
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with open(path, "wb") as out:
                            for piece in self.files.read(bot_key(account, f["sha256"])):
                                out.write(piece)
                    why = self.measure(module, folder if data else None)
            except BotRefused as refused:
                log.info("submission %s: refused at the check (it would not start, or ran out of memory)", sid)
                return {"refused": str(refused).splitlines()}
            except subprocess.TimeoutExpired:
                log.warning("submission %s: its memory measurement timed out", sid)
                why = "its measurement timed out"
            except Exception:
                log.exception("submission %s: its memory could not be measured", sid)
                why = "the league could not measure it"
        if isinstance(why, int):
            log.info("submission %s: bot memory measured, %d MiB", sid, why >> 20)
            return {"memory_bytes": why}
        log.info("submission %s: bot memory unmeasured: %s", sid, why)
        return {"memory_unmeasured": why}

    def _native(self, account: str, sid: str, sub: dict) -> None:
        """Compile a checked module to its native artifact and keep it at
        native_key, beside the module: a session job then loads the coach's
        bot from it rather than compiling it (several seconds on one vCPU).
        Only the league writes there. An artifact already there is kept if
        it is the one this checker makes (its header, the module's sha and
        the wasmtime and target, says so), and replaced if not (made by an
        older wasmtime): so resubmitting the same module after an upgrade
        refreshes it. A module that cannot be made one is logged, and filed
        all the same: its sessions compile it."""
        if self.precompile is None:
            return
        sha = sub["wasm"]["sha256"]
        key = native_key(account, sha)
        try:
            artifact = self.precompile(b"".join(self.files.read(bot_key(account, sha))))
            if self.files.size(key) is not None:
                if _native_key_lines(b"".join(self.files.read(key))) == _native_key_lines(artifact):
                    return  # made when this module was checked before, by this wasmtime
                log.info("submission %s: its native artifact was made by another wasmtime or for another target; made again", sid)
                self.files.delete(key)
            if self.files.create(key, artifact):
                log.info("submission %s: native artifact made, %d KiB", sid, len(artifact) >> 10)
        except Exception:
            log.exception("submission %s: no native artifact was made; its sessions compile it", sid)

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
    """The division a submission asks for (division_pool.DIVISIONS; League if it
    names none), or Refused."""
    division = body.get("division", division_pool.LEAGUE)
    if division not in division_pool.DIVISIONS:
        raise Refused(400, ["division: " + ", ".join(division_pool.DIVISIONS[:-1]) + " or " + division_pool.DIVISIONS[-1]])
    return division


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


class _Redraw(Exception):
    """The account's versions changed between drawing a version's session and filing it."""


def _clean_path(path: str) -> bool:
    parts = path.split("/")
    return all(p and p not in (".", "..") and not p.startswith(".") and "\\" not in p and "\0" not in p for p in parts)
