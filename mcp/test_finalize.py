"""Checking submissions apart from the request (finalize.py, bots.py's
FinalizeQueue): a finalize queues the submission, state checking; the
runner files the version and queues its ranked table, or rejects it; one
runner at a time under a lease, a stopped one's submission checked again;
the job started when one is queued, and again when a coach asks after one
no runner holds. Fake starters and a local store: no GCP."""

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
from bots import FINALIZE_QUEUE, Bots, FinalizeQueue, Limits
from finalize import MAX_STARTS, Finalizer
from jobs import START_GRACE
from oauth.store import FileStore, MemoryStore
from ranked import QUEUE, RankedTables, table_id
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
    ranked = RankedTables(store, clock)
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), check, Limits(per_hour=0), clock,
                on_finalized=ranked.enqueue, table_of=ranked.of_submission,
                queue=FinalizeQueue(store, clock, starter))
    return bots, ranked, clock


async def _asked(bots, account, wasm=WASM, name="mybot"):
    sub = await bots.create(account, manifest(name, wasm))
    upload_all(bots, sub, by_sha(wasm))
    asked = await bots.finalize(account, sub["id"])
    assert asked["state"] == "checking" and "bot" not in asked
    return sub["id"]


@pytest.mark.asyncio
async def test_a_finalize_is_checked_by_the_runner_and_files_the_version_and_its_table(tmp_path):
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    assert (await bots.status(ALICE, sid))["state"] == "checking"
    assert (await bots.list(ALICE))["bots"] == []  # nothing is a version until it is checked
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"]["version"] == 1 and done["table"] == table_id(sid)
    assert "lease_until" not in await bots.store.get("bot-submissions", sid)
    assert (await bots.list(ALICE))["bots"] == [done["bot"]]
    assert await ranked.queue() == [table_id(sid)] and await bots.queue.submissions() == []


@pytest.mark.asyncio
async def test_a_coach_never_sees_it_finalized_without_its_table(tmp_path):
    """The coach's program polls status while the check runs, and stops at
    the first answer that is not checking. Polled while the ranked table is
    being queued (the moment between filing the version and noting its
    table), it still reads checking; the first finalized it reads has the
    table (else `bot submit` says accepted with no ranked table line)."""
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    seen = []

    async def queue_while_polled(account, version):
        seen.append(await bots.status(ALICE, sid))  # a poll landing mid-check
        table = await ranked.enqueue(account, version)
        seen.append(await bots.status(ALICE, sid))
        return table

    bots.on_finalized = queue_while_polled
    await Finalizer(bots).drain()
    assert [s["state"] for s in seen] == ["checking", "checking"], seen
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["table"] == table_id(sid)


@pytest.mark.asyncio
async def test_a_table_not_queued_leaves_it_checking_and_the_next_start_finishes_it(tmp_path):
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    real = bots.on_finalized

    async def down(account, version):
        raise RuntimeError("the store is down (a test)")

    bots.on_finalized = down
    with pytest.raises(Exception):
        await bots.check(sid)
    assert (await bots.status(ALICE, sid))["state"] == "checking"
    bots.on_finalized = real
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"]["version"] == 1 and done["table"] == table_id(sid)
    assert [v["version"] for v in (await bots.list(ALICE))["bots"]] == [1]  # filed once, though filed twice
    assert await ranked.queue() == [table_id(sid)]


@pytest.mark.asyncio
async def test_a_finalized_record_without_its_table_still_gets_one(tmp_path):
    """A submission finalized with no table noted on it (none was queued
    when it was filed) is still pending: shown as checking, and the runner
    queues its table."""
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    on = bots.on_finalized
    bots.on_finalized = None
    await bots.check(sid)  # files the version, no table
    assert "table" not in await bots.store.get("bot-submissions", sid)
    bots.on_finalized = on
    assert bots.pending(await bots.store.get("bot-submissions", sid))
    shown = await bots.status(ALICE, sid)
    assert shown["state"] == "checking" and "bot" not in shown and "table" not in shown
    await bots.queue.add(sid)
    await Finalizer(bots).drain()
    assert (await bots.status(ALICE, sid))["table"] == table_id(sid) and await ranked.queue() == [table_id(sid)]


@pytest.mark.asyncio
async def test_a_runner_that_takes_the_table_at_once_finds_the_version_on_file(tmp_path):
    """A ranked runner may take the table the moment it is queued (in this
    process, or a job already running): the submission is finalized by
    then, so the table is played, not failed."""
    from ranked import RecordDir, Runner
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    real, got = bots.on_finalized, []

    async def taken_at_once(account, version):
        table = await real(account, version)
        runner = Runner(ranked, "no-binary", "no-guests", str(tmp_path / "bots"), RecordDir(str(tmp_path / "rec")), None)
        got.append(await runner._challenger(await bots.store.get("ranked-tables", table["id"])))
        return table

    bots.on_finalized = taken_at_once
    await Finalizer(bots).drain()
    assert len(got) == 1 and got[0][1] is None, got


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["after-queuing", "after-filing-the-table", "after-the-queue", "before-queuing"])
async def test_a_runner_stopped_at_the_table_every_start_keeps_the_version(tmp_path, where):
    """Stopped at its ranked table on every start, after the version is
    filed: past MAX_STARTS the submission is not rejected (its version is
    filed). If its table was filed (queued, or stopped between filing it and
    putting it on the ranked queue), the queuing is finished and the table
    noted on it; if none was, it shows finalized without a table, not
    checking for good."""
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    real, store_update = bots.on_finalized, bots.store.update
    queued = where != "before-queuing"
    for _ in range(MAX_STARTS + 1):  # the start that files the version settles the record: the count starts after it
        reached = anyio.Event()

        async def update_until_the_queue(kind, key, change):
            if kind == ("account-ranked" if where == "after-the-queue" else "ranked-queue"):  # stopped before this write
                reached.set()
                await anyio.sleep_forever()
            return await store_update(kind, key, change)

        async def stopped(account, version):
            if where in ("after-filing-the-table", "after-the-queue"):
                bots.store.update = update_until_the_queue
            table = await real(account, version) if queued else None
            reached.set()
            await anyio.sleep_forever()  # the job's task shut down here
            return table

        bots.on_finalized = stopped
        async with anyio.create_task_group() as tg:
            tg.start_soon(Finalizer(bots).drain)
            with anyio.fail_after(10):
                await reached.wait()
            tg.cancel_scope.cancel()
        bots.store.update = store_update
        assert (await bots.status(ALICE, sid))["state"] == "checking"
    if where == "after-filing-the-table":
        assert await bots.store.get("ranked-tables", table_id(sid)) is not None and await ranked.queue() == []
    if where == "after-the-queue":
        assert await ranked.queue() == [table_id(sid)] and not (await bots.store.get("account-ranked", ALICE) or {"tables": []})["tables"]
    bots.on_finalized = real
    await Finalizer(bots).drain()
    shown = await bots.status(ALICE, sid)
    assert shown["state"] == "finalized" and shown["bot"]["version"] == 1, shown
    assert shown.get("table") == (table_id(sid) if queued else None), shown
    assert [v["version"] for v in (await bots.list(ALICE))["bots"]] == [1]
    assert await ranked.queue() == ([table_id(sid)] if queued else []) and await bots.queue.submissions() == []
    assert (await bots.store.get("account-ranked", ALICE) or {"tables": []})["tables"] == ([table_id(sid)] if queued else [])


@pytest.mark.asyncio
@pytest.mark.parametrize("filed", [True, False], ids=["its-table-filed", "no-table-filed"])
async def test_a_record_the_old_runner_left_at_max_starts_is_settled_when_asked_after(tmp_path, filed):
    """The runner before this one, at MAX_STARTS without a table, logged it
    and took the submission off the queue, leaving it finalized with no
    table and no mark (and, if a start stopped part way through queuing it,
    its table filed). Asked after, it goes back on the queue (shown as
    checking meanwhile), and the runner settles it as the cap does now."""
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    on = bots.on_finalized
    bots.on_finalized = None
    await bots.check(sid)  # filed, no table
    bots.on_finalized = on
    if filed:  # a start stopped after filing its table, before the ranked queue's write
        version = (await bots.store.get("bot-submissions", sid))["bot"]
        await ranked.store.put("ranked-tables", table_id(sid), {
            "account": ALICE, "bot": version["name"], "version": version["version"], "submission": sid,
            "seed": 1, "state": "queued", "queued_at": 0, "attempts": 0})
    sub = await bots.store.get("bot-submissions", sid)
    await bots.store.put("bot-submissions", sid, {**sub, "attempts": MAX_STARTS, "lease_until": 0})
    await bots.queue.remove(sid)
    assert (await bots.status(ALICE, sid))["state"] == "checking"
    assert await bots.queue.submissions() == [sid]  # asking after it put it back
    await Finalizer(bots).drain()
    shown = await bots.status(ALICE, sid)
    assert shown["state"] == "finalized" and shown["bot"]["version"] == 1, shown
    assert shown.get("table") == (table_id(sid) if filed else None), shown
    assert await ranked.queue() == ([table_id(sid)] if filed else []) and await bots.queue.submissions() == []


@pytest.mark.asyncio
async def test_a_rejected_submission_leaves_no_version_and_no_table(tmp_path):
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE, wasm=WASM + b"\0\x07refuse")
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "rejected" and done["problems"] == ["wasm: it exports no bot (a test module)"]
    assert (await bots.list(ALICE))["bots"] == [] and await ranked.queue() == []
    assert not os.path.exists(os.path.join(bots.files.root, "uploads", ALICE, sid))
    assert await bots.store.get("account-bots", ALICE) == {"versions": [], "open": None, "checking": None,
                                                           "asked": [1_800_000_000]}  # the hour's one, used
    assert (await bots.status(ALICE, await _asked(bots, ALICE)))["state"] == "checking"  # the account may go again


@pytest.mark.asyncio
async def test_the_runner_drains_the_queue_in_order(tmp_path):
    bots, ranked, _ = _league(tmp_path)
    first, second = await _asked(bots, ALICE), await _asked(bots, BOB)
    assert await bots.queue.submissions() == [first, second]
    await Finalizer(bots).drain()
    assert [(await bots.status(a, s))["state"] for a, s in ((ALICE, first), (BOB, second))] == ["finalized"] * 2
    assert await ranked.queue() == [table_id(first), table_id(second)]


@pytest.mark.asyncio
async def test_a_stopped_runners_submission_is_checked_again_and_failed_after_max_starts(tmp_path):
    bots, _, clock = _league(tmp_path)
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


@pytest.mark.asyncio
async def test_a_runner_stopped_mid_check_leaves_it_for_the_next_start(tmp_path):
    bots, _, _ = _league(tmp_path)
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
async def test_a_version_filed_again_queues_one_table(tmp_path):
    bots, ranked, _ = _league(tmp_path)
    sid = await _asked(bots, ALICE)
    await Finalizer(bots).drain()
    version = (await bots.status(ALICE, sid))["bot"]
    again = await ranked.enqueue(ALICE, version)  # as a runner stopped after the table, before noting it
    assert again["id"] == table_id(sid)
    assert await ranked.queue() == [table_id(sid)]
    assert (await bots.store.get("account-ranked", ALICE))["tables"] == [table_id(sid)]


@pytest.mark.asyncio
async def test_the_job_is_started_when_one_is_queued_and_when_a_coach_asks_after_one(tmp_path, caplog):
    starter = Starter()
    bots, _, clock = _league(tmp_path, starter=starter)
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
    bots, _, _ = _league(tmp_path)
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
    bots, _, _ = _league(tmp_path, store=FileStore(auth))
    sid = anyio.run(_asked, bots, ALICE)
    check = tmp_path / "botcheck"
    check.write_text("#!/bin/sh\ncat > /dev/null\nexit 0\n")
    check.chmod(check.stat().st_mode | stat.S_IXUSR)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OBGL_")}
    env.update(OBGL_AUTH_STORE="file", OBGL_AUTH_FILE=auth, OBGL_BOT_STORE=f"local:{tmp_path / 'bots'}",
               OBGL_BOTCHECK=str(check))
    done = subprocess.run([sys.executable, os.path.join(ME_DIR, "finalize.py"), "run"], env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    store = FileStore(auth)
    sub = anyio.run(store.get, "bot-submissions", sid)
    assert sub["state"] == "finalized" and sub["table"] == table_id(sid), done.stderr
    assert anyio.run(store.get, *FINALIZE_QUEUE)["submissions"] == []
    assert anyio.run(store.get, "ranked-queue", QUEUE)["tables"] == [table_id(sid)]
    assert os.path.exists(os.path.join(tmp_path / "bots", bot_key(ALICE, hashlib.sha256(WASM).hexdigest())))
