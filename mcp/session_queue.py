"""session_queue.py: queue a session, to be run in waves.

SessionQueue.add() draws the session's plan with the Go sessionplan
command (poker/arena/session/cmd/sessionplan), so the plan is drawn by the
same code the waves check it with and its sha is the sha of Go's own bytes.
It then files, in one store transaction,

    store "session-secrets"   {secret, plan_sha, owner, open}: read only by
                              the session worker, to check the session's messages
    store "sessions"          the session's index, {owner, state "queued",
                              plan, plan_sha, queued_at, size, price, pool (the pool's
                              name, division_pool.POOLS; plan.pool is its seats),
                              division (the challenger's), seats (each coach's
                              version by its plan name: account, bot, version),
                              left_out (if any: coaches' versions drawn, left out)}
    store "account-sessions"  the owner's session ids, newest first, and
                              each one's queued_at (queued: by id); a
                              defending coach's too (a Lightweight session
                              whose plan seats its versions)
    store "session-sweep"     the sessions open, for the sweep (session_sweep.py)
    store "credits"           the owner's balance, less the session's price
                              (credits.py); a balance short of it files nothing
                              and add() refuses with NotEnoughCredits
    store "session-progress"  its progress and first wave (session_open.PROGRESS)

then writes its run request and secret to the run bucket and starts its
first wave (session_run.py). The run request is one JSON object,

    {"v": 1, "plan": <the plan>, "plan_sha": "<64 hex>",
     "modules": {"<module sha>": "gs://..."},
     "data": {"<data sha>": {"<path in the data folder>": "gs://..."}},
     "native": {"<the challenger's module sha>": "gs://..."}}

(native: where the league keeps the artifact it compiled of the
challenger's module when it checked it, if it made one; a wave loads the
challenger's bot from that rather than compiling it.) If the run request
can't be written, the session is marked failed and its owner given its
price back, and add() raises; a first wave that does not start is the
scheduler's to see.

The env (queue_from_env):

    OBGL_SESSION_RUN_BUCKET   the run bucket, and OBGL_SESSION_WAVES,
                              projects/<project>/locations/<region> where the
                              wave jobs are (session_run.runner_from_env).
                              Unset: no sessions are queued here.
    OBGL_SESSIONPLAN          the sessionplan binary (the image sets it)
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import subprocess
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

import anyio.to_thread

import credits
import division_pool
import session_open
import session_run
import session_sweep
from oauth.store import AuthStore

log = logging.getLogger("obgl.sessions")

SECRETS, SESSIONS, ACCOUNTS = "session-secrets", "sessions", "account-sessions"
SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")  # as sessionplan and session_dir have it
SHA = re.compile(r"[0-9a-f]{64}")
GS = re.compile(r"gs://[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]/\S*")


class QueueError(ValueError):
    """A session add() refuses: the id is taken, or a seat is not one the job could fetch."""


class Conflict(QueueError):
    """A repeated request that names a session filed for something else."""

    status = 409


def _seats(owner: str, challenger: Seat, pool: Sequence[Seat]) -> dict[str, dict]:
    """The index's `seats`: each coach's version in the session, by its
    name in the plan -> its account, bot and version (the boards' rows;
    the plan has a version's label, "mybot v2 #2", not which bot it is).
    The challenger is the owner's; a house bot is not in it."""
    out = {s.name: {"account": s.account, "bot": s.bot, "version": s.version} for s in pool if s.account}
    if challenger.bot:
        out[challenger.name] = {"account": owner, "bot": challenger.bot, "version": challenger.version}
    return out


def _repeated(filed: dict, owner: str, challenger: Seat, size: int) -> dict:
    """The index of a session a repeated request finds filed: refused
    unless it is the owner's, for the same challenger: its name (the bot's
    name and version, "mybot v2"), module and data; and of the same size
    (one filed before sessions had sizes is of the default). So another
    version is refused even when its files are the same as the first's,
    and a retry never changes what was bought. (A version's division, and so
    the session's pool, is fixed when it is filed: the same version is
    the same pool.)"""
    was, now = filed["plan"].get("challenger", {}), challenger.entrant()
    if (filed.get("owner") != owner or any(was.get(k, "") != now.get(k, "") for k in ("name", "module_sha", "data_sha"))
            or filed.get("size", credits.DEFAULT_SIZE) != size):
        raise Conflict("that request already started a different session: start this one as a new request")
    return filed


class NoTableFits(QueueError):
    """Not one table of the session fits a machine within its budget (its
    bots' data or memory): its text says so."""

    def __init__(self) -> None:
        super().__init__("not one table of this session fits a machine within its budget")


class NotEnoughCredits(QueueError):
    """The owner's balance is short of a session's price: its text says so, for them."""

    status = 402  # Payment Required: the routes answer a QueueError with its status, 400 by default


@dataclass(frozen=True)
class Seat:
    """A bot for a session: its name at the table, its module's sha and
    where the job fetches it, its data's sha (DataSHA), files and size, if
    it has data (each file's path in its data folder -> where the job
    fetches it), and the most memory it has been seen to use (0: never
    measured), from which a defender's reservation is made; and, for the
    challenger only, where the league keeps the native artifact it compiled
    of its module (bot_files.native_key; "": none, it is compiled)."""

    name: str
    module_sha: str
    module_url: str
    data_sha: str = ""
    data_files: Mapping[str, str] = field(default_factory=dict)
    data_bytes: int = 0
    peak_bytes: int = 0
    native_url: str = ""
    # A coach's version defending (the Lightweight pool): its account and
    # version number; a house bot has neither.
    account: str = ""
    version: int = 0
    # A coach's version (challenger or defender): its bot's name, of which
    # it is `version`; "" for a house bot. Not in the plan: the index's
    # `seats` (SessionQueue.prepare).
    bot: str = ""
    # The challenger's division (division_pool.DIVISIONS), whose pool the
    # session draws from; a defender's is not used.
    division: str = division_pool.BEGINNER

    def entrant(self) -> dict:
        e = {"name": self.name, "module_sha": self.module_sha, "peak_bytes": self.peak_bytes}
        e |= {"data_sha": self.data_sha, "data_bytes": self.data_bytes} if self.data_sha else {}
        return e | ({"account": self.account, "version": self.version} if self.account else {})


Planner = Callable[[dict], bytes]  # a plan request -> the plan's JSON, as Go wrote it


class GoPlanner:
    """sessionplan: the request on stdin, the plan's JSON on stdout, 1 and
    the reason on stderr for a request it refuses (QueueError); any other
    ending is the command's own failure."""

    def __init__(self, command: str, timeout: float = 30) -> None:
        self.command, self.timeout = command, timeout

    def __call__(self, request: dict) -> bytes:
        done = subprocess.run([self.command], input=json.dumps(request).encode(), capture_output=True, timeout=self.timeout)
        reason = done.stderr.decode(errors="replace").strip()
        if done.returncode == 1 and reason:
            raise QueueError(reason)
        if done.returncode != 0 or not done.stdout:
            raise RuntimeError(f"sessionplan failed (exit {done.returncode}): {reason[-500:]}")
        return done.stdout


def _locations(seats: Sequence[Seat]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """The plan message's modules and data: each module sha's one location,
    and each data sha's files, path -> location; for a sha two seats share,
    the first seat's."""
    modules: dict[str, str] = {}
    data: dict[str, dict[str, str]] = {}
    for s in seats:
        if not SHA.fullmatch(s.module_sha) or not GS.fullmatch(s.module_url):
            raise QueueError(f"{s.name!r}: a module is a sha (64 lowercase hex) and a gs:// path")
        if bool(s.data_sha) != bool(s.data_files) or (s.data_sha and not SHA.fullmatch(s.data_sha)):
            raise QueueError(f"{s.name!r}: data is a sha and its files, both or neither")
        for path, url in s.data_files.items():
            if not _inside(path) or not GS.fullmatch(url):
                raise QueueError(f"{s.name!r}: a data file is a path inside its folder and a gs:// path: {path!r} {url!r}")
        # The same sha is the same bytes wherever they are kept (the job
        # checks every file against its sha): the first seat's places are
        # used. Data under one sha must still be the same files.
        modules.setdefault(s.module_sha, s.module_url)
        if s.data_sha and set(data.setdefault(s.data_sha, dict(s.data_files))) != set(s.data_files):
            raise QueueError(f"{s.name!r}: data {s.data_sha} is given as two different sets of files")
    return modules, data


def data_sha(files: Iterable[Mapping]) -> str:
    """A bot's data's sha (session.DataSHA) from its files' paths, sizes
    and sha256s alone ({path, size, sha256}, as a submission declares them):
    the SHA-256 of a line "<path>\\0<size>\\0<sha256>\\n" per file, in path order."""
    h = hashlib.sha256()
    for f in sorted(files, key=lambda f: f["path"].encode()):
        h.update(f"{f['path']}\0{f['size']}\0{f['sha256']}\n".encode())
    return h.hexdigest()


def _inside(path: str) -> bool:
    """Whether path names a file inside a folder: slash-separated and
    relative, with no empty, "." or ".." element (as Go's fs.ValidPath
    has it, which the job checks too) and no backslash."""
    return path != "" and all(p not in ("", ".", "..") for p in path.split("/")) and "\\" not in path


@dataclass(frozen=True)
class Filing:
    """A session drawn and ready to file (SessionQueue.prepare): the
    records its transaction reads and writes (keys), the writes that file
    it given those records as read (write: it raises NotEnoughCredits if
    the owner's balance is short of its price, QueueError if the id is
    taken; None: a repeated request found it filed), and what is done
    once that transaction has committed (finish: its run request filed
    and first wave started), which answers its
    index. A transaction that files more with it calls write inside its
    own and merges the writes; nothing outside the store is touched
    before finish. No keys: a repeated request answered from the store,
    with nothing to file."""

    sid: str
    keys: list
    write: Callable[[Mapping], dict | None]
    finish: Callable[[], Awaitable[dict]]


class SessionQueue:
    def __init__(self, store: AuthStore, planner: Planner, runner: session_run.Runner, clock: Callable[[], float] = time.time,
                 secret: Callable[[], str] = lambda: secrets.token_hex(32)) -> None:
        """Its sessions are open ones, run in waves by runner (session_run.py)."""
        self.store, self.planner, self.runner, self.clock, self.secret = store, planner, runner, clock, secret

    async def add(self, owner: str, challenger: Seat, pool: Sequence[Seat],
                  session_id: str | None = None, seed: int = 0, repeat: bool = False,
                  size: int = credits.DEFAULT_SIZE, left_out: Sequence[str] = ()) -> dict:
        """Queue a session: prepare() it, then commit() it, on its own."""
        return await self.commit(await self.prepare(owner, challenger, pool, session_id, seed, repeat,
                                                    size, left_out))

    async def commit(self, filing: Filing) -> dict:
        """File a prepared session in a transaction of its own, then
        finish it (Filing): its index record."""
        if filing.keys:
            await self.store.transact(filing.keys, filing.write)
        return await filing.finish()

    async def prepare(self, owner: str, challenger: Seat, pool: Sequence[Seat],
                      session_id: str | None = None, seed: int = 0, repeat: bool = False,
                      size: int = credits.DEFAULT_SIZE, left_out: Sequence[str] = ()) -> Filing:
        """A session drawn and ready to file (Filing): a transaction files
        it (commit(), or one that files more with it: bots.Bots.check
        files a submitted version and its session in one), then it is
        finished. What follows is what commit() does with it.

        Queue a session for `owner`'s `challenger` against defenders
        drawn from `pool`, its tables and hands the scheduler's
        (session_run.py): its index record as filed.
        The session draws from its challenger's division's pool
        (division_pool.pool_of), as the index records. In Lightweight
        the pool's coaches' versions (seats with an account; none of the
        owner's) come first in it, and fill the chairs before the house
        bots after them, one version a coach at a table (the plan's league,
        session.DrawLeague). left_out: the
        names of coaches' versions drawn but left out (no table fit a
        machine with them), as the index records.
        size: the hands it aims for, one of credits.SIZES. The owner pays the size's
        price for it, in the transaction that files it.
        Raises QueueError for a request it refuses (the id is taken, a seat
        cannot be fetched, the plan refuses it; NotEnoughCredits, the
        owner's balance is short of the price), RuntimeError if its run
        request could not be written (the session is then marked failed and
        its price given back).
        repeat: a request that may come more than once (a retry, a second
        click). If session_id is already filed, for this owner and this
        challenger, that session's index is returned as it is now: nothing
        is filed, started or charged. Two such requests at once file one
        session, in the transaction; the other finds it there. Filed for
        another owner, another challenger or another size, it is refused (409)."""
        sid = session_id or f"s-{secrets.token_hex(8)}"
        if not SESSION_ID.fullmatch(sid):
            raise QueueError(f"a session id is 1 to 100 of A-Z a-z 0-9 . _ -, starting with a letter or digit: {sid!r}")
        if not owner:
            raise QueueError("a session needs its owner's account")
        if type(size) is not int or size not in credits.SIZES:  # not True, not 100000.0
            raise QueueError("a session's size is " + " or ".join(f"{n:,}" for n in credits.SIZES) + " hands")
        if challenger.division not in division_pool.DIVISIONS:
            raise QueueError("a challenger's division is " + ", ".join(division_pool.DIVISIONS))
        pool_name = division_pool.pool_of(challenger.division)
        league = next((i for i, s in enumerate(pool) if not s.account), len(pool))
        if any(s.account for s in pool[league:]):
            raise QueueError("a pool's coaches' versions come before its house bots")
        if league and pool_name != division_pool.LIGHTWEIGHT:
            raise QueueError("only a Lightweight session seats coaches' versions")
        price = credits.SIZES[size]
        if repeat:  # a plain retry: answered before any planning
            filed = await self.store.get(SESSIONS, sid)
            if filed is not None:
                answer = _repeated(filed, owner, challenger, size)
                return Filing(sid, [], lambda got: None, self._answer(answer))
        modules, data = _locations([*pool, challenger])  # a sha the house has: fetched from the house's copy
        if any(s.native_url for s in pool) or (challenger.native_url and not GS.fullmatch(challenger.native_url)):
            raise QueueError("only the challenger's module has an artifact of the league's, at a gs:// path")
        native = {challenger.module_sha: challenger.native_url} if challenger.native_url else {}
        # An open plan: the scheduler decides its tables and hands (session_run.py).
        request = {"session": sid, "owner": owner, "open": True, "tables": 0, "memory_bytes": 0, "hands": 0,
                   "seed": str(seed), "challenger": challenger.entrant(), "pool": [s.entrant() for s in pool]}
        if league:
            request["league"] = league
        plan_bytes = await anyio.to_thread.run_sync(self.planner, request)
        plan_sha = hashlib.sha256(plan_bytes).hexdigest()
        plan = json.loads(plan_bytes)
        if plan.get("session") != sid or plan.get("owner") != owner:
            raise RuntimeError(f"sessionplan answered for session {plan.get('session')!r}, owner {plan.get('owner')!r}")
        secret = self.secret()
        index = {"owner": owner, "state": "queued", "plan": plan, "plan_sha": plan_sha, "queued_at": self.clock(),
                 "size": size, "price": price, "pool": pool_name, "division": challenger.division,
                 "seats": _seats(owner, challenger, pool)} | ({"left_out": list(left_out)} if left_out else {})
        defending = sorted({e["account"] for e in plan["pool"] if e.get("account")})  # its coaches' lists get it too
        keys = [(SECRETS, sid), (SESSIONS, sid), (ACCOUNTS, owner), (session_sweep.KIND, session_sweep.OPEN),
                (credits.KIND, owner), *((ACCOUNTS, a) for a in defending)]
        sizes = {s.data_sha: s.data_bytes for s in [*pool, challenger] if s.data_sha}
        progress = self.runner.first(plan, sizes, index["queued_at"], size)
        if progress is None:
            raise NoTableFits()
        keys.append((session_open.PROGRESS, sid))

        found: list[dict] = []  # set when a repeat finds the session filed meanwhile

        def write(got):
            found.clear()  # the transaction may run this again
            if repeat and got[(SESSIONS, sid)] is not None:
                found.append(_repeated(got[(SESSIONS, sid)], owner, challenger, size))
                return None
            if got[(SESSIONS, sid)] is not None or got[(SECRETS, sid)] is not None:
                raise QueueError(f"session {sid} is already queued")
            paid = credits.charged(got[(credits.KIND, owner)], index["queued_at"], price)
            if paid is None:
                raise NotEnoughCredits(credits.short(got[(credits.KIND, owner)], price))
            mine = got[(ACCOUNTS, owner)] or {}
            out = {(credits.KIND, owner): paid,
                   (SECRETS, sid): {"secret": secret, "plan_sha": plan_sha, "owner": owner, "open": True},
                   (SESSIONS, sid): index, (ACCOUNTS, owner): {
                       "ids": [sid, *mine.get("ids", [])], "queued": {**mine.get("queued", {}), sid: index["queued_at"]}},
                   (session_sweep.KIND, session_sweep.OPEN): session_sweep.opened(got[(session_sweep.KIND, session_sweep.OPEN)],
                                                                                 sid, index["queued_at"])}
            if got[(session_open.PROGRESS, sid)] is not None:
                raise QueueError(f"session {sid} is already queued")
            out[(session_open.PROGRESS, sid)] = progress
            for a in defending:  # a defense session: its versions' seats are in the plan (session_dir.seats)
                theirs = got[(ACCOUNTS, a)] or {}
                out[(ACCOUNTS, a)] = {**theirs, "ids": [sid, *theirs.get("ids", [])],
                                      "queued": {**theirs.get("queued", {}), sid: index["queued_at"]}}
            return out


        async def finish() -> dict:
            if found:
                return found[0]
            await self._begin(sid, owner, plan, plan_sha, secret, modules, data, native, progress)
            return index

        return Filing(sid, keys, write, finish)

    @staticmethod
    def _answer(index: dict) -> Callable[[], Awaitable[dict]]:
        async def answer() -> dict:
            return index
        return answer

    async def _unqueue(self, sid: str, owner: str) -> None:
        """As the session worker gives a session up: failed, with no
        result; only if it is still queued. It never ran (its first wave was
        never started), so its owner has its price back, in the same
        transaction."""
        at = self.clock()

        def unqueue(got):
            ix = got[(SESSIONS, sid)]
            if ix is None or ix.get("state") != "queued":
                return None
            back = credits.refunded(got[(credits.KIND, owner)], credits.paid(ix))
            if back is None:  # the balance was deleted (the account is going): no refund
                return {(SESSIONS, sid): {**ix, "state": "failed", "updated": at}}
            return {(SESSIONS, sid): {**ix, "state": "failed", "updated": at, "refunded": credits.paid(ix)},
                    (credits.KIND, owner): back}

        if await self.store.transact([(SESSIONS, sid), (credits.KIND, owner)], unqueue):
            await session_sweep.drop(self.store, sid)

    async def _begin(self, sid: str, owner: str, plan: dict, plan_sha: str, secret: str, modules: dict, data: dict,
                     native: dict, progress: dict) -> None:
        """An open session filed: its run request and secret in the run
        bucket, then its first wave started. If the files can't be
        written, it is given up and its price given back, and this raises;
        a first wave that does not start is the scheduler's to see (the
        session stops as start_failed, and its price is given back)."""
        request = json.dumps({"v": 1, "plan": plan, "plan_sha": plan_sha, "modules": modules, "data": data, "native": native},
                             separators=(",", ":")).encode()
        try:
            await self.runner.files(sid, request, secret)
        except Exception as e:
            log.exception("session %s queued, but its run request was not filed", sid)
            await self._unqueue(sid, owner)
            raise RuntimeError(f"session {sid}: its run request was not filed: {e}") from e
        log.info("session %s queued for %s: open, plan %s, first wave %d tables", sid, owner, plan_sha[:12],
                 progress["launches"][0]["tables"])
        await self.runner.launch(sid, progress["launches"][0])


def queue_from_env(env: Mapping[str, str], store: AuthStore | None) -> SessionQueue | None:
    """The queue the env names, or None if sessions are off. Raises if it
    is half set. Sessions are on with OBGL_SESSION_RUN_BUCKET (the run
    bucket) and OBGL_SESSION_WAVES (projects/<project>/locations/<region>,
    where the wave jobs are): run in waves (session_run.py). They need
    OBGL_SESSIONPLAN and sign-in. The variables of sessions published to
    a topic for one job (OBGL_SESSION_PLANS_TOPIC, OBGL_SESSION_JOB) are
    refused: that path is gone, and a service still set for it should not
    start as if sessions were off. (OBGL_SESSION_MEMORY is not among them:
    a wave's tasks are given it, with another meaning, session_jobs.)"""
    old = [v for v in FIXED_ENV if env.get(v)]
    if old:
        raise ValueError(f"{', '.join(old)}: sessions are no longer published to a topic for one job; they run in "
                         "waves (OBGL_SESSION_RUN_BUCKET, OBGL_SESSION_WAVES)")
    runner = session_run.runner_from_env(env, store)
    if runner is None:
        return None
    if store is None:
        raise ValueError("OBGL_SESSION_RUN_BUCKET needs sign-in (OBGL_PUBLIC_URL): a session is filed under its owner")
    command = env.get("OBGL_SESSIONPLAN", "")
    if not command:
        raise ValueError("OBGL_SESSION_RUN_BUCKET is set but OBGL_SESSIONPLAN is not: the server cannot draw a plan")
    return SessionQueue(store, GoPlanner(command), runner)


FIXED_ENV = ("OBGL_SESSION_PLANS_TOPIC", "OBGL_SESSION_JOB")  # queue_from_env refuses them
