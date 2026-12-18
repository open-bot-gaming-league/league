"""division_pool.py: the division a bot version is submitted to, the pool
its sessions draw from (POOLS), and the Lightweight pool: the coaches' versions a
Lightweight session draws its defenders from.

    store "division-pool"  "lightweight" -> {entries: [{account, name, version, created_at}]}:
                           every League version (six seats) filed in the last
                           WINDOW seconds, oldest first

A version is submitted to a division (DIVISIONS), fixed once it is: Beginner (its
sessions' defenders are the house fish), Practice (it plays the Lightweight
pool, and never defends), or League (it plays the Lightweight pool and is
in it: it defends in other coaches' Lightweight sessions). One filed before
divisions is a Beginner one. To move a bot to another division its coach submits
it again. A session's pool is its challenger's (pool_of).

Practice is not open (OPEN): no version is submitted to it, and none plays
a session in it, but those filed before stay listed and their sessions
readable.

The store has no queries across accounts, so the pool is one record kept
in step with the versions: a League version enters it in the transaction
that files it (bots.Bots.check), and an account's versions leave it when
the account is deleted (without_account). Each is a pure function over the
record, for the caller's own transaction; every write drops the entries
older than WINDOW, so the record holds at most a week's versions (~120
bytes each).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

KEY = ("division-pool", "lightweight")
WINDOW = 7 * 24 * 60 * 60  # a version is drawn for this long after it was filed
BEGINNER, PRACTICE, LEAGUE = "beginner", "practice", "league"
DIVISIONS = (BEGINNER, PRACTICE, LEAGUE)  # every division a record may name
OPEN = (BEGINNER, LEAGUE)  # the divisions a version is submitted to, and plays sessions in, now
NOT_OPEN = "Practice is not open: submit to beginner or league"
LIGHTWEIGHT = "lightweight"
POOLS = (BEGINNER, LIGHTWEIGHT)

Doc = dict[str, Any]


def division_of(version: Mapping[str, Any]) -> str:
    """A version's (an account-bots entry's, or a submission's) division:
    Beginner for one from before divisions."""
    return version.get("division") or BEGINNER


def pool_of(division: str) -> str:
    """The pool a division's sessions draw from: Beginner's own; Practice
    and League play the Lightweight pool."""
    return BEGINNER if division == BEGINNER else LIGHTWEIGHT


def entries(doc: Mapping[str, Any] | None) -> list[dict]:
    return list((doc or {}).get("entries", []))


def _kept(es: list[dict], now: float) -> Doc:
    return {"entries": [e for e in es if e["created_at"] >= now - WINDOW]}


def entered(doc: Mapping[str, Any] | None, account: str, version: Mapping[str, Any], now: float) -> Doc:
    """The pool with the account's version in it, if it is a League one
    (else as it was, pruned)."""
    es = [e for e in entries(doc) if (e["account"], e["name"], e["version"]) != (account, version["name"], version["version"])]
    if division_of(version) == LEAGUE:
        es.append({"account": account, "name": version["name"], "version": version["version"],
                   "created_at": version["created_at"]})
        es.sort(key=lambda e: e["created_at"])
    return _kept(es, now)


def without_account(doc: Mapping[str, Any] | None, account: str, now: float) -> Doc:
    """The pool without any of the account's versions (the account is deleted)."""
    return _kept([e for e in entries(doc) if e["account"] != account], now)


def eligible(doc: Mapping[str, Any] | None, now: float, exclude: str) -> list[dict]:
    """The versions a session of `exclude`'s may draw at `now`: filed in the
    last WINDOW, none of its own."""
    return [e for e in entries(doc) if e["created_at"] >= now - WINDOW and e["account"] != exclude]
