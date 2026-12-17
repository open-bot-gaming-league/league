"""boards.py: what a closed session gives the leaderboards.

A session's rows, one per coach's version that played in it
(contributions): the challenger's, and each defending version's. Each
row carries what every board reads:

    account, bot, version   which version (the index's seats)
    role                    "challenger" (its own session) or "defense"
    sessions                1 for the challenger's row, 0 for a defense:
                            a version ranks once it has played one League
                            session of its own
    hands, net              its hands and net chips, from the tables' records
    n, sum, sumsq           its nets a seat a hand, in chips (sum of squares
                            as a decimal string): the spread bb/100 is shown
                            with (n 0: none known)
    tables, points          the tables it sat at, and its placement points
                            there (POINTS by chips won at each table, ties
                            sharing the places they take)

Only League play counts: a League version's own sessions and its
defenses. A Practice session's challenger never boards; whether the League
versions defending in it do is PRACTICE_DEFENSES_COUNT. A Beginner session,
and one filed before the index named its division and seats, gives none.
House bots take places at a table and have no row.

Once a session is done its rows are filed (board()), each version's in
two records, in one transaction with the session's index (marked
"boarded", so a session is filed once):

    store "board-log" <version>   {sessions, entries}: the version's own
                                  sessions ever, and its rows newest first
                                  (each with its session id and when the
                                  session closed, "at"), as many as reach
                                  WINDOW hands (whole sessions: the one
                                  that crosses it is kept); past
                                  ENTRIES_MAX the two oldest are merged
                                  into one (session "merged")
    store "board"     <version>   its standing: account, bot, version,
                                  sessions, and its log's entries summed
                                  (hands is the hands sampled)

<version> is version_key(). The log keeps when each entry was played, so
a board over a time window can be read from it too.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import logging

import division_pool
import session_open
from session_dir import BIG_BLIND
from oauth.store import AuthStore

log = logging.getLogger("obgl.sessions")

LOG, STANDING, SESSIONS = "board-log", "board", "sessions"
# A version's sample: its latest hands, whole sessions, until they reach this.
WINDOW = 1_000_000
# The most entries a version's log keeps: past it the two oldest merge.
ENTRIES_MAX = 400
# What an entry, and a standing, sums (sumsq too, as a decimal string).
SUMS = ("hands", "net", "n", "sum", "tables", "points")

# 10/6/4/3/2/1 for first to sixth by chips won at a table; 0 below sixth.
POINTS = (10, 6, 4, 3, 2, 1)
# Whether a League version's defenses in another coach's Practice session
# count on the boards: they do. The defender is a League version, and its
# hands are real.
PRACTICE_DEFENSES_COUNT = True


def counts(index: Mapping[str, Any]) -> tuple[bool, bool]:
    """Whether the session's challenger row counts, and whether its
    defenses do: (League, League) for a League session, (False,
    PRACTICE_DEFENSES_COUNT) for a Practice one, else (False, False)."""
    if "seats" not in index:
        return False, False
    division = index.get("division")
    if division == division_pool.LEAGUE:
        return True, True
    if division == division_pool.PRACTICE:
        return False, PRACTICE_DEFENSES_COUNT
    return False, False


def placements(records: Iterable[Mapping[str, Any]]) -> dict[str, tuple[int, float]]:
    """Each name's tables and placement points over the records: at each
    table its bots (by name: a name's stints and copies summed) ordered
    by chips won; the k-th place gets POINTS[k] (0 past them), and bots
    tied share the points of the places they take, evenly. A bot that
    played no hand at a table takes no place there."""
    out: dict[str, tuple[int, float]] = {}
    for r in records:
        nets: dict[str, int] = {}
        for e in r.get("entries", []):
            if e["to"] >= e["from"]:
                nets[e["name"]] = nets.get(e["name"], 0) + e["net"]
        order = sorted(nets.values(), reverse=True)
        for name, net in nets.items():
            first, last = order.index(net), len(order) - order[::-1].index(net)  # the places it shares
            share = sum(POINTS[k] if k < len(POINTS) else 0 for k in range(first, last)) / (last - first)
            tables, points = out.get(name, (0, 0.0))
            out[name] = (tables + 1, points + share)
    return out


def contributions(index: Mapping[str, Any], records: list[Mapping[str, Any]],
                  stats: Mapping[str, Any] | None) -> list[dict]:
    """A closed session's rows (module docstring): `records` its tables'
    records as merged into its result, `stats` its boards (a defender's
    spread: its seat_hands, net in big blinds, and net_sq in chips squared;
    None: not known). [] if it counts for none. n and sum are a version's
    seat-hands and chips from the records, exact. Its spread is known only
    when the boards read the same hands and net as its records (a table
    merged with its log cut short, lost, reads fewer); else n, sum and
    sumsq are 0, and its hands and net still count."""
    own, defenses = counts(index)
    if not (own or defenses):
        return []
    hands: dict[str, int] = {}
    net: dict[str, int] = {}
    for r in records:
        for e in r.get("entries", []):
            if e["to"] >= e["from"]:
                hands[e["name"]] = hands.get(e["name"], 0) + e["to"] - e["from"] + 1
                net[e["name"]] = net.get(e["name"], 0) + e["net"]
    placed = placements(records)
    # A defender's spread from its boards, only when they read the same hands
    # and chips as its records: a spread of some of its hands is not one of all.
    # (The boards' net is in big blinds to 2 places: exact in chips while a big
    # blind is 100; at another a spread can only fail to match, never mismatch.)
    spread = {o["name"]: str(o["net_sq"]) for o in (stats or {}).get("opponents", [])
              if "net_sq" in o and (o["seat_hands"], round(o["net"] * BIG_BLIND)) == (hands.get(o["name"]), net.get(o["name"]))}
    result = index.get("result") or {}
    challenger = index["plan"].get("challenger", {}).get("name")
    rows = []
    for name, who in sorted(index["seats"].items()):
        mine = name == challenger
        if not hands.get(name) or not (own if mine else defenses):
            continue
        # Its spread: the challenger's from its result, a defender's from the boards.
        if mine:
            sumsq = str(result["sumsq"]) if result.get("sumsq") is not None else None
        else:
            sumsq = spread.get(name)
        n, total, sumsq = (hands[name], net[name], sumsq) if sumsq is not None else (0, 0, "0")
        tables, points = placed.get(name, (0, 0.0))
        rows.append({"account": who["account"], "bot": who["bot"], "version": who["version"],
                     "role": "challenger" if mine else "defense", "sessions": 1 if mine else 0,
                     "hands": hands[name], "net": net[name], "n": n, "sum": total, "sumsq": sumsq,
                     "tables": tables, "points": points})
    return rows


def version_key(account: str, bot: str, version: int) -> str:
    """A version's key in the boards' records: account~bot~version (a
    bot's name has no "~", bots.NAME)."""
    return f"{account}~{bot}~{version}"


def logged(log: Mapping[str, Any] | None, sid: str, at: float, row: Mapping[str, Any]) -> dict:
    """A version's log (module docstring) with session `sid`'s row added,
    closed at `at`."""
    entries = [{"sid": sid, "at": at, **{k: row[k] for k in SUMS}, "sumsq": row["sumsq"]},
               *(log or {}).get("entries", [])]
    entries.sort(key=lambda e: e["at"], reverse=True)
    kept, hands = [], 0
    for e in entries:
        if hands >= WINDOW:
            break
        kept.append(e)
        hands += e["hands"]
    while len(kept) > ENTRIES_MAX:
        newer, older = kept[-2], kept[-1]
        kept[-2:] = [{"sid": "merged", "at": newer["at"], **{k: newer[k] + older[k] for k in SUMS},
                      "sumsq": str(int(newer["sumsq"]) + int(older["sumsq"]))}]
    return {"sessions": (log or {}).get("sessions", 0) + row["sessions"], "entries": kept}


def standing(row: Mapping[str, Any], log: Mapping[str, Any], at: float) -> dict:
    """A version's standing (module docstring) from its log."""
    entries = log["entries"]
    return {"account": row["account"], "bot": row["bot"], "version": row["version"], "sessions": log["sessions"],
            **{k: sum(e[k] for e in entries) for k in SUMS},
            "sumsq": str(sum(int(e["sumsq"]) for e in entries)), "updated": at}


async def board(store: AuthStore, sid: str) -> bool:
    """File a done session's rows (module docstring), once: its index
    marked boarded with them. Its records are its merged tables' (its
    result's: every one of them read, else nothing is filed and it waits
    for a sweep), its spread its stats; a session not done (a failed one's
    stats are partial) files none. True when nothing is left to do (done
    now or before, or nothing to file); False if it could not be filed
    (logged, never raised): its sweep entry should stay, so a sweep files
    it (session_sweep)."""
    try:
        index = await store.get(SESSIONS, sid)
        if index is None or index.get("state") != "done" or index.get("boarded") or not any(counts(index)):
            return True
        merged = {t["table"] for t in index["result"]["table"]}
        docs = {t: await store.get(*session_open.table_key(sid, t)) for t in sorted(merged)}  # its tables only
        records = {t: d["record"] for t, d in docs.items() if d is not None and d.get("record") is not None}
        if set(records) != merged:  # a table read short would board part of its hands with all of its spread
            log.warning("session %s done, but tables %s of its result could not be read: its boards wait for a sweep",
                        sid, sorted(merged - set(records)))
            return False
        rows = contributions(index, [records[t] for t in sorted(records)], index.get("stats"))
        at = index.get("updated", 0)
        keys = {version_key(r["account"], r["bot"], r["version"]) for r in rows}
        ix_key = (SESSIONS, sid)

        def change(got):
            ix = got[ix_key]
            if ix is None or ix.get("boarded"):  # filed before (a retry, a sweep)
                return None
            out = {ix_key: {**ix, "boarded": True}}
            for r in rows:
                k = version_key(r["account"], r["bot"], r["version"])
                log_ = logged(got[(LOG, k)], sid, at, r)  # a version has one row a session (its seats)
                out[(LOG, k)], out[(STANDING, k)] = log_, standing(r, log_, at)
            return out

        await store.transact([ix_key, *((kind, k) for k in sorted(keys) for kind in (LOG, STANDING))], change)
        return True
    except Exception:
        log.exception("session %s done, but its boards were not filed (a sweep will)", sid)
        return False
