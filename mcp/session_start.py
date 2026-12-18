"""session_start.py: a signed-in coach starts a session for one of their bots.

The coach names a bot of theirs (and a version, else its highest semver). The
server makes it the session's challenger, against defenders drawn from the
house pool, and queues the session (session_queue.SessionQueue.add), which
starts its first wave. The browser and the coach's agent start one the
same way:

    POST /table/sessions/api/new   {"bot": name, "version": n (optional), "request": key (optional),
                                    "size": hands (optional: 10000, the default, or 100000)}
                                   -> {session, state, tables, url}
    MCP tool start_session(bot, version=None, request=None, size=10000)

A session's size is the hands it aims for, and sets its price
(credits.SIZES: 100 credits for 10,000, 900 for 100,000).

A request key makes a start safe to send again (a retry after a timeout,
a second click): the session's id is derived from the account and the key
(session_id), so the same key from the same account always names the same
session, and a start that finds it filed answers it, charging nothing
(SessionQueue.add, repeat). A key names one start of one bot version:
sent for another version or another size it is refused (409), and a start that failed
keeps its key (the key answers the failed session), so trying again takes
a new key. Without one, every start is a new session.

A bot must be one that plays at a six-seat table (ABI version 2), as its
version records it: a heads-up bot is refused, with why, and so is one
whose ABI the league cannot confirm, a version filed before versions
recorded their ABI among them. Nothing here runs a coach's module: that is
the check's (bots.py), in a process with no store.

The challenger's module and data are where the bots' bucket keeps them,
one object per sha256 (bot_files.bot_key). The house pool is a JSON file in
the image ($OBGL_SESSION_POOL):

    {"bots": [{"name", "module", "data" (optional), "peak_bytes"}, ...]}

module and data are paths relative to the file's folder (a wasm module,
a data folder). The server hashes them when it starts. The deploy stages
each file in the bots' bucket at house/<sha256>, where a wave fetches it:
`python mcp/session_start.py pool` lists each one as "<file> gs://<bucket>/house/<sha256>".
peak_bytes is the most wasm memory each bot has been seen to use. A
defender's memory is reserved from it at each table, and the scheduler
fits tables to the wave machines with it (session_run.py). A bot without
one reserves all its seat holds beside its data (a seat holds a bot's
memory and its data together, 1 GiB).

The env (session_starter_from_env): OBGL_SESSION_RUN_BUCKET turns it on
(session_queue.queue_from_env), and then the bots must be in a bucket
(OBGL_BOT_STORE=gcs:<bucket>) and OBGL_SESSION_POOL must name the pool.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import random
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import anyio.to_thread

import credits
import division_pool
from bot_files import bot_key, native_key
from bots import HEADS_UP, HEADS_UP_NOTE, RING, SEAT_BYTES, SEMVER, Bots, Refused, label_of
import session_run
from session_queue import Filing, NoTableFits, QueueError, Seat, SessionQueue, data_sha

HOUSE = "house/"  # the house bots' files in the bots' bucket, by sha256
REQUEST = re.compile(r"[A-Za-z0-9_-]{16,100}")  # a start's request key
LEAGUE_MAX = 20  # the most coaches' versions a session's pool draws (SessionStarter.defenders)


def session_id(account: str, request: str) -> str:
    """The session a request key names for an account. The account is in
    the hash, so one account's key never names another's session; 64 bits,
    as a random id has. No secret is needed: the id is no credential (each
    session page checks its owner), and an account can only ever reach the
    ids of its own keys."""
    h = hashlib.sha256(b"obgl session request\0" + account.encode() + b"\0" + request.encode())
    return "s-" + h.hexdigest()[:16]


class Ambiguous(QueueError):
    """A semver that names versions in more than one division, with none given."""

    status = 409


log = logging.getLogger("obgl.session_start")


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(1 << 20), b""):
            h.update(piece)
    return h.hexdigest()


def _pool_files(pool_file: str) -> list[tuple[dict, Path, list[tuple[str, Path]]]]:
    """Each house bot in the pool file: its entry, its module file, and its
    data files (path in its data folder, file)."""
    root = Path(pool_file).parent
    with open(pool_file, encoding="utf-8") as f:
        bots = json.load(f)["bots"]
    out = []
    for b in bots:
        data = []
        if b.get("data"):
            folder = root / b["data"]
            data = sorted((p.relative_to(folder).as_posix(), p) for p in folder.rglob("*") if p.is_file())
            if not data:
                raise ValueError(f"{pool_file}: {b['name']}'s data folder {folder} has no files")
        out.append((b, root / b["module"], data))
    return out


def load_pool(pool_file: str, bucket: str) -> list[Seat]:
    """The house pool as the session's defenders, each file where the
    deploy stages it: gs://<bucket>/house/<sha256>."""
    seats = []
    for b, module, data in _pool_files(pool_file):
        files = [{"path": p, "size": f.stat().st_size, "sha256": _sha_file(f)} for p, f in data]
        seats.append(Seat(b["name"], _sha_file(module), f"gs://{bucket}/{HOUSE}{_sha_file(module)}",
                          data_sha(files) if files else "",
                          {f["path"]: f"gs://{bucket}/{HOUSE}{f['sha256']}" for f in files},
                          sum(f["size"] for f in files), int(b.get("peak_bytes", 0))))
    return seats


def staging(pool_file: str, bucket: str) -> list[tuple[Path, str]]:
    """Each file the pool needs in the bucket: (the file, gs://bucket/house/<sha256>), once each."""
    out: dict[str, Path] = {}
    for _, module, data in _pool_files(pool_file):
        for f in [module, *(f for _, f in data)]:
            out.setdefault(f"gs://{bucket}/{HOUSE}{_sha_file(f)}", f)
    return [(f, gs) for gs, f in out.items()]


class SessionStarter:
    def __init__(self, queue: SessionQueue, bots: Bots, bucket: str, pool: Sequence[Seat],
                 rng: random.Random | None = None) -> None:
        self.queue, self.bots, self.bucket, self.pool = queue, bots, bucket, list(pool)
        self.rng = rng or random.SystemRandom()

    async def start(self, account: str, bot: str, version: int | str | None = None, request: str | None = None,
                    size: int | None = None, division: str | None = None) -> dict:
        """Queue a session for the account's bot: {session, state, tables}.
        With a request key, the session that key names for this account:
        queued by the first start that gives it, found by any later one.
        It draws from its version's division's pool: its defenders are the
        house fish (a Beginner version), or drawn from the Lightweight pool
        with fish filling the chairs it leaves (a League one: defenders).
        A Practice version (filed before Practice closed) is refused.
        Raises QueueError for one it refuses (no such bot, a heads-up bot,
        anything SessionQueue.add refuses), with a sentence the coach can act on."""
        if not isinstance(bot, str) or not bot or not (
                version is None or type(version) is int or isinstance(version, str) and SEMVER.fullmatch(version)):
            raise QueueError("name one of your bots (bot), and its version (semver, e.g. \"1.0.3\") if not its highest")
        if request is not None and not (isinstance(request, str) and REQUEST.fullmatch(request)):
            raise QueueError("a request key is 16 to 100 of A-Z a-z 0-9 _ - (a random one, made once per start: a UUID will do)")
        size = credits.DEFAULT_SIZE if size is None else size  # SessionQueue.add refuses one that is not a size
        if division == division_pool.PRACTICE:
            raise QueueError(division_pool.NOT_OPEN)
        if division is not None and division not in division_pool.OPEN:
            raise QueueError("division: " + " or ".join(division_pool.OPEN))
        try:
            entry = await self.bots.version(account, bot, version, division)
        except Refused as e:
            raise Ambiguous("; ".join(e.problems)) from None
        if entry is None:
            raise QueueError(f"you have no bot {bot!r}" + (f" at version {version}" if version is not None else "")
                             + (f" in {division}" if division is not None else "")
                             + ": submit it first (your bots are listed at GET /table/api/bots)")
        label = label_of(entry)
        abi = entry.get("abi")
        if abi == HEADS_UP:
            raise QueueError(f"{label} is {HEADS_UP_NOTE}")
        if abi != RING:
            raise QueueError(f"the league could not confirm that {label} is built for six seats (its check did not "
                             "say so, or it was filed before versions recorded it): submit it again")
        filing = await self.prepare(account, entry, size, session_id(account, request) if request is not None else None,
                                    repeat=request is not None)
        index = await self.queue.commit(filing)
        return {"session": index["plan"]["session"], "state": index["state"], "tables": index["plan"]["tables"]}

    async def prepare(self, account: str, entry: Mapping, size: int, sid: str | None = None,
                      repeat: bool = False) -> Filing:
        """A session for a six-seat version of the account's (Bots.version's
        entry, with its files), drawn and ready to file (session_queue.Filing):
        its challenger the version, named "<name> v<version>"; its defenders
        as start() says. sid: its id (None: a new one); repeat: a request
        that may come more than once, which answers the session filed
        under sid if there is one (SessionQueue.add). Without repeat a
        session filed under sid is refused (QueueError), in the transaction.
        Raises QueueError for one it refuses."""
        label = f"{entry['name']} v{entry['version']}"  # its seat's name, as the session pages know it
        division = division_pool.division_of(entry)
        if division not in division_pool.OPEN:  # filed before Practice closed: kept, but plays no more
            raise QueueError(f"{label_of(entry)} is a Practice version, and Practice is not open: "
                             "submit it again to beginner or league")
        module = entry["wasm"]["sha256"]
        # The artifact the league compiled of the module when it checked it
        # (bots.Bots._native), if there is one: a wave loads the bot from it.
        native = native_key(account, module)
        try:
            made = await anyio.to_thread.run_sync(lambda: self.bots.files.size(native)) is not None
        except Exception:  # only a faster start is lost: the wave compiles it
            log.warning("%s: whether its native artifact is there could not be read; queued without it", label, exc_info=True)
            made = False
        challenger = dataclasses.replace(self._seat(account, entry, label), division=division,
                                         native_url=f"gs://{self.bucket}/{native}" if made else "")
        coaches = await self.defenders(account, label, division_pool.pool_of(division))
        challenger, *pool = [await self._peaked(s) for s in [challenger, *coaches, *self.pool]]
        if challenger.data_bytes >= SEAT_BYTES:  # a version filed before the cap: it can sit nowhere
            raise QueueError(f"{label}'s data, {challenger.data_bytes:,} bytes, leaves it no memory: a seat holds a bot's "
                             f"memory and its data together, {SEAT_BYTES >> 20} MiB; submit it with less data")
        league, left_out = pool[:len(coaches)], []
        for s in [s for s in league if s.data_bytes >= SEAT_BYTES]:  # filed before the cap: no seat holds it
            log.warning("%s: %s has %d bytes of data, more than a seat holds; drawn without it", label, s.name, s.data_bytes)
            league.remove(s)
            left_out.append(s.name)
        while True:
            try:
                return await self.queue.prepare(account, challenger, [*league, *pool[len(coaches):]], session_id=sid,
                                                repeat=repeat, size=size, left_out=left_out)
            except NoTableFits:
                # Other coaches' data must never keep a session from starting: the version with the most
                # leaves the draw, until a table fits (with none left, fish fill every chair); if none is
                # left and still none fits, it is the challenger's own data.
                if not league:
                    raise
                drop = max(league, key=lambda s: s.data_bytes)
                log.warning("%s: no table fits with %s (%d bytes of data) in the draw; drawn without it",
                            label, drop.name, drop.data_bytes)
                league = [s for s in league if s is not drop]
                left_out.append(drop.name)



    def submitted(self, account: str, submission: str) -> str:
        """The id of the session a submission's version plays (bots.Bots.check
        files it with the version): from the submission's id, under a name
        no request key can take (a key has no ':')."""
        return session_id(account, "submission:" + submission)

    def _seat(self, account: str, entry: Mapping, name: str) -> Seat:
        """A version of the account's (Bots.version: with its files) as a
        bot for a session, named `name`. Its memory is as measured when it
        was checked (bots.Bots._memory), from which the session reserves
        its seats' memory; a version never measured has all a seat leaves
        beside its data (session.ChallengerReserve, session.Reserve)."""
        files = entry["files"]
        url = lambda sha: f"gs://{self.bucket}/{bot_key(account, sha)}"  # noqa: E731
        module = entry["wasm"]["sha256"]
        return Seat(name, module, url(module), data_sha(files) if files else "", {f["path"]: url(f["sha256"]) for f in files},
                    sum(f["size"] for f in files), int(entry.get("memory_bytes", 0)),
                    version=int(entry["version"]), bot=entry["name"])

    async def defenders(self, account: str, challenger: str, pool: str) -> list[Seat]:
        """The coaches' versions a session of the account's, drawing from `pool`,
        seats before the house fish: none in Beginner; in Lightweight up to
        LEAGUE_MAX drawn from the pool (division_pool.eligible: League
        versions filed in its window, none of the account's own), each
        version as likely as any other, so a coach with more versions in
        it is drawn more often. A table seats one version a coach at most
        (session.DrawLeague). If no table of the session would fit a
        machine with them all (their data), start draws without the
        largest, one at a time, down to none (the fish fill the chairs),
        and the index names those left out (left_out). A version gone since (deleted, its account
        too) or not six-seat is left out. Each is named by its label, made
        unique in the session (" #2" ...: the plan's names are), and
        carries its account and version."""
        if pool != division_pool.LIGHTWEIGHT:
            return []
        now = self.queue.clock()
        eligible = division_pool.eligible(await self.queue.store.get(*division_pool.KEY), now, account)
        picked = self.rng.sample(eligible, min(LEAGUE_MAX, len(eligible)))
        taken, out = {challenger, *(s.name for s in self.pool)}, []
        for e in picked:
            entry = await self.bots.version(e["account"], e["name"], e["version"])
            if entry is None or entry.get("abi") != RING or division_pool.division_of(entry) != division_pool.LEAGUE:
                continue  # gone since it was pooled (the version decides, not the pool record)
            name, k = f"{e['name']} v{e['version']}", 1
            while name in taken:
                k += 1
                name = f"{e['name']} v{e['version']} #{k}"
            taken.add(name)
            out.append(dataclasses.replace(self._seat(e["account"], entry, name), account=e["account"], version=e["version"]))
        return out

    async def _peaked(self, s: Seat) -> Seat:
        """s with the most memory it has been seen to use: its own peak, or
        what a session saw it use when it outgrew its seat (bot-peaks, filed
        by session_run), whichever is more."""
        if not s.peak_bytes:  # never measured: its seats are reserved whole
            return s
        seen = await self.queue.store.get(session_run.PEAKS, session_run.peak_key(s.entrant()))
        if seen is None or int(seen["peak_bytes"]) <= s.peak_bytes:
            return s
        return dataclasses.replace(s, peak_bytes=int(seen["peak_bytes"]))


def session_starter_from_env(env: Mapping[str, str], queue: SessionQueue | None, bots: Bots | None) -> SessionStarter | None:
    """The starter the env sets up with `queue`, or None if no sessions are queued here."""
    if queue is None:
        return None
    kind, _, bucket = env.get("OBGL_BOT_STORE", "").partition(":")
    if bots is None or kind != "gcs" or not bucket:
        raise ValueError("queued sessions need the bots in a bucket (OBGL_BOT_STORE=gcs:<bucket>): "
                         "the session job fetches them from there")
    pool_file = env.get("OBGL_SESSION_POOL", "")
    if not pool_file:
        raise ValueError("sessions are queued but OBGL_SESSION_POOL is not set: no house bots to play")
    return SessionStarter(queue, bots, bucket, load_pool(pool_file, bucket))


def main(argv: Sequence[str]) -> int:
    if len(argv) != 2 or argv[1] != "pool":
        print("usage: OBGL_SESSION_POOL=... OBGL_BOT_STORE=gcs:<bucket> python mcp/session_start.py pool", file=sys.stderr)
        return 2
    kind, _, bucket = os.environ.get("OBGL_BOT_STORE", "").partition(":")
    pool_file = os.environ.get("OBGL_SESSION_POOL", "")
    if kind != "gcs" or not bucket or not pool_file:
        print("set OBGL_SESSION_POOL and OBGL_BOT_STORE=gcs:<bucket>", file=sys.stderr)
        return 2
    for f, gs in staging(pool_file, bucket):
        print(f, gs)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
