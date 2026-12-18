"""The check job (check_job.py): a coach's module is checked in a process
with no store, and the finalize job takes its verdict only when it is the
one asked for, signed with that check's secret."""

import hashlib
import json
import os
import re
import stat
import subprocess
import sys

import pytest

import check_job
from bot_check import NATIVE_MAX, CheckFile, CheckRequest
from bot_files import LocalFiles, bot_key, native_key
from bots import CHANGED, Bots, Limits
from check_job import UNFINISHED, VERDICT_MAX, JobCheck, mac
from finalize import Finalizer
from oauth.store import MemoryStore
from session_blobs import LocalBlobs, MemoryBlobs
from test_bots import ALICE, WASM, by_sha, manifest, upload_all

HERE = os.path.dirname(os.path.abspath(__file__))
NATIVE = b"obgl-native 1\nmodule m\nwasmtime v1\nmachine code"

# A botcheck that runs nothing: abi 2, fits, and a native artifact (bot_check.GoBotCheck's calls).
FAKE_BOTCHECK = """#!/bin/sh
cat > /dev/null
case "$1" in
  -data-bytes) exit 0 ;;
  -precompile) printf 'obgl-native 1\\nmodule m\\nwasmtime v1\\nmachine code' > "$2"; exit 0 ;;
  -) echo "abi 2"; exit 0 ;;
esac
exit 2
"""


@pytest.fixture
def botcheck(tmp_path):
    path = tmp_path / "botcheck"
    path.write_text(FAKE_BOTCHECK)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


class Runs:
    """The Run API, here: each execution is the check job run as its own
    process (python check_job.py), with the job's env and the execution's."""

    def __init__(self, env, answer=None):
        self.env, self.answer, self.ran = env, answer, []

    def run(self, job, env, tasks, timeout_s):
        assert (job, tasks) == ("obgl-check", 1)
        self.ran.append(dict(env))
        if self.answer is not None:  # a test's own: the execution as it says, no job run
            return self.answer(env)
        done = subprocess.run([sys.executable, os.path.join(HERE, "check_job.py")], env={**self.env, **env},
                              capture_output=True, timeout=60)
        name = f"executions/{len(self.ran)}"
        self.done = {"name": name, "completionTime": "now", "succeededCount": int(done.returncode == 0),
                     "failedCount": int(done.returncode != 0), "stderr": done.stderr.decode()}
        return name

    def execution(self, name):
        return self.done


def _job_env(tmp_path, botcheck):
    return {"PATH": os.environ["PATH"], "OBGL_BOT_STORE": f"local:{tmp_path / 'bots'}",
            "OBGL_CHECK_BUCKET": f"local:{tmp_path / 'checks'}", "OBGL_BOTCHECK": botcheck}


def _league(tmp_path, runs):
    files = LocalFiles(str(tmp_path / "bots"), "http://league.test")
    return Bots(MemoryStore(), files, JobCheck(runs, "obgl-check", LocalBlobs(str(tmp_path / "checks")), poll=0), Limits())


async def _queued(bots, data=None):
    sub = await bots.create(ALICE, manifest(data=data))
    upload_all(bots, sub, by_sha(WASM, *(data or {}).values()))
    await bots.finalize(ALICE, sub["id"])
    return sub["id"]


@pytest.mark.asyncio
async def test_a_bot_checked_in_the_check_job_is_filed_with_its_native_artifact(tmp_path, botcheck):
    runs = Runs(_job_env(tmp_path, botcheck))
    bots = _league(tmp_path, runs)
    sid = await _queued(bots, data={"w.bin": b"weights"})
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "finalized" and done["bot"]["abi"] == 2, (done, runs.done)
    sha = hashlib.sha256(WASM).hexdigest()
    assert b"".join(bots.files.read(native_key(ALICE, sha))) == NATIVE
    assert bots.files.size(bot_key(ALICE, sha)) == len(WASM)
    (env,) = runs.ran
    request = json.loads(env["OBGL_CHECK_REQUEST"])
    assert request["sid"] == sid and request["start"] == 1 and env["OBGL_CHECK_AT"].startswith(f"checks/{sid}/1-")
    assert [f["path"] for f in request["data"]] == ["w.bin"] and len(env["OBGL_CHECK_SECRET"]) == 64


def _forged(tmp_path, change):
    """An execution that 'succeeded' and left the verdict change(verdict, env) makes, signed as change says."""
    out = LocalBlobs(str(tmp_path / "checks"))

    class Forged(Runs):
        def __init__(self):
            super().__init__({}, answer=self.forge)

        def forge(self, env):
            request = json.loads(env["OBGL_CHECK_REQUEST"])
            at, secret = env["OBGL_CHECK_AT"], env["OBGL_CHECK_SECRET"]
            v = {"sid": request["sid"], "start": request["start"], "at": at, "changed": False, "abi": 2, "problems": [],
                 "unfinished": None, "memory": {}, "native": {"sha256": hashlib.sha256(NATIVE).hexdigest(), "size": len(NATIVE)}}
            out.create(at + "native", NATIVE)
            v, at_, key = change(v, at, secret)
            out.create(at_ + "verdict.json", json.dumps({"verdict": v, "mac": mac(key, v)}).encode())
            self.done = {"completionTime": "now", "succeededCount": 1}
            return "executions/1"
    return Forged()


OTHER = "ab" * 32
FORGERIES = {
    "honest": lambda v, at, s: (v, at, s),
    "another secret": lambda v, at, s: (v, at, OTHER),
    "another submission": lambda v, at, s: ({**v, "sid": "x" + v["sid"][1:]}, at, s),
    "another start": lambda v, at, s: ({**v, "start": v["start"] + 1}, at, s),
    "another place": lambda v, at, s: ({**v, "at": v["at"] + "x/"}, at, s),
    "not where asked": lambda v, at, s: (v, at + "x/", s),
    "another native": lambda v, at, s: ({**v, "native": {**v["native"], "sha256": "0" * 64}}, at, s),
    "a native of another size": lambda v, at, s: ({**v, "native": {**v["native"], "size": 1}}, at, s),
    "memory not a dict": lambda v, at, s: ({**v, "memory": [1]}, at, s),
    "memory of another kind": lambda v, at, s: ({**v, "memory": {"memory_bytes": "big"}}, at, s),
    "abi a bool": lambda v, at, s: ({**v, "abi": True}, at, s),
    "problems not words": lambda v, at, s: ({**v, "problems": [1]}, at, s),
    "a field missing": lambda v, at, s: ({k: x for k, x in v.items() if k != "memory"}, at, s),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("forgery", FORGERIES)
async def test_a_verdict_not_the_one_asked_for_files_nothing(tmp_path, forgery):
    """A verdict with another check's MAC, naming another submission,
    start or place, with a native artifact other than the one it names, or
    not of a verdict's shape, is a check the league could not finish: the
    start counts, nothing is filed."""
    bots = _league(tmp_path, _forged(tmp_path, FORGERIES[forgery]))
    sid = await _queued(bots)
    await Finalizer(bots).step()
    sub = await bots.store.get("bot-submissions", sid)
    if forgery == "honest":
        assert sub["state"] == "finalized"
        return
    assert sub["state"] == "checking" and sub["attempts"] == 1 and "retry_at" in sub, sub
    assert (await bots.list(ALICE))["bots"] == []
    assert bots.files.size(bot_key(ALICE, hashlib.sha256(WASM).hexdigest())) is None


class Reading(LocalBlobs):
    """The check bucket, keeping how many bytes of each object were read."""

    def __init__(self, root):
        super().__init__(root)
        self.read = {}

    def get(self, name, limit=None):
        got = super().get(name, limit)
        self.read[name.rsplit("/", 1)[1]] = None if got is None else len(got)
        return got


HUGE = 4 << 20
OVERSIZED = {  # each signed with the check's own secret, as a module that broke out of its sandbox could
    "a verdict over its cap": (lambda v, at, s: ({**v, "problems": ["x" * VERDICT_MAX]}, at, s),
                               {"verdict.json": VERDICT_MAX + 1}),
    "a verdict padded past its cap": (lambda v, at, s: (v, at, s), {"verdict.json": VERDICT_MAX + 1}),  # still JSON whole
    "a native longer than it names": (lambda v, at, s: (v, at, s), {"verdict.json": None, "native": len(NATIVE) + 1}),
    "a native named over its cap": (lambda v, at, s: ({**v, "native": {**v["native"], "size": NATIVE_MAX + 1}}, at, s),
                                    {"verdict.json": None}),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", OVERSIZED)
async def test_an_oversized_verdict_or_native_is_not_read_whole(tmp_path, case):
    """The finalize job reads no more of the check bucket than a verdict
    can be (VERDICT_MAX) and the native artifact it names (at most
    NATIVE_MAX), plus one byte that shows an object is over: a module that
    broke out of its sandbox and wrote a huge object at its own place
    cannot run the finalize job out of memory. Its check is one the league
    could not finish."""
    change, reads = OVERSIZED[case]
    forged = _forged(tmp_path, change)
    forge = forged.forge

    def longer(env):
        name = forge(env)
        if case == "a native longer than it names":
            path = tmp_path / "checks" / (env["OBGL_CHECK_AT"] + "native")
            path.write_bytes(NATIVE + b"x" * HUGE)
        if case == "a verdict padded past its cap":
            path = tmp_path / "checks" / (env["OBGL_CHECK_AT"] + "verdict.json")
            path.write_bytes(path.read_bytes() + b" " * VERDICT_MAX)
        return name

    forged.answer = longer
    out = Reading(str(tmp_path / "checks"))
    bots = Bots(MemoryStore(), LocalFiles(str(tmp_path / "bots"), "http://league.test"),
                JobCheck(forged, "obgl-check", out, poll=0), Limits())
    v = await bots.checker.run(bots.files, CheckRequest("s", 1, CheckFile("k", None, "s", 1), ()))
    assert v.unfinished == UNFINISHED
    for name, most in reads.items():
        got = out.read[name]
        assert got is not None and got <= (most if most is not None else VERDICT_MAX + 1), (name, got)
    if case == "a native named over its cap":
        assert "native" not in out.read


@pytest.mark.parametrize("blobs", ["memory", "local"])
def test_a_limited_get_reads_at_most_one_byte_past_its_limit(tmp_path, blobs):
    out = MemoryBlobs() if blobs == "memory" else LocalBlobs(str(tmp_path))
    out.create("a", b"0123456789")
    assert out.get("a", 4) == b"01234" and out.get("a", 10) == b"0123456789" and out.get("a", 0) == b"0"
    assert out.get("a") == b"0123456789" and out.get("b", 4) is None


@pytest.mark.asyncio
async def test_an_execution_that_failed_is_not_taken_even_with_a_verdict(tmp_path):
    forged = _forged(tmp_path, FORGERIES["honest"])
    honest = forged.forge
    forged.answer = lambda env: (honest(env), forged.done.update(succeededCount=0, failedCount=1))[0]
    bots = _league(tmp_path, forged)
    v = await bots.checker.run(bots.files, CheckRequest("s", 1, CheckFile("k", None, "s", 1), ()))
    assert v.unfinished == UNFINISHED


@pytest.mark.asyncio
async def test_an_earlier_starts_verdict_is_not_taken_at_a_later_start(tmp_path):
    """A verdict replayed from an earlier start (its own secret, its own
    place) at the next start: not taken."""
    honest = _forged(tmp_path, FORGERIES["honest"])
    bots = _league(tmp_path, honest)
    sid = await _queued(bots)
    request = CheckRequest(sid, 1, CheckFile("k", None, "s", 1), ())
    v = await bots.checker.run(bots.files, request)
    assert v.abi == 2 and v.native == NATIVE
    first = honest.ran[0]
    replay = _forged(tmp_path, lambda v, at, s: (v, at, s))
    replay.forge = lambda env: (setattr(replay, "done", {"completionTime": "now", "succeededCount": 1}), "executions/2")[1]
    replay.answer = replay.forge  # writes nothing: the earlier verdict is all there is
    check = JobCheck(replay, "obgl-check", LocalBlobs(str(tmp_path / "checks")), poll=0)
    again = await check.run(bots.files, CheckRequest(sid, 2, request.module, ()))
    assert again.unfinished == UNFINISHED and replay.ran[0]["OBGL_CHECK_AT"] != first["OBGL_CHECK_AT"]
    copied = check.read(CheckRequest(sid, 2, request.module, ()), first["OBGL_CHECK_AT"], replay.ran[0]["OBGL_CHECK_SECRET"])
    assert copied.unfinished == UNFINISHED  # read at the earlier place with this check's secret: refused too


@pytest.mark.asyncio
@pytest.mark.parametrize("execution", ["failed", "never ends", "not started", "unnamed"])
async def test_a_check_job_that_fails_is_a_check_unfinished(tmp_path, execution):
    clock = [0.0]

    class Broken(Runs):
        def __init__(self):
            super().__init__({})

        def run(self, job, env, tasks, timeout_s):
            if execution == "not started":
                raise RuntimeError("jobs.run: HTTP 503 (a test)")
            return None if execution == "unnamed" else "executions/1"

        def execution(self, name):
            clock[0] += 600
            return {"completionTime": "now", "succeededCount": 0, "failedCount": 1} if execution == "failed" else {}

    check = JobCheck(Broken(), "obgl-check", LocalBlobs(str(tmp_path / "checks")), poll=0, clock=lambda: clock[0])
    v = await check.run(None, CheckRequest("s", 1, CheckFile("k", None, "s", 1), ()))
    assert v.unfinished == UNFINISHED


@pytest.mark.asyncio
async def test_a_file_changed_under_the_job_rejects_the_submission(tmp_path):
    bots = _league(tmp_path, _forged(tmp_path, lambda v, at, s: ({**v, "changed": True}, at, s)))
    sid = await _queued(bots)
    await Finalizer(bots).drain()
    done = await bots.status(ALICE, sid)
    assert done["state"] == "rejected" and done["problems"] == [CHANGED], done


def test_the_check_job_imports_no_store_and_refuses_one(tmp_path, botcheck):
    """The job, run as itself, never loads the store or Firestore's client,
    and will not start with a store's env set."""
    files = LocalFiles(str(tmp_path / "bots"), "http://league.test")
    sha = hashlib.sha256(WASM).hexdigest()
    files.create(bot_key(ALICE, sha), WASM)
    env = {**_job_env(tmp_path, botcheck), "OBGL_CHECK_AT": "checks/s/1-x/", "OBGL_CHECK_SECRET": "cd" * 32,
           "OBGL_CHECK_REQUEST": json.dumps(CheckRequest("s", 1, CheckFile(bot_key(ALICE, sha), None, sha, len(WASM)), ()).to_json())}
    probe = ("import sys, runpy; sys.argv = ['check_job.py']; runpy.run_path('check_job.py', run_name='__main__'); "
             "bad = sorted(m for m in sys.modules if m.split('.')[0] in ('oauth', 'bots', 'credits', 'session_queue') "
             "or m.startswith('google.cloud.firestore')); print('STORE', bad)")
    env["OBGL_AUTH_STORE"] = ""  # as check-job.yaml blanks the image's
    done = subprocess.run([sys.executable, "-c", probe], cwd=HERE, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and "STORE []" in done.stdout, (done.stdout, done.stderr)
    assert LocalBlobs(str(tmp_path / "checks")).get("checks/s/1-x/verdict.json") is not None
    for k in check_job.STORE_ENV:
        held = subprocess.run([sys.executable, "check_job.py"], cwd=HERE, env={**env, k: "x"}, capture_output=True, text=True, timeout=60)
        assert held.returncode != 0 and "must not reach the store" in held.stderr, (k, held.stderr)


def test_the_check_jobs_deploy_sets_no_store():
    """check-job.yaml: its own account, the image's store setting blanked,
    no other store env, and the command the image runs."""
    with open(os.path.join(HERE, "..", "deploy", "cloudrun", "check-job.yaml"), encoding="utf-8") as f:
        text = f.read()
    names = dict(re.findall(r'- name: (\w+)\n\s+value: (.*)', text))
    assert names["OBGL_AUTH_STORE"] == '""' and not set(check_job.STORE_ENV) - {"OBGL_AUTH_STORE"} & set(names), names
    assert "serviceAccountName: obgl-check@PROJECT.iam.gserviceaccount.com" in text
    assert 'command: ["python", "./mcp/check_job.py"]' in text
