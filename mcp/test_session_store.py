"""The session pages' cloud store (session_store.CloudSessions): what the
session worker filed reads back as SessionDir reads the same session's
files (rows, sessions, boards, the download), and the live boards keep
to their bounds."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import session_open
import session_store
import session_worker
from oauth.store import MemoryStore
from session_blobs import MemoryBlobs, chunk_name
from session_dir import SessionDir
from session_wire import signed

FIXTURE = Path(__file__).parent / "testdata" / "sessions" / "fixture-1"
SECRET = "c0" * 32


def _respell(b: bytes, sid: str, sha: str | None) -> bytes:
    """A fixture file's JSON (a value, or lines of them) as session sid's."""
    def one(v):
        v = json.loads(v)
        v["session"] = sid
        if sha is not None and "plan_sha" in v:
            v["plan_sha"] = sha
        return json.dumps(v, separators=(",", ":")).encode()
    if b.count(b"\n") > 1 and not b.lstrip().startswith(b"{\n"):
        return b"".join(one(l) + b"\n" for l in b.splitlines())
    return one(b) + b"\n"


def directory(root: Path, sid: str, owner: str | None, defenders: dict[str, str] | None = None,
              unseated: dict[str, str] | None = None, idle: dict[str, str] | None = None, seed: str | None = None) -> Path:
    """The fixture copied as session sid of owner (None: no owner); with
    defenders ({pool name: account}), those pool bots are coaches' versions
    (a Lightweight session's league); with unseated ({name: account}), more
    coaches' versions in the plan's pool that no table seats; with idle,
    ones seated at a table that played no hand there; seed: the plan's seed
    (the fixture's is 7, too short to look for in a response)."""
    d = root / sid
    shutil.copytree(FIXTURE, d)
    plan = json.loads((d / "plan.json").read_text())
    plan["session"] = sid
    if seed is not None:
        plan["seed"] = seed
    for e in plan["pool"]:
        if e["name"] in (defenders or {}):
            e.update(account=defenders[e["name"]], version=1)
    for name, account in (unseated or {}).items():
        plan["pool"].append({**plan["pool"][0], "name": name, "account": account, "version": 1})
    for name, account in (idle or {}).items():  # seated at table 0, where it played no hand (to = from - 1)
        plan["pool"].append({**plan["pool"][0], "name": name, "account": account, "version": 1})
        rec = json.loads((d / "tables" / "0.json").read_text())
        rec["entries"].append({**rec["entries"][0], "name": name, "from": 41, "to": 40, "net": 0})
        (d / "tables" / "0.json").write_text(json.dumps(rec, indent=2) + "\n")
    if owner is None:
        plan.pop("owner")
    else:
        plan["owner"] = owner
    (d / "plan.json").write_bytes(json.dumps(plan, indent=2).encode() + b"\n")
    sha = hashlib.sha256((d / "plan.json").read_bytes()).hexdigest()
    for f in [*d.glob("tables/*.json"), *d.glob("hands/*.jsonl"), d / "result.json"]:
        f.write_bytes(_respell(f.read_bytes(), sid, sha))
    return d


def messages(d: Path, size: int = 7, playing: bool = False):
    """What the session's wave task publishes for the session in d (one
    execution plays every table), chunks of size hands; playing: its
    tables' records not yet their last (still playing)."""
    plan = (d / "plan.json").read_bytes()
    sid, sha = json.loads(plan)["session"], hashlib.sha256(plan).hexdigest()

    def m(kind, body, **extra):
        a = {"v": "1", "kind": kind, "session": sid, "attempt": "1", "started": "5", "plan_sha": sha, "seq": "0",
             "execution": "exec-1/0"}
        return signed(SECRET, {**a, **{k: str(v) for k, v in extra.items()}}, body), body

    out = []
    for t in range(json.loads(plan)["tables"]):
        lines = (d / "hands" / f"{t}.jsonl").read_bytes().splitlines(keepends=True)
        for i, k in enumerate(range(0, len(lines), size)):
            out.append(m("hands", gzip.compress(b"".join(lines[k:k + size]), mtime=0), table=t, seq=i, first=k + 1,
                         lines=len(lines[k:k + size])))
        out.append(m("record", _record(d, t, playing), table=t, seq=json.loads(_record(d, t, playing))["seq"]))
    return out


def _record(d: Path, t: int, playing: bool) -> bytes:
    rec = (d / "tables" / f"{t}.json").read_bytes()
    return json.dumps({**json.loads(rec), "state": "playing"}).encode() + b"\n" if playing else rec


def queue(run, store, d: Path, queued_at: float = 1.0e9, last: bool = True) -> None:
    """What SessionQueue files for the session in d, run in waves: its
    secret, its index (queued, its plan an open one's), its owner's list,
    and its progress, every table started in one wave (last: the scheduler
    told to stop, so it closes once its tables' last records are in)."""
    plan = json.loads((d / "plan.json").read_bytes())
    sid, owner, tables = plan["session"], plan.get("owner"), plan["tables"]
    sha = hashlib.sha256((d / "plan.json").read_bytes()).hexdigest()
    lists = ([owner] if owner else []) + sorted({e["account"] for e in plan["pool"] if e.get("account")})
    keys = [("session-secrets", sid), ("sessions", sid), (session_open.PROGRESS, sid)] + [("account-sessions", a) for a in lists]

    def change(got):
        out = {("session-secrets", sid): {"secret": SECRET, "plan_sha": sha, "owner": owner, "open": True},
               ("sessions", sid): {"owner": owner, "state": "queued", "plan": {**plan, "tables": 0, "table": None},
                                   "plan_sha": sha, "queued_at": queued_at},
               (session_open.PROGRESS, sid): {"next_table": tables, "stop": "target" if last else None,
                                              "launches": [{"first": 0, "tables": tables, "ended": None}]}}
        for a in lists:  # the owner's list, and each defending coach's
            ids = (got[("account-sessions", a)] or {}).get("ids", [])
            out[("account-sessions", a)] = {"ids": [sid, *ids]}
        return out

    run(store.transact(keys, change))


def file_open(run, store, blobs, d: Path, last: bool = True, **kw) -> None:
    """The session in d run in waves: queued, and its tables' messages
    filed by the session worker."""
    queue(run, store, d, last=last)
    v = session_worker.Validator(store, blobs, clock=lambda: 2.0e9)
    for msg in messages(d, **kw):
        assert run(v.handle(*msg)).status == "filed"


RUN = (1, 5)  # the run (attempt, started) the sessions filed before waves are filed under


def file_all(run, store, blobs, d: Path, size: int = 7, last: bool = True, playing: bool = False) -> None:
    """The session in d as the session worker filed one published for a
    job to play, before waves (such sessions stay readable): one index
    with its records and chunk cursors, its chunks named by its run; its
    boards once every table's last record is in, and with last its result
    (done)."""
    plan = json.loads((d / "plan.json").read_bytes())
    sid, owner, tables = plan["session"], plan.get("owner"), plan["tables"]
    lists = ([owner] if owner else []) + sorted({e["account"] for e in plan["pool"] if e.get("account")})
    index = {"owner": owner, "state": "playing", "plan": plan,
             "plan_sha": hashlib.sha256((d / "plan.json").read_bytes()).hexdigest(), "queued_at": 1.0e9,
             "attempt": RUN[0], "started": RUN[1], "echo": True, "job": None, "result": None, "stats": None,
             "updated": 2.0e9, "tables": {}, "chunks": {}}
    for t in range(tables):
        lines = (d / "hands" / f"{t}.jsonl").read_bytes().splitlines(keepends=True)
        n = 0
        for n, k in enumerate(range(0, len(lines), size), 1):
            blobs.put_once(chunk_name(sid, RUN, t, n - 1), gzip.compress(b"".join(lines[k:k + size]), mtime=0))
        index["tables"][str(t)] = json.loads(_record(d, t, playing))
        index["chunks"][str(t)] = {"next": n, "hands": len(lines), "got": {}}
    if not playing:
        cursors = {t: c["next"] for t, c in index["chunks"].items()}
        index["stats"] = session_worker._boards(blobs, sid, RUN, index, cursors, False)
        if last:
            index.update(result=json.loads((d / "result.json").read_bytes()), state="done")
    run(store.put("sessions", sid, index))
    for a in lists:  # the owner's list, and each defending coach's
        run(store.update("account-sessions", a, lambda r: {"ids": [sid, *(r or {}).get("ids", [])]}))


def call(fn, *args):
    return asyncio.run(fn(*args))


class Counting(MemoryBlobs):
    def __init__(self):
        super().__init__()
        self.gets = 0

    def get(self, name):
        self.gets += 1
        return super().get(name)


@pytest.fixture
def world(tmp_path):
    store, blobs = MemoryStore(), Counting()
    d = directory(tmp_path, "s-1", "github:1001")
    return store, blobs, d, CloudSessions(store, blobs)


def CloudSessions(store, blobs):
    return session_store.CloudSessions(store, blobs, call=call, clock=lambda: 2.0e9 + 1)


def _minus_started(x):
    """A session or row less what only the cloud knows: when it was queued
    (started, and the Cloud Compute panel's zero; a directory keeps neither)."""
    out = {k: v for k, v in x.items() if k != "started"}
    if "compute" in out and "start" in out["compute"]:
        out["compute"] = {k: v for k, v in out["compute"].items() if k not in ("start", "queued")}
    return out


def test_a_done_session_reads_as_its_directory(world):
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d)
    local = SessionDir(d.parent)
    # A list written as before queued times were kept: its ids, no times.
    assert cloud.owned("github:1001") == (["s-1"], {}) and cloud.owned("github:2") == ([], {})
    asyncio.run(store.put("account-sessions", "github:1001", {"ids": ["s-1"], "queued": {"s-1": 1.0e9}}))
    assert cloud.owned("github:1001") == (["s-1"], {"s-1": 1.0e9})  # and each one's queued time, as the queue files it
    assert _minus_started(cloud.session("s-1")) == _minus_started(local.session("s-1"))
    assert cloud.session("s-1")["started"] == "2001-09-09T01:46:40+00:00"
    assert cloud.session("s-1")["compute"]["start"] == 1e9 and local.session("s-1")["compute"]["start"] is None
    assert _minus_started(cloud.summary("s-1")) == _minus_started(local.summary("s-1"))
    assert cloud.stats("s-1") == local.stats("s-1")
    assert cloud.session("nope") is None and cloud.session("../x") is None and cloud.stats("nope") is None


def test_a_done_sessions_boards_need_no_hand_logs(world):
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d)
    want = SessionDir(d.parent).stats("s-1")
    blobs.objects.clear()  # 14 days on
    blobs.gets = 0
    assert cloud.stats("s-1") == want and cloud.summary("s-1")["chips"] == want["chips"]["total"]
    assert blobs.gets == 0
    with pytest.raises(session_store.Expired):
        cloud.download("s-1")



def test_a_done_sessions_boards_from_a_defenders_seat_say_when_the_hand_logs_are_gone(world):
    """Boards from a defender's seat (focus) are read from the hand logs,
    which go after 14 days: with them gone the boards say expired (and
    partial); read while they are there, neither. Too many bytes is partial
    only."""
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d)
    st = cloud.stats("s-1", focus="Badger")
    assert st["hands"] > 0 and "partial" not in st and "expired" not in st
    blobs.objects.clear()  # 14 days on
    cloud2 = CloudSessions(store, blobs)  # a fresh instance: nothing kept from the read before
    st = cloud2.stats("s-1", focus="Badger")
    assert st["partial"] is True and st["expired"] is True


def test_boards_cut_at_the_ceiling_are_not_called_expired(world, monkeypatch):
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d, last=False, playing=True)
    sizes = sorted(len(b) for b in blobs.objects.values())
    monkeypatch.setattr(session_store, "LIVE_MAX_BYTES", sum(sizes[:3]))
    st = cloud.stats("s-1")
    assert st["partial"] is True and "expired" not in st

def test_live_boards_are_the_directorys_and_read_each_chunk_once(world):
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d, last=False, playing=True)
    assert cloud.session("s-1")["state"] == "running"
    assert cloud.summary("s-1")["chips"] == []  # the list builds no boards
    assert cloud.stats("s-1") == SessionDir(d.parent).stats("s-1")
    chunks = len(blobs.objects)
    assert blobs.gets == chunks
    assert cloud.stats("s-1") == SessionDir(d.parent).stats("s-1") and blobs.gets == chunks  # nothing new: no reads
    assert cloud.summary("s-1")["chips"] == SessionDir(d.parent).stats("s-1")["chips"]["total"]


def test_live_boards_grow_with_new_chunks_only(tmp_path):
    store, blobs = MemoryStore(), Counting()
    d = directory(tmp_path, "s-1", "github:1001")
    cloud = CloudSessions(store, blobs)
    queue(asyncio.run, store, d, last=False)
    v = session_worker.Validator(store, blobs)
    ms = [m for m in messages(d, size=5, playing=True)]
    records = [m for m in ms if m[0]["kind"] == "record"]
    hands0 = [m for m in ms if m[0]["kind"] == "hands" and m[0]["table"] == "0"]
    for m in records + hands0[:3]:
        call(v.handle, *m)
    assert cloud.stats("s-1")["hands"] == 15 and blobs.gets == 3
    for m in hands0[3:5]:
        call(v.handle, *m)
    assert cloud.stats("s-1")["hands"] == 25 and blobs.gets == 5


def test_live_boards_stop_at_their_ceiling(world, monkeypatch):
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d, last=False, playing=True)
    sizes = sorted(len(b) for b in blobs.objects.values())
    monkeypatch.setattr(session_store, "LIVE_MAX_BYTES", sum(sizes[:3]))
    st = cloud.stats("s-1")
    assert st["partial"] is True and 0 < st["hands"] < 80
    gets = blobs.gets
    assert cloud.stats("s-1") == st and blobs.gets == gets  # stopped: no more reading


def test_live_boards_are_kept_for_a_few_sessions(tmp_path, monkeypatch):
    monkeypatch.setattr(session_store, "LIVE_KEPT", 2)
    store, blobs = MemoryStore(), Counting()
    cloud = CloudSessions(store, blobs)
    for i in range(3):
        file_all(asyncio.run, store, blobs, directory(tmp_path, f"s-{i}", "github:1001"), last=False, playing=True)
        cloud.stats(f"s-{i}")
    assert list(cloud._live) == [("s-1", None), ("s-2", None)]


def test_the_download_is_the_hand_logs(world):
    store, blobs, d, cloud = world
    file_all(asyncio.run, store, blobs, d)
    want = b"".join((d / "hands" / f"{t}.jsonl").read_bytes() for t in range(2))
    assert gzip.decompress(b"".join(cloud.download("s-1"))) == want
    assert gzip.decompress(b"".join(SessionDir(d.parent).download("s-1"))) == want
    assert cloud.download("nope") is None and SessionDir(d.parent).download("nope") is None
    run = RUN
    names = sorted(n for n in blobs.objects if "/hands/1-5/" in n)
    del blobs.objects[chunk_name("s-1", run, 1, 2)]  # gone while read: the stream fails, no shorter file
    with pytest.raises(session_store.Expired):
        b"".join(cloud.download("s-1"))
    blobs.objects.clear()
    blobs.objects.update({n: b"x" for n in names[:1]})  # the last one gone: expired up front
    with pytest.raises(session_store.Expired):
        cloud.download("s-1")


def test_chunks_before_their_tables_record_are_read_once_it_comes(tmp_path):
    store, blobs = MemoryStore(), Counting()
    d = directory(tmp_path, "s-1", "github:1001")
    cloud = CloudSessions(store, blobs)
    queue(asyncio.run, store, d, last=False)
    v = session_worker.Validator(store, blobs)
    ms = messages(d, size=5, playing=True)
    hands = [m for m in ms if m[0]["kind"] == "hands"]
    records = [m for m in ms if m[0]["kind"] == "record"]
    for m in hands:
        call(v.handle, *m)
    assert cloud.stats("s-1")["hands"] == 0  # no record yet says who the challenger is
    for m in records:
        call(v.handle, *m)
    assert cloud.stats("s-1") == SessionDir(d.parent).stats("s-1")


def test_a_directory_download_leaves_a_half_written_line(tmp_path):
    d = directory(tmp_path, "s-1", "github:1001")
    want = b"".join((d / "hands" / f"{t}.jsonl").read_bytes() for t in range(2))
    with open(d / "hands" / "1.jsonl", "ab") as f:
        f.write(b'{"v":1,"session":"s-1","tab')
    assert gzip.decompress(b"".join(SessionDir(d.parent).download("s-1"))) == want


def test_a_given_up_session_has_a_terminal_state_and_keeps_its_partial_boards(world):
    store, blobs, d, cloud = world
    file_open(asyncio.run, store, blobs, d, last=False, playing=True)
    assert asyncio.run(session_worker.Validator(store, blobs).fail("s-1")) is True
    session = cloud.session("s-1")
    assert session["state"] == "failed" and session["result"] is None
    assert cloud.summary("s-1")["state"] == "failed"
    st = cloud.stats("s-1")
    assert st["partial"] is True and st["hands"] == 80


@pytest.mark.parametrize("age", [5, 60])
def test_waves_with_no_records_yet_stay_running(age):
    ix = {"plan": {"tables": 0, "hand_cap": 0}, "state": "queued", "updated": 100}
    view = session_store._view("s-1", ix, 100 + age)
    assert view["state"] == "running" and view["tables"] == [] and view["result"] is None


class Flaky(Counting):
    """A bucket whose nth read times out, once."""

    def __init__(self, n):
        super().__init__()
        self.n = n

    def get(self, name):
        if self.gets + 1 == self.n:
            self.gets += 1
            raise TimeoutError(name)
        return super().get(name)


def test_a_live_read_that_fails_partway_counts_no_hand_twice(tmp_path):
    store, blobs = MemoryStore(), Flaky(3)
    d = directory(tmp_path, "s-1", "github:1001")
    cloud = CloudSessions(store, blobs)
    file_all(asyncio.run, store, blobs, d, last=False, playing=True)
    blobs.gets = 0
    with pytest.raises(TimeoutError):
        cloud.stats("s-1")
    assert cloud.stats("s-1") == SessionDir(d.parent).stats("s-1")


def test_a_slow_live_read_does_not_hold_up_another_sessions(tmp_path):
    """While one session's live boards wait on a slow chunk read, another
    session's are read (the cache's lock is not held over bucket reads)."""
    import threading

    store, blobs = MemoryStore(), Counting()
    for i in range(2):
        file_all(asyncio.run, store, blobs, directory(tmp_path, f"s-{i}", "github:1001"), last=False, playing=True)
    entered, release = threading.Event(), threading.Event()
    real = blobs.get

    def get(name):
        if name.startswith("sessions/s-0/"):
            entered.set()
            assert release.wait(10), "s-1 never got its boards while s-0 was reading"
        return real(name)

    blobs.get = get
    cloud = CloudSessions(store, blobs)
    slow = threading.Thread(target=cloud.stats, args=("s-0",))
    slow.start()
    assert entered.wait(10)
    done = []
    other = threading.Thread(target=lambda: done.append(cloud.stats("s-1")["hands"]))
    other.start()
    other.join(5)
    release.set()
    slow.join(10)
    assert done and done[0] > 0


def test_eviction_does_not_split_a_sessions_read_lock(monkeypatch):
    """A reader waits on a session's read lock while the cache evicts that
    session: a later reader of the same session must wait on the same lock,
    not take a new one and read alongside."""
    monkeypatch.setattr(session_store, "LIVE_KEPT", 1)
    cloud = session_store.CloudSessions(None, None)
    monkeypatch.setattr(cloud, "_index", lambda sid: {"attempt": 1, "started": 1})
    waiting, resume, early = threading.Event(), threading.Event(), threading.Event()

    class HeldLock:  # the session's read lock, held until resume
        def __init__(self):
            self.lock = threading.Lock()

        def __enter__(self):
            waiting.set()
            assert resume.wait(3)
            self.lock.acquire()

        def __exit__(self, *args):
            self.lock.release()

    def read(self, sid, *args):
        if sid == "s-a" and not resume.is_set():
            early.set()
        return {"hands": 1}

    monkeypatch.setattr(session_store._Live, "read", read)
    cloud.stats("s-a")
    early.clear()  # that read was before any lock was held
    cloud._reading[("s-a", None)] = [HeldLock(), 0]  # as a first reader leaves it
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(cloud.stats, "s-a")
        try:
            assert waiting.wait(2)
            cloud.stats("s-b")  # evicts s-a's boards while the first reader waits on its lock
            later = pool.submit(cloud.stats, "s-a")
            assert not early.wait(0.25), "a read of s-a began while its lock was held"
        finally:
            resume.set()
        assert first.result(timeout=2) == later.result(timeout=2) == {"hands": 1}
    assert cloud._reading == {}  # no lock outlives its readers


def test_a_rows_boards_are_never_a_past_attempts(monkeypatch):
    """The list row of a session still playing uses the boards its view
    last built only if they are of the same run: after a fixed session's
    attempt 2 starts, attempt 1's opponents and chips are not its."""
    cloud = session_store.CloudSessions(None, None, clock=lambda: 10.0)
    ix = {"attempt": 1, "started": 1, "queued_at": 1.0, "updated": 9.0,
          "plan": {"tables": 1, "hand_cap": 100, "challenger": {"name": "J"}, "pool": []},
          "tables": {"0": {"v": session_store.VERSION, "table": 0, "state": "running", "hands": 10, "chal": {"net": 0}}}}
    monkeypatch.setattr(cloud, "_index", lambda sid: ix)
    kept = session_store._Live((1, 1))
    kept.out = ((), {"chips": {"total": [[1, 5.0]]}, "opponents": [{"name": "Old", "net": 0, "seat_hands": 1}]})
    cloud._live[("s-1", None)] = kept
    row = cloud.summary("s-1")
    assert row["opponents"] == ["Old"] and row["chips"] == [[1, 5.0]]  # the same run: its boards
    ix.update(attempt=2, started=7)
    row = cloud.summary("s-1")
    assert row["opponents"] == [] and row["chips"] == []
