"""boards.py: what a closed session gives the leaderboards.

A session's rows, one per coach's version that played in it
(contributions): the challenger's, and each defending version's. The
boards sum them over a window (24 hours, 7 days, lifetime), per version
and per coach. Each row carries what every board reads:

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
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import division_pool
from session_dir import BIG_BLIND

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
    records as merged into its result, `stats` its boards (the defenders'
    spread: each opponent's seat_hands, net (in big blinds, as the
    boards give it) and net_sq (chips squared); None: not known). [] if it counts for none.
    A row's n, sum and sumsq are its spread: n 0 when not known (no
    boards, or boards that read other hands than its records), so its
    hands and net still count and its spread is left out."""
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
    # as its records: a table merged with its log cut short (lost) reads fewer,
    # and a spread of some of its hands is not one of all of them.
    spread = {o["name"]: (o["seat_hands"], round(o["net"] * BIG_BLIND), str(o["net_sq"]))
              for o in (stats or {}).get("opponents", []) if "net_sq" in o}
    spread = {name: s for name, s in spread.items() if s[:2] == (hands.get(name), net.get(name))}
    result = index.get("result") or {}
    challenger = index["plan"].get("challenger", {}).get("name")
    rows = []
    for name, who in sorted(index["seats"].items()):
        mine = name == challenger
        if not hands.get(name) or not (own if mine else defenses):
            continue
        if mine and result.get("sumsq") is not None:
            n, total, sumsq = result["hands"], result["net"], str(result["sumsq"])
        else:
            n, total, sumsq = spread.get(name, (0, 0, "0"))
        tables, points = placed.get(name, (0, 0.0))
        rows.append({"account": who["account"], "bot": who["bot"], "version": who["version"],
                     "role": "challenger" if mine else "defense", "sessions": 1 if mine else 0,
                     "hands": hands[name], "net": net[name], "n": n, "sum": total, "sumsq": sumsq,
                     "tables": tables, "points": points})
    return rows
