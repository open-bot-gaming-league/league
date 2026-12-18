"""boards.py: a closed session's leaderboard rows, and filing them."""
import asyncio
import math
from fractions import Fraction

import pytest

import boards
import session_sweep
import session_open as so
from test_session_worker import SID, World, backend, chunks, rec, run, tables_messages  # noqa: F401

ME, YOU = "github:1", "github:2"


@pytest.mark.parametrize("division, want", [("league", (True, True)), ("practice", (False, True)),
                                            ("beginner", (False, False)), (None, (False, False))])
def test_what_counts_by_division(division, want):
    index = {"seats": {}} | ({"division": division} if division else {})
    assert boards.counts(index) == want
    assert boards.counts({"division": "league"}) == (False, False)  # filed before the index named its seats


def test_practice_defenses_are_one_constant(monkeypatch):
    monkeypatch.setattr(boards, "PRACTICE_DEFENSES_COUNT", False)
    assert boards.counts({"division": "practice", "seats": {}}) == (False, False)


def entry(name, net, frm=1, to=100, chal=False):
    return {"name": name, "net": net, "from": frm, "to": to} | ({"challenger": True} if chal else {})


def test_placement_points_by_chips_won_ties_shared():
    t0 = {"table": 0, "entries": [entry("Me", 500, chal=True), entry("A", 300), entry("B", 300), entry("C", -100),
                                  entry("D", -300), entry("E", -400), entry("F", 0, frm=5, to=4)]}  # F never played
    # A table with a bot replaced mid-table (its two stints one bot) and seven bots: the seventh scores 0.
    t1 = {"table": 1, "entries": [entry("Me", -50, chal=True), entry("A", 10, to=40), entry("A", 30, frm=41),
                                  entry("B", 0), entry("C", -1), entry("D", -2), entry("E", -3), entry("G", 100, to=10)]}
    got = boards.placements([t0, t1])
    # t0: Me 1st, A and B tied 2nd-3rd, C, D, E; t1: G, A (40), B, C, D, E 6th, Me 7th of seven.
    assert got["Me"] == (2, 10 + 0)
    assert got["A"] == (2, (6 + 4) / 2 + 6) and got["B"] == (2, (6 + 4) / 2 + 4)
    assert "F" not in got and got["G"] == (1, 10)
    assert got["E"] == (2, 1 + 1) and got["C"] == (2, 3 + 3)


def test_placement_points_are_kept_exact_however_many_bots_tie(monkeypatch):
    """With bots replaced at a table more than nine can tie: 11, 19 and 17
    tied (all even) give shares 26/11, 26/19 and 26/17. The log and the
    standing carry the sum exactly, merged entries too, and the points
    board ranks by it: equal to one table's worth at the same average."""
    tied = [{"table": t, "entries": [entry("Me" if k == 0 else f"x{k}", 0) for k in range(size)]}
            for t, size in enumerate((11, 19, 17))]
    exact = Fraction(26, 11) + Fraction(26, 19) + Fraction(26, 17)
    tables, points = boards.placements(tied)["Me"]
    assert (tables, points) == (3, exact)
    monkeypatch.setattr(boards, "ENTRIES_MAX", 2)
    log = None
    for k, q in enumerate((Fraction(26, 11), Fraction(26, 19), Fraction(26, 17))):  # three sessions, the oldest two merged
        log = boards.logged(log, f"s-{k}", float(k), row(10, sessions=1, points=float(q), points_q=str(q)))
    assert [e["sid"] for e in log["entries"]] == ["s-2", "merged"]
    me = boards.standing({"account": ME, "bot": "me", "version": 1}, log, 9.0)
    assert Fraction(me["points_q"]) == exact and me["tables"] == 3
    # The same average from one table.
    one = st(YOU, "one", 1, tables=1, points=float(exact / 3), points_q=str(exact / 3))
    better = st(YOU, "better", 1, tables=2, points=10.0)
    got = boards.rank({0: me, 1: one, 2: better}, "points")
    assert [(r["rank"], r["label"]) for r in got] == [(1, "better v1"), (2, "one v1"), (2, "me v1")]


SEATS = {"mybot v2": {"account": ME, "bot": "mybot", "version": 2},
         "theirs v1": {"account": YOU, "bot": "theirs", "version": 1},
         "idle v3": {"account": "github:3", "bot": "idle", "version": 3}}


def session(division="league"):
    records = [{"table": 0, "entries": [entry("mybot v2", 800, chal=True), entry("theirs v1", -200), entry("Bass", -600),
                                        entry("idle v3", 0, frm=1, to=0)]},
               {"table": 1, "entries": [entry("mybot v2", -100, chal=True), entry("theirs v1", 300, to=50),
                                        entry("Bass", -200)]}]
    index = {"owner": ME, "division": division, "seats": SEATS, "plan": {"challenger": {"name": "mybot v2"}},
             "result": {"hands": 200, "net": 700, "sumsq": "123456789012345678"}}
    stats = {"opponents": [{"name": "theirs v1", "seat_hands": 150, "net": 1.0, "net_sq": 9_000_000},
                           {"name": "Bass", "seat_hands": 200, "net": -8.0, "net_sq": 1}]}
    return index, records, stats


def test_a_league_session_gives_the_challenger_and_each_defense_that_played_a_row():
    index, records, stats = session()
    rows = {r["bot"]: r for r in boards.contributions(index, records, stats)}
    assert set(rows) == {"mybot", "theirs"}  # the house bot, and a version that never played, have none
    me, them = rows["mybot"], rows["theirs"]
    assert (me["role"], me["sessions"], me["hands"], me["net"]) == ("challenger", 1, 200, 700)
    assert (me["n"], me["sum"], me["sumsq"]) == (200, 700, "123456789012345678")  # the result's own spread
    assert (them["role"], them["sessions"], them["hands"], them["net"]) == ("defense", 0, 150, 100)
    assert (them["n"], them["sum"], them["sumsq"]) == (150, 100, "9000000")  # the boards' spread, nets in chips
    assert (them["account"], them["version"], them["tables"], them["points"]) == (YOU, 1, 2, 6 + 10)
    assert (me["tables"], me["points"]) == (2, 10 + 6)


def test_a_practice_session_gives_its_defenses_only_and_beginner_nothing(monkeypatch):
    index, records, stats = session("practice")
    assert [r["role"] for r in boards.contributions(index, records, stats)] == ["defense"]
    monkeypatch.setattr(boards, "PRACTICE_DEFENSES_COUNT", False)
    assert boards.contributions(index, records, stats) == []
    assert boards.contributions(session("beginner")[0], records, stats) == []


def test_no_known_spread_is_n_zero():
    index, records, _ = session()
    del index["result"]["sumsq"]
    rows = {r["bot"]: r for r in boards.contributions(index, records, None)}
    assert all((r["n"], r["sum"], r["sumsq"]) == (0, 0, "0") for r in rows.values())


def test_a_defenders_spread_from_fewer_hands_than_its_records_is_not_known():
    """A lost table is merged with its record's totals while its log was
    cut short: the boards read fewer of the defender's hands than the
    records count. Its hands and net stand; its spread is not known."""
    index, records, stats = session()
    short = {"opponents": [{**stats["opponents"][0], "seat_hands": 1, "net": -1.0, "net_sq": 10_000}]}
    them = next(r for r in boards.contributions(index, records, short) if r["bot"] == "theirs")
    assert (them["hands"], them["net"]) == (150, 100) and (them["n"], them["sum"], them["sumsq"]) == (0, 0, "0")
    off = {"opponents": [{**stats["opponents"][0], "net": 1.01}]}  # the same hands, another net: not its records'
    assert next(r for r in boards.contributions(index, records, off) if r["bot"] == "theirs")["n"] == 0


def test_a_table_merged_with_its_log_cut_short_gives_its_defenders_no_spread():
    """The close's own path: table 1's record arrives, and only its first
    chunk of hands. Its record's totals are merged; the boards read only
    that chunk. Every defender's hands and net are the records'; a spread
    is given only where the boards read all of them."""
    w = World(stop="target")
    for m in chunks(0, 7) + [rec(0)] + chunks(1, 7)[:1] + [rec(1)]:
        w.send(m)
    key, store = (so.PROGRESS, SID), w.open()  # its wave ended long ago: what arrived is all there is
    run(store.transact([key], lambda got: {key: {**got[key], "launches": [{**got[key]["launches"][0],
                                                                            "ended": 1000.0 - so.DELIVERY_GRACE}]}}))
    run(w.v.close(SID))
    ix = w.index()
    assert ix["state"] == "done" and [t["table"] for t in ix["result"]["table"]] == [0, 1]
    index = {**ix, "division": "league",
             "seats": {n: {"account": f"github:{k}", "bot": n.lower(), "version": 1}
                       for k, n in enumerate(("Badger", "Cheetah"), start=2)}}
    rows = boards.contributions(index, [w.doc(t)["record"] for t in (0, 1)], ix["stats"])
    seen = {o["name"]: o["seat_hands"] for o in ix["stats"]["opponents"]}
    assert rows and all(r["hands"] > seen[r["bot"].title()] for r in rows)  # the boards read fewer hands
    assert all((r["n"], r["sum"], r["sumsq"]) == (0, 0, "0") for r in rows)


# ---- the log and its window -----------------------------------------------------

def row(hands, sessions=0, **more):
    return {"hands": hands, "net": hands, "n": hands, "sum": hands, "tables": 1, "points": 1.0, "points_q": "1",
            "sumsq": str(hands), "sessions": sessions, **more}


def test_the_window_keeps_whole_sessions_newest_first_to_the_one_that_crosses_it(monkeypatch):
    monkeypatch.setattr(boards, "WINDOW", 100)
    log = None
    for k, hands in enumerate((50, 40, 30)):  # oldest first
        log = boards.logged(log, f"s-{k}", float(k), row(hands, sessions=1))
    assert [e["sid"] for e in log["entries"]] == ["s-2", "s-1", "s-0"]  # 30 + 40 < 100: the crossing one is kept
    log = boards.logged(log, "s-3", 3.0, row(30))
    assert [e["sid"] for e in log["entries"]] == ["s-3", "s-2", "s-1"]  # 30 + 30 + 40 reaches it at s-1
    assert log["sessions"] == 3  # its own sessions ever, the dropped one too
    late = boards.logged(log, "s-old", 0.5, row(1))  # filed late, played before: it goes where its time is
    assert [e["sid"] for e in late["entries"]] == ["s-3", "s-2", "s-1"]


def test_past_the_most_entries_the_two_oldest_merge(monkeypatch):
    monkeypatch.setattr(boards, "ENTRIES_MAX", 3)
    log = None
    for k in range(5):
        log = boards.logged(log, f"s-{k}", float(k), row(10 + k))
    assert [e["sid"] for e in log["entries"]] == ["s-4", "s-3", "merged"]
    old = log["entries"][-1]
    assert (old["at"], old["hands"], old["sumsq"]) == (2.0, 10 + 11 + 12, str(10 + 11 + 12))
    st = boards.standing({"account": ME, "bot": "b", "version": 1}, log, 9.0)
    assert (st["hands"], st["sumsq"], st["points"], st["sessions"]) == (sum(range(10, 15)), str(sum(range(10, 15))), 5.0, 0)


# ---- filing a closed session -------------------------------------------------------

LEAGUE = {"Jaguar": {"account": "github:1001", "bot": "jaguar", "version": 1},
          "Badger": {"account": "github:2", "bot": "badger", "version": 3},
          "Cheetah": {"account": "github:3", "bot": "cheetah", "version": 1}}  # Anglerfish: a house bot


def league_world(stop="target", division="league"):
    """The fixture session (test_session_worker), as a League one, beside
    another in the sweep's open record."""
    w = World(stop=stop)
    store = w.open()
    run(store.update("sessions", SID, lambda ix: {**ix, "division": division, "seats": LEAGUE}))
    run(store.put(session_sweep.KIND, session_sweep.OPEN, {SID: {"at": 0.0}, "s-other": {"at": 1.0}}))
    return w, store


def filed(store):
    return {r["bot"]: (run(store.get(boards.LOG, boards.version_key(r["account"], r["bot"], r["version"]))),
                       run(store.get(boards.STANDING, boards.version_key(r["account"], r["bot"], r["version"]))))
            for r in LEAGUE.values()}


def test_a_done_league_session_files_each_versions_log_and_standing_once():
    w, store = league_world()
    for m in tables_messages():
        w.send(m)
    ix = w.index()
    assert ix["state"] == "done" and ix["boarded"] is True
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {"s-other": {"at": 1.0}}
    got = filed(store)
    rows = {r["bot"]: r for r in boards.contributions(ix, [w.doc(t)["record"] for t in range(2)], ix["stats"])}
    assert set(rows) == {"jaguar", "badger", "cheetah"}
    for bot, (log, st) in got.items():
        r = rows[bot]
        assert log["entries"] == [{"sid": SID, "at": ix["updated"], **{k: r[k] for k in boards.SUMS}, "sumsq": r["sumsq"],
                                  "points_q": r["points_q"]}]
        assert log["sessions"] == r["sessions"] == (bot == "jaguar")
        assert st == {"account": r["account"], "bot": bot, "version": r["version"], "sessions": r["sessions"],
                      **{k: r[k] for k in boards.SUMS}, "sumsq": r["sumsq"], "points_q": r["points_q"],
                      "updated": ix["updated"]}
        assert Fraction(r["points_q"]) == r["points"]
    # A defender's sample is its seat-hands and chips (two Cheetahs a table), exact: as its boards count them.
    cheetah = next(o for o in ix["stats"]["opponents"] if o["name"] == "Cheetah")
    assert (rows["cheetah"]["n"], rows["cheetah"]["sum"]) == (cheetah["seat_hands"], round(cheetah["net"] * 100))
    assert rows["jaguar"]["n"] == ix["result"]["hands"] and rows["jaguar"]["sumsq"] == ix["result"]["sumsq"]
    assert run(boards.board(store, SID)) is True and filed(store) == got  # again: nothing more


def test_boards_that_fail_to_file_keep_it_open_and_a_sweep_files_them(monkeypatch, caplog):
    w, store = league_world()
    real = type(store).transact

    async def transact(self, keys, change):
        if any(k[0] == boards.LOG for k in keys):
            raise RuntimeError("the store went away")
        return await real(self, keys, change)

    monkeypatch.setattr(type(store), "transact", transact)
    for m in tables_messages():
        w.send(m)
    assert w.index()["state"] == "done" and "boarded" not in w.index()  # the close stands
    assert SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    assert f"session {SID} done, but its boards were not filed" in caplog.text
    sweep = session_sweep.Sweep(store, w.v.fail, w.v.tick, clock=lambda: 1000.0)
    assert run(sweep.run())["closed"] == 1  # s-other (gone); it stays
    assert SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    monkeypatch.setattr(type(store), "transact", real)
    assert run(sweep.run())["closed"] == 1
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {} and w.index()["boarded"] is True
    assert all(log and st for log, st in filed(store).values())


def errors(caplog) -> list[str]:
    """What the boards logged as an ERROR: the sessions' logger only (a
    store client's own teardown noise, grpc's 'Event loop is closed', is
    not the boards')."""
    return [r.getMessage() for r in caplog.records if r.name == boards.log.name and r.levelname == "ERROR"]

def test_boards_that_never_file_are_given_up_after_their_tries(monkeypatch, caplog):
    """A board write that fails every time: each failure is counted on the
    index, and the BOARD_TRIES-th closes the session without its rows (out
    of the open record), with one ERROR line naming it and the last error;
    no sweep tries again after that."""
    w, store = league_world()
    real = type(store).transact
    tries = [0]

    async def transact(self, keys, change):
        if any(k[0] == boards.LOG for k in keys):
            tries[0] += 1
            raise RuntimeError(f"no room for it, try {tries[0]}")
        return await real(self, keys, change)

    monkeypatch.setattr(type(store), "transact", transact)
    for m in tables_messages():
        w.send(m)
    assert tries[0] == 1 and w.index()["board_tries"] == 1  # the close's own try
    sweep = session_sweep.Sweep(store, w.v.fail, w.v.tick, clock=lambda: 1000.0)
    for n in range(2, boards.BOARD_TRIES):
        run(sweep.run())
        ix = w.index()
        assert (tries[0], ix["board_tries"]) == (n, n) and "board_failed" not in ix
        assert SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    assert not errors(caplog)
    run(sweep.run())  # the last try
    ix = w.index()
    assert ix["board_failed"] is True and ix["board_tries"] == boards.BOARD_TRIES and "boarded" not in ix
    assert ix["board_error"] == f"RuntimeError: no room for it, try {boards.BOARD_TRIES}" and ix["state"] == "done"
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}
    said = errors(caplog)
    assert len(said) == 1 and SID in said[0] and f"no room for it, try {boards.BOARD_TRIES}" in said[0], said
    assert all(log is None and st is None for log, st in filed(store).values())
    run(sweep.run())
    assert run(boards.board(store, SID)) is True and tries[0] == boards.BOARD_TRIES  # given up: never tried again
    assert len(errors(caplog)) == 1


def test_a_write_in_flight_files_nothing_once_its_session_is_given_up(monkeypatch):
    """One board() is past its reads when another's last failure gives the
    session up: the first's write then files nothing (given up is final)."""
    w, store = league_world()
    real = type(store).transact
    paused = [False]
    ready, release = asyncio.Event(), asyncio.Event()

    async def transact(self, keys, change):
        if not any(k[0] == boards.LOG for k in keys):
            return await real(self, keys, change)
        if paused[0] and not ready.is_set():
            ready.set()
            await release.wait()
            return await real(self, keys, change)
        raise RuntimeError("the store went away")

    monkeypatch.setattr(type(store), "transact", transact)
    for m in tables_messages():
        w.send(m)
    for _ in range(boards.BOARD_TRIES - 2):
        assert run(boards.board(store, SID)) is False
    assert w.index()["board_tries"] == boards.BOARD_TRIES - 1
    paused[0] = True

    async def race():
        slow = asyncio.ensure_future(boards.board(store, SID))
        try:
            await asyncio.wait_for(ready.wait(), 2)
            assert await boards.board(store, SID) is True  # the last try: given up
        finally:
            release.set()
        assert await slow is True

    run(race())
    ix = w.index()
    assert ix["board_failed"] is True and "boarded" not in ix
    assert all(log is None and st is None for log, st in filed(store).values())


def test_a_board_write_that_fails_a_while_still_files_on_a_later_try(monkeypatch, caplog):
    """Failures short of BOARD_TRIES are only counted: the try that works
    files the rows, once, as if none had failed."""
    w, store = league_world()
    real = type(store).transact
    failing = [boards.BOARD_TRIES - 1]

    async def transact(self, keys, change):
        if failing[0] and any(k[0] == boards.LOG for k in keys):
            failing[0] -= 1
            raise RuntimeError("the store went away")
        return await real(self, keys, change)

    monkeypatch.setattr(type(store), "transact", transact)
    for m in tables_messages():
        w.send(m)
    sweep = session_sweep.Sweep(store, w.v.fail, w.v.tick, clock=lambda: 1000.0)
    for _ in range(boards.BOARD_TRIES):
        run(sweep.run())
    ix = w.index()
    assert ix["boarded"] is True and "board_failed" not in ix and ix["board_tries"] == boards.BOARD_TRIES - 1
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}
    assert all(len(log["entries"]) == 1 and st for log, st in filed(store).values())
    assert not errors(caplog)


def test_a_session_given_up_files_no_boards():
    """Its stats are partial (a table never sent its last record): nothing
    of it boards."""
    w, store = league_world()
    for m in tables_messages()[:4]:
        w.send(m)
    assert run(w.v.fail(SID)) is True
    assert w.index()["state"] == "failed" and w.index().get("stats") is not None
    assert run(boards.board(store, SID)) is True
    assert all(log is None and st is None for log, st in filed(store).values())


def test_a_practice_session_files_its_defenses_only():
    w, store = league_world(division="practice")
    for m in tables_messages():
        w.send(m)
    got = filed(store)
    assert got["jaguar"] == (None, None) and all(log and st for b, (log, st) in got.items() if b != "jaguar")


def test_a_session_finished_as_the_sweep_gives_it_up_leaves_only_once_boarded(monkeypatch):
    """The sweep goes to give it up, and its close lands first ("finished"):
    if that close's boards failed, the sweep leaves it open for the next."""
    w, store = league_world()
    real = type(store).transact
    broken = [True]

    async def transact(self, keys, change):
        if broken[0] and any(k[0] == boards.LOG for k in keys):
            raise RuntimeError("the store went away")
        return await real(self, keys, change)

    async def give_up(sid, last):
        for m in tables_messages():
            await w.v.handle(*m)
        return "finished"

    monkeypatch.setattr(type(store), "transact", transact)
    sweep = session_sweep.Sweep(store, give_up, w.v.tick, clock=lambda: 5000.0)
    assert run(sweep.run())["finished"] == 0 and SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    broken[0] = False
    assert run(sweep.run())["closed"] == 1 and w.index()["boarded"] is True
    assert run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}


def test_only_the_tables_its_result_merged_board():
    """A table that sent part of its log and no record (its wave ended
    long ago) is not merged: the session closes with table 0's hands, and
    the boards are table 0's."""
    w, store = league_world()
    for m in chunks(0, 7) + [rec(0)] + chunks(1, 7)[:1]:
        w.send(m)
    key = (so.PROGRESS, SID)
    run(store.transact([key], lambda got: {key: {**got[key], "launches": [{**got[key]["launches"][0],
                                                                            "ended": 1000.0 - so.DELIVERY_GRACE}]}}))
    run(w.v.close(SID))
    ix = w.index()
    assert ix["state"] == "done" and [t["table"] for t in ix["result"]["table"]] == [0] and ix["boarded"] is True
    assert w.doc(1) is not None and w.doc(1).get("record") is None
    _, st = filed(store)["jaguar"]
    assert st["hands"] == ix["result"]["hands"] == st["n"] and st["tables"] == 1


def test_a_table_of_its_result_that_cannot_be_read_files_nothing_and_a_later_sweep_files_it_whole(monkeypatch, caplog):
    """The close's board write fails; the next sweep can't read one of the
    tables its result merged: it files nothing (part of the hands beside
    the whole spread), keeps the session open, and a sweep that reads
    every table files the complete rows, once."""
    w, store = league_world()
    real_transact, real_get = type(store).transact, type(store).get
    broken, hidden = [True], [False]

    async def transact(self, keys, change):
        if broken[0] and any(k[0] == boards.LOG for k in keys):
            raise RuntimeError("the store went away")
        return await real_transact(self, keys, change)

    async def get(self, kind, key):
        if hidden[0] and (kind, key) == so.table_key(SID, 1):
            return None
        return await real_get(self, kind, key)

    monkeypatch.setattr(type(store), "transact", transact)
    monkeypatch.setattr(type(store), "get", get)
    for m in tables_messages():
        w.send(m)
    broken[0], hidden[0] = False, True
    sweep = session_sweep.Sweep(store, w.v.fail, w.v.tick, clock=lambda: 1000.0)
    run(sweep.run())
    assert "boarded" not in w.index() and SID in run(store.get(session_sweep.KIND, session_sweep.OPEN))
    assert all(log is None and st is None for log, st in filed(store).values())
    assert "tables [1] of its result could not be read" in caplog.text
    hidden[0] = False
    run(sweep.run())
    ix = w.index()
    assert ix["boarded"] is True and run(store.get(session_sweep.KIND, session_sweep.OPEN)) == {}
    log, st = filed(store)["jaguar"]
    assert len(log["entries"]) == 1 and st["hands"] == st["n"] == ix["result"]["hands"] and st["sumsq"] == ix["result"]["sumsq"]


def test_a_table_its_result_did_not_merge_is_never_read(monkeypatch):
    """Only the tables the result merged are read: one it left out (lost
    with no record) can't block the boards, even if reading it fails."""
    w, store = league_world()
    for m in chunks(0, 7) + [rec(0)] + chunks(1, 7)[:1]:
        w.send(m)
    key = (so.PROGRESS, SID)
    run(store.transact([key], lambda got: {key: {**got[key], "launches": [{**got[key]["launches"][0],
                                                                            "ended": 1000.0 - so.DELIVERY_GRACE}]}}))
    real = type(store).get

    async def get(self, kind, k):
        if (kind, k) in (so.table_key(SID, 1), key) and broken[0]:
            raise TimeoutError("the store timed out")
        return await real(self, kind, k)

    broken = [False]
    monkeypatch.setattr(type(store), "get", get)
    real_transact = type(store).transact

    async def transact(self, keys, change):  # the close's own board write fails, so the sweep files them
        if any(k[0] == boards.LOG for k in keys) and not broken[0]:
            raise RuntimeError("the store went away")
        return await real_transact(self, keys, change)

    monkeypatch.setattr(type(store), "transact", transact)
    run(w.v.close(SID))
    ix = w.index()
    assert ix["state"] == "done" and [t["table"] for t in ix["result"]["table"]] == [0] and "boarded" not in ix
    broken[0] = True  # table 1 (not merged) and the progress now time out
    assert run(boards.board(store, SID)) is True and w.index()["boarded"] is True
    assert filed(store)["jaguar"][1]["tables"] == 1


# ---- reading the boards -----------------------------------------------------------

def st(account, bot, version, hands=1000, net=0, n=None, sumsq=None, sessions=1, tables=10, points=30.0, points_q=None):
    n = hands if n is None else n
    return {"account": account, "bot": bot, "version": version, "sessions": sessions, "hands": hands, "net": net,
            "n": n, "sum": net if n == hands else 0, "sumsq": str(sumsq if sumsq is not None else n * 100 ** 2),
            "tables": tables, "points": points, "points_q": points_q or str(Fraction(points)), "updated": 0.0}


def test_a_row_is_bb_per_100_over_the_hands_sampled_and_its_range_from_the_known_spread():
    r = boards.row(st(ME, "b", 1, hands=400, net=800, sumsq=400 * 200 ** 2 + 0))
    assert (r["label"], r["hands"], r["bb_per_100"], r["spread_hands"]) == ("b v1", 400, 2.0, 400)
    # chips a hand: mean 2, E[x^2] 40,000: var (16,000,000 - 1,600) / 399; se of bb/100 = sqrt(var / 400)
    assert r["se_bb_per_100"] == pytest.approx(math.sqrt((400 * 200 ** 2 - 800 ** 2 / 400) / 399 / 400), rel=1e-12)
    # The spread of 2 of its 4 hands is no bound on the rest: no range, and how many hands it would have covered.
    part = boards.row(st(ME, "b", 1, hands=4, net=0, n=2, sumsq=2 * 100 ** 2))
    assert part["spread_hands"] == 2 and part["se_bb_per_100"] is None
    assert boards.row(st(ME, "b", 1, n=1))["se_bb_per_100"] is None and boards.row(st(ME, "b", 1, n=0))["se_bb_per_100"] is None
    assert boards.row(st(ME, "b", 1, tables=4, points=10.0))["points_per_table"] == 2.5
    assert "account" not in boards.row(st(ME, "b", 1))


def test_the_ranking_ties_share_a_rank_a_row_a_version():
    standings = {k: s for k, s in enumerate([
        st(ME, "a", 1, net=3000), st(ME, "a", 2, net=1000), st(YOU, "z", 1, net=1000, hands=2000),
        st(YOU, "y", 1, net=1000), st("github:3", "c", 1, net=9000, sessions=0),  # defenses only: not ranked
        st("github:4", "d", 1, hands=0, net=0)])}  # no hand sampled: not ranked
    got = boards.rank(standings, "bb100")
    assert [(r["rank"], r["label"]) for r in got] == [(1, "a v1"), (2, "a v2"), (2, "y v1"), (4, "z v1")]
    standings[0].update(points=1.0, points_q="1")
    # Points a table all 3.0 but a v1's: more hands first (z v1), then by label; a coach's versions each a row.
    assert [r["label"] for r in boards.rank(standings, "points")] == ["z v1", "a v2", "y v1", "a v1"]


def test_the_ranking_compares_exact_scores_not_the_shown_floats():
    """1/3 and 3/9 chips a hand are equal (one rank, more hands first),
    though 1/3 / 100 * 100 and 3/9 / 100 * 100 differ as floats; so are
    points sums that are equal as fractions but not as floats."""
    a, b = st(ME, "a", 1, hands=3, net=1), st(YOU, "b", 1, hands=9, net=3)
    assert boards.row(a)["bb_per_100"] != boards.row(b)["bb_per_100"]  # the floats differ
    got = boards.rank({0: a, 1: b}, "bb100")
    assert [(r["rank"], r["label"]) for r in got] == [(1, "b v1"), (1, "a v1")]
    summed = 0.0
    for share in (8 / 3, 17.0, 14 / 3):  # as a board's log sums them: 73/3, not quite as a float
        summed += share
    c = st(ME, "c", 1, tables=3, points=summed, points_q="73/3")  # the float shown; the exact sum ranked
    d = st(YOU, "d", 1, tables=3, points=73 / 3, points_q="73/3", hands=2000)
    assert summed != 73 / 3
    assert [(r["rank"], r["label"]) for r in boards.rank({0: c, 1: d}, "points")] == [(1, "d v1"), (1, "c v1")]


def test_the_board_reads_the_standings_once_a_minute_and_answers_the_top(monkeypatch):
    from oauth.store import MemoryStore
    store, now, scans = MemoryStore(), [100.0], []
    real = store.scan

    async def scan(kind):
        scans.append(kind)
        return await real(kind)

    monkeypatch.setattr(store, "scan", scan)
    monkeypatch.setattr(boards, "TOP", 2)

    async def check():  # one event loop: a re-read runs on in it after the caller that started it has its answer
        for v in range(1, 4):
            await store.put(boards.STANDING, boards.version_key(ME, "b", v), st(ME, "b", v, net=v))
        s = boards.Standings(store, clock=lambda: now[0])
        got = await s.board("bb100")
        assert (got["ranked"], [r["version"] for r in got["standings"]], got["read_at"]) == (3, [3, 2], 100.0)
        await store.put(boards.STANDING, boards.version_key(ME, "b", 9), st(ME, "b", 9, net=99))
        now[0] += boards.CACHE_S - 1
        assert (await s.board("points"))["ranked"] == 3 and scans == ["board"]  # the read kept: not v9
        # Past CACHE_S: the read before, at once, while one reads again; then the new one.
        now[0] += 1
        assert (await s.board("bb100"))["read_at"] == 100.0
        for _ in range(5):
            await asyncio.sleep(0)  # the re-read runs
        assert scans == ["board", "board"]
        got = await s.board("bb100")
        assert (got["standings"][0]["version"], got["read_at"]) == (9, now[0]) and scans == ["board", "board"]
        with pytest.raises(ValueError):
            await s.board("total")

    run(asyncio.wait_for(check(), 10))  # a reader held by a re-read would hang: fail instead


def test_readers_share_one_read_and_a_failure_is_kept_and_a_slow_re_read_holds_no_one(monkeypatch):
    from oauth.store import MemoryStore
    store, now, scans, fail, gate = MemoryStore(), [100.0], [], [False], []
    real = store.scan

    async def scan(kind):
        scans.append(kind)
        await gate[0].wait()  # under way until the check lets it end
        if fail[0]:
            raise TimeoutError("scan")
        return await real(kind)

    monkeypatch.setattr(store, "scan", scan)

    async def check():
        await store.put(boards.STANDING, boards.version_key(ME, "b", 1), st(ME, "b", 1))
        s = boards.Standings(store, clock=lambda: now[0])

        async def readers(n, cancel_first=False):
            gate[:] = [asyncio.Event()]
            tasks = [asyncio.ensure_future(s.board("bb100")) for _ in range(n)]
            await asyncio.sleep(0)
            if cancel_first:
                tasks[0].cancel()  # a reader that goes away doesn't end the read
                await asyncio.sleep(0)
            gate[0].set()
            return await asyncio.gather(*tasks, return_exceptions=True)

        # No good read yet: five readers, one scan, and each gets its own Unread, the scan's failure its cause.
        fail[0] = True
        got = await readers(5)
        assert scans == ["board"] and all(type(g) is boards.Unread and isinstance(g.__cause__, TimeoutError) for g in got)
        assert len({id(g) for g in got}) == 5  # a new one each: no shared traceback grows
        # The failure is kept FAILED_S: no read before then.
        now[0] += boards.FAILED_S - 1
        with pytest.raises(boards.Unread):
            await s.board("bb100")
        assert scans == ["board"]
        # Then one read again, shared, even with a reader gone.
        now[0] += 1
        fail[0] = False
        got = await readers(5, cancel_first=True)
        assert scans == ["board"] * 2 and isinstance(got[0], asyncio.CancelledError)
        assert all(g["read_at"] == now[0] and g["ranked"] == 1 for g in got[1:])
        good = now[0]
        # Past CACHE_S, a re-read under way holds no one: every reader has the last good read at once.
        now[0] += boards.CACHE_S
        fail[0] = True
        gate[:] = [asyncio.Event()]
        got = [await s.board("bb100") for _ in range(3)]
        await asyncio.sleep(0)
        assert scans == ["board"] * 3 and all(g["read_at"] == good for g in got)
        gate[0].set()
        for _ in range(3):
            await asyncio.sleep(0)
        # It failed: while that failure is kept, still the last good read, and no read.
        now[0] += boards.FAILED_S - 1
        assert (await s.board("points"))["read_at"] == good and scans == ["board"] * 3
        now[0] += 1  # then one again
        assert (await s.board("points"))["read_at"] == good
        await asyncio.sleep(0)
        assert scans == ["board"] * 4
        gate[0].set()

    run(asyncio.wait_for(check(), 10))  # a reader held by a re-read would hang: fail instead
