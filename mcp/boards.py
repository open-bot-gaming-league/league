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
    points_q                those points exactly, a fraction as a string
                            ("31/3"): any number of bots can tie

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

A session whose rows can't be filed stays open for the sweep to try again;
after BOARD_TRIES failures it is closed without them ("board_failed" on its
index, with the last error) and one ERROR line says so.

Standings reads the boards (GET /table/boards/api, session_web.py): every
standing at once (the store's scan), kept CACHE_S seconds, ranked as
rank() says.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import asyncio
import logging
import math
import time
from collections.abc import Callable
from fractions import Fraction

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


def placements(records: Iterable[Mapping[str, Any]]) -> dict[str, tuple[int, Fraction]]:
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
            share = Fraction(sum(POINTS[k] if k < len(POINTS) else 0 for k in range(first, last)), last - first)
            tables, points = out.get(name, (0, Fraction(0)))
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
        tables, points = placed.get(name, (0, Fraction(0)))
        rows.append({"account": who["account"], "bot": who["bot"], "version": who["version"],
                     "role": "challenger" if mine else "defense", "sessions": 1 if mine else 0,
                     "hands": hands[name], "net": net[name], "n": n, "sum": total, "sumsq": sumsq,
                     "tables": tables, "points": float(points), "points_q": str(points)})
    return rows


def version_key(account: str, bot: str, version: int) -> str:
    """A version's key in the boards' records: account~bot~version (a
    bot's name has no "~", bots.NAME)."""
    return f"{account}~{bot}~{version}"


def exact_points(*summed: Mapping[str, Any]) -> str:
    """The entries' points_q summed, exactly."""
    return str(sum((Fraction(e["points_q"]) for e in summed), Fraction(0)))


def logged(log: Mapping[str, Any] | None, sid: str, at: float, row: Mapping[str, Any]) -> dict:
    """A version's log (module docstring) with session `sid`'s row added,
    closed at `at`."""
    entries = [{"sid": sid, "at": at, **{k: row[k] for k in SUMS}, "sumsq": row["sumsq"], "points_q": row["points_q"]},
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
                      "sumsq": str(int(newer["sumsq"]) + int(older["sumsq"])), "points_q": exact_points(newer, older)}]
    return {"sessions": (log or {}).get("sessions", 0) + row["sessions"], "entries": kept}


def standing(row: Mapping[str, Any], log: Mapping[str, Any], at: float) -> dict:
    """A version's standing (module docstring) from its log."""
    entries = log["entries"]
    return {"account": row["account"], "bot": row["bot"], "version": row["version"], "sessions": log["sessions"],
            **{k: sum(e[k] for e in entries) for k in SUMS},
            "sumsq": str(sum(int(e["sumsq"]) for e in entries)), "points_q": exact_points(*entries), "updated": at}


# A session whose boards fail this many times is closed without them (board()).
BOARD_TRIES = 5
BOARD_ERROR_MAX = 500  # the most of the last error kept on its index


async def board(store: AuthStore, sid: str) -> bool:
    """File a done session's rows (module docstring), once: its index
    marked boarded with them. Its records are its merged tables' (its
    result's: every one of them read, else nothing is filed and it waits
    for a sweep), its spread its stats; a session not done (a failed one's
    stats are partial) files none. True when nothing is left to do (done
    now or before, or nothing to file, or given up); False if it could not
    be filed (logged, never raised): its sweep entry should stay, so a
    sweep files it (session_sweep). Each such failure is counted on its
    index (board_tries, board_error); the BOARD_TRIES-th gives up
    (board_failed: closed without its rows, one ERROR line), so a write
    that never succeeds is not tried each sweep for ever."""
    try:
        index = await store.get(SESSIONS, sid)
        if (index is None or index.get("state") != "done" or index.get("boarded") or index.get("board_failed")
                or not any(counts(index))):
            return True
        merged = {t["table"] for t in index["result"]["table"]}
        docs = {t: await store.get(*session_open.table_key(sid, t)) for t in sorted(merged)}  # its tables only
        records = {t: d["record"] for t, d in docs.items() if d is not None and d.get("record") is not None}
        if set(records) != merged:  # a table read short would board part of its hands with all of its spread
            why = f"tables {sorted(merged - set(records))} of its result could not be read"
            log.warning("session %s done, but %s: its boards wait for a sweep", sid, why)
            return await _failed(store, sid, why)
        rows = contributions(index, [records[t] for t in sorted(records)], index.get("stats"))
        at = index.get("updated", 0)
        keys = {version_key(r["account"], r["bot"], r["version"]) for r in rows}
        ix_key = (SESSIONS, sid)

        def change(got):
            ix = got[ix_key]
            if ix is None or ix.get("boarded") or ix.get("board_failed"):  # filed or given up meanwhile
                return None
            out = {ix_key: {**ix, "boarded": True}}
            for r in rows:
                k = version_key(r["account"], r["bot"], r["version"])
                log_ = logged(got[(LOG, k)], sid, at, r)  # a version has one row a session (its seats)
                out[(LOG, k)], out[(STANDING, k)] = log_, standing(r, log_, at)
            return out

        await store.transact([ix_key, *((kind, k) for k in sorted(keys) for kind in (LOG, STANDING))], change)
        return True
    except Exception as e:
        log.warning("session %s done, but its boards were not filed (a sweep will)", sid, exc_info=True)
        return await _failed(store, sid, f"{type(e).__name__}: {e}")


async def _failed(store: AuthStore, sid: str, why: str) -> bool:
    """Count a failed board() on the session's index; True once it is the
    BOARD_TRIES-th (given up, logged once as an ERROR naming the last
    error), else False (a sweep tries again). A count that cannot be
    written is a try not counted (False)."""
    key = (SESSIONS, sid)

    def change(got):
        ix = got[key]
        if ix is None or ix.get("boarded") or ix.get("board_failed"):
            return None
        tries = ix.get("board_tries", 0) + 1
        return {key: {**ix, "board_tries": tries, "board_error": why[:BOARD_ERROR_MAX],
                      **({"board_failed": True} if tries >= BOARD_TRIES else {})}}

    try:
        got = (await store.transact([key], change)).get(key)
    except Exception:
        log.exception("session %s: its failed boards try could not be counted", sid)
        return False
    if got is None or not got.get("board_failed"):
        return False
    log.error("session %s: its boards could not be filed in %d tries; it is closed without them. Last error: %s",
              sid, got["board_tries"], why)
    return True


# ---- reading the boards ---------------------------------------------------------------

BOARDS = ("bb100", "points")  # a board: by bb/100 (the premier board), or by placement points a table
TOP = 100  # the most rows a board answers
CACHE_S = 60.0  # how long the standings read are kept
FAILED_S = 5.0  # how long a failed read is kept before another is tried


def row(st: Mapping[str, Any]) -> dict:
    """A standing as a board shows it: the version (its bot's name and
    number; its coach's account is not shown), its hands sampled, bb/100
    over them, and its range: the standard error of bb/100, given only
    when the spread of every hand sampled is known (spread_hands, n, equal
    to hands) and there are at least 2; else None. A spread of some of the
    hands says nothing about the rest, so it bounds nothing; spread_hands
    says how many it would have covered. And its placement points a table,
    over the same sessions."""
    hands, n, total = st["hands"], st["n"], st["sum"]
    se = None
    if n == hands and n >= 2:
        var = (Fraction(int(st["sumsq"])) - Fraction(total * total, n)) / (n - 1)
        se = math.sqrt(float(var) / n) / BIG_BLIND * 100
    return {"bot": st["bot"], "version": st["version"], "label": f"{st['bot']} v{st['version']}",
            "sessions": st["sessions"], "hands": hands, "bb_per_100": st["net"] / BIG_BLIND / hands * 100,
            "se_bb_per_100": se, "spread_hands": n, "tables": st["tables"],
            "points_per_table": st["points"] / st["tables"] if st["tables"] else 0.0}


def rank(standings: Mapping[str, Mapping[str, Any]], board: str) -> list[dict]:
    """A board's rows, a row a version, best first, numbered (equal scores
    share a rank, the next after them skips): each version with a League
    session of its own and a hand sampled, scored by bb/100 (board
    "bb100") or points a table ("points"); ties then by more hands, then
    by label."""
    ranked = [(exact(st, board), row(st)) for st in standings.values() if st["sessions"] >= 1 and st["hands"] > 0]
    ranked.sort(key=lambda a: (-a[0], -a[1]["hands"], a[1]["label"]))
    out: list[dict] = []
    last = None
    for score, r in ranked:
        out.append({"rank": out[-1]["rank"] if out and score == last else len(out) + 1, **r})
        last = score
    return out


def exact(st: Mapping[str, Any], board: str) -> Fraction:
    """The score a board ranks a standing by, exact (the rows' floats are
    for showing: two equal scores can differ in their last bits): its net
    a hand ("bb100", in proportion to bb/100), or its points a table
    (points_q)."""
    if board == "bb100":
        return Fraction(st["net"], st["hands"])
    if not st["tables"]:
        return Fraction(0)
    return Fraction(st["points_q"]) / st["tables"]


class Unread(Exception):
    """The standings could not be read, and there is no earlier read to give."""


class Standings:
    """The boards as read: every standing (one scan), kept CACHE_S seconds.
    Past that, a caller gets the last good read at once (its read_at says
    how old) while one read again runs; with no good read yet, callers
    wait for that one read. A failed read is kept FAILED_S seconds (no
    read is tried before then); callers with no good read to get then get
    Unread, a new one each, its cause the failure."""

    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock
        self._read: tuple[float, dict[str, dict]] | None = None  # the last good read
        self._failed: tuple[float, BaseException] | None = None  # the last read's failure, if it failed
        self._reading: asyncio.Task | None = None

    async def standings(self) -> tuple[float, dict[str, dict]]:
        now = self.clock()
        if self._read is not None and now - self._read[0] < CACHE_S:
            return self._read
        if self._failed is None or now - self._failed[0] >= FAILED_S:
            if self._reading is None:
                self._reading = asyncio.ensure_future(self._scan())
            if self._read is None:
                # Shielded: a caller that goes away doesn't end the read the others wait on.
                await asyncio.shield(self._reading)
        if self._read is not None:
            return self._read
        raise Unread("the boards could not be read") from self._failed[1]

    async def _scan(self) -> None:
        """One read: its result kept, or its failure (never raised: no
        caller need be waiting for it)."""
        at = self.clock()
        try:
            self._read = (at, await self.store.scan(STANDING))
        except Exception as e:
            self._failed = (self.clock(), e)
            log.warning("boards: reading the standings failed: %r%s", e,
                        "; serving the read of %.0f" % self._read[0] if self._read else "")
        finally:
            self._reading = None


    async def board(self, board: str) -> dict:
        """GET /table/boards/api?board= (default bb100): {board, read_at,
        ranked, standings}; read_at: when the standings were read (CACHE_S
        old or more: the last good read is served while a new one runs or
        after one fails); ranked: how many rows the board has, of which
        standings are the first TOP. Raises ValueError for a board not known."""
        if board not in BOARDS:
            raise ValueError("board is " + " or ".join(BOARDS))
        at, standings = await self.standings()
        ranked = rank(standings, board)
        return {"board": board, "read_at": at, "ranked": len(ranked), "standings": ranked[:TOP]}
