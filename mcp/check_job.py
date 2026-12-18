"""The check job: the check of a submitted bot's module (bot_check.py), run
in a Cloud Run job whose account holds no store, no secret and no write to
the bots' bucket. A coach's module runs only here (and at the tables), never
in a process that can reach the accounts.

The finalize job (finalize.py) is the orchestrator. For each check, JobCheck
(below, its Checker) starts one execution with the request and a secret of
its own in the execution's env:

    OBGL_CHECK_REQUEST  the check (bot_check.CheckRequest, JSON): the submission,
                        the runner's start, and the module and data files to read,
                        each at the generation the finalize job read it back at
    OBGL_CHECK_AT       where its answer goes in the check bucket:
                        checks/<submission>/<start>-<random>/ (a name used once)
    OBGL_CHECK_SECRET   the HMAC key its verdict is signed with, made for this check

The job reads the files (the bots' bucket, OBGL_BOT_STORE: read only),
checks the module, and writes, each once, to the check bucket
(OBGL_CHECK_BUCKET):

    <at>native        the module's native artifact, if one was made
    <at>verdict.json  {"verdict": {...}, "mac": HMAC-SHA256(secret, the verdict as JSON)}

The verdict names the submission, the start and <at>, and the native
artifact's sha256 and size. JobCheck reads it when the execution has
succeeded, and takes it only if the MAC is the one its secret makes, it names
what was asked, and the native artifact is the one it names. It reads no
more of either than it can be (VERDICT_MAX, and the size named, at most
bot_check.NATIVE_MAX), plus one byte that shows an object is over. Anything else
(an execution that failed or ran out of time, no verdict, a verdict that is
not that) is a check the league could not finish (bots.CheckUnfinished: the
start counts, and after finalize.MAX_STARTS the submission is rejected). A
module that broke out of its sandbox here holds only its own check's secret,
so it can say only what its own check says; the bots it runs with are
bounded at every table anyway.

    python check_job.py      (the job's command; env as above, and
                              OBGL_BOTCHECK* as bot_check.checker_from_env reads)

This module imports no store, and the job refuses to start with one set
(test_check_job.py).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

import anyio
import anyio.to_thread

from bot_check import NATIVE_MAX, CheckRequest, Verdict, checker_from_env
from bot_files import BotFiles, Changed
from session_blobs import Blobs

log = logging.getLogger("obgl.check")

# Why a check the league could not finish rejects a submission, at its last start.
UNFINISHED = "the league could not finish checking it: submit it again"
# The largest verdict.json read. One is a few hundred bytes; its problems
# are botcheck's own words. Past this it is not a verdict, and the rest of
# it is never read.
VERDICT_MAX = 1 << 20
# Env that says a process can reach the store: the check job refuses to start with any of it.
STORE_ENV = ("OBGL_AUTH_STORE", "OBGL_AUTH_FILE", "FIRESTORE_EMULATOR_HOST", "OBGL_PUBLIC_URL")


def _canonical(verdict: Mapping) -> bytes:
    return json.dumps(verdict, sort_keys=True, separators=(",", ":")).encode()


def mac(secret: str, verdict: Mapping) -> str:
    return hmac.new(bytes.fromhex(secret), _canonical(verdict), hashlib.sha256).hexdigest()


def verdict_json(request: CheckRequest, at: str, verdict: Verdict | None, native: bytes | None) -> dict:
    """The verdict as the job writes it (None: a file changed under the check)."""
    out = {"sid": request.sid, "start": request.start, "at": at, "changed": verdict is None}
    if verdict is not None:
        out |= {"abi": verdict.abi, "problems": list(verdict.problems), "unfinished": verdict.unfinished,
                "memory": verdict.memory,
                "native": None if native is None else {"sha256": hashlib.sha256(native).hexdigest(), "size": len(native)}}
    return out


def check(env: Mapping[str, str], files: BotFiles, out: Blobs) -> None:
    """One check, as the job does it: the request from env, its files from
    files, its answer written to out (session_blobs.Blobs: the check bucket)."""
    request = CheckRequest.from_json(json.loads(env["OBGL_CHECK_REQUEST"]))
    at, secret = env["OBGL_CHECK_AT"], env["OBGL_CHECK_SECRET"]
    try:
        verdict = checker_from_env(env).verdict(files, request)
    except Changed:
        verdict = None
    native = verdict.native if verdict is not None else None
    if native is not None and not out.create(at + "native", native):
        raise RuntimeError(f"{at}native was there already")
    v = verdict_json(request, at, verdict, native)
    if not out.create(at + "verdict.json", json.dumps({"verdict": v, "mac": mac(secret, v)}).encode()):
        raise RuntimeError(f"{at}verdict.json was there already")
    log.info("check %s: submission %s start %d: %s", at, request.sid, request.start,
             "changed" if verdict is None else v["problems"] or v["unfinished"] or f"abi {v['abi']}")


class Runs(Protocol):
    """The Cloud Run API calls JobCheck makes (jobs.CloudRunWaves)."""

    def run(self, job: str, env: Mapping[str, str], tasks: int, timeout_s: int) -> str | None: ...

    def execution(self, name: str) -> dict: ...


@dataclass
class JobCheck:
    """The Checker that runs the check in the check job (bot_check.Checker):
    one execution per check, its verdict read back and verified. job: the
    job's name in runs' place; out: the check bucket (session_blobs.Blobs)."""
    runs: Runs
    job: str
    out: Blobs
    timeout: float = 600  # the execution's task timeout (check-job.yaml's): the longest check
    poll: float = 5
    clock: Callable[[], float] = time.monotonic

    async def run(self, files: BotFiles, request: CheckRequest) -> Verdict:  # noqa: ARG002: the job reads them
        at = f"checks/{request.sid}/{request.start}-{secrets.token_hex(8)}/"
        secret = secrets.token_hex(32)
        env = {"OBGL_CHECK_REQUEST": json.dumps(request.to_json()), "OBGL_CHECK_AT": at, "OBGL_CHECK_SECRET": secret}
        try:
            name = await anyio.to_thread.run_sync(lambda: self.runs.run(self.job, env, 1, int(self.timeout)))
        except Exception as e:
            log.warning("submission %s: its check could not be started: %s", request.sid, e)
            return Verdict(unfinished=UNFINISHED)
        if name is None:
            log.warning("submission %s: its check was started, but the answer did not name the execution", request.sid)
            return Verdict(unfinished=UNFINISHED)
        deadline = self.clock() + self.timeout + 120
        while True:
            try:
                ex = await anyio.to_thread.run_sync(lambda: self.runs.execution(name))
            except Exception as e:  # read again: a failed read says nothing about the check
                log.warning("submission %s: its check %s could not be read: %s", request.sid, name, e)
                ex = {}
            if ex.get("completionTime"):
                break
            if self.clock() > deadline:
                log.warning("submission %s: its check %s did not end in time", request.sid, name)
                return Verdict(unfinished=UNFINISHED)
            await anyio.sleep(self.poll)
        if ex.get("succeededCount") != 1:
            log.warning("submission %s: its check %s failed (%s)", request.sid, name,
                        {k: ex.get(k) for k in ("succeededCount", "failedCount", "cancelledCount")})
            return Verdict(unfinished=UNFINISHED)
        return await anyio.to_thread.run_sync(lambda: self.read(request, at, secret))

    def read(self, request: CheckRequest, at: str, secret: str) -> Verdict:
        """The verdict the check wrote at `at`, if it is the one asked for and
        signed with this check's secret; else a check the league could not
        finish. Changed if a file changed under the check."""
        def unsure(why: str) -> Verdict:
            log.warning("submission %s: the verdict at %s is not taken: %s", request.sid, at, why)
            return Verdict(unfinished=UNFINISHED)

        raw = self.out.get(at + "verdict.json", VERDICT_MAX)
        if raw is None:
            return unsure("there is none")
        if len(raw) > VERDICT_MAX:
            return unsure(f"it is over {VERDICT_MAX} bytes")
        try:
            got = json.loads(raw)
            v, said = got["verdict"], got["mac"]
            if not (isinstance(v, dict) and isinstance(said, str)):
                return unsure("not a verdict")
        except (ValueError, KeyError, TypeError):
            return unsure("not a verdict")
        if not hmac.compare_digest(said, mac(secret, v)):
            return unsure("its MAC is not this check's")
        if (v.get("sid"), v.get("start"), v.get("at")) != (request.sid, request.start, at):
            return unsure("it names another check")
        if v.get("changed") is True:
            raise Changed(f"a file of submission {request.sid} changed under its check")
        if not _well_formed(v):
            return unsure("not a verdict")
        abi, problems, unfinished, memory, n = v["abi"], v["problems"], v["unfinished"], v["memory"], v["native"]
        native = None
        if n is not None:
            if n["size"] > NATIVE_MAX:
                return unsure(f"its native artifact is over {NATIVE_MAX} bytes")
            native = self.out.get(at + "native", n["size"])  # one byte past what it names shows it is not that one
            if native is None or len(native) != n.get("size") or hashlib.sha256(native).hexdigest() != n.get("sha256"):
                return unsure("its native artifact is not the one it names")
        return Verdict(abi=abi, problems=tuple(problems), unfinished=unfinished, memory=memory, native=native)


def _int(x) -> bool:
    return type(x) is int


def _well_formed(v: dict) -> bool:
    """Whether a verdict has every field, each of its type, so what is filed from it is what Bots files."""
    memory, n = v.get("memory"), v.get("native", 0)
    return (all(k in v for k in ("abi", "problems", "unfinished", "memory", "native"))
            and (v["abi"] is None or _int(v["abi"]))
            and isinstance(v["problems"], list) and all(isinstance(p, str) for p in v["problems"])
            and (v["unfinished"] is None or isinstance(v["unfinished"], str))
            and isinstance(memory, dict) and (memory == {} or (len(memory) == 1 and (
                _int(memory.get("memory_bytes")) or isinstance(memory.get("memory_unmeasured"), str))))
            and (n is None or (isinstance(n, dict) and _int(n.get("size")) and n["size"] >= 0 and isinstance(n.get("sha256"), str))))


def job_check_from_env(env: Mapping[str, str]) -> JobCheck:
    """The check job the finalize job runs checks in: OBGL_CHECK_JOB
    (projects/<project>/locations/<region>/jobs/<name>) and the bucket its
    answers go to, OBGL_CHECK_BUCKET (gcs:<bucket>; local:<dir> in tests)."""
    from jobs import JOB_NAME, CloudRunWaves

    name = env.get("OBGL_CHECK_JOB", "")
    if not JOB_NAME.fullmatch(name):
        raise ValueError(f"OBGL_CHECK_JOB must be projects/<project>/locations/<region>/jobs/<name>, got {name!r}")
    parent, _, job = name.rpartition("/jobs/")
    return JobCheck(CloudRunWaves(parent), job, _out(env))


def _files(env: Mapping[str, str]) -> BotFiles:
    spec = env.get("OBGL_BOT_STORE", "")
    kind, _, where = spec.partition(":")
    if kind == "gcs" and where:
        from bot_files_gcs import GcsFiles

        return GcsFiles(where)
    if kind == "local" and where:
        from bot_files import LocalFiles

        return LocalFiles(where, "")
    raise ValueError(f"OBGL_BOT_STORE must be local:<dir> or gcs:<bucket>, got {spec!r}")


def _out(env: Mapping[str, str]) -> Blobs:
    spec = env.get("OBGL_CHECK_BUCKET", "")
    kind, _, where = spec.partition(":")
    if kind == "gcs" and where:
        from session_blobs import GcsBlobs

        return GcsBlobs(where, content_type="application/octet-stream")
    if kind == "local" and where:
        from session_blobs import LocalBlobs

        return LocalBlobs(where)
    raise ValueError(f"OBGL_CHECK_BUCKET must be gcs:<bucket> or local:<dir> (where the check job's answers go), got {spec!r}")


def main(env: Mapping[str, str] = os.environ) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    held = [k for k in STORE_ENV if env.get(k)]
    if held:
        raise SystemExit(f"the check job runs a coach's module and must not reach the store: unset {', '.join(held)}")
    check(env, _files(env), _out(env))


if __name__ == "__main__":
    main()
