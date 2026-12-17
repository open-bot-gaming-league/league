"""boards.py: a closed session's leaderboard rows."""
import pytest

import boards
import session_open as so
from test_session_worker import SID, World, backend, chunks, rec, run  # noqa: F401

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
