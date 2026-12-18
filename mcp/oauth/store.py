"""Where the OAuth server keeps its records, behind one small interface.

Everything the authorization server must remember across requests (and,
with a durable backend, across restarts) is a JSON object filed under a
*kind* and a key:

    clients   registered OAuth clients (dynamic client registration), by client_id
    pending   sign-ins in progress (between /authorize and the user's choice), by request id
    codes     authorization codes, by sha256 of the code
    access    access tokens, by sha256 of the token
    refresh   refresh tokens, by sha256 of the token
    accounts  provider + provider user id + display name, by account id
    table-sessions  who owns a table session, by table session id
    watch-tokens    a table session's old watch token -> the session, by sha256 of the token
                    (no longer made; kept so account deletion finds the old ones)
    account-tables  an account's table sessions, newest first, by account id
                    (the newest is the account's one table)
    (the last three were the heads-up table's: no longer written; kept so account deletion finds them)
    program-tokens    a program token -> its account, by sha256 of the token
    account-programs  an account's program tokens (ids, labels; never the tokens), by account id
    program-usage     when a program token was last used, by token id
    (the last three belong to mcp/programs.py)
    submit-keys       a submit key -> its account, by sha256 of the key (mcp/submit_keys.py)
    bot-submissions   a bot submission: its files, its state, by submission id
    account-bots      an account's bot versions, its open submission and the one being checked, by account id
    finalize-queue    the submissions waiting to be checked, in order (one record, key "queue")
    (the last three belong to mcp/bots.py)
    ranked-tables     a ranked table of a submitted bot: its state, its result, by table id
    account-ranked    an account's ranked tables, by account id
    ranked-queue      the tables waiting or playing, in order (one record, key "queue")
    account-badges    the badges an account's ranked tables earned, by account id
    (the last four are from ranked tables, which the league no longer plays: kept, read by no one,
    deleted with their account: deploy/cloudrun/delete_account.py)
    signin-allowlist  the accounts that may sign in, when the allowlist is on (one record, key "list";
                      oauth/allowlist.py)
    session-secrets   a queued session's secret and plan sha, by session id: read only by the
                      session worker, to check the session's messages
    sessions          a session's index: owner, state, plan, its tables' latest records, its
                      hand-log chunks filed, result, by session id
    account-sessions  an account's session ids, newest first, by account id
    (the last three: made by SessionQueue; filed into by session_worker.py, read by session_store.py)
    session-sweep     the sessions not yet done or failed (one record, key "open"): added by
                      SessionQueue, dropped by what finishes one, swept by session_sweep.py
    session-tables    an open session's table: its latest record and hand-log chunks filed,
                      by "<session id>.<table>"
    session-progress  an open session's tables started and the scheduler's decisions, by
                      session id (the last two: mcp/session_open.py)
    division-pool     a pool: the League versions its sessions draw defenders from,
                      the last week's (one record, key "lightweight"; mcp/division_pool.py)

Bearer secrets (codes, tokens) are filed by their sha256, never in the
clear, so a copy of the store is not a copy of anyone's tokens. (Registered
clients' secrets are the exception: the SDK's ClientAuthenticator compares
`client_secret` as stored, so it is kept as issued.)

A record with an "expires_at" field (unix seconds) is the caller's to
expire: the provider checks it on read. Stores may drop expired records
whenever convenient (FileStore does on load; FirestoreStore by TTL policy,
and it reads an expired record as absent).

Backends: MemoryStore (tests; a bare local run), FileStore (one JSON file,
rewritten atomically on every change: survives a restart on the same
disk, one process only), FirestoreStore (Cloud Run: durable, shared by
every instance). `store_from_env` picks one.
"""

from __future__ import annotations

import asyncio
import copy
import datetime
import json
import logging
import os
import random
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

KINDS = (
    "clients", "pending", "codes", "access", "refresh", "accounts",
    "table-sessions", "watch-tokens", "account-tables",
    "program-tokens", "account-programs", "program-usage", "submit-keys",
    "bot-submissions", "account-bots", "finalize-queue",
    "ranked-tables", "account-ranked", "ranked-queue",
    "account-badges",
    "signin-allowlist",
    "session-secrets", "sessions", "account-sessions", "session-sweep", "session-tables", "session-progress", "bot-peaks",
    "division-pool", "board-log", "board",
    "credits", "credits-reward",
    "feedback", "feedback-rate",
    "live-tables", "live-seats", "ring-visitor-rate", "ring-input",
)

# The kinds that may be read whole (scan): the boards' standings, one
# small record a version, read together to rank them.
SCANNABLE = ("board",)

Record = dict[str, Any]
Key = tuple[str, str]  # (kind, key): one record

log = logging.getLogger("obgl.store")


class AuthStore(Protocol):
    async def get(self, kind: str, key: str) -> Record | None:
        """The record, or None. The caller gets its own copy."""
        ...

    async def put(self, kind: str, key: str, value: Record) -> None:
        """Create or replace."""
        ...

    async def delete(self, kind: str, key: str) -> None:
        """Remove if present; no error if not."""
        ...

    async def take(self, kind: str, key: str) -> Record | None:
        """Get and delete in one step, so a single-use record (an
        authorization code, a refresh token being rotated) can be
        redeemed at most once even under concurrent requests."""
        ...

    async def update(self, kind: str, key: str, change: Callable[[Record | None], Record | None]) -> Record | None:
        """Read, change and write one record as one step: `change` gets
        the record (its own copy) or None, and returns the record to file,
        or None to leave the store as it is. Under concurrent updates, from
        any process, none is lost: a backend that cannot hold a lock runs
        `change` again on what the other wrote. So `change` must do
        nothing but compute. Returns what was filed (or None)."""
        ...

    async def scan(self, kind: str) -> dict[str, Record]:
        """Every record of a kind, by key (each the caller's own copy). Only
        for a kind in SCANNABLE: a whole kind is read at once, so only one
        meant to be read whole (the boards' standings) may be."""
        ...

    async def transact(self, keys: Sequence[Key],
                       change: Callable[[dict[Key, Record | None]], Mapping[Key, Record] | None]) -> Mapping[Key, Record]:
        """update() over several records at once: `change` gets each of
        `keys`' records (its own copy, or None) and returns the records to
        file, each under one of `keys` (one not named is left as it is), or
        None to file nothing. All of them are filed or none is: a failure
        part way (the process, the store) leaves every record as it was.
        Under concurrent writers `change` may run again on what they wrote,
        so it must do nothing but compute (it may raise, which files
        nothing and raises to the caller). Returns what was filed."""
        ...


def _writes(keys: Sequence[Key], writes: Mapping[Key, Record] | None) -> dict[Key, Record]:
    """A transaction's writes, checked: each under a key it read."""
    writes = dict(writes or {})
    stray = [k for k in writes if k not in keys]
    if stray:
        raise ValueError(f"a transaction may write only what it read: {stray!r}")
    return writes


def _check_kind(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"unknown record kind {kind!r}")


def _check_scannable(kind: str) -> None:
    _check_kind(kind)
    if kind not in SCANNABLE:
        raise ValueError(f"record kind {kind!r} is not read whole")


class MemoryStore:
    """In-process dicts. Lost when the process exits. Every method body
    runs without an await, so on one event loop each call is atomic."""

    def __init__(self) -> None:
        self._data: dict[str, dict[str, Record]] = {kind: {} for kind in KINDS}

    async def get(self, kind: str, key: str) -> Record | None:
        _check_kind(kind)
        _check_doc_id(key)
        value = self._data[kind].get(key)
        return copy.deepcopy(value) if value is not None else None

    async def scan(self, kind: str) -> dict[str, Record]:
        _check_scannable(kind)
        return {k: copy.deepcopy(v) for k, v in self._data[kind].items()}

    async def put(self, kind: str, key: str, value: Record) -> None:
        _check_kind(kind)
        _check_doc_id(key)
        self._data[kind][key] = copy.deepcopy(value)
        self._changed()

    async def delete(self, kind: str, key: str) -> None:
        _check_kind(kind)
        _check_doc_id(key)
        if self._data[kind].pop(key, None) is not None:
            self._changed()

    async def take(self, kind: str, key: str) -> Record | None:
        _check_kind(kind)
        _check_doc_id(key)
        value = self._data[kind].pop(key, None)
        if value is not None:
            self._changed()
        return value

    async def update(self, kind: str, key: str, change: Callable[[Record | None], Record | None]) -> Record | None:
        _check_kind(kind)
        _check_doc_id(key)
        value = change(copy.deepcopy(self._data[kind].get(key)))
        if value is not None:
            self._data[kind][key] = copy.deepcopy(value)
            self._changed()
        return value

    async def transact(self, keys: Sequence[Key],
                       change: Callable[[dict[Key, Record | None]], Mapping[Key, Record] | None]) -> Mapping[Key, Record]:
        for kind, key in keys:
            _check_kind(kind)
            _check_doc_id(key)
        writes = _writes(keys, change({(kind, key): copy.deepcopy(self._data[kind].get(key)) for kind, key in keys}))
        if not writes:
            return {}
        before = {k: self._data[k[0]].get(k[1]) for k in writes}
        try:
            for (kind, key), value in writes.items():
                self._write(kind, key, copy.deepcopy(value))
            self._changed()
        except BaseException:
            for (kind, key), value in before.items():  # none of it, in memory as on disk
                if value is None:
                    self._data[kind].pop(key, None)
                else:
                    self._data[kind][key] = value
            raise
        return writes

    def _write(self, kind: str, key: str, value: Record) -> None:
        """One record of a transaction (a seam for the tests' injected failures)."""
        self._data[kind][key] = value

    def _changed(self) -> None:
        """Hook for FileStore; nothing to do in memory."""


class FileStore(MemoryStore):
    """MemoryStore plus one JSON file holding all of it, rewritten after
    every change (write to a temp file in the same directory, fsync,
    os.replace): a crash leaves the old file or the new one, never half
    of either. Mode 0600. Fine for one process and the record counts of
    a play-money service; not for several processes sharing one file
    (each would overwrite the others' changes).
    Expired records are dropped when the file is loaded."""

    def __init__(self, path: str) -> None:
        super().__init__()
        self.path = path
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                loaded = json.load(f)
            now = time.time()
            for kind in KINDS:
                for key, value in loaded.get(kind, {}).items():
                    expires_at = value.get("expires_at")
                    if expires_at is None or expires_at >= now:
                        self._data[kind][key] = value
        else:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def _changed(self) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".oauth-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._data, f, separators=(",", ":"))
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise


class FirestoreStore:
    """Firestore (native mode): the durable store for Cloud Run, shared by
    every instance, so a cold start or a second instance signs no one out.

    Layout: one collection per kind, `oauth_<kind>` (`oauth_codes`,
    `oauth_table-sessions`, ...); document id = the key. Each document has
    two fields:

        record      the record, JSON-encoded (a string), so it reads back
                    exactly as written -- the same round trip FileStore
                    makes, with none of Firestore's own type rules (no
                    nested arrays, ints vs floats) in the way
        expires_at  a Timestamp, present only when the record has an
                    "expires_at": the field a Firestore TTL policy on each
                    collection deletes by (CLOUDRUN.md, OAuth, Storage)

    TTL deletion is lazy (typically within a day of expiry), so reads also
    treat a record past its expires_at as absent.

    `take` reads the document, then deletes it with a precondition: only
    if it is unchanged since that read (its update time). Of concurrent
    takers exactly one delete succeeds; the others' preconditions fail and
    they read again, finding nothing.

    The project comes from the argument (store_from_env passes
    GOOGLE_CLOUD_PROJECT), else Application Default Credentials (on Cloud Run: the service's own
    project). With FIRESTORE_EMULATOR_HOST set, the client talks to that
    emulator instead, without credentials.

    The async client's gRPC channel belongs to the event loop it was made
    on, so the client is made on first use and remade if the loop changes
    (pytest gives each test its own loop; the server has one)."""

    def __init__(self, project: str | None = None) -> None:
        # Imported here, not at the top: the Google client (gRPC and all)
        # loads only in a process that uses Firestore, not in stdio runs
        # or the memory/file-store tests.
        from google.cloud import firestore

        self._firestore = firestore
        self.project = project or _adc_project()
        if not self.project:
            raise ValueError(
                "OBGL_AUTH_STORE=firestore: no Google Cloud project "
                "(set GOOGLE_CLOUD_PROJECT, or run where Application Default Credentials name one)"
            )
        self._client = None
        self._loop = None

    def _db(self):
        loop = asyncio.get_running_loop()
        if self._client is None or self._loop is not loop:
            self._client = self._firestore.AsyncClient(project=self.project)
            self._loop = loop
        return self._client

    def _doc(self, kind: str, key: str):
        _check_kind(kind)
        _check_doc_id(key)
        return self._db().collection(f"oauth_{kind}").document(key)

    @staticmethod
    def _live(snapshot) -> Record | None:
        if not snapshot.exists:
            return None
        value = json.loads(snapshot.get("record"))
        expires_at = value.get("expires_at")
        if expires_at is not None and expires_at < time.time():
            return None
        return value

    async def _read(self, ref):
        """ref's snapshot, read again (READ_TRIES in all, a longer pause
        each time) when Firestore answers UNAVAILABLE: a dropped channel
        (an idle instance's connection reset) that the next read
        reconnects. A read changes nothing, so it is safe to repeat; any
        other error (a try past READ_TIMEOUT: TimeoutError), or the last
        UNAVAILABLE, is raised. At most READ_TRIES x READ_TIMEOUT + the
        pauses (0.6 s): 15.6 s."""
        from google.api_core import exceptions

        for attempt in range(1, READ_TRIES + 1):
            try:
                # This loop is the read's only retry (retry=None: the client's
                # own default would retry for up to 300 s under it), and each
                # try, the stream's answer included, has READ_TIMEOUT.
                return await asyncio.wait_for(ref.get(retry=None, timeout=READ_TIMEOUT), READ_TIMEOUT)
            except exceptions.ServiceUnavailable:
                if attempt == READ_TRIES:
                    raise
                log.warning("firestore read of %s unavailable (try %d of %d); reading again", ref.path, attempt, READ_TRIES)
                await asyncio.sleep(READ_PAUSE * attempt)

    async def get(self, kind: str, key: str) -> Record | None:
        return self._live(await self._read(self._doc(kind, key)))

    async def scan(self, kind: str) -> dict[str, Record]:
        """The kind's documents, streamed, in SCAN_TIMEOUT all told (a
        TimeoutError past it); not retried: a caller reads again later."""
        _check_scannable(kind)

        async def read() -> dict[str, Record]:
            out = {}
            async for snap in self._db().collection(f"oauth_{kind}").stream(retry=None, timeout=SCAN_TIMEOUT):
                value = self._live(snap)
                if value is not None:
                    out[snap.id] = value
            return out

        return await asyncio.wait_for(read(), SCAN_TIMEOUT)

    def _body(self, value: Record) -> dict[str, Any]:
        body: dict[str, Any] = {"record": json.dumps(value, separators=(",", ":"))}
        expires_at = value.get("expires_at")
        if expires_at is not None:
            body["expires_at"] = datetime.datetime.fromtimestamp(expires_at, tz=datetime.timezone.utc)
        return body

    async def put(self, kind: str, key: str, value: Record) -> None:
        await self._doc(kind, key).set(self._body(value))

    async def delete(self, kind: str, key: str) -> None:
        await self._doc(kind, key).delete()

    async def take(self, kind: str, key: str) -> Record | None:
        from google.api_core import exceptions

        ref = self._doc(kind, key)
        client = self._db()
        while True:
            snapshot = await self._read(ref)
            if not snapshot.exists:
                return None
            try:
                await ref.delete(option=client.write_option(last_update_time=snapshot.update_time))
            except (exceptions.FailedPrecondition, exceptions.Aborted):
                # FailedPrecondition: someone else took (or rewrote) it since
                # our read. Aborted: write contention. Either way, look again.
                continue
            # Ours, and gone. An expired one is gone too, but was never there to take.
            return self._live(snapshot)

    async def transact(self, keys: Sequence[Key],
                       change: Callable[[dict[Key, Record | None]], Mapping[Key, Record] | None]) -> Mapping[Key, Record]:
        """A Firestore transaction: every record read in it, then the writes,
        committed together; if another writer changed a record read since,
        the commit is refused and it runs again (up to TRANSACT_ATTEMPTS).
        A transaction that gives up under contention (Aborted, or the
        client's ValueError wrapping one after TRANSACT_ATTEMPTS) starts
        over after a short random pause, as update() does: contention
        ends. Not past TRANSACT_DEADLINE, though: a run is never started
        after it, and one that gives up then raises Contended (a TimeoutError, as a read past its time is),
        which a caller answers as any store failure (a 500, or a step tried
        again). The deadline is checked between runs, never inside one: a
        run is not cut off part way, where its commit may have landed."""
        from google.api_core import exceptions

        refs = {k: self._doc(*k) for k in keys}
        filed: dict[Key, Record] = {}

        @self._firestore.async_transactional
        async def run(transaction):
            seen = {k: self._live(await ref.get(transaction=transaction)) for k, ref in refs.items()}
            writes = _writes(keys, change(seen))
            for k, value in writes.items():
                self._write(transaction, refs[k], self._body(value))
            filed.clear()
            filed.update(writes)

        def contended(runs: int) -> Contended:
            return Contended(f"a transaction over {len(keys)} records still contended after "
                             f"{_monotonic() - began:.0f} s ({runs} runs): nothing written")

        pause, began, runs = TRANSACT_PAUSE, _monotonic(), 0
        while True:
            runs += 1
            try:
                await run(self._db().transaction(max_attempts=TRANSACT_ATTEMPTS))
            except (exceptions.Aborted, ValueError) as e:
                if not isinstance(e, exceptions.Aborted) and not isinstance(e.__cause__, exceptions.Aborted):
                    raise  # not contention: change() refused, or a write it didn't read
                wait = random.uniform(0, pause)
                if _monotonic() - began + wait > TRANSACT_DEADLINE:
                    raise contended(runs) from e
                await asyncio.sleep(wait)
                if _monotonic() - began > TRANSACT_DEADLINE:  # the pause ran over
                    raise contended(runs) from e
                pause = min(TRANSACT_PAUSE_MAX, pause * 2)
                continue
            return filed
    @staticmethod
    def _write(transaction, ref, body: dict[str, Any]) -> None:
        """One record of a transaction: set, so a field not in the body
        (an expires_at no longer there) goes. A seam for the tests."""
        transaction.set(ref, body)

    async def update(self, kind: str, key: str, change: Callable[[Record | None], Record | None]) -> Record | None:
        """The write is conditional on the document being as read: created
        only if still absent, else replaced only if unchanged since the
        read (its update time). If another writer got there first, read
        again and run `change` on that."""
        from google.api_core import exceptions

        ref = self._doc(kind, key)
        client = self._db()
        while True:
            snapshot = await self._read(ref)
            value = change(self._live(snapshot))
            if value is None:
                return None
            body = self._body(value)
            try:
                if snapshot.exists:
                    if "expires_at" not in body:
                        body["expires_at"] = self._firestore.DELETE_FIELD
                    await ref.update(body, option=client.write_option(last_update_time=snapshot.update_time))
                else:
                    await ref.create(body)
            except (exceptions.FailedPrecondition, exceptions.Aborted, exceptions.Conflict):
                # Changed since our read (Conflict: created since), or write contention.
                continue
            return value


READ_TRIES = 3  # a read's tries when Firestore answers UNAVAILABLE (_read)
READ_PAUSE = 0.2  # s: the pause before a read's second try; then twice that
SCAN_TIMEOUT = 30.0  # s: a whole kind read at once (scan), its stream included
READ_TIMEOUT = 5.0  # s: one try of a read, its answer included (a read takes milliseconds)
TRANSACT_ATTEMPTS = 5  # a Firestore transaction's tries under contention before it gives up (then transact() starts it over). Each refused commit can wait out a 2 s lock timeout: 5 keeps one run near 10 s, under TRANSACT_DEADLINE, so the paced start-over gets its turns
TRANSACT_PAUSE = 0.02  # s: transact()'s first pause before starting over is at random up to this; the bound doubles
TRANSACT_PAUSE_MAX = 1.0  # s: and its longest
TRANSACT_DEADLINE = 30.0  # s: after this long under contention transact() gives up (Contended) rather than start over
_monotonic = time.monotonic  # transact()'s clock (a seam for the tests)


class Contended(TimeoutError):
    """A transaction that could not commit for contention within TRANSACT_DEADLINE: nothing of it was written."""


def _adc_project() -> str | None:
    import google.auth
    import google.auth.exceptions

    try:
        return google.auth.default()[1]
    except google.auth.exceptions.DefaultCredentialsError:
        return None


def is_key(key: str) -> bool:
    """Whether key can name a record: Firestore's document-id rules, which
    every store keeps. A key from outside (a request id in a URL) that is
    not one names no record."""
    return bool(key) and "/" not in key and key not in (".", "..") \
        and not (key.startswith("__") and key.endswith("__")) and len(key.encode()) <= 1500


def _check_doc_id(key: str) -> None:
    """A bad key fails here with its name instead of as a path error deep
    in the Firestore client."""
    if not is_key(key):
        raise ValueError(f"key {key!r} cannot be a Firestore document id")


def store_kind(env: Mapping[str, str]) -> str:
    """The backend store_from_env picks: OBGL_AUTH_STORE, else firestore
    when OBGL_PUBLIC_URL is set, else memory."""
    return env.get("OBGL_AUTH_STORE") or ("firestore" if env.get("OBGL_PUBLIC_URL") else "memory")


def store_from_env(env: Mapping[str, str]) -> AuthStore:
    """OBGL_AUTH_STORE picks the backend:
    - `firestore`: the default when OBGL_PUBLIC_URL is set (OAuth on: a
      deployed server). Project: GOOGLE_CLOUD_PROJECT, else ADC.
    - `memory`: the default otherwise; lost on restart.
    - `file`: OBGL_AUTH_FILE, else $OBGL_STATE_DIR/oauth.json."""
    kind = store_kind(env)
    if kind == "memory":
        return MemoryStore()
    if kind == "file":
        path = env.get("OBGL_AUTH_FILE")
        if not path:
            state_dir = env.get("OBGL_STATE_DIR")
            if not state_dir:
                raise ValueError("OBGL_AUTH_STORE=file needs OBGL_AUTH_FILE or OBGL_STATE_DIR")
            path = os.path.join(state_dir, "oauth.json")
        return FileStore(path)
    if kind == "firestore":
        return FirestoreStore(env.get("GOOGLE_CLOUD_PROJECT"))
    raise ValueError(f"OBGL_AUTH_STORE={kind!r}: choose memory, file or firestore")
