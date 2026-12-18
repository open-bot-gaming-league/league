"""A submission is a session (bots.py, session_start.py): filing a
six-seat version files its session and takes its price in the same
transaction, or files neither; a balance short of the price is refused
before anything is filed; a stored version plays again by the same
command with no upload (POST /table/api/bots/sessions, the SDK's submit
without -wasm). The plans are drawn by the real sessionplan."""

import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import credits
from bot_check import FIT_UNCHECKED, BotRefused, GoBotCheck
from bots import NOT_SIX_SEAT, Refused
from conftest import USER_A
from finalize import MAX_STARTS, Finalizer
from oauth.store import MemoryStore
from session_queue import NoTableFits, QueueError
from test_bots import WASM, by_sha, upload_all
from test_bots import manifest as _manifest
from test_session_start import submit  # a Beginner version: these leagues run no scheduler
from test_session_queue import Ran, sessionplan  # noqa: F401  (the fixture)
from test_session_start import DATA, ME, _bots, _starter, pool_file, start_site  # noqa: F401  (fixtures)

ME_DIR = os.path.dirname(os.path.abspath(__file__))


class Recording(MemoryStore):
    """A memory store that keeps the keys each committed transaction wrote."""

    def __init__(self) -> None:
        super().__init__()
        self.wrote: list[set] = []

    async def transact(self, keys, fn):
        def kept(records):
            out = fn(records)
            if out:
                self.wrote.append(set(out))
            return out
        return await super().transact(keys, kept)


def manifest(*args, **kw):
    """test_bots.manifest, a Beginner version: a Practice or League one
    draws from the Lightweight pool (test_division_pool)."""
    return _manifest(*args, **kw) | {"division": "beginner"}


def _league(sessionplan, pool_file, tmp_path, said=2, store=None, **runner):
    """Bots that check every module as `said` says (2: six seats), with
    sessions drawn by sessionplan (runner: the waves' Runner's options)."""
    store = store if store is not None else Recording()
    ran = Ran()
    bots = _bots(store, tmp_path, said)
    bots.sessions = _starter(sessionplan, store, bots, pool_file(), ran, **runner)
    return store, bots, ran


async def _balance(store):
    return credits.balance(await store.get(credits.KIND, ME))


async def _asked(bots, size=None):
    """A submission uploaded and asked to finalize: its id, queued to be checked."""
    body = manifest(data=DATA) | ({"size": size} if size is not None else {})
    sub = await bots.create(ME, body)
    upload_all(bots, sub, by_sha(WASM, *DATA.values()))
    assert (await bots.finalize(ME, sub["id"]))["state"] == "checking"
    return sub["id"]


@pytest.mark.asyncio
async def test_a_program_s_submission_is_not_a_log_in(sessionplan, pool_file, tmp_path):
    """The daily reward is for a person on the site (credits.Credits.visit):
    a program token's submission, a day after the last reward, is charged
    and given nothing."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    await store.put(credits.KIND, ME, {"balance": 500, "day": "2026-01-01"})
    await submit(bots, ME, data=DATA)
    assert (await store.get(credits.KIND, ME))["balance"] == 400 and await store.get(credits.REWARD_KIND, ME) is None


@pytest.mark.asyncio
async def test_a_six_seat_version_and_its_paid_session_are_filed_in_one_transaction(sessionplan, pool_file, tmp_path):
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    done = await submit(bots, ME, data=DATA)
    sid = done["session_id"]
    assert sid == bots.sessions.submitted(ME, done["id"])
    index = await store.get("sessions", sid)
    assert index["owner"] == ME and index["price"] == 100 and index["plan"]["challenger"]["name"] == "mybot v1"
    assert await _balance(store) == credits.REWARD - 100
    assert (await store.get("account-sessions", ME))["ids"] == [sid] and len(ran.requests) == 1
    # The version, the session and the charge: one transaction wrote them all, and no other wrote any.
    filed = [w for w in store.wrote if ("account-bots", ME) in w and ("sessions", sid) in w]
    assert len(filed) == 1 and {(credits.KIND, ME), ("session-secrets", sid), ("bot-submissions", done["id"])} <= filed[0]
    assert sum((credits.KIND, ME) in w for w in store.wrote) == 1
    assert sum(("sessions", sid) in w for w in store.wrote) == 1
    # Checked again (a second runner, a redelivery): nothing more filed or charged.
    await bots.check(done["id"])
    assert await _balance(store) == credits.REWARD - 100 and len(ran.requests) == 1


@pytest.mark.asyncio
async def test_a_balance_short_of_the_price_is_refused_before_anything_is_filed(sessionplan, pool_file, tmp_path):
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    await store.put(credits.KIND, ME, {"balance": 50, "day": credits.day(time.time())})
    sub = await bots.create(ME, manifest(data=DATA))
    upload_all(bots, sub, by_sha(WASM, *DATA.values()))
    with pytest.raises(Refused) as e:
        await bots.finalize(ME, sub["id"])
    assert e.value.status == 402 and "costs 100 credits and you have 50" in e.value.problems[0]
    assert (await bots.status(ME, sub["id"]))["state"] == "open"  # kept: asked again once topped up, it goes on
    assert await bots.queue.submissions() == [] and (await bots.list(ME))["bots"] == []
    # The price is the size's: 500 is short of 100,000 hands' 900.
    await store.put(credits.KIND, ME, {"balance": 500, "day": credits.day(time.time())})
    big = await bots.create(ME, manifest(data=DATA) | {"size": 100000})
    with pytest.raises(Refused) as e:
        await bots.finalize(ME, big["id"])
    assert e.value.status == 402 and "costs 900 credits" in e.value.problems[0]
    assert await _balance(store) == 500 and not ran.requests and not await store.get("account-sessions", ME)


@pytest.mark.asyncio
async def test_a_balance_spent_while_it_was_checked_files_neither_version_nor_session(sessionplan, pool_file, tmp_path):
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    sub = await _asked(bots)
    await store.put(credits.KIND, ME, {"balance": 30, "day": credits.day(time.time())})  # spent meanwhile
    await Finalizer(bots).drain()
    done = await bots.status(ME, sub)
    assert done["state"] == "rejected" and "costs 100 credits and you have 30" in done["problems"][0]
    assert (await bots.list(ME))["bots"] == [] and await _balance(store) == 30
    assert await store.get("sessions", bots.sessions.submitted(ME, sub)) is None and not ran.requests
    assert (await store.get("account-bots", ME)).get("checking") is None  # free to submit again


@pytest.mark.asyncio
async def test_a_session_that_cannot_be_filed_leaves_the_version_unfiled_and_uncharged(sessionplan, pool_file, tmp_path):
    """The session's part of the transaction refuses (here: its id taken):
    the transaction files nothing at all, the version included, and the
    submission waits for the next start."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    sub = await _asked(bots)
    await store.put("sessions", bots.sessions.submitted(ME, sub), {"owner": "github:someone", "state": "queued", "plan": {}})
    with pytest.raises(QueueError, match="already queued"):
        await bots.check(sub)  # as a runner's start does: the start fails, and the next checks it again
    assert (await bots.list(ME))["bots"] == [] and await store.get(credits.KIND, ME) is None
    assert (await bots.status(ME, sub))["state"] == "checking" and await bots.queue.submissions() == [sub]
    assert not ran.requests


@pytest.mark.asyncio
async def test_a_session_no_table_can_hold_rejects_the_submission(sessionplan, pool_file, tmp_path):
    """A session refused when it is drawn (here: a budget no table fits):
    the submission is rejected with why, and nothing is filed or charged."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path, budget=1e-6)
    sub = await _asked(bots)
    await Finalizer(bots).drain()
    done = await bots.status(ME, sub)
    assert done["state"] == "rejected" and done["problems"][0] == "its session: " + NoTableFits().args[0]
    assert (await bots.list(ME))["bots"] == [] and await store.get(credits.KIND, ME) is None and not ran.requests


@pytest.mark.asyncio
@pytest.mark.parametrize("said", [1, None])
async def test_a_bot_that_is_not_six_seat_is_rejected_and_costs_nothing(sessionplan, pool_file, tmp_path, said):
    """A heads-up bot (abi 1), or one whose check does not say: no session
    could seat it, so where every version plays one it is rejected, nothing filed or charged."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path, said=said)
    sub = await _asked(bots)
    await Finalizer(bots).drain()
    done = await bots.status(ME, sub)
    assert done["state"] == "rejected" and done["problems"] == [NOT_SIX_SEAT]
    assert "six-seat bots only" in NOT_SIX_SEAT and "obgl_ring" in NOT_SIX_SEAT
    assert (await bots.list(ME))["bots"] == [] and await store.get(credits.KIND, ME) is None and not ran.requests


@pytest.mark.asyncio
async def test_the_size_is_a_json_integer_and_a_new_size_is_a_new_submission(sessionplan, pool_file, tmp_path):
    store, bots, _ = _league(sessionplan, pool_file, tmp_path)
    for size in ("10000", True, 10000.0, 5000):
        with pytest.raises(Refused, match="size: the hands its session aims for, 10000 or 100000"):
            await bots.create(ME, manifest() | {"size": size})
    a = await bots.create(ME, manifest())
    assert (await bots.create(ME, manifest() | {"size": 10000}))["id"] == a["id"]  # the default, said
    b = await bots.create(ME, manifest() | {"size": 100000})
    assert b["id"] != a["id"] and b["size"] == 100000


@pytest.mark.asyncio
async def test_a_program_plays_a_stored_version_again(start_site):
    """POST /table/api/bots/sessions with the program token: what submit
    does with no upload, charged as any session; a request key answers once."""
    ran = Ran()
    with start_site(ran) as site:
        await submit(site.wiring.bots, ME, data=DATA)
        async with site.browser(USER_A) as browser:
            token = (await browser.post("/table/api/token", json={"label": "test"})).json()["token"]
        auth = {"Authorization": f"Bearer {token}"}
        async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
            body = {"bot": "mybot", "request": "k" * 20}
            got = [await http.post("/table/api/bots/sessions", headers=auth, json=body) for _ in range(2)]
            assert [r.status_code for r in got] == [200, 200] and got[0].json() == got[1].json(), got[1].text
            sid = got[0].json()["session"]
            assert got[0].json()["url"] == f"/table/sessions/{sid}"
            r = await http.post("/table/api/bots/sessions", headers=auth, json={"bot": "nobot"})
            assert r.status_code == 400 and "no bot" in r.json()["error"]
            r = await http.post("/table/api/bots/sessions", headers=auth, json={"bot": "mybot", "size": 100000})
            assert r.status_code == 402 and "costs 900 credits" in r.json()["error"]  # the size reaches the queue
            await site.wiring.bots.store.put(credits.KIND, ME, {"balance": 10, "day": credits.day(time.time())})
            r = await http.post("/table/api/bots/sessions", headers=auth, json={"bot": "mybot"})
            assert r.status_code == 402 and "costs 100 credits" in r.json()["error"]
            assert (await http.post("/table/api/bots/sessions", json={"bot": "mybot"})).status_code == 401
    assert len(ran.requests) == 2  # the submission's own session, and the program's


def test_the_finalize_job_refuses_a_bucket_without_sessions(tmp_path):
    """With the bots in a bucket (a deployed league) and no sessions set up,
    every version would be filed free: the job refuses to start."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OBGL_")}
    env.update(OBGL_AUTH_STORE="file", OBGL_AUTH_FILE=str(tmp_path / "auth.json"), OBGL_BOT_STORE="gcs:tmg-bots",
               OBGL_BOTCHECK="/bin/true", STORAGE_EMULATOR_HOST="http://127.0.0.1:1", GOOGLE_CLOUD_PROJECT="demo-obgl")
    done = subprocess.run([sys.executable, os.path.join(ME_DIR, "finalize.py"), "run"], env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 1 and "set OBGL_CHECK_JOB" in done.stderr, done.stderr  # no check job: nothing checks here
    env.update(OBGL_CHECK_JOB="projects/p/locations/r/jobs/obgl-check", OBGL_CHECK_BUCKET="gcs:tmg-runs")
    done = subprocess.run([sys.executable, os.path.join(ME_DIR, "finalize.py"), "run"], env=env, capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 1 and "set the sessions' env as the server's" in done.stderr, done.stderr


@pytest.mark.asyncio
async def test_a_version_filed_while_its_session_was_drawn_files_neither(sessionplan, pool_file, tmp_path):
    """The session is drawn for the version number the account's next one
    would have; if another is filed before the transaction, the drawn
    session would name the wrong version: nothing is filed, the start
    fails, and the next start draws it again."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    sub = await _asked(bots)
    draw = bots.sessions.prepare

    async def meanwhile(*a, **k):
        filing = await draw(*a, **k)
        await store.update("account-bots", ME, lambda i: {**i, "versions": [{"name": "mybot", "version": 1, "submission": "x"}]})
        return filing

    bots.sessions.prepare = meanwhile
    with pytest.raises(RuntimeError, match="versions changed while its session was drawn"):
        await bots.check(sub)
    assert await store.get(credits.KIND, ME) is None and not ran.requests
    assert await store.get("sessions", bots.sessions.submitted(ME, sub)) is None
    assert (await bots.status(ME, sub))["state"] == "checking"


class Fits:
    """A fit check (Bots.fits) that fails, as the league's checker can (an
    exit 2, a timeout), the first `failures` times it is asked, then says
    the module fits, or that it does not (refuse)."""

    def __init__(self, failures=0, refuse=""):
        self.failures, self.refuse, self.asked = failures, refuse, 0

    def __call__(self, wasm, data_bytes):
        self.asked += 1
        if self.asked <= self.failures:
            raise subprocess.TimeoutExpired("botcheck", 120)
        if self.refuse:
            raise BotRefused(self.refuse)


@pytest.mark.asyncio
async def test_the_fit_check_failing_once_is_tried_again_and_the_version_filed(sessionplan, pool_file, tmp_path):
    """Whether the module fits beside its data is asked of every six-seat
    bot, measured or not (here no measurement is wired). A checker that
    fails once: the start counts, and the next files the version and its
    session, charged once."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    bots.checker.fits = Fits(failures=1)
    sid = await _asked(bots)
    await Finalizer(bots, retry_after=0).drain()  # retries at once (spacing: test_finalize)
    done = await bots.status(ME, sid)
    assert done["state"] == "finalized" and bots.checker.fits.asked == 2
    assert await _balance(store) == credits.REWARD - 100 and len(ran.requests) == 1


@pytest.mark.asyncio
async def test_a_fit_check_that_keeps_failing_rejects_the_submission_after_max_starts_with_nothing_filed(sessionplan, pool_file, tmp_path):
    """A checker that fails every time: tried MAX_STARTS times, then the
    submission is rejected saying the league could not check it (not that
    it does not fit): no version, no session, nothing charged."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    bots.checker.fits = Fits(failures=MAX_STARTS + 5)
    sid = await _asked(bots)
    before = await _balance(store)
    await Finalizer(bots, retry_after=0).drain()  # retries at once (spacing: test_finalize)
    done = await bots.status(ME, sid)
    assert done["state"] == "rejected" and done["problems"] == [FIT_UNCHECKED] and bots.checker.fits.asked == MAX_STARTS
    assert (await bots.list(ME))["bots"] == [] and await store.get("account-sessions", ME) is None
    assert await _balance(store) == before and ran.requests == [] and await bots.queue.submissions() == []


@pytest.mark.asyncio
async def test_a_module_that_does_not_fit_beside_its_data_is_rejected_at_once(sessionplan, pool_file, tmp_path):
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    bots.checker.fits = Fits(refuse="its module starts with 4 MiB of memory, and its 1021 MiB of data leave it 3 MiB")
    sid = await _asked(bots)
    before = await _balance(store)
    await Finalizer(bots, retry_after=0).drain()  # retries at once (spacing: test_finalize)
    done = await bots.status(ME, sid)
    assert done["state"] == "rejected" and done["problems"] == [bots.checker.fits.refuse] and bots.checker.fits.asked == 1
    assert await _balance(store) == before and ran.requests == []


def _botcheck(tmp_path, *outcomes):
    """A stand-in botcheck for -data-bytes: its n-th run exits as outcomes[n]
    says ((exit code, standard error)), the last repeated."""
    count, script = tmp_path / "runs", tmp_path / "botcheck"
    lines = ["#!/bin/sh", "cat >/dev/null", f'n=$(cat {count} 2>/dev/null || echo 0); echo $((n + 1)) > {count}']
    for k, (code, err) in enumerate(outcomes):
        test = "true" if k == len(outcomes) - 1 else f'[ "$n" = {k} ]'
        lines.append(f"if {test}; then printf '%s\\n' '{err}' >&2; exit {code}; fi")
    script.write_text("\n".join(lines) + "\n")
    script.chmod(0o755)
    return GoBotCheck(str(script)), count


@pytest.mark.asyncio
async def test_botcheck_failing_on_the_fit_question_is_retried_not_taken_for_a_refusal(sessionplan, pool_file, tmp_path):
    """botcheck exiting 1 (as its ABI preflight's deadline does in the
    ordinary check), or 2: not the fit mode's refusal (3), so the start
    counts and the next files the version."""
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    check, runs = _botcheck(tmp_path, (1, "wasm trap: past the deadline"), (2, "botcheck failed"), (0, ""))
    bots.checker.fits = check.fits
    sid = await _asked(bots)
    await Finalizer(bots, retry_after=0).drain()  # retries at once (spacing: test_finalize)
    assert (await bots.status(ME, sid))["state"] == "finalized" and runs.read_text().strip() == "3"
    assert await _balance(store) == credits.REWARD - 100


@pytest.mark.asyncio
async def test_botcheck_saying_the_module_does_not_fit_rejects_it_at_once(sessionplan, pool_file, tmp_path):
    store, bots, ran = _league(sessionplan, pool_file, tmp_path)
    check, runs = _botcheck(tmp_path, (3, "its module starts with 4 MiB of memory, and its 1021 MiB of data leave it 3 MiB"))
    bots.checker.fits = check.fits
    sid = await _asked(bots)
    before = await _balance(store)
    await Finalizer(bots, retry_after=0).drain()  # retries at once (spacing: test_finalize)
    done = await bots.status(ME, sid)
    assert done["state"] == "rejected" and runs.read_text().strip() == "1"
    assert done["problems"] == ["its module starts with 4 MiB of memory, and its 1021 MiB of data leave it 3 MiB"]
    assert await _balance(store) == before and ran.requests == []
