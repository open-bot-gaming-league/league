"""Checking submissions apart from the request (finalize.py, bots.py's
FinalizeQueue): a finalize queues the submission, state checking; the
runner files the version, or rejects it; one
runner at a time under a lease, a stopped one's submission checked again;
the job started when one is queued, and again when a coach asks after one
no runner holds. Fake starters and a local store: no GCP."""

import copy
import hashlib
import json
import logging
import os
import stat
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio
import anyio.to_thread
import pytest

from bot_files import LocalFiles, bot_key
from bots import FIT_UNCHECKED, FINALIZE_QUEUE, HEADS_UP, HEADS_UP_NOTE, NOT_SIX_SEAT, RING, Bots, FinalizeQueue, Limits
from finalize import MAX_STARTS, Finalizer
from jobs import START_GRACE
from oauth.store import FileStore, MemoryStore
from test_bots import ALICE, BOB, WASM, Clock, accept, by_sha, manifest, upload_all

ME_DIR = os.path.dirname(os.path.abspath(__file__))


class Starter:
    def __init__(self):
        self.starts, self.fail = 0, False

    def start(self):
        if self.fail:
            raise RuntimeError("jobs.run: HTTP 503 (a test)")
        self.starts += 1
        return f"execution {self.starts}"


def _league(tmp_path, check=accept, starter=None, store=None):
    clock, store = Clock(), store or MemoryStore()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), check, Limits(per_hour=0), clock,
                queue=FinalizeQueue(store, clock, starter))
    return bots, clock


async def _asked(bots, account, wasm=WASM, name="mybot"):
    sub = await bots.create(account, manifest(name, wasm))
    upload_all(bots, sub, by_sha(wasm))
    asked = await bots.finalize(account, sub["id"])
    assert asked["state"] == "checking" and "bot" not in asked
    return sub["id"]


@pytest.mark.asyncio
async def test_a_finalize_is_checked_by_the_runner_and_files_the_version_and_its_table(tmp_path):
    bots, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    assert (await bots.status(ALICE, sid))["state"] == "checking"
    assert (await bots.list(ALICE))["bots"] == []  # nothing is a version until it is checked
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"]["version"] == 1 and "table" not in done
    assert "lease_until" not in await bots.store.get("bot-submissions", sid)
    assert (await bots.list(ALICE))["bots"] == [done["bot"]]
    assert await bots.queue.submissions() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("said", [2, 1, None])
async def test_only_a_six_seat_bot_is_filed(tmp_path, said):
    """A six-seat bot's version says abi 2. A heads-up bot (abi 1), or one
    whose check says no version, is rejected with why: nothing in the
    league could seat it. No version, and no session for it."""
    bots, _ = _league(tmp_path, check=lambda wasm: said)
    sid = await _asked(bots, ALICE)
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    if said == RING:
        assert done["state"] == "finalized" and done["bot"]["abi"] == RING and "note" not in done
        assert (await bots.list(ALICE))["bots"][0]["abi"] == RING
    else:
        assert (done["state"], done["problems"]) == ("rejected", [NOT_SIX_SEAT]) and "obgl_ring" in NOT_SIX_SEAT
        assert (await bots.list(ALICE))["bots"] == []


@pytest.mark.asyncio
async def test_a_heads_up_version_filed_before_keeps_its_note(tmp_path):
    """A heads-up version filed before the league took six-seat bots only
    stays listed, and its submission's status says why it plays nothing."""
    bots, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    await Finalizer(bots).drain()
    sub = await bots.store.get("bot-submissions", sid)
    await bots.store.put("bot-submissions", sid, {**sub, "bot": {**sub["bot"], "abi": HEADS_UP}})
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["note"] == HEADS_UP_NOTE and "obgl_ring" in done["note"]


class Failing(MemoryStore):
    """A memory store whose transactions fail as they write their n-th
    record (fail_at, counted from the next transaction), as a store that
    goes down part way would."""

    fail_at = None

    def _write(self, kind, key, value):
        if self.fail_at is not None:
            self.fail_at -= 1
            if self.fail_at == 0:
                raise OSError("the store failed part way (a test)")
        super()._write(kind, key, value)


async def every_write(store, act):
    """Run act() with the store failing at its 1st, 2nd, ... written record
    in turn: each time the records are all as they were (nothing filed),
    until a run with more writes left than it makes succeeds. The number
    of records that run wrote."""
    n = 0
    while True:
        n += 1
        before = copy.deepcopy(store._data)
        store.fail_at = n
        try:
            await act()
        except OSError:
            store.fail_at = None
            assert store._data == before, f"a failure at write {n} left some of the writes filed"
            continue
        store.fail_at = None
        return n - 1


@pytest.mark.asyncio
async def test_filing_a_version_is_all_or_nothing(tmp_path):
    """The check's transaction: the account's versions, the submission
    finalized, off the finalize queue, the Lightweight pool. A failure at any of its
    writes files none of them (the submission still checking, as a
    coach's poll sees it, and the next check files it all)."""
    store = Failing()
    bots, _ = _league(tmp_path, store=store)
    sid = await _asked(bots, ALICE)

    async def check():
        await bots.check(sid)
        assert (await bots.status(ALICE, sid))["state"] == "finalized"

    async def polled_checking():
        shown = await bots.status(ALICE, sid)
        assert shown["state"] == "checking" and not {"bot", "version", "table"} & set(shown), shown

    real = bots.check

    async def check_then_poll():
        try:
            await real(sid)
        except OSError:
            await polled_checking()
            raise

    assert await every_write(store, check_then_poll) == 4
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"]["version"] == 1
    assert [v["version"] for v in (await bots.list(ALICE))["bots"]] == [1]
    assert await bots.queue.submissions() == [] and (await store.get("account-bots", ALICE))["checking"] is None


@pytest.mark.asyncio
async def test_asking_to_finalize_is_all_or_nothing(tmp_path):
    store = Failing()
    bots, _ = _league(tmp_path, store=store)
    sub = await bots.create(ALICE, manifest("mybot", WASM))
    upload_all(bots, sub, by_sha(WASM))
    assert await every_write(store, lambda: bots.finalize(ALICE, sub["id"])) == 3
    assert (await bots.status(ALICE, sub["id"]))["state"] == "checking" and await bots.queue.submissions() == [sub["id"]]
    assert (await store.get("account-bots", ALICE))["checking"] == sub["id"]


@pytest.mark.asyncio
async def test_rejecting_is_all_or_nothing(tmp_path):
    store = Failing()
    bots, _ = _league(tmp_path, store=store)
    sid = await _asked(bots, ALICE)
    sub = await store.get("bot-submissions", sid)
    assert await every_write(store, lambda: bots.reject(sid, sub, ["no (a test)"])) == 3
    done = await bots.status(ALICE, sid)
    assert (done["state"], done["problems"]) == ("rejected", ["no (a test)"]) and await bots.queue.submissions() == []
    assert (await store.get("account-bots", ALICE))["checking"] is None


@pytest.mark.asyncio
async def test_a_version_the_runner_before_transactions_filed_is_not_filed_twice(tmp_path):
    """The one state left by the runner before these transactions that the
    check still reads: stopped after filing the version and before marking
    the submission finalized. The check files the submission with that
    version, and no second one."""
    bots, clock = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    sub = await bots.store.get("bot-submissions", sid)
    old = {"name": "mybot", "version": 1, "submission": sid, "created_at": int(clock()) - 60, "wasm": sub["wasm"],
           "data_files": 0, "data_bytes": 0}
    await bots.store.update("account-bots", ALICE, lambda i: {**i, "versions": [old], "checking": None})  # as it left it
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"] == old
    assert (await bots.list(ALICE))["bots"] == [{**old, "division": "beginner"}]  # filed before divisions


@pytest.mark.asyncio
async def test_a_checking_submission_the_writer_before_transactions_left_off_the_queue_is_queued_when_asked_after(tmp_path):
    """The other state the writer before these transactions could leave
    that a coach still meets: the submission marked checking, then stopped
    before it was put on the finalize queue. Asked after, it is queued, and
    the runner files it (else it would stay checking for good, and block
    the account's next finalize)."""
    bots, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    await bots.store.put(*FINALIZE_QUEUE, {"submissions": []})
    assert (await bots.status(ALICE, sid))["state"] == "checking" and await bots.queue.submissions() == [sid]
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"]["version"] == 1


class Transacting(MemoryStore):
    """A store that counts its transactions."""

    transactions = 0

    async def transact(self, keys, change):
        self.transactions += 1
        return await super().transact(keys, change)


@pytest.mark.asyncio
async def test_polling_a_queued_submission_takes_no_part_in_a_transaction(tmp_path):
    """A coach polls a submission being checked every few seconds: while
    it is on the finalize queue a poll reads the queue and no more, so
    polls never contend for the queue's one record with the runner."""
    store = Transacting()
    bots, _ = _league(tmp_path, store=store)
    sid = await _asked(bots, ALICE)
    asked = store.transactions
    for _ in range(3):
        assert (await bots.status(ALICE, sid))["state"] == "checking"
    assert store.transactions == asked and await bots.queue.submissions() == [sid]

@pytest.mark.asyncio
async def test_a_rejected_submission_leaves_no_version_and_no_table(tmp_path):
    bots, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE, wasm=WASM + b"\0\x07refuse")
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "rejected" and done["problems"] == ["wasm: it exports no bot (a test module)"]
    assert (await bots.list(ALICE))["bots"] == []
    assert not os.path.exists(os.path.join(bots.files.root, "uploads", ALICE, sid))
    assert await bots.store.get("account-bots", ALICE) == {"versions": [], "open": None, "checking": None,
                                                           "asked": [1_800_000_000]}  # the hour's one, used
    assert (await bots.status(ALICE, await _asked(bots, ALICE)))["state"] == "checking"  # the account may go again


@pytest.mark.asyncio
async def test_the_runner_drains_the_queue_in_order(tmp_path):
    bots, _ = _league(tmp_path)
    first, second = await _asked(bots, ALICE), await _asked(bots, BOB)
    assert await bots.queue.submissions() == [first, second]
    await Finalizer(bots).drain()
    assert [(await bots.status(a, s))["state"] for a, s in ((ALICE, first), (BOB, second))] == ["finalized"] * 2


@pytest.mark.asyncio
async def test_a_stopped_runners_submission_is_checked_again_and_failed_after_max_starts(tmp_path):
    bots, clock = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    # A runner died holding it: its lease is live, so another leaves it.
    sub = await bots.store.get("bot-submissions", sid)
    await bots.store.put("bot-submissions", sid, {**sub, "lease_until": clock() + 120, "attempts": 1})
    await Finalizer(bots).drain()
    assert (await bots.status(ALICE, sid))["state"] == "checking"
    clock.t += 121  # the lease ran out: the next runner checks it again
    await Finalizer(bots).drain()
    assert (await bots.status(ALICE, sid))["state"] == "finalized"

    other = await _asked(bots, BOB)
    sub = await bots.store.get("bot-submissions", other)
    await bots.store.put("bot-submissions", other, {**sub, "lease_until": clock() - 1, "attempts": MAX_STARTS})
    await Finalizer(bots).drain()
    done = await bots.status(BOB, other)
    assert done["state"] == "rejected" and "interrupted 3 times" in done["problems"][0]
    assert (await bots.list(BOB))["bots"] == []


class Sleeps:
    """Finalizer.sleep on a test's clock: each wait recorded, and the clock moved on by it."""

    def __init__(self, clock):
        self.clock, self.waits = clock, []

    async def __call__(self, seconds):
        self.waits.append(seconds)
        self.clock.t += seconds


@pytest.mark.asyncio
async def test_one_drain_waits_out_a_cooldown_and_files_the_head_and_the_one_behind_it(tmp_path):
    """The hosted job: one drain, nothing else (no coach's poll, no second
    runner). The head's fit check fails once: the start counts, the head
    cools down retry_after seconds (kick starts no runner meanwhile), the
    drain waits that out rather than exiting, then files it, and the
    submission behind it."""
    calls = []

    def flaky(wasm, data_bytes):
        calls.append(data_bytes)
        if len(calls) == 1:
            raise RuntimeError("botcheck -data-bytes failed (exit 2): a test")

    starter = Starter()
    bots, clock = _league(tmp_path, starter=starter)
    bots.fits = flaky
    head, tail = await _asked(bots, ALICE), await _asked(bots, BOB)
    sleeps = Sleeps(clock)
    assert Finalizer(bots).retry_after == 60
    await Finalizer(bots, sleep=sleeps).drain()
    assert sleeps.waits == [60] and len(calls) == 3
    assert [(await bots.status(a, s))["state"] for a, s in ((ALICE, head), (BOB, tail))] == ["finalized"] * 2


@pytest.mark.asyncio
async def test_a_check_that_cannot_finish_is_rejected_after_max_starts_each_after_a_cooldown(tmp_path):
    """A fit check that always fails: one drain tries it MAX_STARTS times,
    waiting retry_after before each again, then rejects it as not checked.
    While it cools down a coach's poll starts no other runner; a drain
    that would run past its stop_after leaves it cooling (the lease runs
    out, and a poll starts the next)."""
    def failing(wasm, data_bytes):
        raise RuntimeError("botcheck -data-bytes failed (exit 2): a test")

    starter = Starter()
    bots, clock = _league(tmp_path, starter=starter)
    bots.fits = failing
    sid = await _asked(bots, ALICE)
    starter.starts = 0
    await Finalizer(bots, sleep=Sleeps(clock)).drain(stop_after=30)  # one start, then the cooldown outlasts the budget
    assert (await bots.status(ALICE, sid))["state"] == "checking" and starter.starts == 0  # polled: held, no start
    sleeps = Sleeps(clock)
    await Finalizer(bots, sleep=sleeps).drain()
    done = await bots.status(ALICE, sid)
    assert sleeps.waits == [60] * (MAX_STARTS - 1) and done["state"] == "rejected" and done["problems"] == [FIT_UNCHECKED]


class NoWaits:
    """A drain that must not wait: any wait fails the test (rather than spin)."""

    async def __call__(self, seconds):
        raise AssertionError(f"drain waited {seconds} s")


@pytest.mark.asyncio
async def test_the_runner_that_claims_a_cooled_down_head_clears_its_cooldown(tmp_path):
    """After a cooldown the next runner claims the head; under its lease
    the head is that runner's at work, not cooling, so another drain
    leaves it at once."""
    calls = []

    def flaky(wasm, data_bytes):
        calls.append(data_bytes)
        if len(calls) == 1:
            raise RuntimeError("botcheck -data-bytes failed (exit 2): a test")

    bots, clock = _league(tmp_path)
    bots.fits = flaky
    sid = await _asked(bots, ALICE)
    await Finalizer(bots, sleep=Sleeps(clock)).drain(stop_after=30)  # one start, then it cools down
    assert "retry_at" in await bots.store.get("bot-submissions", sid)
    clock.t += Finalizer(bots).retry_after
    checking, real = anyio.Event(), bots.check

    async def stuck(s):
        checking.set()
        await anyio.sleep_forever()

    bots.check = stuck
    async with anyio.create_task_group() as tg:
        tg.start_soon(Finalizer(bots).drain)
        await checking.wait()
        sub = await bots.store.get("bot-submissions", sid)
        assert sub["attempts"] == 2 and "retry_at" not in sub
        with anyio.fail_after(5):
            await Finalizer(bots, sleep=NoWaits()).drain()
        tg.cancel_scope.cancel()
    bots.check = real


@pytest.mark.asyncio
async def test_a_retry_at_left_under_another_runners_lease_is_not_a_cooldown(tmp_path):
    """A record claimed by a runner that kept the old retry_at (a revision
    before claim cleared it): held by that runner, so a drain leaves it
    at once rather than waiting on a cooldown that is over."""
    bots, clock = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    now = clock()
    await bots.store.update("bot-submissions", sid,
                            lambda s: {**s, "lease_until": now + 120, "attempts": 2, "retry_at": now - 5})
    with anyio.fail_after(5):
        await Finalizer(bots, sleep=NoWaits()).drain()
    sub = await bots.store.get("bot-submissions", sid)
    assert sub["state"] == "checking" and sub["attempts"] == 2


@pytest.mark.asyncio
async def test_a_runner_stopped_mid_check_leaves_it_for_the_next_start(tmp_path):
    bots, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    checking = anyio.Event()
    real = bots.check

    async def stuck(s):  # a check the runner is stopped in (the job's task shut down)
        checking.set()
        await anyio.sleep_forever()

    bots.check = stuck
    async with anyio.create_task_group() as tg:
        tg.start_soon(Finalizer(bots).drain)
        await checking.wait()
        tg.cancel_scope.cancel()
    sub = await bots.store.get("bot-submissions", sid)
    assert sub["state"] == "checking" and sub["lease_until"] == 0 and sub["attempts"] == 1  # free now; the start counted
    bots.check = real
    await Finalizer(bots).drain()
    assert (await bots.status(ALICE, sid))["state"] == "finalized"


@pytest.mark.asyncio
async def test_the_job_is_started_when_one_is_queued_and_when_a_coach_asks_after_one(tmp_path, caplog):
    starter = Starter()
    bots, clock = _league(tmp_path, starter=starter)
    sid = await _asked(bots, ALICE)
    assert starter.starts == 1
    await _asked(bots, BOB)
    assert starter.starts == 1  # started a moment ago: time for it to take the head
    await bots.status(ALICE, sid)
    assert starter.starts == 1
    clock.t += START_GRACE + 1  # it never came: the coach's next look starts another
    await bots.status(ALICE, sid)
    assert starter.starts == 2

    # A runner holds the head: nothing is started, and its taking the head
    # clears the last start, so the next queued after it starts at once.
    sub = await bots.store.get("bot-submissions", sid)
    await bots.store.put("bot-submissions", sid, {**sub, "lease_until": clock() + 120, "attempts": 1})
    await bots.queue.taken()
    clock.t += 1
    await bots.status(ALICE, sid)
    assert starter.starts == 2 and "started_at" not in await bots.store.get(*FINALIZE_QUEUE)

    # A start that fails: the finalize still answers, and the next look tries again.
    clock.t += 121
    starter.fail = True
    with caplog.at_level(logging.ERROR, logger="obgl.bots"):
        await bots.status(ALICE, sid)
    assert "did not start" in caplog.text and "HTTP 503" in caplog.text


@pytest.mark.asyncio
async def test_no_starter_wakes_the_runner_in_this_process(tmp_path):
    bots, _ = _league(tmp_path)
    async with anyio.create_task_group() as tg:
        tg.start_soon(Finalizer(bots).serve, 3600)
        await anyio.sleep(0.05)
        sid = await _asked(bots, ALICE)
        with anyio.fail_after(10):
            while (await bots.status(ALICE, sid))["state"] == "checking":
                await anyio.sleep(0.01)
        tg.cancel_scope.cancel()
    assert (await bots.status(ALICE, sid))["state"] == "finalized"


def test_the_job_command_checks_the_queue_and_exits(tmp_path):
    """`python finalize.py run` as the job runs it, on a file store and a local bot store."""
    auth = str(tmp_path / "auth.json")
    bots, _ = _league(tmp_path, store=FileStore(auth))
    sid = anyio.run(_asked, bots, ALICE)
    check = tmp_path / "botcheck"
    check.write_text("#!/bin/sh\ncat > /dev/null\necho abi 2\n")  # a six-seat bot; nothing else is filed
    check.chmod(check.stat().st_mode | stat.S_IXUSR)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OBGL_")}
    env.update(OBGL_AUTH_STORE="file", OBGL_AUTH_FILE=auth, OBGL_BOT_STORE=f"local:{tmp_path / 'bots'}",
               OBGL_BOTCHECK=str(check))
    done = subprocess.run([sys.executable, os.path.join(ME_DIR, "finalize.py"), "run"], env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    store = FileStore(auth)
    sub = anyio.run(store.get, "bot-submissions", sid)
    assert sub["state"] == "finalized" and "table" not in sub, done.stderr
    assert anyio.run(store.get, *FINALIZE_QUEUE)["submissions"] == []
    assert os.path.exists(os.path.join(tmp_path / "bots", bot_key(ALICE, hashlib.sha256(WASM).hexdigest())))
