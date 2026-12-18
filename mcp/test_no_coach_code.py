"""No process that holds the accounts' store runs a coach's module: the
web server checks no bot (it reads a version's ABI as filed), and runs
the Finalizer in process only in a development setup."""

import json
import os
import subprocess
import sys

import pytest

from bot_web import local_check_allowed
from server import finalizer_in_process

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
]

@pytest.mark.parametrize("bots, store, outcome", MAIN_CASES)
def test_main_runs_the_finalizer_in_process_only_in_development(bots, store, outcome, tmp_path):
    env = {**bots, **store}
    if bots is LOCAL:
        env["OBGL_BOT_STORE"] = f"local:{tmp_path / 'bots'}"
    if store is FILE:
        env["OBGL_AUTH_FILE"] = str(tmp_path / "auth.json")
    got = _main(env)
    if outcome == "dev":
        assert got == {"finalizer": "Finalizer", "served": True, "error": None, "checker": "LocalCheck"}, got
    else:
        assert not got["served"] and got["finalizer"] is None and "set OBGL_FINALIZE_JOB" in got["error"], got
    with_job = _main({**env, **JOB})  # a finalize job checks: the server serves and runs no Finalizer
    assert with_job == {"finalizer": None, "served": True, "error": None, "checker": None}, with_job  # nor a checker
