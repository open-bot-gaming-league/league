"""No process that holds the accounts' store runs a coach's module: the
web server checks no bot (it reads a version's ABI as filed), and runs
the Finalizer in process only in a development setup; the finalize job
checks each in the check job (check_job.py), which holds none."""

import json
import os
import subprocess
import sys

import pytest

from bot_check import GoBotCheck
from bot_web import bots_from_env, local_check_allowed
from check_job import JobCheck
from finalize import Finalizer
from oauth.store import MemoryStore
from server import finalizer_in_process
from test_bots import ALICE, WASM, by_sha, manifest, upload_all
from test_check_job import Runs, _job_env, botcheck  # noqa: F401: botcheck is a fixture

LOCAL, GCS = {"OBGL_BOT_STORE": "local:/x"}, {"OBGL_BOT_STORE": "gcs:b"}
JOB = {"OBGL_FINALIZE_JOB": "projects/p/locations/r/jobs/obgl-finalize"}
URL = {"OBGL_PUBLIC_URL": "https://league.example"}  # OAuth on: the store is Firestore unless said
DEV = [
    {},  # the memory store
    {"OBGL_AUTH_STORE": "memory"},
    {"OBGL_AUTH_STORE": "file", "OBGL_AUTH_FILE": "/x/a.json"},
    {**URL, "OBGL_AUTH_STORE": "file", "OBGL_AUTH_FILE": "/x/a.json"},
    {**URL, "FIRESTORE_EMULATOR_HOST": "127.0.0.1:8187"},
    {"OBGL_AUTH_STORE": "firestore", "FIRESTORE_EMULATOR_HOST": "localhost:8187"},
    {"OBGL_AUTH_STORE": "firestore", "FIRESTORE_EMULATOR_HOST": "[::1]:8187"},
    {"OBGL_AUTH_STORE": "firestore", "FIRESTORE_EMULATOR_HOST": "127.0.0.2:8187"},
]
NOT_DEV = [
    URL,  # a real Firestore
    {"OBGL_AUTH_STORE": "firestore"},
    {**URL, "FIRESTORE_EMULATOR_HOST": ""},
    {**URL, "FIRESTORE_EMULATOR_HOST": "10.0.0.5:8187"},
    {**URL, "FIRESTORE_EMULATOR_HOST": "emulator.example:8187"},
    {**URL, "FIRESTORE_EMULATOR_HOST": "localhost.example.com:8187"},
    {**URL, "FIRESTORE_EMULATOR_HOST": "0.0.0.0:8187"},
    {"OBGL_AUTH_STORE": "postgres"},  # no such store: not a development one either
]


@pytest.mark.parametrize("store", DEV)
def test_a_development_setup_checks_in_the_server(store):
    assert local_check_allowed({**LOCAL, **store}) and finalizer_in_process({**LOCAL, **store})
    assert not finalizer_in_process({**LOCAL, **store, **JOB})  # its finalize job checks, if it has one


@pytest.mark.parametrize("bots", [LOCAL, GCS])
@pytest.mark.parametrize("store", NOT_DEV + DEV)
def test_anything_else_refuses_to_start_without_a_finalize_job(bots, store):
    env = {**bots, **store}
    if bots is LOCAL and store in DEV:
        return  # the development setups, above
    assert not local_check_allowed(env)
    with pytest.raises(ValueError, match="set OBGL_FINALIZE_JOB"):
        finalizer_in_process(env)
    assert not finalizer_in_process({**env, **JOB})


CLOUD_RUN = [{"K_SERVICE": "obgl-run"}, {"CLOUD_RUN_JOB": "obgl-finalize"}]


@pytest.mark.parametrize("cloud", CLOUD_RUN)
@pytest.mark.parametrize("store", DEV)
def test_nothing_on_cloud_run_checks_in_process(store, cloud, tmp_path):
    """A development setup's env on a Cloud Run service or job (a
    misconfiguration) still refuses: the server to start without a
    finalize job, the finalize job to check without the check job."""
    env = {**LOCAL, **store, **cloud}
    assert not local_check_allowed(env)
    with pytest.raises(ValueError, match="set OBGL_FINALIZE_JOB"):
        finalizer_in_process(env)
    job = {**env, "OBGL_BOT_STORE": f"local:{tmp_path}", "OBGL_BOTCHECK": "/x"}
    with pytest.raises(ValueError, match="checked in the check job, never in a process that holds the store"):
        bots_from_env(job, MemoryStore(), "http://league.test", checks=True)


def test_a_server_that_keeps_no_bots_checks_none():
    for store in NOT_DEV + DEV:
        assert not finalizer_in_process(store)


# server.main itself, run as its own process under each setup: whether it
# starts, and whether it runs the Finalizer in process. Its server and
# runner are stubbed: nothing is served, no store or bucket is called.
MAIN = """
import json, sys
import server
got = {"finalizer": None, "served": False, "error": None, "checker": None}
made = server.bots_from_env
def bots_from_env(*a, **k):
    bots = made(*a, **k)
    got["checker"] = type(bots.checker).__name__ if bots is not None and bots.checker is not None else None
    return bots
server.bots_from_env = bots_from_env
server.with_runner = lambda app, runner: got.__setitem__("finalizer", type(runner).__name__)
server.anyio.run = lambda *a, **k: got.__setitem__("served", True)
try:
    server.main()
except Exception as e:
    got["error"] = f"{type(e).__name__}: {e}"
print("RESULT " + json.dumps(got))
"""
HERE = os.path.dirname(os.path.abspath(__file__))


def _main(env):
    base = {k: v for k, v in os.environ.items() if not k.startswith(("OBGL_", "FIRESTORE_", "STORAGE_", "GOOGLE_"))}
    base.update({"OBGL_TRANSPORT": "http", "HOST": "127.0.0.1", "OBGL_DEV_SIGNIN": "1", "OBGL_BOTCHECK": "/bin/false",
                 "GOOGLE_CLOUD_PROJECT": "demo-obgl", "STORAGE_EMULATOR_HOST": "http://127.0.0.1:1"}, **env)
    base["OBGL_PUBLIC_URL"] = "http://127.0.0.1:9"  # OAuth on (the dev sign-in's issuer must be loopback)
    done = subprocess.run([sys.executable, "-c", MAIN], cwd=HERE, env=base, capture_output=True, text=True, timeout=120)
    line = [l for l in done.stdout.splitlines() if l.startswith("RESULT ")]
    assert line, (done.stdout, done.stderr)
    return json.loads(line[-1][7:])


FILE = {"OBGL_AUTH_STORE": "file"}  # its file under the test's folder (_main's caller)
MAIN_CASES = [
    (LOCAL, {"FIRESTORE_EMULATOR_HOST": "127.0.0.1:8187"}, "dev"),
    (LOCAL, FILE, "dev"),
    (LOCAL, {"OBGL_AUTH_STORE": "memory"}, "dev"),
    (LOCAL, {}, "refused"),  # OAuth on and no store said: a real Firestore
    (LOCAL, {"FIRESTORE_EMULATOR_HOST": "10.0.0.5:8187"}, "refused"),
    (LOCAL, {"FIRESTORE_EMULATOR_HOST": "0.0.0.0:8187"}, "refused"),
    (GCS, {}, "refused"),
    (GCS, {"FIRESTORE_EMULATOR_HOST": "127.0.0.1:8187"}, "refused"),
    (GCS, FILE, "refused"),
    # A development setup's env on Cloud Run (here CLOUD_RUN_JOB: the dev sign-in these runs use already refuses K_SERVICE).
    (LOCAL, {**FILE, "CLOUD_RUN_JOB": "obgl-run"}, "refused"),
]

@pytest.mark.parametrize("bots, store, outcome", MAIN_CASES)
def test_main_runs_the_finalizer_in_process_only_in_development(bots, store, outcome, tmp_path):
    env = {**bots, **store}
    if bots is LOCAL:
        env["OBGL_BOT_STORE"] = f"local:{tmp_path / 'bots'}"
    if store.get("OBGL_AUTH_STORE") == "file":
        env["OBGL_AUTH_FILE"] = str(tmp_path / "auth.json")
    got = _main(env)
    if outcome == "dev":
        assert got == {"finalizer": "Finalizer", "served": True, "error": None, "checker": "LocalCheck"}, got
    else:
        assert not got["served"] and got["finalizer"] is None and "set OBGL_FINALIZE_JOB" in got["error"], got
    with_job = _main({**env, **JOB})  # a finalize job checks: the server serves and runs no Finalizer
    assert with_job == {"finalizer": None, "served": True, "error": None, "checker": None}, with_job  # nor a checker


@pytest.fixture
def no_coach_code_here(monkeypatch, tmp_path):
    """This process may start no botcheck, arena or ringtable: what runs a coach's module."""
    real = subprocess.Popen
    ran = []

    def guarded(args, *a, **kw):
        argv = [args] if isinstance(args, (str, bytes)) else list(args)
        name = os.path.basename(str(argv[0]))
        if name in ("botcheck", "arena", "ringtable"):
            pytest.fail(f"a coach's module was run in a process that holds the store: {argv}")
        ran.append(argv)
        return real(args, *a, **kw)
    monkeypatch.setattr(subprocess, "Popen", guarded)
    return ran


@pytest.mark.asyncio
async def test_a_submission_is_checked_only_in_the_check_job(tmp_path, botcheck, no_coach_code_here):
    """The server's bots (a finalize job set: no checker) take the
    submission, the finalize job's (a check job set) check it; this process,
    which holds the store, runs no botcheck: the check job, its own process,
    does."""
    store = MemoryStore()
    env = {"OBGL_BOT_STORE": f"local:{tmp_path / 'bots'}", "OBGL_BOTCHECK": botcheck,
           "OBGL_FINALIZE_JOB": "projects/p/locations/r/jobs/obgl-finalize"}
    server = bots_from_env(env, store, "http://league.test", checks=finalizer_in_process(env))
    assert server.checker is None
    server.queue.starter = None  # the finalize job is run below, by hand
    job_env = {**env, "OBGL_CHECK_JOB": "projects/p/locations/r/jobs/obgl-check", "OBGL_CHECK_BUCKET": f"local:{tmp_path / 'checks'}"}
    finalize = bots_from_env(job_env, store, "http://league.test", checks=True)
    assert isinstance(finalize.checker, JobCheck) and finalize.checker.runs.parent == "projects/p/locations/r"
    finalize.checker.runs, finalize.checker.poll = Runs(_job_env(tmp_path, botcheck)), 0
    sub = await server.create(ALICE, manifest())
    upload_all(server, sub, by_sha(WASM))
    await server.finalize(ALICE, sub["id"])
    await Finalizer(finalize).drain()
    done = await server.status(ALICE, sub["id"])
    assert done["state"] == "finalized" and done["bot"]["abi"] == 2, done
    assert [os.path.basename(a[1]) for a in no_coach_code_here] == ["check_job.py"]


@pytest.mark.parametrize("bots", [LOCAL, GCS])
@pytest.mark.parametrize("store", NOT_DEV + DEV)
def test_outside_development_bots_are_checked_only_in_the_check_job(bots, store, tmp_path):
    """The finalize job's bots (checks): a check job, or a development setup."""
    env = {**bots, **store, "OBGL_BOTCHECK": "/x"}
    if bots is LOCAL:
        env["OBGL_BOT_STORE"] = f"local:{tmp_path}"
    if bots is LOCAL and store in DEV:
        assert bots_from_env(env, MemoryStore(), "http://league.test", checks=True).checker is not None
        return
    with pytest.raises(ValueError, match="checked in the check job, never in a process that holds the store"):
        bots_from_env(env, MemoryStore(), "http://league.test", checks=True)


def test_the_guard_stops_a_botcheck_in_this_process(botcheck, no_coach_code_here):
    """The control: the guard above fails a test that runs botcheck here."""
    with pytest.raises(pytest.fail.Exception, match="a coach's module was run"):
        GoBotCheck(botcheck)(WASM)
