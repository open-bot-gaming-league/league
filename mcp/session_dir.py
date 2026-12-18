"""A session directory, read for the session pages (session_web.py): the
files the arena's session runner writes as it plays (poker/arena/session:
cmd/session, Dir), one directory a session under a root.

    <root>/<id>/plan.json         the plan, written before any table starts
    <root>/<id>/tables/<t>.json   table t's latest record, replaced whole
    <root>/<id>/hands/<t>.jsonl   table t's hand log, a line a hand, appended
    <root>/<id>/result.json       the merged result, once every table is done

Everything here is read from those files and nothing else, so what a page
shows is what the runner wrote. A session still playing is read as it
stands: its records are its tables' latest, and its hand logs may end in a
line half-written, which is left for the next read. The stats are the
after-action report's boards, from the hand logs; a finished session's
files never change, so they are kept until the files do.
"""

from __future__ import annotations

import datetime
import gzip
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import session_open
import session_scheduler

VERSION = 1  # the records' and hand lines' "v" this reader knows
BIG_BLIND = 100  # chips: the arena's session.BigBlind
SEATS = 6
# A seat's position by its distance from the button, round the table.
POSITIONS = ("BTN", "SB", "BB", "UTG", "HJ", "CO")
# A seat's flop continuation bets (Boards, _cbets): chances to make one, made, faced, folded to.
CBETS = ("cbet_chances", "cbet", "fcb_chances", "fcb")
# Where a hand ended for the challenger (Boards' endings): the round it folded in, else how it was won or lost.
ENDINGS = ("fold_preflop", "fold_flop", "fold_turn", "fold_river", "uncontested", "showdown")
# The challenger's best made hand when a hand ended (Boards' made, _made); the last takes in every hand above two pair.
MADE = ("high_card", "pair", "two_pair_plus")
CARD_RANKS, CARD_SUITS = "23456789TJQKA", "cdhs"  # a card's name is its rank and suit: "As", "Td" (session.Cards)
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


class SessionDir:
    """The sessions under root: each a directory holding a plan.json."""

    def __init__(self, root: str | os.PathLike, clock: Callable[[], float] = time.time) -> None:
        self.root = Path(root)
        self.clock = clock
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str | None], _Kept] = {}

    def _dir(self, session_id: str) -> Path | None:
        if not _ID.match(session_id):
            return None
        d = self.root / session_id
        return d if (d / "plan.json").is_file() else None

    def ids(self) -> list[str]:
        """Every session's id, the newest first (by when its plan was written)."""
        try:
            entries = list(self.root.iterdir())
        except FileNotFoundError:
            return []
        found = [(p.stat().st_mtime, p.name) for p in entries
                 if _ID.match(p.name) and (p / "plan.json").is_file()]
        return [name for _, name in sorted(found, reverse=True)]

    def session(self, session_id: str) -> dict | None:
        """The session as it stands: its plan, its tables' latest records
        (by table), its result if it has one, its state and when it started;
        None if there is no such session."""
        d = self._dir(session_id)
        if d is None:
            return None
        plan = _read_json(d / "plan.json")
        if plan is None:
            return None
        tables, last_write = [], 0.0
        for t in range(int(plan.get("tables", 0))):
            rec = _read_json(d / "tables" / f"{t}.json")
            if rec is not None and rec.get("v") == VERSION:
                tables.append(rec)
                last_write = max(last_write, _mtime(d / "tables" / f"{t}.json"))
        result = _read_json(d / "result.json")
        return {"id": session_id, "plan": plan, "tables": tables, "result": result,
                "state": _state(plan, tables, result, last_write, self.clock()), "started": _mtime_iso(d / "plan.json"),
                "progress": progress(plan, tables), "table_progress": [table_progress(plan, r) for r in tables],
                "compute": session_open.compute(None, tables, None, False, int(plan.get("tables", 0)))}  # no queued time or waves here

    def owned(self, account: str) -> tuple[list[str], dict[str, float]]:
        """The account's sessions' ids, the newest first: those whose plan
        names it as owner or seats its versions (seats); and when each
        started (its plan written)."""
        out, at = [], {}
        for i in self.ids():
            s = self.session(i)
            if s is not None and seats(s, account):
                out.append(i)
                at[i] = (self.root / i / "plan.json").stat().st_mtime
        return out, at

    def summary(self, session_id: str) -> dict | None:
        """A session's row in the list: what it is, how far it got, how the
        challenger did so far, and its chips line."""
        got = self.read(session_id)
        return None if got is None else got[1]

    def read(self, session_id: str) -> tuple[dict, dict] | None:
        """The session and its row in the list."""
        s = self.session(session_id)
        if s is None:
            return None
        return s, summary_row(s, self.stats(session_id))

    def download(self, session_id: str) -> Iterator[bytes] | None:
        """The session's hand logs as one .jsonl.gz, a table after another
        (each table's whole lines, gzipped as a stream of its own: gzip
        streams joined are one gzip file); None if there is no such session."""
        d = self._dir(session_id)
        if d is None:
            return None
        tables = int((_read_json(d / "plan.json") or {}).get("tables", 0))

        def chunks() -> Iterator[bytes]:
            for t in range(tables):
                f = d / "hands" / f"{t}.jsonl"
                if f.is_file():
                    lines = b"".join(raw for raw in f.read_bytes().splitlines(keepends=True) if raw.endswith(b"\n"))
                    if lines:
                        yield gzip.compress(lines, mtime=0)

        return chunks()

    def stats(self, session_id: str, points: int = 120, focus: str | None = None) -> dict | None:
        """The after-action boards (Boards), from the hand logs, from the
        challenger's seat or focus's (a defender's name in the plan). A
        session's boards are kept between reads, and each read adds only
        the lines appended since (the logs only grow); a log that shrank or
        was replaced is read again from the start."""
        d = self._dir(session_id)
        if d is None:
            return None
        with self._lock:
            kept = self._cache.get((session_id, focus))
            if kept is None or kept.dir != d:
                kept = self._cache[(session_id, focus)] = _Kept(d, focus)
            return kept.read(self.session(session_id)["tables"], points)



# A session in these states is watched live: its page shows the chips
# chart, which has a line a table already, and no boards.
PLAYING = ("running", "ending")


def shown(boards: dict, state: str) -> dict:
    """The boards a session's page is answered with: while it plays, less
    by_table (each table's boards, read only once it is over; a poll a
    second need not carry them)."""
    return {k: v for k, v in boards.items() if k != "by_table"} if state in PLAYING else boards


class _Kept:
    """One session's boards and how far into each hand log they have read."""

    def __init__(self, d: Path, focus: str | None = None) -> None:
        self.dir, self.focus = d, focus
        self.boards = Boards([], focus)
        self.at: dict[str, tuple[int, int]] = {}  # log name: (inode, bytes read)
        self.out: tuple[tuple, dict] | None = None

    def read(self, records: list[dict], points: int) -> dict:
        logs = sorted((self.dir / "hands").glob("*.jsonl"))
        stats = {f.name: f.stat() for f in logs}
        if any(n not in stats or stats[n].st_ino != ino or stats[n].st_size < at for n, (ino, at) in self.at.items()):
            self.boards, self.at, self.out = Boards([], self.focus), {}, None
        self.boards.records(records)
        for f in logs:
            if not self.boards.knows(int(f.stem)):
                continue  # no record yet says who the challenger is there
            ino, at = self.at.get(f.name, (stats[f.name].st_ino, 0))
            if stats[f.name].st_size > at:
                for line in _hand_lines(f, at):
                    self.boards.add(line[0])
                    at = line[1]
            self.at[f.name] = (ino, at)
        key = (tuple(sorted(self.at.items())), points)
        if self.out is None or self.out[0] != key:
            self.out = (key, self.boards.done(points))
        return self.out[1]


def summary_row(s: dict, boards: dict | None) -> dict:
    """A session's row in the list, from session() and its boards (None:
    none built yet). Besides the totals it has what the session page's two
    summary lines say: the challenger's place at its tables (place, of
    players), the bots it played against (opponents), and its run's
    numbers (compute: jobs, waves, runtime, total). The place only once
    the boards are of the whole result (not partial, the same hands), and
    the opponents those the boards saw play."""
    plan, tables, result = s["plan"], s["tables"], s["result"]
    hands = sum(r.get("hands", 0) for r in tables)
    net = sum(r.get("chal", {}).get("net", 0) for r in tables)
    c = s["compute"]
    row = {"id": s["id"], "state": s["state"], "started": s["started"],
           "challenger": plan.get("challenger", {}).get("name"),
           "tables": plan.get("tables") or sum(r.get("hands", 0) > 0 for r in tables),
           "hand_cap": plan.get("hand_cap"), "hands": hands, "net_bb": _bb(net),
           "hz": sum(r.get("wall", {}).get("hz", 0) for r in tables),
           "progress": s["progress"], "bb_per_100": None, "se_bb_per_100": None,
           "chips": boards["chips"]["total"] if boards else [],
           "opponents": [o["name"] for o in boards["opponents"]] if boards else [], "place": None, "players": None,
           "compute": {k: c[k] for k in ("jobs", "waves", "runtime", "total", "total_bound")}}
    if result is not None:
        row.update(hands=result["hands"], net_bb=result["net_bb"], hz=result["hz"],
                   bb_per_100=result["bb_per_100"], se_bb_per_100=result["se_bb_per_100"])
        if boards and not boards.get("partial") and boards.get("hands") == result["hands"]:  # boards of the whole result
            row.update(place=place(result["net_bb"], result["hands"], boards["opponents"]), players=1 + len(boards["opponents"]))
    elif hands:
        row["bb_per_100"] = net / BIG_BLIND / hands * 100
    return row


def seats(s: dict, account: str) -> list[str]:
    """The names `account` has in session s: the challenger's if it owns
    the session; else its versions defending there that have played (a
    Lightweight session's league: each a coach's version with its account;
    played = at least one hand in its tables' records); [] if neither, and
    it has no part in it. A version drawn into the plan that has not sat,
    or never sits, gives its coach nothing: games are visible to the
    coaches whose bots played in them (docs/PRIVACY.md)."""
    plan = s["plan"]
    if plan.get("owner") == account:
        return [plan["challenger"]["name"]]
    played = {e["name"] for r in s["tables"] for e in r.get("entries", []) if e["to"] >= e["from"]}
    return [e["name"] for e in plan.get("pool", []) if e.get("account") == account and e["name"] in played]


def defense_row(s: dict, names: list[str]) -> dict:
    """A defending coach's row of a session (summary_row's, without the
    challenger's numbers): its versions' hands and net, from the table
    records' entries named by them (no hand log read), marked defense.
    A version drawn into the session that never sat has 0 hands."""
    row = summary_row(s, None)
    hands = net = 0
    for r in s["tables"]:
        for e in r.get("entries", []):
            if e["name"] in names:  # one that never played a hand has to = from - 1 (record.go): 0 hands
                hands, net = hands + e["to"] - e["from"] + 1, net + e["net"]
    row.update(defense=True, seats=list(names), hands=hands, net_bb=_bb(net), place=None, players=None,
               bb_per_100=net / BIG_BLIND / hands * 100 if hands else None, se_bb_per_100=None, opponents=[], chips=[])
    return row


def place(net_bb: float, hands: int, opponents: list[dict]) -> int:
    """The challenger's place among the bots at its tables, a seat's net a
    hand: 1 and one more for each bot (the boards' opponents, by name)
    whose net a hand in its seats (its net over its seat_hands: its copies
    pooled, each copy's hands counted) beat the challenger's (its net over
    its hands). A tie does not put it behind. By a hand, not by net, as a
    bot seated twice wins with two seats."""
    mine = net_bb / hands if hands else 0.0
    return 1 + sum(o["seat_hands"] > 0 and o["net"] / o["seat_hands"] > mine for o in opponents)


def table_progress(plan: dict, r: dict) -> float:
    """How far a table has got, 0 to 1: done when it has stopped, else the
    further of its hands toward the cap and its minute of play, so a table
    the minute will stop is not shown far from its end."""
    if r["state"] in ("done", "failed"):
        return 1.0
    played = r.get("wall", {}).get("elapsed_ms", 0) / (1000 * plan["table_s"]) if plan.get("table_s") else 0.0
    return min(1.0, max(r.get("hands", 0) / plan["hand_cap"] if plan.get("hand_cap") else 0.0, played))


def progress(plan: dict, tables: list[dict]) -> float:
    """How far the session has got, 0 to 1: its tables' progress, a table
    with no record yet at 0."""
    n = plan.get("tables") or 0
    return sum(table_progress(plan, r) for r in tables) / n if n else 0.0


def run_log(s: dict) -> list[dict]:
    """The session's log: a line for each thing its records say happened,
    in order, each naming the record field it comes from. The same lines
    show while it plays (from the records so far) and after."""
    plan, lines = s["plan"], []

    def line(table: int | None, hand: int, text: str, field: str) -> None:
        lines.append({"table": table, "hand": hand, "text": text, "field": field})

    format_ = f"{plan['tables']} tables of up to {plan['hand_cap']} hands" if plan["tables"] else "tables started in waves"
    line(None, 0, f"Plan: {format_}, {plan['challenger']['name']} against {len(plan.get('pool', []))} bots", "plan")
    for r in s["tables"]:
        t = r["table"]
        wall = r.get("wall", {})
        if r["state"] != "loading":
            line(t, 0, f"Table {t}: its bots loaded in {wall.get('load_ms', 0) / 1000:.1f} s", "wall.load_ms")
        if r.get("hands", 0) >= 1:
            line(t, 1, f"Table {t}: hand 1 played", "hands")
        if wall.get("clock0"):
            line(t, 1, f"Table {t}: the minute of play starts", "wall.clock0")
        for e in r.get("entries", []):
            if e.get("from", 1) > 1:
                line(t, e["from"], f"Table {t}: {e['name']} sits in at chair {e['chair']}", "entries.from")
            if e.get("fault"):
                line(t, max(e.get("to", 0), 0), f"Table {t}: {e['name']} stood up: {e['fault']}", "entries.fault")
        if r["state"] in ("done", "failed"):
            why = r.get("stop_reason", "")
            text = f"Table {t}: stopped after {r['hands']} hands (by {STOPS.get(why, why)})"
            if r.get("error"):
                text += f": {r['error']}"
            line(t, r["hands"], text, "stop_reason")
    if s["result"] is not None:
        res = s["result"]
        line(None, res["hands"], f"Done: {res['hands']} hands, {res['bb_per_100']:+.1f} ± "
             f"{res['se_bb_per_100']:.1f} bb/100", "result")
    head, rest = lines[:1], lines[1:]
    rest.sort(key=lambda x: (x["hand"], x["table"] if x["table"] is not None else -1))
    return head + rest


STOPS = {"cap": "the hand cap", "clock": "the minute of play", "session_deadline": "the session's deadline",
         "deadline": "the wave's deadline", "stopped": "the scheduler stopping the session", "outgrowth": "a bot outgrowing its memory",
         "fault": "the challenger standing up", "host": "the host", "error": "an error",
         "": "nothing recorded (its last record never came)"}
"""Words for why a table stopped (its record's stop_reason: the runner's
StopReasons, poker/arena/session/record.go; "" for a table whose last
record never came, which the merge counts under no reason), 'Stopped by
...'. The one copy: the pages get it from the session API."""

SESSION_STOPS = {"target": f"its target (its size in hands, over at least {session_scheduler.WALL_MIN:g} s of play)",  # 10,000 or 100,000
                 "hands_max": f"the {session_scheduler.HANDS_MAX:,}-hand limit",
                 "wall_max": f"the {session_scheduler.WALL_MAX / 60:g}-minute limit", "budget": "its budget",
                 "start_failed": "no table starting", "outgrown": "the challenger outgrowing a whole seat's memory"}
"""Words for why the scheduler stopped a session played in waves (its
progress's stop: session_scheduler.Stop, or outgrown from session_run)."""


class Boards:
    """The after-action boards, a hand at a time:

    chips      the challenger's net in big blinds after each hand, a line a
               table and their total, each at most `points` long (the last
               hand always kept), and what x is: "time" when every hand
               line and record says its time (each point [s, net] at s
               seconds after the session's first hand was dealt, as each
               hand ended, so the total is the challenger's net at that
               moment; each line starts at 0 bb where it starts, a table at
               its own hand 1: _ended), else "hand" (each point at its
               table's hand k, the total hand k of every table, as boards
               were before they said an order). Boards saved between the
               two say "ended": [n, net] at the session's n-th hand to end;
    opponents  each defender by name: the hands it sat in at the
               challenger's table, and the most copies of it seated at once
               (a bot can fill more than one chair); per chair it sat in a
               hand (seat_hands), how often it played (put chips in by
               choice, before the flop: VPIP) and raised before the flop
               (PFR); the hands it played against the challenger (a copy
               and the challenger both put chips in by choice: a call, bet
               or raise in any round, not a blind alone); its own net (and
               net_sq, each seat-hand's net squared and summed, in chips:
               the spread boards.py ranges bb/100 with), and
               the challenger's net against it: each hand's chips go from
               those who lost them to those who won them, a loser's loss
               shared among the winners as their winnings are, so these
               sum to the challenger's net;
    positions  the challenger's hands and net by its seat from the button;
    you        the challenger's own VPIP and PFR, counted as the opponents'
               are, to read beside theirs;
    endings    the challenger's hands and net by where each hand ended for
               it: folded before the flop, on the flop, turn or river; won
               with no showdown (everyone else folded); or at a showdown.
               They sum to its hands and its net.
    made       the challenger's hands and net by the best hand its two
               cards made with the board as dealt when the hand ended for
               it (_board_seen: a fold on the flop sees the flop only;
               _made): high card, a pair, or two pair or better. A hand
               it folded before the flop is not counted, so these sum to
               its hands and net less those of endings' fold_preflop.
    by_table   hands, opponents, positions, you, endings and made again for
               each table alone, keyed by its number as a string (as the
               chips' tables are): the page shows any of its boards for one
               table or for all. Each count and net is its tables' summed;
               an opponent's copies is the most at any one table.

    Each opponent, and `you`, also has its flop continuation bets, counted
    a seat a hand like VPIP: cbet_chances (it made the last raise before
    the flop, and on the flop no one bet before it acted), cbet (it bet
    then), fcb_chances (its first flop action after a continuation bet,
    with no raise between) and fcb (that action was a fold).

    Each opponent also has together_net: the challenger's net against it
    over the pots they played together alone, so that with `together` it
    gives a rate for the pots both chose to play; challenger_net less
    together_net is what moved between them when one of them only posted
    a blind or folded without putting chips in by choice.

    It knows a table's challenger from the table's records, given first and
    again as they change (a hand line names its seats' entries). A store
    of sessions can feed it the same records and lines. With a focus (a
    defender's name in the plan) the boards are from that bot's seat: it
    is "the challenger" above, and the challenger is one of its opponents.
    """

    def __init__(self, records: list[dict], focus: str | None = None) -> None:
        self.focus = focus
        self.chal: dict[int, set[int]] = {}
        self.hand1: dict[int, float | None] = {}  # when each table's hand 1 was dealt: its lines' wall_ms count from it
        self.records(records)
        self.nets: dict[int, list[int]] = {}
        self.walls: dict[int, list[int | None]] = {}  # each table's hands' wall_ms, as the nets
        self.all = _Tally()  # the boards of every table together
        self.tables: dict[int, _Tally] = {}  # and of each table alone (by_table)

    def records(self, records: list[dict]) -> None:
        for r in records:
            self.chal[r["table"]] = {i for i, e in enumerate(r.get("entries", []))
                                     if (e.get("challenger") if self.focus is None else e["name"] == self.focus)}
            self.hand1[r["table"]] = session_open.epoch(r.get("wall", {}).get("times", {}).get("hand1"))

    def knows(self, table: int) -> bool:
        return bool(self.chal.get(table))

    def add(self, h: dict) -> None:
        if h.get("v") != VERSION:
            return
        chal = self.chal.get(h["table"], set())
        mine = [s for s in h["seats"] if s["entry"] in chal]
        if not mine:
            return
        me = mine[0]
        net = me["won"] - me["put"]
        run = self.nets.setdefault(h["table"], [])
        run.append((run[-1] if run else 0) + net)
        self.walls.setdefault(h["table"], []).append(h.get("wall_ms"))
        hand = _Hand(h, me)
        self.all.count(hand)
        self.tables.setdefault(h["table"], _Tally()).count(hand)

    def done(self, points: int) -> dict:
        ended = _ended(self.nets, self.walls, self.hand1)
        if ended is not None:
            order = "time"
            t0 = min((self.hand1[t] for t in self.nets), default=0)  # the session's first hand dealt: 0 s
            tables: dict[int, list[tuple[float, int]]] = {t: [] for t in sorted(self.nets)}
            total, now, sum_now = [], dict.fromkeys(self.nets, 0), 0
            for t, k in ended:
                at = round(self.hand1[t] + self.walls[t][k] / 1000 - t0, 1)
                sum_now += self.nets[t][k] - now[t]
                now[t] = self.nets[t][k]
                tables[t].append((at, now[t]))
                total.append((at, sum_now))
            # Each line from where it starts at 0 bb: a table from its own hand 1 dealt, the total from 0 s.
            starts = {t: round(self.hand1[t] - t0, 1) for t in tables}
            tables = {t: [(starts[t], 0)] + _thin(pts, points) for t, pts in tables.items()}
            total = [(0, 0)] + _thin(total, points)
        else:
            order = "hand"
            tables = {t: list(enumerate(run, start=1)) for t, run in sorted(self.nets.items())}
            longest = max((len(run) for run in self.nets.values()), default=0)
            total = [(k + 1, sum(run[min(k, len(run) - 1)] for run in self.nets.values() if run)) for k in range(longest)]
            tables = {t: _thin(pts, points) for t, pts in tables.items()}
            total = _thin(total, points)
        bb = lambda pts: [[k, _bb(v)] for k, v in pts]  # noqa: E731
        return {"chips": {"order": order, "tables": {str(t): bb(pts) for t, pts in tables.items()},
                          "total": bb(total)},
                **self.all.done(),
                "by_table": {str(t): self.tables[t].done() for t in sorted(self.tables)}}


class _Hand:
    """What one hand says about the challenger's seat (me) and the others,
    worked out once for every board it counts in."""

    def __init__(self, h: dict, me: dict) -> None:
        self.h, self.me = h, me
        self.net = me["won"] - me["put"]
        self.position = POSITIONS[(me["chair"] - h["button"]) % SEATS]
        self.gained = sum(max(s["won"] - s["put"], 0) for s in h["seats"])
        self.chose = {e["seat"] for e in h["events"] if e["round"] == 0 and e["kind"] in ("call", "raise", "bet")}
        self.acted = {e["seat"] for e in h["events"] if e["kind"] in ("call", "raise", "bet")}  # chips in by choice
        self.raised = {e["seat"] for e in h["events"] if e["round"] == 0 and e["kind"] in ("raise", "bet")}
        self.cb = _cbets(h["events"])
        self.ending = _ending(h, me["chair"])
        self.made = None if self.ending == "fold_preflop" else _made(me["cards"] + _board_seen(h, me["chair"]))


class _Tally:
    """The boards but chips (Boards: opponents, positions, you, endings,
    made) over the hands counted into it: every table's, or one table's."""

    def __init__(self) -> None:
        self.opp: dict[str, dict[str, int]] = {}
        self.pos = {p: {"hands": 0, "net": 0} for p in POSITIONS}
        self.you = {"hands": 0, "vpip": 0, "pfr": 0, **dict.fromkeys(CBETS, 0)}
        self.ends = {e: {"hands": 0, "net": 0} for e in ENDINGS}
        self.made = {m: {"hands": 0, "net": 0} for m in MADE}

    def count(self, hand: _Hand) -> None:
        h, me, net = hand.h, hand.me, hand.net
        p = self.pos[hand.position]
        p["hands"] += 1
        p["net"] += net
        self.you["hands"] += 1
        self.you["vpip"] += me["chair"] in hand.chose
        self.you["pfr"] += me["chair"] in hand.raised
        for k in CBETS:
            self.you[k] += me["chair"] in hand.cb[k]
        end = self.ends[hand.ending]
        end["hands"] += 1
        end["net"] += net
        if hand.made is not None:
            made = self.made[hand.made]
            made["hands"] += 1
            made["net"] += net
        copies: dict[str, int] = {}
        together: set[str] = set()
        for s in h["seats"]:
            if s is me:
                continue
            o = self.opp.setdefault(s["name"], {"hands": 0, "copies": 0, "seat_hands": 0, "vpip": 0, "pfr": 0,
                                                "together": 0, "net": 0, "net_sq": 0, "challenger_net": 0, "together_net": 0,
                                                **dict.fromkeys(CBETS, 0)})
            copies[s["name"]] = copies.get(s["name"], 0) + 1
            o["seat_hands"] += 1
            o["vpip"] += s["chair"] in hand.chose
            o["pfr"] += s["chair"] in hand.raised
            for k in CBETS:
                o[k] += s["chair"] in hand.cb[k]
            o["net"] += s["won"] - s["put"]
            o["net_sq"] += (s["won"] - s["put"]) ** 2  # chips squared, a seat a hand: the boards' spread (boards.py)
            both = s["chair"] in hand.acted and me["chair"] in hand.acted
            if both:
                together.add(s["name"])
            theirs = s["won"] - s["put"]
            if net * theirs < 0:  # one lost what the other won: its share of the hand's flow
                flow = (net if net > 0 else -theirs) * abs(theirs if net > 0 else net) / hand.gained
                o["challenger_net"] += flow
                if both:
                    o["together_net"] += flow
        for name, n in copies.items():
            o = self.opp[name]
            o["hands"] += 1
            o["copies"] = max(o["copies"], n)
            o["together"] += name in together

    def done(self) -> dict:
        return {"hands": self.you["hands"],
                "opponents": [{"name": n, **{k: (_bb(v) if k.endswith("net") else v) for k, v in o.items()}}
                              for n, o in sorted(self.opp.items())],
                "positions": [{"position": p, "hands": v["hands"], "net_bb": _bb(v["net"])}
                              for p, v in self.pos.items()],
                "you": dict(self.you),
                "endings": [{"ending": e, "hands": v["hands"], "net_bb": _bb(v["net"])} for e, v in self.ends.items()],
                "made": [{"made": m, "hands": v["hands"], "net_bb": _bb(v["net"])} for m, v in self.made.items()]}

def _cbets(events: list[dict]) -> dict[str, set[int]]:
    """The chairs with each of Boards' continuation-bet counts in a hand
    (CBETS): the last raiser before the flop had a chance to continuation
    bet if it acted on the flop before anyone else bet, and made one if
    that action was a bet; a seat faced it if it acted after that bet
    with no raise between, and folded to it if that action was a fold."""
    out: dict[str, set[int]] = {k: set() for k in CBETS}
    pre = [e for e in events if e["round"] == 0 and e["kind"] in ("raise", "bet")]
    if not pre:
        return out
    agg = pre[-1]["seat"]
    flop = [e for e in events if e["round"] == 1]
    for i, e in enumerate(flop):
        if e["seat"] == agg:
            break
        if e["kind"] in ("bet", "raise"):
            return out  # someone bet into it first
    else:
        return out  # it never acted on the flop (all in, or the hand ended before)
    out["cbet_chances"].add(agg)
    if e["kind"] != "bet":
        return out
    out["cbet"].add(agg)
    seen = {agg}
    for f in flop[i + 1:]:
        if f["seat"] not in seen:  # its first answer to the bet: a raise is one too
            seen.add(f["seat"])
            out["fcb_chances"].add(f["seat"])
            if f["kind"] == "fold":
                out["fcb"].add(f["seat"])
        if f["kind"] == "raise":
            break  # those after it face the raise, not the continuation bet
    return out


def _folded(h: dict, chair: int) -> int | None:
    """The round the seat in chair folded in in hand h (0 before the flop),
    or None if it never folded."""
    for e in h["events"]:
        if e["seat"] == chair and e["kind"] == "fold":
            return min(e["round"], 3)
    return None


def _ending(h: dict, chair: int) -> str:
    """Where hand h ended for the seat in chair: the round it folded in, or,
    if it never folded, at a showdown or with everyone else folded."""
    folded = _folded(h, chair)
    if folded is not None:
        return ENDINGS[folded]
    return "showdown" if h.get("showdown") else "uncontested"


def _board_seen(h: dict, chair: int) -> list[str]:
    """The board as dealt when hand h ended for the seat in chair: up to the
    round it folded in (none of it before the flop), else the whole board.
    Cards dealt after its fold were never part of its hand."""
    folded = _folded(h, chair)
    return h["board"] if folded is None else h["board"][:(0, 3, 4, 5)[folded]]


def _made(cards: list[str]) -> str:
    """The best hand cards make (a seat's two and the board dealt), as one
    of MADE: two pair or better is two pairs, three or four of a kind, a
    full house, a straight (the ace high or low) or a flush. A pair on the
    board is a pair here too: it is part of every seat's best hand. A name
    that is not a card raises ValueError."""
    ranks, suits = [], []
    for c in cards:
        if len(c) != 2:
            raise ValueError(f"not a card: {c!r}")
        ranks.append(CARD_RANKS.index(c[0]))
        suits.append(CARD_SUITS.index(c[1]))
    counts = [ranks.count(r) for r in set(ranks)]
    have = set(ranks) | ({-1} if 12 in ranks else set())  # the ace plays low in A-2-3-4-5
    straight = any(all(r + i in have for i in range(5)) for r in range(-1, 9))
    if sum(n >= 2 for n in counts) >= 2 or max(counts) >= 3 or straight or max(map(suits.count, suits)) >= 5:
        return "two_pair_plus"
    return "pair" if max(counts) == 2 else "high_card"


def _bb(chips: int) -> float:
    """Chips in big blinds, to the chip."""
    return round(chips / BIG_BLIND, 2)


def _ended(nets: dict[int, list[int]], walls: dict[int, list[int | None]],
           hand1: dict[int, float | None]) -> list[tuple[int, int]] | None:
    """Every table's hands, (table, index into its nets), in the order they
    ended: by the time each line says (its table's hand 1 dealt, and its
    wall_ms from then). None if a hand or a table says no time (lines from
    before they had wall_ms): those boards are in hand order."""
    hands = [(t, k) for t, run in nets.items() for k in range(len(run))]
    if not all(hand1.get(t) is not None and walls[t][k] is not None for t, k in hands):
        return None
    return sorted(hands, key=lambda h: (hand1[h[0]] + walls[h[0]][h[1]] / 1000, h[1], h[0]))


def _thin(pts: list[tuple[int, int]], points: int) -> list[tuple[int, int]]:
    """At most `points` of pts, evenly spaced, the last always among them."""
    n = len(pts)
    if n == 0:
        return []
    step = max(1, -(-n // points))
    keep = list(range(step - 1, n, step))
    if keep[-1] != n - 1:
        keep.append(n - 1)
    return [pts[k] for k in keep]


# How long after its last table's record a session may still be merging
# its tables into result.json; past it with no result, the run stopped.
ENDING_S = 30


def _state(plan: dict, tables: list[dict], result: dict | None, last_write: float, now: float) -> str:
    """running; ending (every table has stopped and the result is not
    written yet); done (it is); unpublished (still no result ENDING_S after
    the last record: what stopped the run, the files do not say)."""
    if result is not None:
        return "done"
    n = plan.get("tables")
    if n and len(tables) == n and all(r["state"] in ("done", "failed") for r in tables):
        return "ending" if now - last_write < ENDING_S else "unpublished"
    return "running"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None


def _hand_lines(path: Path, at: int):
    """(line, offset after it) for each whole line from byte at on; a last
    line without its newline is being written and is left."""
    with open(path, "rb") as f:
        f.seek(at)
        for raw in f:
            if not raw.endswith(b"\n"):
                return
            at += len(raw)
            try:
                yield json.loads(raw), at
            except ValueError:
                continue  # not a line the runner wrote whole (the log was rewritten in place): passed over


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except FileNotFoundError:
        return 0.0


def _mtime_iso(path: Path) -> str:
    return started_iso(path.stat().st_mtime)


def started_iso(at: float) -> str:
    """When a session started, as its row says it: the time to the
    microsecond (which may round up), then cut to the second. Everything
    that judges a start by its seconds goes through here."""
    return datetime.datetime.fromtimestamp(at, datetime.UTC).isoformat(timespec="seconds")
