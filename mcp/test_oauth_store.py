"""One contract, every backend: the AuthStore tests run against
MemoryStore, FileStore and FirestoreStore alike.

FirestoreStore runs against the Firestore emulator, and only when
FIRESTORE_EMULATOR_HOST names one (otherwise those cases skip). Each test
gets its own emulator project, so tests never see each other's records.
Starting the emulator (needs Java and the firebase CLI; no Google account
or project):

    firebase emulators:start --only firestore --project demo-obgl   # prints host:port
    FIRESTORE_EMULATOR_HOST=127.0.0.1:8080 python -m pytest mcp/test_oauth_store.py -q
"""

import asyncio
import datetime
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio
import pytest

from oauth.store import KINDS, Contended, FileStore, FirestoreStore, MemoryStore

EMULATOR = os.environ.get("FIRESTORE_EMULATOR_HOST")
FAR = 4_000_000_000  # an expires_at well in the future (2096)


@pytest.fixture(params=["memory", "file", "firestore"])
def open_store(request, tmp_path):
    """A factory: each call opens the same backing store afresh (a new
    process's view: the file reloaded, a new Firestore client). Memory has
    no backing, so it hands back the one instance."""
    if request.param == "memory":
        store = MemoryStore()
        return lambda: store
    if request.param == "file":
        path = str(tmp_path / "oauth.json")
        return lambda: FileStore(path)
    if not EMULATOR:
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    project = f"demo-obgl-{uuid.uuid4().hex[:12]}"
    return lambda: FirestoreStore(project)


@pytest.fixture
def store(open_store):
    return open_store()


@pytest.mark.asyncio
async def test_put_get_replace_delete(store):
    assert await store.get("clients", "c1") is None
    await store.put("clients", "c1", {"client_id": "c1", "n": 1})
    assert await store.get("clients", "c1") == {"client_id": "c1", "n": 1}
    await store.put("clients", "c1", {"client_id": "c1", "n": 2})
    assert await store.get("clients", "c1") == {"client_id": "c1", "n": 2}
    await store.delete("clients", "c1")
    assert await store.get("clients", "c1") is None
    await store.delete("clients", "c1")  # absent: no error


@pytest.mark.asyncio
async def test_records_round_trip_exactly(store):
    record = {
        "s": "\u00e9t\u00e9 \U0001f0a1",
        "i": 2**53,
        "f": 1.5,
        "whole_float": 3.0,
        "b": False,
        "none": None,
        "list": [1, "a", None, [2, [3]]],  # nested arrays: no native Firestore equivalent
        "map": {"": "empty key", "a.b": {"c": []}},
        "expires_at": FAR + 0.25,
    }
    await store.put("codes", "k", record)
    got = await store.get("codes", "k")
    assert got == record
    assert type(got["whole_float"]) is float and type(got["i"]) is int


@pytest.mark.asyncio
async def test_callers_get_copies(store):
    value = {"redirect_uris": ["https://a.example/cb"]}
    await store.put("clients", "c", value)
    value["redirect_uris"].append("https://evil.example/cb")
    got = await store.get("clients", "c")
    assert got == {"redirect_uris": ["https://a.example/cb"]}
    got["redirect_uris"].clear()
    assert await store.get("clients", "c") == {"redirect_uris": ["https://a.example/cb"]}


@pytest.mark.asyncio
async def test_a_scannable_kind_reads_whole_and_no_other_does(store):
    await store.put("board", "a~b~1", {"x": 1})
    await store.put("board", "c~d~2", {"x": 2})
    await store.put("sessions", "s-1", {"x": 3})
    got = await store.scan("board")
    assert got == {"a~b~1": {"x": 1}, "c~d~2": {"x": 2}}
    got["a~b~1"]["x"] = 9  # the caller's own copy
    assert (await store.scan("board"))["a~b~1"] == {"x": 1}
    await store.delete("board", "a~b~1")
    assert list(await store.scan("board")) == ["c~d~2"]
    for kind in ("sessions", "access", "nope"):
        with pytest.raises(ValueError):
            await store.scan(kind)


@pytest.mark.asyncio
async def test_kinds_are_separate(store):
    for kind in KINDS:
        await store.put(kind, "same-key", {"kind": kind})
    for kind in KINDS:
        assert await store.get(kind, "same-key") == {"kind": kind}
    await store.delete("access", "same-key")
    assert await store.get("access", "same-key") is None
    assert await store.get("refresh", "same-key") == {"kind": "refresh"}
    with pytest.raises(ValueError):
        await store.get("tokens", "same-key")


@pytest.mark.asyncio
async def test_take_is_get_and_delete(store):
    await store.put("codes", "once", {"x": 1, "expires_at": FAR})
    assert await store.take("codes", "once") == {"x": 1, "expires_at": FAR}
    assert await store.take("codes", "once") is None
    assert await store.get("codes", "once") is None
    assert await store.take("codes", "never") is None


@pytest.mark.asyncio
async def test_twenty_concurrent_takes_one_winner(open_store):
    """A code redeemed by twenty requests at once is redeemed once. The
    takers are spread over four store instances (four clients: four
    server instances, where the backend has a shared backing)."""
    stores = [open_store() for _ in range(4)]
    for round_ in range(3):
        key = f"code-{round_}"
        await stores[0].put("codes", key, {"round": round_, "expires_at": FAR})
        results = await asyncio.gather(*(stores[i % 4].take("codes", key) for i in range(20)))
        winners = [r for r in results if r is not None]
        assert winners == [{"round": round_, "expires_at": FAR}], results
        assert await stores[1].get("codes", key) is None


@pytest.mark.asyncio
async def test_update_reads_changes_and_writes(store):
    assert await store.update("ranked-queue", "q", lambda v: None) is None  # nothing to file: nothing filed
    assert await store.get("ranked-queue", "q") is None
    assert await store.update("ranked-queue", "q", lambda v: {"n": 1} if v is None else None) == {"n": 1}
    assert await store.update("ranked-queue", "q", lambda v: {"n": v["n"] + 1}) == {"n": 2}
    await store.put("ranked-queue", "e", {"n": 0, "expires_at": FAR})
    assert await store.update("ranked-queue", "e", lambda v: {"n": v["n"] + 1}) == {"n": 1}  # expires_at dropped
    assert await store.get("ranked-queue", "e") == {"n": 1}
    assert await store.get("ranked-queue", "q") == {"n": 2}


@pytest.mark.asyncio
async def test_twenty_concurrent_updates_none_lost(open_store):
    """Twenty appends at once, over four store instances where the
    backend is shared (four processes): all twenty land."""
    first = open_store()
    if isinstance(first, FileStore):
        pytest.skip("a file store is one process's")
    stores = [first] + [open_store() for _ in range(3)]

    def append(i):
        return lambda v: {"items": [*(v or {"items": []})["items"], i]}

    await asyncio.gather(*(stores[i % 4].update("ranked-queue", "queue", append(i)) for i in range(20)))
    got = await stores[1].get("ranked-queue", "queue")
    assert sorted(got["items"]) == list(range(20)), got


A, B, C = ("ranked-queue", "queue"), ("account-ranked", "github:1"), ("ranked-tables", "t1")
CONCURRENT_LIMIT = 90  # s: four_concurrent at most (each transact gives up after TRANSACT_DEADLINE, 30 s, and the run in progress)


@pytest.mark.asyncio
async def test_transact_reads_every_record_and_writes_them_together(store):
    await store.put(*A, {"tables": ["t0"]})
    seen = {}

    def change(r):
        seen.update(r)
        return {A: {"tables": [*r[A]["tables"], "t1"]}, B: {"tables": ["t1"]}, C: {"state": "queued", "expires_at": FAR}}

    filed = await store.transact([A, B, C], change)
    assert seen == {A: {"tables": ["t0"]}, B: None, C: None}
    assert filed == {A: {"tables": ["t0", "t1"]}, B: {"tables": ["t1"]}, C: {"state": "queued", "expires_at": FAR}}
    assert [await store.get(*k) for k in (A, B, C)] == [filed[A], filed[B], filed[C]]
    # A record not named in the writes is left as it is; None files nothing.
    assert await store.transact([A, B], lambda r: {B: {"tables": []}}) == {B: {"tables": []}}
    assert await store.get(*A) == {"tables": ["t0", "t1"]}
    assert await store.transact([A], lambda r: None) == {}


@pytest.mark.asyncio
async def test_transact_files_nothing_when_change_raises_or_writes_what_it_did_not_read(store):
    await store.put(*A, {"n": 1})

    def boom(r):
        raise LookupError("refused (a test)")

    with pytest.raises(LookupError):
        await store.transact([A, B], boom)
    with pytest.raises(ValueError):
        await store.transact([A], lambda r: {A: {"n": 2}, B: {"n": 2}})
    assert await store.get(*A) == {"n": 1} and await store.get(*B) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("at", [1, 2, 3])
async def test_transact_is_all_or_nothing_under_a_failure_at_any_write(open_store, monkeypatch, at):
    """The store fails as it writes the at-th record of three: none of the
    three is filed, in this process or (reopened) on disk / in Firestore."""
    store = open_store()
    await store.put(*A, {"n": 0})
    await store.put(*C, {"n": 0, "expires_at": FAR})
    writes = []
    real = type(store)._write

    def failing(*args):
        writes.append(args)
        if len(writes) == at:
            raise OSError("the store failed part way (a test)")
        return real(*args)

    monkeypatch.setattr(type(store), "_write", staticmethod(failing) if isinstance(store, FirestoreStore) else failing)
    with pytest.raises(OSError):
        await store.transact([A, B, C], lambda r: {A: {"n": 1}, B: {"n": 1}, C: {"n": 1}})
    monkeypatch.undo()
    for s in (store, open_store()):
        assert [await s.get(*k) for k in (A, B, C)] == [{"n": 0}, None, {"n": 0, "expires_at": FAR}]


@pytest.mark.asyncio
async def test_file_store_transact_is_all_or_nothing_when_the_file_cannot_be_written(tmp_path, monkeypatch):
    path = str(tmp_path / "oauth.json")
    store = FileStore(path)
    await store.put(*A, {"n": 0})

    def no_disk(*args):
        raise OSError("disk full (a test)")

    monkeypatch.setattr(os, "replace", no_disk)
    with pytest.raises(OSError):
        await store.transact([A, B], lambda r: {A: {"n": 1}, B: {"n": 1}})
    monkeypatch.undo()
    assert [await store.get(*k) for k in (A, B)] == [{"n": 0}, None]
    assert [await FileStore(path).get(*k) for k in (A, B)] == [{"n": 0}, None]


@pytest.mark.asyncio
async def test_four_concurrent_transactions_none_lost(open_store):
    """Four transactions at once, each appending to two records, over
    four store instances where the backend is shared: every append lands
    in both, in the same order (Firestore runs a refused commit again, and
    transact() starts over one that gave up). Four, not more: Firestore
    holds a transaction's reads under a lock, and at eight at once on two
    documents, with the emulator loaded, a transaction can stay contended
    past TRANSACT_DEADLINE (our writers are the server and two jobs)."""
    first = open_store()
    if isinstance(first, FileStore):
        pytest.skip("a file store is one process's")
    stores = [first] + [open_store() for _ in range(3)]

    def append(i):
        return lambda r: {k: {"items": [*(r[k] or {"items": []})["items"], i]} for k in (A, B)}

    with anyio.move_on_after(CONCURRENT_LIMIT) as waited:
        await asyncio.gather(*(stores[i % 4].transact([A, B], append(i)) for i in range(4)))
    if waited.cancelled_caught:
        pytest.fail(f"four concurrent transactions had not all committed after {CONCURRENT_LIMIT} s "
                    f"(each gives up after TRANSACT_DEADLINE: a run that never ends)")
    a, b = await stores[1].get(*A), await stores[2].get(*B)
    assert sorted(a["items"]) == list(range(4)) and a == b, (a, b)


@pytest.mark.asyncio
async def test_survives_reopen(open_store):
    await open_store().put("accounts", "github:abc", {"provider": "github"})
    await open_store().put("table-sessions", "t-1", {"owner": "github:abc"})
    reopened = open_store()
    assert await reopened.get("accounts", "github:abc") == {"provider": "github"}
    assert await reopened.get("table-sessions", "t-1") == {"owner": "github:abc"}


# ---- Firestore only ---------------------------------------------------------

firestore_only = pytest.mark.skipif(not EMULATOR, reason="FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")


@pytest.fixture
def fs():
    return FirestoreStore(f"demo-obgl-{uuid.uuid4().hex[:12]}")


@firestore_only
@pytest.mark.asyncio
async def test_firestore_layout_and_ttl_field(fs):
    """What the deployer's TTL policy relies on: collection oauth_<kind>, document
    id = key, expires_at a Timestamp (absent when the record has none)."""
    await fs.put("access", "h1", {"sub": "github:a", "expires_at": FAR})
    await fs.put("accounts", "github:a", {"provider": "github"})
    db = fs._db()
    doc = (await db.collection("oauth_access").document("h1").get()).to_dict()
    assert set(doc) == {"record", "expires_at"}
    assert isinstance(doc["expires_at"], datetime.datetime)
    assert doc["expires_at"] == datetime.datetime.fromtimestamp(FAR, tz=datetime.timezone.utc)
    assert set((await db.collection("oauth_accounts").document("github:a").get()).to_dict()) == {"record"}


@firestore_only
@pytest.mark.asyncio
async def test_firestore_reads_expired_as_absent(fs):
    """TTL deletion lags (up to a day), so an expired record that is still
    there reads as gone, and a take of it finds nothing (and clears it)."""
    await fs.put("codes", "old", {"expires_at": 1})
    await fs.put("refresh", "old", {"expires_at": 1})
    assert await fs.get("codes", "old") is None
    assert await fs.take("refresh", "old") is None
    assert not (await fs._db().collection("oauth_refresh").document("old").get()).exists


@pytest.mark.asyncio
async def test_every_store_rejects_keys_that_are_not_document_ids(store):
    """Firestore's document-id rules hold in every store, so a key from
    outside that Firestore refuses fails the same way in a test as in prod."""
    for bad in ["", "a/b", ".", "..", "__x__", "k" * 1501]:
        for call in (lambda: store.get("clients", bad), lambda: store.put("clients", bad, {}),
                     lambda: store.delete("clients", bad), lambda: store.take("clients", bad),
                     lambda: store.update("clients", bad, lambda r: r),
                     lambda: store.transact([("clients", bad)], lambda got: None)):
            with pytest.raises(ValueError):
                await call()
    await store.put("accounts", "github:4242", {"ok": True})  # what real keys look like
    assert await store.get("accounts", "github:4242") == {"ok": True}


@firestore_only
@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["commit", "body"])
async def test_firestore_transact_starts_over_when_it_gives_up(fs, monkeypatch, where):
    """Contention the client gives up on, in both shapes it comes in: a
    commit refused TRANSACT_ATTEMPTS times (the client's ValueError
    wrapping Aborted), or Aborted inside the transaction's body, as a read refused under
    the lock is (raised as is). transact()
    runs the whole transaction again; what it files lands once."""
    from google.api_core import exceptions
    from google.cloud.firestore_v1.async_transaction import AsyncTransaction
    import oauth.store

    monkeypatch.setattr(oauth.store, "TRANSACT_ATTEMPTS", 2)
    refusals = [3]  # commit: two refused (a give-up), then one more in the next transaction
    if where == "commit":
        commit = AsyncTransaction._commit

        async def refused(self):
            if refusals[0]:
                refusals[0] -= 1
                # As the server does with a commit it refuses: the transaction
                # ends there and its reads are let go. (A fresh one stands in
                # for it, holding nothing, for the client's give-up to roll back.)
                await self._rollback()
                await self._begin()
                raise exceptions.Aborted("contention")
            return await commit(self)

        monkeypatch.setattr(AsyncTransaction, "_commit", refused)
    else:
        refusals[0] = 1
        write = FirestoreStore._write

        def aborted(transaction, ref, body):
            if refusals[0]:
                refusals[0] -= 1
                raise exceptions.Aborted("Transaction lock timeout")
            write(transaction, ref, body)

        monkeypatch.setattr(FirestoreStore, "_write", staticmethod(aborted))
    runs = []

    def append(r):
        runs.append(1)
        return {k: {"items": [*(r[k] or {"items": []})["items"], 1]} for k in (A, B)}

    await fs.transact([A, B], append)
    assert refusals == [0]
    # Commit: two refused (the give-up), one more refused, one that lands.
    assert len(runs) == (4 if where == "commit" else 2)
    assert await fs.get(*A) == await fs.get(*B) == {"items": [1]}


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["gave-up", "aborted"])
async def test_firestore_transact_starts_over_and_its_pause_doubles_to_a_second(monkeypatch, shape):
    """No emulator: the Firestore client stubbed to give up 1,100 times
    running, in either shape, inside TRANSACT_DEADLINE (the pauses are not
    slept). transact() starts over every time and files the records the
    once; the bound on each pause is 20 ms, doubling, then one second for
    good."""
    pytest.importorskip("google.api_core")
    from types import SimpleNamespace

    from google.api_core import exceptions
    import oauth.store

    gave_up, runs, written, bounds = 1100, [], [], []

    def transactional(body):
        async def run(transaction):
            runs.append(1)
            if len(runs) <= gave_up:
                if shape == "aborted":
                    raise exceptions.Aborted("Transaction lock timeout")
                raise ValueError("Failed to commit transaction in 20 attempts.") from exceptions.Aborted("contention")
            await body(transaction)
        return run

    async def get(transaction=None):
        return None

    async def sleep(seconds):
        pass

    store = object.__new__(FirestoreStore)
    store._firestore = SimpleNamespace(async_transactional=transactional)
    store._db = lambda: SimpleNamespace(transaction=lambda **_: SimpleNamespace())
    store._doc = lambda kind, key: SimpleNamespace(get=get)
    store._live = lambda snapshot: snapshot
    monkeypatch.setattr(FirestoreStore, "_write", staticmethod(lambda transaction, ref, body: written.append(body)))
    monkeypatch.setattr(oauth.store.asyncio, "sleep", sleep)
    monkeypatch.setattr(oauth.store.random, "uniform", lambda low, high: bounds.append((low, high)) or high)

    assert await store.transact([A], lambda r: {A: {"ok": True}}) == {A: {"ok": True}}
    assert len(runs) == gave_up + 1 and len(written) == 1
    highs = [high for _, high in bounds]
    assert len(bounds) == gave_up and {low for low, _ in bounds} == {0}
    assert highs[:7] == pytest.approx([0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.0])
    assert set(highs[6:]) == {1.0}


@pytest.mark.asyncio
@pytest.mark.parametrize("overrun", [0, 0.5, 40])
@pytest.mark.parametrize("shape", ["gave-up", "aborted"])
async def test_firestore_transact_gives_up_after_its_deadline(monkeypatch, shape, overrun):
    """No emulator: the Firestore client stubbed to give up every time, on a
    clock the pauses move (each pause running over by `overrun` s, as a
    loaded loop's do; 40: a loop stalled past the deadline). transact() starts over until TRANSACT_DEADLINE,
    then raises Contended (from the last give-up) rather than start over
    again: no run starts past the deadline, however a pause ran."""
    pytest.importorskip("google.api_core")
    from types import SimpleNamespace

    from google.api_core import exceptions
    import oauth.store

    now, runs = [1000.0], []

    def transactional(body):
        async def run(transaction):
            runs.append(now[0])
            if len(runs) > 10_000:
                raise AssertionError("transact() still starting over: no deadline")
            if shape == "aborted":
                raise exceptions.Aborted("Transaction lock timeout")
            raise ValueError("Failed to commit transaction in 20 attempts.") from exceptions.Aborted("contention")
        return run

    async def sleep(seconds):
        now[0] += seconds + overrun

    store = object.__new__(FirestoreStore)
    store._firestore = SimpleNamespace(async_transactional=transactional)
    store._db = lambda: SimpleNamespace(transaction=lambda **_: SimpleNamespace())
    monkeypatch.setattr(oauth.store.asyncio, "sleep", sleep)
    monkeypatch.setattr(oauth.store, "_monotonic", lambda: now[0])
    monkeypatch.setattr(oauth.store.random, "uniform", lambda low, high: high)
    store._doc = lambda kind, key: SimpleNamespace()

    start = now[0]
    with pytest.raises(Contended) as raised:
        await store.transact([A], lambda r: {A: {"ok": True}})
    assert isinstance(raised.value, TimeoutError) and isinstance(raised.value.__cause__, (exceptions.Aborted, ValueError))
    deadline = oauth.store.TRANSACT_DEADLINE
    assert all(run - start <= deadline for run in runs)  # no run started past it
    assert now[0] - start <= deadline + overrun  # and no pause begun that would end past it
    if overrun == 0:
        assert 20 < len(runs) < 60 and deadline < runs[-1] - start + 1.0
    if overrun == 40:  # one stalled pause: given up after it, not run again
        assert len(runs) == 1


@firestore_only
@pytest.mark.asyncio
async def test_firestore_transact_does_not_start_over_on_a_refusal_that_is_not_contention(fs):
    runs = []

    def unread(r):
        runs.append(1)
        return {("accounts", "github:other"): {"x": 1}}

    with pytest.raises(ValueError):
        await fs.transact([A], unread)
    assert runs == [1]


@firestore_only
def test_firestore_store_across_event_loops(fs):
    """One store used from successive event loops (the provider tests'
    asyncio.run per step) remakes its client instead of reusing a channel
    bound to a closed loop."""
    asyncio.run(fs.put("pending", "r1", {"state": "s"}))
    assert asyncio.run(fs.get("pending", "r1")) == {"state": "s"}


class _Snap:
    exists, update_time = True, None

    def get(self, field):
        return '{"n": 1}'


class _FlakyRef:
    """A document whose reads answer UNAVAILABLE `fails` times, then read."""
    path = "oauth_sessions/s-1"

    def __init__(self, fails, error=None):
        from google.api_core import exceptions

        self.fails, self.reads = fails, 0
        self.error = error or exceptions.ServiceUnavailable("Stream removed (recvmsg:Connection reset by peer (104))")

    async def get(self, **kw):
        self.reads += 1
        self.kw = kw
        if self.reads <= self.fails:
            raise self.error
        return _Snap()


def _firestore_over(ref, monkeypatch):
    import oauth.store as st

    monkeypatch.setattr(st, "READ_PAUSE", 0)
    s = object.__new__(FirestoreStore)
    s._doc = lambda kind, key: ref
    return s


@pytest.mark.asyncio
async def test_a_firestore_read_answered_unavailable_is_read_again(monkeypatch, caplog):
    """A dropped channel (UNAVAILABLE) is read again, up to READ_TRIES in
    all, and logged; the last one is raised; another error is not
    retried. (No emulator needed: the document is a fake.)"""
    import oauth.store as st
    from google.api_core import exceptions

    ref = _FlakyRef(st.READ_TRIES - 1)
    assert await _firestore_over(ref, monkeypatch).get("sessions", "s-1") == {"n": 1}
    assert ref.reads == st.READ_TRIES and "unavailable (try 1 of" in caplog.text
    assert ref.kw == {"retry": None, "timeout": st.READ_TIMEOUT}  # this loop is the only retry
    ref = _FlakyRef(st.READ_TRIES)
    with pytest.raises(exceptions.ServiceUnavailable):
        await _firestore_over(ref, monkeypatch).get("sessions", "s-1")
    assert ref.reads == st.READ_TRIES
    ref = _FlakyRef(1, exceptions.PermissionDenied("no"))
    with pytest.raises(exceptions.PermissionDenied):
        await _firestore_over(ref, monkeypatch).get("sessions", "s-1")
    assert ref.reads == 1


@pytest.mark.asyncio
async def test_a_firestore_read_that_does_not_answer_ends_at_its_timeout(monkeypatch):
    """A try that hangs (its stream never answers) ends at READ_TIMEOUT
    with TimeoutError, not retried: a slow read is not a dropped channel."""
    import oauth.store as st

    class Hangs:
        path, reads = "oauth_sessions/s-1", 0

        async def get(self, **kw):
            self.reads += 1
            await asyncio.sleep(60)

    monkeypatch.setattr(st, "READ_TIMEOUT", 0.05)
    ref = Hangs()
    t0 = asyncio.get_running_loop().time()
    with pytest.raises(TimeoutError):
        await _firestore_over(ref, monkeypatch).get("sessions", "s-1")
    assert ref.reads == 1 and asyncio.get_running_loop().time() - t0 < 1
