"""The six-seat table's keeping (ring_web.py): the web, not the ring
table service, owns each account's table.

The ring table service (poker/arena/cmd/ringtable, run with -snapshots)
holds no credential and keeps tables in memory only. Every answer that
changed a table carries the table's snapshot (its API.md, "Snapshots"); the
web takes it off before anything goes on to a page or an agent (it holds the
seed, which shows every card to come, and the seat codes), checks it, and
keeps it here:

    live-tables/<account>        {table, copy, seq, snapshot, cookie, saved_at}: the account's table
    live-seats/<sha256(code)>    {account, table}: whose table a seat code is at

When the service answers that it has no such table (a new instance, another
one, or one that let it go), the web restores the kept snapshot there and
asks again. A seat code is a secret, so its record is keyed by its hash,
as watch tokens were. The codes themselves are in the kept snapshot, raw
(`ais[].code`): a restore gives the table back its seat codes, so they
can't be hashed there. Deleting an account (deploy/cloudrun/
delete_account.py) removes its live-tables record, snapshot and codes with
it, and its live-seats records.

A snapshot the web refuses is not kept, and the change it holds is never
answered as done: ring_web.py drops the copy it came from and tells the
caller the change didn't happen. So nothing a legal table does may outgrow
the checks: the service keeps only the names still in use (its maxNames),
far below _NAMES.

A snapshot comes back from the process that runs coaches' code, so it is
untrusted input: it is checked against the shape the service writes
(check), refused over 64 KiB, kept only under the account the web chose,
and a version it seats is restored only if it is one of that account's
(RingVersions.for_snapshot), never signed for otherwise.

Which snapshot is kept (decide): two instances of the service may each
hold a copy of one table, and one copy's answers may reach the web out of
order. Each snapshot names its copy (`copy`) and the `seq` the copy began
at (`base`). A snapshot of the kept copy is kept when its `seq` is past
the kept one (a later one is already kept: superseded, not an error); one
of another copy only when it was made from exactly the kept table, at its
first change (from == base == the kept seq); any other is refused, and the
web drops that copy where it is (ring_web.py). Plain compare-and-set on
`from` alone would keep the second change of a copy that fell behind,
whose `from` can equal the kept `seq` by chance.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping
from typing import Any

import anyio.to_thread

from bot_files import bot_key, native_key
from bots import RING
from oauth.store import AuthStore, Record

KIND = "live-tables"
SEATS = "live-seats"
MAX_SNAPSHOT = 64 << 10  # bytes of a snapshot's JSON: the ring table's are about 5-20 KiB
MAX_COOKIE = 4096  # bytes of the service's affinity cookie kept for a table
YOURS = 10  # versions the page offers a chair, newest first
URL_SECONDS = 600  # how long a signed URL to a version's file lasts: its load takes at most 3 minutes (versions.go)

log = logging.getLogger("obgl.live")


class Refused(Exception):
    """A snapshot (or a seat in one) the web will not keep or restore."""


class Conflict(Exception):
    """A snapshot of a copy of the table other than the one kept, and not
    made from it: another copy moved on first."""


SAVE, SUPERSEDED, HELD = "save", "superseded", "held"  # HELD: only_new, and the account has a table


def seat_key(code: str) -> str:
    """A seat code's record key: its sha256, so the store holds no codes as keys."""
    return hashlib.sha256(code.encode()).hexdigest()


# ---- the snapshot's shape --------------------------------------------------------
# What poker/arena/cmd/ringtable/snapshot.go and poker/arena/session/snapshot.go
# write, and nothing else: a key the service does not write, a wrong type or
# too many of something is refused. (field: (type, required))

_HEX16 = re.compile(r"[0-9a-f]{16}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_SEED = re.compile(r"[0-9]{1,20}")
_CODE = re.compile(r"seat_[A-Za-z0-9_-]{8,64}")
_CARD = re.compile(r"[2-9TJQKA][cdhs]")
_NAMES = 64  # names, players: a table seats few (ringtable's maxNames, 21); this is far past any real one


def _int(lo: int = 0, hi: int = 1 << 62):
    return ("int", lo, hi)


def _str(pattern: re.Pattern | None = None, most: int = 200):
    return ("str", pattern, most)


BOOL = ("bool",)


def _list(item, most: int):
    return ("list", item, most)


def _obj(fields: dict):
    return ("obj", fields)


_VERSION = _obj({"name": (_str(most=48 * 4), True), "module": (_str(_HEX64), True), "data": (_str(_HEX64), False),
                 "peak": (_int(1), True)})
_PLAYER = _obj({"name": (_str(), True), "bot": (_str(most=100), False), "version": (_VERSION, False),
                "owner": (BOOL, False), "gone": (BOOL, False), "drawn": (BOOL, False)})
_SESSION = _obj({
    "deck": (_int(), True), "seed": (_str(_SEED), True), "hands": (_int(), True), "button": (_int(0, 5), True),
    "replaced": (_int(), True), "entries": (_int(), True), "stopped": (_str(most=500), False),
    "chairs": (_list(_obj({"entry": (_int(), True), "rand": (_str(most=200), True), "from": (_int(), True),
                           "to": (_int(), True), "stack": (_int(), True), "bought": (_int(), True),
                           "rebuys": (_int(), True), "off": (_int(), True)}), 6), True),
    "current": (_obj({"hand": (_int(), True), "button": (_int(0, 5), True), "stacks": (_list(_int(), 6), True),
                      "actions": (_list(_obj({"kind": (_int(0, 255), True), "to": (_int(), False)}), 1000), True)}),
                False),
})
SNAPSHOT = _obj({
    "seq": (_int(1), True), "from": (_int(), True), "copy": (_str(_HEX16), True), "base": (_int(), True),
    "table": (_str(_HEX16), True), "owner": (_str(most=300), False), "owned": (BOOL, False),
    "you": (_int(-1, 5), True), "stood": (BOOL, False), "me": (_int(-1, _NAMES), True), "swapped": (_int(), True),
    "names": (_list(_str(), _NAMES), True), "players": (_list(_PLAYER, _NAMES), True),
    "chairs": (_list(_int(0, _NAMES), 6), True),
    "next": (_list(_obj({"chair": (_int(0, 5), True), "player": (_int(0, _NAMES), True)}), 6), False),
    "ais": (_list(_obj({"chair": (_int(0, 5), True), "code": (_str(_CODE), True), "made": (_int(), True),
                        "seat": (_int(-1, _NAMES), True), "name": (_str(most=200), False), "acted": (BOOL, False),
                        "joined": (BOOL, False)}), 6), False),
    "reset": (_obj({"hand": (_int(), True), "bases": (_list(_obj({
        "from": (_int(), True), "hands": (_int(), True), "net": (_int(-(1 << 62)), True), "rebuys": (_int(), True)}), 6), True)}),
        False),
    "log": (_list(_obj({"hand": (_int(), True), "board": (_list(_str(_CARD), 5), False), "note": (_str(most=600), False),
                        "wins": (_list(_obj({"name": (_str(most=200), True), "owner": (BOOL, False), "got": (_int(1), True),
                                             "holds": (_str(most=60), False), "cards": (_list(_str(_CARD), 2), False)}), 6),
                                 False)}), 60), False),
    "left": (_list(_str(most=600), 6), False),
    "session": (_SESSION, True),
})


def _shape(value: Any, spec: tuple, at: str) -> None:
    kind = spec[0]
    if kind == "int":
        if type(value) is not int or not spec[1] <= value <= spec[2]:
            raise Refused(f"{at}: not a whole number from {spec[1]} to {spec[2]}")
    elif kind == "str":
        if type(value) is not str or len(value) > spec[2] or spec[1] is not None and not spec[1].fullmatch(value):
            raise Refused(f"{at}: not the text it should be")
    elif kind == "bool":
        if type(value) is not bool:
            raise Refused(f"{at}: not true or false")
    elif kind == "list":
        if type(value) is not list or len(value) > spec[2]:
            raise Refused(f"{at}: not a list of at most {spec[2]}")
        for i, item in enumerate(value):
            _shape(item, spec[1], f"{at}[{i}]")
    else:
        fields = spec[1]
        if type(value) is not dict:
            raise Refused(f"{at}: not an object")
        stray = sorted(set(value) - set(fields))
        if stray:
            raise Refused(f"{at}: keys a snapshot has none of: {stray}")
        for name, (sub, required) in fields.items():
            if name in value:
                _shape(value[name], sub, f"{at}.{name}")
            elif required:
                raise Refused(f"{at}: no {name}")


def check(snap: Any, account: str) -> None:
    """Refused unless snap is a snapshot as the ring table service writes
    them, at most MAX_SNAPSHOT bytes, of a table `account` owns."""
    size = len(json.dumps(snap, separators=(",", ":"), ensure_ascii=False).encode())  # UTF-8, as the ring table budgets it
    if size > MAX_SNAPSHOT:
        raise Refused(f"a snapshot of {size} bytes: the most kept is {MAX_SNAPSHOT}")
    _shape(snap, SNAPSHOT, "snapshot")
    if not snap.get("owned") or snap.get("owner") != account:
        raise Refused("a snapshot of a table this account does not own")
    for c in snap["session"]["chairs"]:
        try:
            base64.b64decode(c["rand"], validate=True)
        except ValueError:
            raise Refused("snapshot.session.chairs: a random source that is not base64") from None
    n = len(snap["players"])
    if len(snap["chairs"]) != 6 or any(i >= n for i in snap["chairs"]) or snap["me"] >= n or \
            any(q["player"] >= n for q in snap.get("next", [])) or any(a["seat"] >= n for a in snap.get("ais", [])):
        raise Refused("a snapshot whose chairs name no player")
    if snap["from"] != snap["seq"] - 1 or snap["base"] > snap["from"]:
        raise Refused("a snapshot whose seq, from and base don't follow")


def decide(stored: Record | None, snap: Mapping, new: bool) -> str:
    """Whether to keep snap over the stored record (SAVE), or leave it for
    a later snapshot of the same copy already kept (SUPERSEDED); Conflict
    if another copy of the table moved on first (the module's docstring)."""
    if stored is None or new:
        return SAVE  # no table kept, or the account has opened a new one
    if snap["table"] != stored["table"]:
        raise Conflict(f"a snapshot of table {snap['table']}: the account's is {stored['table']}")
    if snap["copy"] == stored["copy"]:
        return SAVE if snap["seq"] > stored["seq"] else SUPERSEDED
    if snap["from"] == snap["base"] == stored["seq"]:
        return SAVE
    raise Conflict(f"copy {snap['copy']} of table {snap['table']} at {snap['from']} from {snap['base']}: "
                   f"copy {stored['copy']} at {stored['seq']} is kept")


_ANY = object()  # save(over=): no record read by the failed save


def kept_already(kept: Record | None, snap: Mapping) -> bool:
    """Whether the kept record holds snap, or a later state of its copy."""
    return kept is not None and kept.get("copy") == snap.get("copy") and kept.get("seq", -1) >= snap.get("seq", 0)


def codes(snap: Mapping | None) -> set[str]:
    return {a["code"] for a in (snap or {}).get("ais", [])}


class LiveTables:
    """The accounts' tables and seat codes, in the auth store."""

    def __init__(self, store: AuthStore, clock=time.time) -> None:
        self.store, self.clock = store, clock

    async def get(self, account: str) -> Record | None:
        return await self.store.get(KIND, account)

    async def account_of(self, code: str) -> str | None:
        """The account whose table seat code `code` is at, if one was kept."""
        rec = await self.store.get(SEATS, seat_key(code))
        if rec is None:
            return None
        # A record the save that took the code off the table failed to
        # delete (save()): the kept table no longer has the code.
        kept = await self.store.get(KIND, rec["account"])
        if kept is None or code not in codes(kept.get("snapshot")):
            return None
        return rec["account"]

    async def save(self, account: str, snap: Mapping, *, new: bool, cookie: str | None, only_new: bool = False,
                   seen: list | None = None, again: bool = False, over: Any = _ANY) -> str:
        """Keep snap (checked) as the account's table, with the service's
        affinity cookie, and a record for each of its seat codes, in one
        transaction: SAVE, SUPERSEDED or HELD (nothing written; HELD: only_new,
        and the account has a table, decided in the same transaction);
        Conflict, or Refused for a seat code another account's table holds. A
        seat code the table no longer has loses its record after.

        seen, if given, is set to [the account's record as the transaction
        read it]. again makes it the save of snap again after one whose
        outcome is unknown: snap, or a later state of its copy, already kept
        is SAVE with nothing written, whatever else is known. over is the
        record the failed save read, if it read one: a record other than
        that is Conflict, never replaced. With no over the failed save wrote
        nothing (it never read), so this is its first save, decided as above."""
        mine = sorted(codes(snap))
        keys = [(KIND, account), *((SEATS, seat_key(c)) for c in mine)]
        before: list[Record | None] = [None]
        verdict: list[str] = [SAVE]
        settled = [False]

        def change(got):
            stored = got[(KIND, account)]
            if seen is not None:
                seen[:] = [stored]
            if again and kept_already(stored, snap):
                verdict[0], settled[0] = SAVE, True
                return None
            if over is not _ANY:
                if stored != over:
                    raise Conflict(f"the account's table changed since a save of table {snap['table']} whose "
                                   f"outcome is unknown")
            verdict[0], before[0] = HELD if only_new and stored is not None else decide(stored, snap, new), stored
            if verdict[0] != SAVE:
                return None
            writes = {(KIND, account): {"table": snap["table"], "copy": snap["copy"], "seq": snap["seq"],
                                        "snapshot": dict(snap), "cookie": cookie, "saved_at": self.clock()}}
            for c in mine:
                rec, want = got[(SEATS, seat_key(c))], {"account": account, "table": snap["table"]}
                if rec is not None and rec.get("account") != account:
                    raise Refused("a snapshot naming a seat code of another account's table")
                if rec != want:
                    writes[(SEATS, seat_key(c))] = want
            return writes

        await self.store.transact(keys, change)
        if verdict[0] == SAVE and not settled[0]:
            # After the commit, so best-effort: a record left behind names a
            # code the kept table no longer has, which account_of ignores.
            for c in codes((before[0] or {}).get("snapshot")) - set(mine):
                try:
                    await self.store.delete(SEATS, seat_key(c))
                except Exception:
                    log.warning("seat code record of %s's table not deleted; account_of ignores it", account, exc_info=True)
        return verdict[0]

    async def keep_cookie(self, account: str, table: str, cookie: str | None) -> None:
        """The service's affinity cookie for the account's table, as its
        last answer set it (an answer that changed nothing has no snapshot
        to keep it with)."""

        def change(rec):
            if rec is None or rec["table"] != table or rec.get("cookie") == cookie:
                return None
            return {**rec, "cookie": cookie}

        await self.store.update(KIND, account, change)


def ring_cookie(set_cookies: list[str]) -> str | None:
    """The Cookie header that replays what the service set (Cloud Run's
    session affinity cookie, whatever it is named): each cookie's
    name=value, attributes dropped; None if it set none, or too much to
    keep."""
    pairs = [c.split(";", 1)[0].strip() for c in set_cookies]
    pairs = [p for p in pairs if "=" in p and p.split("=", 1)[0]]
    cookie = "; ".join(pairs)
    return cookie if cookie and len(cookie) <= MAX_COOKIE else None


# ---- coaches' versions -----------------------------------------------------------


class RingVersions:
    """A coach's versions as the ring table service seats them (its API.md,
    "Coaches' versions"): the account's own checked six-seat versions only,
    with short-lived signed URLs to their files. The web is the only gate to
    the bots' bucket: the service holds no credential."""

    def __init__(self, bots, seconds: int = URL_SECONDS) -> None:
        self.bots, self.seconds = bots, seconds

    async def seat(self, account: str, name: str, number: int) -> dict:
        """The account's version `number` of bot `name`, to give a chair:
        Refused (with words for the page) if there is no such version, it
        is not a checked six-seat version, or it was never measured."""
        entry, label, peak = await self._entry(account, name, number)
        return await anyio.to_thread.run_sync(lambda: self._signed(account, entry, label, peak))

    async def for_snapshot(self, account: str, snap: Mapping) -> list[dict]:
        """Each version a kept snapshot seats, with fresh files: Refused if
        one is not the account's own (its name, module, data and peak all
        as the account's version has them)."""
        out, seen = [], set()
        for p in snap.get("players", []):
            v = p.get("version")
            key = None if v is None else (v["name"], v["module"], v.get("data", ""), v["peak"])
            if key is None or key in seen:
                continue
            seen.add(key)
            entry = await self._match(account, v)
            if entry is None:
                raise Refused(f"the kept table seats version {v['name']!r} (module {v['module'][:12]}), "
                              "which is not one of this account's")
            out.append(await anyio.to_thread.run_sync(lambda: self._signed(account, entry, v["name"], v["peak"])))
        return out

    async def yours(self, account: str) -> list[dict]:
        """The account's versions a chair may hold, for the page's picker:
        checked six-seat versions with a measured peak, the newest YOURS
        first, each {name, version}. None kept, or no bots here: []."""
        if self.bots is None:
            return []
        out = []
        for v in sorted((await self.bots.list(account))["bots"], key=lambda v: v.get("created_at", 0), reverse=True):
            peak = v.get("memory_bytes")
            if v.get("abi") == RING and type(peak) is int and peak > 0:
                out.append({"name": v["name"], "version": v["version"]})
                if len(out) == YOURS:
                    break
        return out

    async def _entry(self, account: str, name: str, number: int) -> tuple[dict, str, int]:
        if self.bots is None:
            raise Refused("this server keeps no bots, so no version can sit at the table")
        entry = await self.bots.version(account, name, number)
        if entry is None:
            raise Refused(f"you have no version {number} of {name!r}")
        label = f"{entry['name']} v{entry['version']}"
        if entry.get("abi") != RING:  # as filed: nothing here runs a coach's module
            raise Refused(f"{label} is not a checked six-seat bot, so it can't sit at this table")
        peak = entry.get("memory_bytes")
        if type(peak) is not int or peak <= 0:
            raise Refused(f"{label} was never measured, so it can't sit at a table: submit it again")
        return entry, label, peak

    async def _match(self, account: str, v: Mapping) -> dict | None:
        """The account's version a snapshot's version is, or None."""
        from session_queue import data_sha

        if self.bots is None:
            return None
        for e in (await self.bots.list(account))["bots"]:
            if f"{e['name']} v{e['version']}" != v["name"] or e.get("wasm", {}).get("sha256") != v["module"]:
                continue
            try:
                entry, _, peak = await self._entry(account, e["name"], e["version"])
            except Refused:
                return None
            data = entry.get("files") or []
            return entry if (data_sha(data) if data else "") == v.get("data", "") and peak == v["peak"] else None
        return None

    def _signed(self, account: str, entry: Mapping, label: str, peak: int) -> dict:
        from session_queue import data_sha

        files, sign = self.bots.files, lambda key: self.bots.files.signed_url(key, self.seconds)  # noqa: E731
        module = entry["wasm"]["sha256"]
        where: dict[str, Any] = {"module": sign(bot_key(account, module))}
        if files.size(native_key(account, module)) is not None:
            where["native"] = sign(native_key(account, module))
        data = entry.get("files") or []
        if data:
            where["data"] = {f["path"]: sign(bot_key(account, f["sha256"])) for f in data}
        return {"name": label, "module": module, **({"data": data_sha(data)} if data else {}), "peak": peak,
                "files": where}
