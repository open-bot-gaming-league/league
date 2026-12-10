"""session_scheduler.py: how many tables a session plays, and when it stops.

A session's tables run until they are told to stop. The scheduler decides
from what the tables report every second (their records: hands so far,
and each table's rate over its play so far) whether to start more tables
or to stop, and spends a budget of compute dollars to get there. This
module is only the decision: a pure function of a snapshot. The session
worker calls it, files what it decides and starts the job executions.

The target: at least `target` hands (the session's size; HANDS_MIN unless
it says otherwise) and WALL_MIN seconds from the session's first hand. The caps: HANDS_MAX hands, WALL_MAX seconds, or the
budget spent, whichever comes first; the budget wins over the target. The
scheduler aims to reach the target AIM seconds after the first hand: a
first wave sized from the field's predicted rate, then, once the real rate
is known (MEASURE_AFTER seconds in), a second wave if the first falls
short. The budget is checked against an estimate (price x each task's
billed time as the records show it), not the bill: start-up and
shut-down are counted as START_S, and a stop is counted as taking
STOP_AFTER to take effect. Placing tables ignores the time each task
takes to fetch the bots' data, which would favour fewer, bigger tasks
when the data is large. A table started late must still be able to play BILLED_MIN seconds
(the platform bills each instance for at least a minute), so none is
started that could not.

A table runs on one vCPU. Tables are packed into tasks of a size class
(CLASSES: one Cloud Run job per class, the same but for its vCPU and
memory), as many to a task as it has vCPUs and its memory holds. A wave
is one execution of one class's job: `tasks` tasks of `per_task` tables,
table numbers first .. first + tables - 1.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

HANDS_MIN = 10_000
WALL_MIN = 60.0
HANDS_MAX = 100_000
WALL_MAX = 300.0
AIM = 120.0  # seconds from the first hand the scheduler aims to reach the target by
BUDGET_USD = 0.10  # compute dollars a session may spend: its 100 credits at 1,000 credits a dollar
MEASURE_AFTER = 30.0  # seconds of play before the measured rate replaces the predicted one
START_S = 25.0  # a task's start-up and shut-down: cold start, loading the bots, stopping
BILLED_MIN = 60.0  # the least time an instance is billed for
LOST_AFTER = 10.0  # a playing table silent this long is lost
STOP_AFTER = 10.0  # from a stop decided to the tasks gone: the next step, the stop poll, the hand in play
# A table not playing this long after its launch, and not heard from in
# LOST_AFTER, is lost. A task starts (~8 s on Cloud Run), then fetches and
# loads its bots, one at a time (35-47 s for the five fish and a coach's
# bot, measured on staging): 150 s, until a start is measured.
START_LOST_AFTER = 150.0
TABLES_MAX = 32  # the most tables a session has running at once
GIB = 1 << 30
TASK_OVERHEAD = GIB // 4  # a task's own memory, besides the tables and the bots' data
DEFENDERS = 5  # the defenders at a table (session.Seats - 1)

# Cloud Run jobs, us-west1, instance-based: per vCPU-second and per GiB-second.
CPU_USD = 0.000018
MEMORY_USD = 0.000002


@dataclass(frozen=True)
class SizeClass:
    """One job definition: its name, vCPUs and memory."""
    name: str
    cpu: int
    memory: int  # bytes

    @property
    def usd_per_s(self) -> float:
        return self.cpu * CPU_USD + self.memory / GIB * MEMORY_USD

    def tables(self, f: Field) -> int:
        """How many tables of f one task holds: k tables of f.table_bytes
        each, with the data k tables can seat (Field.data) on its disk."""
        for k in range(self.cpu, 0, -1):
            if k * f.table_bytes + f.data(k) <= self.memory - TASK_OVERHEAD:
                return k
        return 0


# The size classes deployed (one job each). Cloud Run ties memory to vCPU:
# 2 GiB at 1 vCPU, 8 GiB at 2 at most; 12-16 GiB needs 4, 32 GiB needs 8.
CLASSES = (
    SizeClass("c1m2", 1, 2 * GIB),
    SizeClass("c2m4", 2, 4 * GIB),
    SizeClass("c2m8", 2, 8 * GIB),
    SizeClass("c4m8", 4, 8 * GIB),
    SizeClass("c8m8", 8, 8 * GIB),
    SizeClass("c4m16", 4, 16 * GIB),
    SizeClass("c8m32", 8, 32 * GIB),
)


@dataclass(frozen=True)
class Field:
    """What a session's tables need: the memory one table reserves (its
    six seats' reservations), the bots' data (data_bytes: every bot's), and
    the predicted hands a second of one table (on its one vCPU; more than
    0). defender_data: the defenders' data, if the data a task holds is to
    be bounded by the defenders its tables can seat (else every bot's data
    is on every task's disk): a group a coach (the bytes of each of its
    versions' data, the largest first), and a group of one for each house
    bot's; a file two groups share is in both (counted twice: more than
    the task holds, never less). own_data: the challenger's data, with
    defender_data."""
    table_bytes: int
    data_bytes: int
    rate: float
    defender_data: tuple[tuple[int, ...], ...] = ()
    own_data: int = 0

    def data(self, tables: int) -> int:
        """The most data a task of `tables` tables holds on its disk: the
        challenger's, and the largest of the defenders its tables can seat,
        Seats-1 a table and one version of a coach a table (so at most
        `tables` of a group); never more than every bot's."""
        if not self.defender_data:
            return self.data_bytes
        seatable = sorted((b for g in self.defender_data for b in g[:tables]), reverse=True)
        return min(self.data_bytes, self.own_data + sum(seatable[:DEFENDERS * tables]))


@dataclass(frozen=True)
class Launch:
    """One wave: `tables` tables, numbered from `first`, in `tasks` tasks of
    `per_task` (the last may hold fewer), of class `size`, started at `at`."""
    size: SizeClass
    first: int
    tables: int
    per_task: int
    at: float
    # When its execution is known to have ended (it completed, or its
    # timeout passed), if it is: until then it may
    # still be billing, whatever its tables have reported.
    ended: float | None = None

    @property
    def tasks(self) -> int:
        return math.ceil(self.tables / self.per_task)

    def numbers(self) -> range:
        return range(self.first, self.first + self.tables)

    def cost(self, until: float) -> float:
        """What its tasks cost if they run from `at` until `until`."""
        return self.tasks * self.size.usd_per_s * max(BILLED_MIN, until - self.at)


@dataclass(frozen=True)
class Table:
    """A table as its latest record has it. playing: its first hand dealt;
    ended: its last record written (done, stopped, failed, outgrown)."""
    hands: int = 0
    rate: float = 0.0  # its hands a second over its play so far
    played: float = 0.0  # the seconds of play its rate is over (0: no rate yet)
    playing: bool = False
    ended: bool = False
    heard: float | None = None  # when its latest record came


@dataclass(frozen=True)
class Snapshot:
    now: float
    first_hand: float | None  # when the session's first hand was dealt, if yet
    launches: tuple[Launch, ...]
    tables: dict[int, Table] = field(default_factory=dict)


Stop = Literal["target", "hands_max", "wall_max", "budget", "start_failed"]


@dataclass(frozen=True)
class Decision:
    """What step decided, and what it decided from: why (a word, below),
    the session's hands so far, its seconds of play since the first hand
    (None before it), the rate a table it went by (measured: from the
    tables' records, else the field's prediction), and the hands it
    expected by the end it aims for (None if it got no further)."""
    launch: Launch | None = None
    stop: Stop | None = None
    spent: float = 0.0  # compute dollars spent so far
    why: str = ""
    hands: int = 0
    played: float | None = None
    rate: float | None = None
    measured: bool = False
    by_end: float | None = None


# Decision.why, besides a stop's own reason (Stop):
#   starting    nothing has played yet: the first wave is still starting
#   on_course   the tables up and starting reach the target by the end
#   too_late    short, but a table started now could not play its billed minute
#   short       short: more tables (the launch; none if no room, the
#               budget or no class holds them)
#   replacing   short before the rate is measured: only lost tables are replaced


def place(n: int, f: Field) -> tuple[SizeClass, int] | None:
    """The class whose tasks run n tables of f for the least per second,
    and how many tables a task holds; None if no class holds one table."""
    best = None
    for c in CLASSES:
        k = c.tables(f)
        if k < 1:
            continue
        usd = math.ceil(n / k) * c.usd_per_s
        if best is None or usd < best[0]:
            best = (usd, c, min(k, n))
    return None if best is None else (best[1], best[2])


def first_wave(f: Field, now: float, budget: float = BUDGET_USD, target: int = HANDS_MIN) -> Launch | None:
    """The tables to start when the session is queued: enough, at f's
    predicted rate, to reach the target AIM seconds after the first hand,
    as many as the budget pays for. None if not even one table fits a
    class or the budget."""
    n = min(need(target, f.rate, AIM), TABLES_MAX)
    return _launch(n, f, 0, now, now + START_S + AIM + STOP_AFTER, budget)


def step(s: Snapshot, f: Field, next_table: int, budget: float = BUDGET_USD, target: int = HANDS_MIN) -> Decision:
    """What to do now: stop, start more tables (numbered from next_table),
    or nothing. f is the field as it is now (a table that outgrew its
    reservation raised it)."""
    spent = sum(l.cost(_until(s, l, s.now)) for l in s.launches)
    # What will have been spent when the tasks are gone, if we stopped
    # now: the budget is a ceiling on that, not on the spend so far.
    stopping = sum(l.cost(_until(s, l, s.now + STOP_AFTER)) for l in s.launches)
    alive = _alive(s)
    hands = sum(t.hands for t in s.tables.values())
    played = 0.0 if s.first_hand is None else s.now - s.first_hand
    seen = {"spent": spent, "hands": hands, "played": None if s.first_hand is None else played}

    def stop(why: Stop) -> Decision:
        return Decision(stop=why, why=why, **seen)

    if hands >= HANDS_MAX:
        return stop("hands_max")
    if played >= WALL_MAX:
        return stop("wall_max")
    # The target before the budget: a session that met its target on the
    # step its budget ran out got what it aimed for, and says so.
    if hands >= target and played >= WALL_MIN:
        return stop("target")
    if stopping >= budget:
        return stop("budget")
    if not alive:
        # Every table launched ended or never came up, and none is
        # coming: a session whose tables all fail to start would fail
        # the same way again, so it stops rather than relaunch.
        if s.first_hand is None:
            return stop("start_failed")
    if s.first_hand is None:
        return Decision(why="starting", **seen)

    playing = [t for left, t in alive if left is None]
    starting = [left for left, _ in alive if left is not None]
    # Pooled over the tables with a rate, each weighted by its seconds of
    # play: a table only seconds old weighs little against one a minute in.
    measured = [t for t in playing if t.played > 0]
    is_measured = played >= MEASURE_AFTER and bool(measured)
    rate = f.rate
    if is_measured:
        rate = sum(t.rate * t.played for t in measured) / sum(t.played for t in measured)
    # The latest the target can be reached: AIM, or later if a table
    # started now could not play its billed minute by then.
    end = min(max(AIM, played + START_S + BILLED_MIN), WALL_MAX)
    by_end = hands + rate * (len(playing) * (end - played) + sum(max(0.0, end - played - left) for left in starting))
    seen.update(rate=rate, measured=is_measured, by_end=by_end)
    if by_end >= target:
        return Decision(why="on_course", **seen)
    play = end - played - START_S  # what a table started now plays by the end
    if play < BILLED_MIN:
        return Decision(why="too_late", **seen)
    room = TABLES_MAX - len(playing) - len(starting)
    why = "short"
    if played < MEASURE_AFTER:
        # Before the rate is measured, only lost tables are replaced: a
        # shortfall at the predicted rate is the first wave's own, and
        # the measurement decides whether it was right.
        lost = sum(l.tables for l in s.launches) - len(alive)
        n, why = min(lost, need(target - by_end, rate, play), room), "replacing"
    else:
        n = min(need(target - by_end, rate, play), room)
    if n < 1:
        return Decision(why=why, **seen)
    left = budget - sum(l.cost(_until(s, l, s.now + (end - played) + STOP_AFTER)) for l in s.launches)
    launch = _launch(n, f, next_table, s.now, s.now + START_S + (end - played) + STOP_AFTER, left)
    return Decision(launch=launch, why=why, **seen)


def need(hands: float, rate: float, seconds: float) -> int:
    """Tables to play `hands` hands at `rate` a table in `seconds`; 0 if
    no number of tables can (no time left, or no rate to go by)."""
    if hands <= 0:
        return 0
    if rate <= 0 or seconds <= 0:
        return 0
    return max(1, math.ceil(hands / (rate * seconds)))


def _until(s: Snapshot, l: Launch, otherwise: float) -> float:
    """When l's tasks stop costing: when its execution ended, if that is
    known, or its last record if every table of it has written its last;
    else `otherwise` (now, or the projected end). A table the scheduler
    counts as lost (silent, or never up) is not ended: its task may
    still be billing, so its cost stays reserved until the execution is
    known to have ended."""
    if l.ended is not None:
        return l.ended
    ts = [s.tables.get(n) for n in l.numbers()]
    if all(t is not None and t.ended and t.heard is not None for t in ts):
        return max(t.heard for t in ts)
    return otherwise


def _alive(s: Snapshot) -> list[tuple[float | None, Table | None]]:
    """The tables still counted on: for each, the seconds it has left to
    start (None if it is playing) and its record (None if none yet). A
    table ended, silent too long, not up in time (START_LOST_AFTER from
    its launch, and not heard from in LOST_AFTER: a table that has loaded
    is heard dealing hand 1; nothing is heard while a task fetches its
    bots, after its loading record), or of a wave whose execution has
    ended (or was refused) is lost."""
    out = []
    for l in s.launches:
        if l.ended is not None:
            continue  # its execution is over: none of its tables plays on, or comes up
        for n in l.numbers():
            t = s.tables.get(n)
            if t is not None and t.ended:
                continue
            if t is not None and t.playing:
                if t.heard is not None and s.now - t.heard > LOST_AFTER:
                    continue
                out.append((None, t))
            elif s.now - l.at <= START_LOST_AFTER or (t is not None and t.heard is not None and s.now - t.heard <= LOST_AFTER):
                out.append((max(0.0, l.at + START_S - s.now), t))
    return out


def _launch(n: int, f: Field, first: int, now: float, until: float, budget: float) -> Launch | None:
    """n tables of f (fewer if the budget can't pay for them running until
    `until`), or None."""
    while n >= 1:
        placed = place(n, f)
        if placed is None:
            return None
        size, per_task = placed
        l = Launch(size, first, n, per_task, now)
        if l.cost(until) <= budget:
            return l
        n -= 1
    return None
