"""The check of a submitted bot's module: everything that runs a coach's
code, and nothing that reaches the league's store. Bots.check (bots.py)
reads the submission's files back and decides; a Checker says what the
module is:

- the wasm check: its ABI version, or why it can't run as a bot;
- for a six-seat bot, whether it starts beside its data (fits);
- its memory at a table against the house bots (measure);
- its native artifact (precompile), for session jobs and the ring.

LocalCheck does it in this process (the local stack, tests, and the check
job, check_job.py). On a deployed league it runs in the check job, a
process with no store: JobCheck (check_job.py) starts it and reads its
signed verdict. This module imports no store, so the check job doesn't
either (test_check_job.py).
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

import anyio
import anyio.to_thread

from bot_files import BotFiles, Changed

log = logging.getLogger("obgl.bots")

HEADS_UP = 1  # the ABI version of a heads-up bot (abi.VersionHeadsUp)
RING = 2  # the ABI version of a bot that plays at a ring table (abi.Version)

# The wasm check: a str is why the module cannot run as a bot; an int, the
# ABI version of one that can (1 heads-up only, 2 at a ring table too);
# None, one that can, its version not said.
WasmCheck = Callable[[bytes], "str | int | None"]


# The memory measurement: a module and its data's folder (None: no data)
# -> the most memory it used at the check's table (bytes), or why it has
# no measurement (str); BotRefused for a module that would not start.
Measure = Callable[[bytes, "str | None"], "int | str"]
# A bot whose data is larger than this is not measured: its data is staged
# on the checker's disk, which on Cloud Run is memory.
MEASURE_DATA_MAX = 128 << 20

# The largest native artifact kept. botcheck -precompile made 17.7 MB of
# machine code from a 7.1 MB module (2.5 times); this leaves the largest
# module the league takes (64 MiB) room for 4 times. One past it is not
# kept (its sessions compile the module), and a check job's verdict naming
# one is not read (check_job.py).
NATIVE_MAX = 256 << 20
# Whether a module can start beside its data, by its size (GoBotCheck.fits):
# BotRefused if its module starts with more memory than the data leaves.
# Every six-seat bot is asked, before (and apart from) its measurement.
# botcheck compiles the module and runs none of it: no data staged, no
# ABI preflight (the ordinary check has done that), no table.
Fits = Callable[[bytes, int], None]
# botcheck -data-bytes's exit when the module does not fit (its own code,
# so no other failure is taken for that refusal).
FITS_NOT = 3


class BotRefused(Exception):
    """A module that passed the load-time check but cannot be seated: it
    would not start (botcheck's measurement, exit 1). args[0] is botcheck's
    reason, every line of it."""


# Why a submission is rejected when the league could not check, MAX_STARTS
# times (finalize.py), whether its module fits beside its data: the league's
# failure, not the bot's (not TooLittleMemory, which says it does not fit).
FIT_UNCHECKED = "the league could not check whether its module fits beside its data: submit it again"


class GoBotCheck:
    """The wasm check as the arena does it: `botcheck` (poker/arena/cmd/botcheck)
    reads the module on stdin and exits 0 if it can run as a bot, saying its
    ABI version on stdout ("abi 2"), 1 with the
    reason on stderr if not. Any other ending is the checker's own failure,
    raised rather than blamed on the module.
    house (botcheck's -house specs) and native (its -native) are what
    measure() measures against; with no house, measure() is not set up."""

    def __init__(self, command: str, timeout: float = 120, house: Sequence[str] = (), native: str = "") -> None:
        self.command, self.timeout, self.house, self.native = command, timeout, list(house), native

    def measure(self, wasm: bytes, data: str | None) -> int | str:
        """The module's memory at botcheck's table against the house bots,
        with its data (a folder): its peak in bytes, or why it has none.
        BotRefused if the module would not start there; RuntimeError if
        botcheck could not measure."""
        if not self.house:
            raise RuntimeError("no house bots to measure against")
        args = [self.command] + [a for spec in self.house for a in ("-house", spec)]
        args += (["-native", self.native] if self.native else []) + (["-data", data] if data else []) + ["-"]
        done = subprocess.run(args, input=wasm, capture_output=True, timeout=self.timeout)
        if done.returncode == 1 and done.stderr.strip():
            raise BotRefused(done.stderr.decode(errors="replace").strip())
        lines = done.stdout.decode(errors="replace").splitlines()
        said = re.fullmatch(r"memory (\d+)|memory unmeasured: (.+)", lines[1]) if done.returncode == 0 and len(lines) == 2 else None
        if said is None:
            reason = done.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"botcheck could not measure (exit {done.returncode}): {reason[-500:]}")
        return int(said.group(1)) if said.group(1) else said.group(2)

    def fits(self, wasm: bytes, data_bytes: int) -> None:
        """BotRefused if the module, a six-seat bot the ordinary check has
        passed, starts with more memory than data_bytes of data leave it
        (botcheck -data-bytes, exit 3: it compiles the module and runs none
        of it); None if it fits (exit 0). Anything else, a timeout included,
        is botcheck's failure, not the bot's: RuntimeError (or
        subprocess.TimeoutExpired), which the caller does not take for a
        refusal."""
        done = subprocess.run([self.command, "-data-bytes", str(data_bytes), "-"], input=wasm,
                              capture_output=True, timeout=self.timeout)
        if done.returncode == FITS_NOT and done.stderr.strip():
            raise BotRefused(done.stderr.decode(errors="replace").strip())
        if done.returncode != 0:
            reason = done.stderr.decode(errors="replace").strip()
            raise RuntimeError(f"botcheck -data-bytes failed (exit {done.returncode}): {reason[-500:]}")

    def precompile(self, wasm: bytes) -> bytes:
        """The module's native artifact (botcheck -precompile), for a module
        the check passes; RuntimeError if botcheck did not make one."""
        with tempfile.TemporaryDirectory(prefix="obgl-native-") as folder:
            out = os.path.join(folder, "bot.native")
            done = subprocess.run([self.command, "-precompile", out, "-"], input=wasm, capture_output=True, timeout=self.timeout)
            if done.returncode != 0 or not os.path.exists(out):
                reason = done.stderr.decode(errors="replace").strip()
                raise RuntimeError(f"botcheck -precompile failed (exit {done.returncode}): {reason[-500:]}")
            with open(out, "rb") as f:
                return f.read()

    def __call__(self, wasm: bytes) -> str | int | None:
        done = subprocess.run([self.command, "-"], input=wasm, capture_output=True, timeout=self.timeout)
        if done.returncode == 0:
            said = re.fullmatch(r"abi (\d+)\s*", done.stdout.decode(errors="replace"))
            return int(said.group(1)) if said else None
        reason = done.stderr.decode(errors="replace").strip()
        if done.returncode == 1 and reason:
            return reason
        raise RuntimeError(f"botcheck failed (exit {done.returncode}): {reason[-500:]}")


@dataclass(frozen=True)
class CheckFile:
    """A file the check reads: its key in the bots' bucket, the generation
    it was read back at (None: as it is, a file the account kept from an
    earlier version), its sha256 and size, and for a data file its path."""
    key: str
    generation: str | None
    sha256: str
    size: int
    path: str = ""

    def to_json(self) -> dict:
        return {"key": self.key, "generation": self.generation, "sha256": self.sha256, "size": self.size, "path": self.path}

    @staticmethod
    def from_json(d: dict) -> CheckFile:
        return CheckFile(d["key"], d["generation"], d["sha256"], d["size"], d["path"])


@dataclass(frozen=True)
class CheckRequest:
    """One check: of submission `sid` at its runner's start `start`
    (finalize.py), of its module and its data files, as read back."""
    sid: str
    start: int
    module: CheckFile
    data: tuple[CheckFile, ...]

    def to_json(self) -> dict:
        return {"sid": self.sid, "start": self.start, "module": self.module.to_json(),
                "data": [f.to_json() for f in self.data]}

    @staticmethod
    def from_json(d: dict) -> CheckRequest:
        return CheckRequest(d["sid"], d["start"], CheckFile.from_json(d["module"]),
                            tuple(CheckFile.from_json(f) for f in d["data"]))


@dataclass(frozen=True)
class Verdict:
    """What a check says. problems: why the bot is refused (the bot's fault;
    nothing else counts then). unfinished: why the league could not finish
    the check (its own fault: the runner counts the start and tries again).
    Otherwise abi (the module's ABI version, None if it doesn't say: only
    a six-seat bot is checked further), memory (for its version: memory_bytes
    or memory_unmeasured; {} where versions are not measured) and native
    (its native artifact, or None if none was made)."""
    abi: int | None = None
    problems: tuple[str, ...] = ()
    unfinished: str | None = None
    memory: dict = field(default_factory=dict)
    native: bytes | None = None


class Checker(Protocol):
    async def run(self, files: BotFiles, request: CheckRequest) -> Verdict:
        """The verdict on the request's module. Raises bot_files.Changed if
        a file is no longer at its generation, and anything else for a
        failure of the runner's own (the bucket)."""
        ...


@dataclass
class LocalCheck:
    """The check in this process. wasm: the wasm check (GoBotCheck);
    fits: whether a six-seat module starts beside its data (GoBotCheck.fits;
    None: not asked); measure: its memory at a table (GoBotCheck.measure;
    None: versions are not measured); precompile: its native artifact
    (GoBotCheck.precompile; None: none is made, and sessions compile the
    coach's module)."""
    wasm: WasmCheck
    measure: Measure | None = None
    fits: Fits | None = None
    precompile: Callable[[bytes], bytes] | None = None

    async def run(self, files: BotFiles, request: CheckRequest) -> Verdict:
        return await anyio.to_thread.run_sync(lambda: self.verdict(files, request))

    def verdict(self, files: BotFiles, request: CheckRequest) -> Verdict:
        """The check, step by step, each only for a module the one before
        passed. A failure of the wasm check itself (RuntimeError) is raised:
        not the bot's."""
        sid = request.sid
        module = b"".join(files.read(request.module.key, request.module.generation))
        checked = self.wasm(module)
        if isinstance(checked, str):
            return Verdict(problems=(f"wasm: {checked}",))
        if checked != RING:  # a heads-up bot, or one that won't say: checked no further
            return Verdict(abi=checked)
        if self.fits is not None:
            try:
                self.fits(module, sum(f.size for f in request.data))
            except BotRefused as refused:
                log.info("submission %s: refused at the check (its module starts with more memory than its data leaves)", sid)
                return Verdict(abi=checked, problems=tuple(str(refused).splitlines()))
            except Exception as e:
                log.warning("submission %s: whether its module fits beside its data could not be checked: %r", sid, e)
                return Verdict(abi=checked, unfinished=FIT_UNCHECKED)
        memory = self._memory(files, request, module)
        if "refused" in memory:
            return Verdict(abi=checked, problems=tuple(memory["refused"]))
        return Verdict(abi=checked, memory=memory, native=self._native(sid, module))

    def _memory(self, files: BotFiles, request: CheckRequest, module: bytes) -> dict:
        """{"memory_bytes": its peak at the check's table}, or
        {"memory_unmeasured": why not} (each logged, so how often bots go
        unmeasured can be counted); {} where versions are not measured;
        {"refused": problems} for a bot that would not start. Its data is
        staged in a folder; a bot whose data is too big to stage is not
        measured (it has been checked to fit beside its data, as every bot is)."""
        if self.measure is None:
            return {}
        sid, size = request.sid, sum(f.size for f in request.data)
        why: int | str
        if size > MEASURE_DATA_MAX:
            why = f"its data, {size >> 20} MiB, is more than the {MEASURE_DATA_MAX >> 20} MiB a check stages"
        else:
            try:
                with tempfile.TemporaryDirectory(prefix="obgl-measure-") as folder:
                    for f in request.data:
                        path = os.path.join(folder, *f.path.split("/"))
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with open(path, "wb") as out:
                            for piece in files.read(f.key, f.generation):
                                out.write(piece)
                    why = self.measure(module, folder if request.data else None)
            except Changed:
                raise  # a file not at the generation read back: the submission's, not a measurement's failure
            except BotRefused as refused:
                log.info("submission %s: refused at the check (it would not start, or ran out of memory)", sid)
                return {"refused": str(refused).splitlines()}
            except subprocess.TimeoutExpired:
                log.warning("submission %s: its memory measurement timed out", sid)
                why = "its measurement timed out"
            except Exception:
                log.exception("submission %s: its memory could not be measured", sid)
                why = "the league could not measure it"
        if isinstance(why, int):
            log.info("submission %s: bot memory measured, %d MiB", sid, why >> 20)
            return {"memory_bytes": why}
        log.info("submission %s: bot memory unmeasured: %s", sid, why)
        return {"memory_unmeasured": why}

    def _native(self, sid: str, module: bytes) -> bytes | None:
        """The module's native artifact, or None: one that cannot be made
        is logged, and the version filed all the same (its sessions compile it)."""
        if self.precompile is None:
            return None
        try:
            native = self.precompile(module)
        except Exception:
            log.exception("submission %s: no native artifact was made; its sessions compile it", sid)
            return None
        if len(native) > NATIVE_MAX:
            log.warning("submission %s: its native artifact, %d bytes, is over %d: not kept; its sessions compile it",
                        sid, len(native), NATIVE_MAX)
            return None
        return native


def checker_from_env(env: Mapping[str, str]) -> LocalCheck:
    """The check OBGL_BOTCHECK (botcheck) does, measuring against
    OBGL_BOTCHECK_HOUSE's house bots if it names any."""
    command = env.get("OBGL_BOTCHECK")
    if not command:
        raise ValueError("OBGL_BOT_STORE is set but OBGL_BOTCHECK is not: submitted modules cannot be checked")
    check = GoBotCheck(command, house=env.get("OBGL_BOTCHECK_HOUSE", "").split(), native=env.get("OBGL_BOTCHECK_NATIVE", ""))
    return LocalCheck(check, measure=check.measure if check.house else None, fits=check.fits, precompile=check.precompile)
