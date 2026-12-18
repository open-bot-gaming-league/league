"""session_dir: a session directory read as the runner wrote it."""

import json
import shutil
from pathlib import Path

import pytest

import session_dir
from session_dir import SessionDir, run_log

FIXTURE = Path(__file__).parent / "testdata" / "sessions"  # cmd/session -x 2 -hands 40 -seed 7


def hands(sid="fixture-1"):
    for f in sorted((FIXTURE / sid / "hands").glob("*.jsonl")):
        for line in f.read_text().splitlines():
            yield json.loads(line)


def test_a_finished_session_reads_as_its_result_says():
    d = SessionDir(FIXTURE)
    assert d.ids() == ["fixture-1"]
    s = d.session("fixture-1")
    result = json.loads((FIXTURE / "fixture-1" / "result.json").read_text())
    assert s["progress"] == 1.0
    assert s["state"] == "done" and s["result"] == result and [r["table"] for r in s["tables"]] == [0, 1]
    row = d.summary("fixture-1")
    assert (row["hands"], row["net_bb"], row["bb_per_100"]) == (result["hands"], result["net_bb"], result["bb_per_100"])
    assert row["challenger"] == "Jaguar" and row["chips"][-1] == [40, result["net_bb"]]


def test_the_boards_add_up_to_the_records():
    d = SessionDir(FIXTURE)
    s, st = d.session("fixture-1"), d.stats("fixture-1")
    nets = {r["table"]: r["chal"]["net"] / 100 for r in s["tables"]}
    assert st["hands"] == 80
    # The fixture's lines say no time: its chips are in hand order, each table's last at its own hand 40.
    assert st["chips"]["order"] == "hand"
    for t, pts in st["chips"]["tables"].items():
        assert pts[-1] == [40, nets[int(t)]]
    assert sum(p["hands"] for p in st["positions"]) == 80
    assert round(sum(p["net_bb"] for p in st["positions"]), 2) == round(sum(nets.values()), 2)
    # Five defenders' chairs a hand; a bot in two chairs counts its hand once.
    assert sum(o["seat_hands"] for o in st["opponents"]) == 5 * 80
    assert all(o["hands"] <= 80 and o["hands"] * o["copies"] >= o["seat_hands"] for o in st["opponents"])
    assert max(o["copies"] for o in st["opponents"]) >= 2  # the fixture seats some bot twice
    # The opponents' nets and the challenger's sum to nothing: chips only move between them.
    assert round(sum(o["net"] for o in st["opponents"]) + sum(nets.values()), 2) == 0
    # What the challenger won from each, and lost to each, adds up to its net.
    assert sum(o["challenger_net"] for o in st["opponents"]) == pytest.approx(sum(nets.values()), abs=0.05)


BOARDS = ("hands", "opponents", "positions", "you", "endings", "made")


@pytest.mark.parametrize("focus", [None, "Badger"])
def test_each_tables_boards_are_its_own_hands(focus):
    """by_table: a table's boards are those of its hands alone, as boards of
    that one table would be; and the tables' counts and nets sum to the
    whole's (an opponent's copies is its most at one table)."""
    st = SessionDir(FIXTURE).stats("fixture-1", focus=focus)
    assert sorted(st["by_table"]) == ["0", "1"]
    for t in (0, 1):
        rec = json.loads((FIXTURE / "fixture-1" / "tables" / f"{t}.json").read_text())
        alone = session_dir.Boards([rec], focus)
        for h in hands():
            if h["table"] == t:
                alone.add(h)
        want = alone.done(120)
        assert st["by_table"][str(t)] == {k: want[k] for k in BOARDS} and want["by_table"] == {str(t): st["by_table"][str(t)]}
        assert st["by_table"][str(t)]["hands"] == 40
    one, two = st["by_table"]["0"], st["by_table"]["1"]
    assert one["hands"] + two["hands"] == st["hands"] and one["you"]["vpip"] + two["you"]["vpip"] == st["you"]["vpip"]
    for k, key in (("positions", "position"), ("endings", "ending"), ("made", "made")):
        for a, b, whole in zip(one[k], two[k], st[k]):
            assert a[key] == b[key] == whole[key] and a["hands"] + b["hands"] == whole["hands"]
            assert a["net_bb"] + b["net_bb"] == pytest.approx(whole["net_bb"])
    by = lambda board: {o["name"]: o for o in board["opponents"]}  # noqa: E731
    for name, o in by(st).items():
        parts = [by(b)[name] for b in (one, two) if name in by(b)]
        assert sum(p["seat_hands"] for p in parts) == o["seat_hands"] and sum(p["hands"] for p in parts) == o["hands"]
        assert sum(p["challenger_net"] for p in parts) == pytest.approx(o["challenger_net"])
        assert max(p["copies"] for p in parts) == o["copies"]


def test_the_boards_of_many_tables_stay_small():
    """A done session's boards are filed in its index, one Firestore
    document of at most 1 MiB, by_table with them: those of 64 tables
    (twice the most a session runs at once) take a small part of it."""
    recs = [json.loads((FIXTURE / "fixture-1" / "tables" / f"{t}.json").read_text()) for t in (0, 1)]
    b = session_dir.Boards([{**recs[t % 2], "table": t} for t in range(64)])
    for t in range(64):
        for h in hands():
            if h["table"] == t % 2:
                b.add({**h, "table": t})
    st = b.done(120)
    assert len(st["by_table"]) == 64
    size = len(json.dumps(st, separators=(",", ":")))
    assert size < 256 << 10, size


def test_positions_agree_with_the_blinds():
    chal = {}
    for t in (0, 1):
        rec = json.loads((FIXTURE / "fixture-1" / "tables" / f"{t}.json").read_text())
        chal[t] = {i for i, e in enumerate(rec["entries"]) if e.get("challenger")}
    for h in hands():
        sb, bb = (b["seat"] for b in h["blinds"])
        assert session_dir.POSITIONS[(sb - h["button"]) % 6] == "SB"
        assert session_dir.POSITIONS[(bb - h["button"]) % 6] == "BB"


def test_vpip_and_pfr_by_hand():
    st = SessionDir(FIXTURE).stats("fixture-1")
    for o in st["opponents"]:
        assert 0 <= o["pfr"] <= o["vpip"] <= o["seat_hands"] and o["together"] <= o["hands"]


def _challengers():
    chal = {}
    for t in (0, 1):
        rec = json.loads((FIXTURE / "fixture-1" / "tables" / f"{t}.json").read_text())
        chal[t] = {i for i, e in enumerate(rec["entries"]) if e.get("challenger")}
    return chal


def test_your_vpip_and_pfr_and_where_your_hands_ended_from_the_hand_lines():
    """The challenger's own VPIP and PFR, and its hands by where each ended
    for it, counted from the fixture's hand lines one by one; the endings
    add up to its hands and its net."""
    st, chal = SessionDir(FIXTURE).stats("fixture-1"), _challengers()
    vpip = pfr = 0
    ends = dict.fromkeys(session_dir.ENDINGS, 0)
    nets = dict.fromkeys(session_dir.ENDINGS, 0)
    for h in hands():
        me = next(s for s in h["seats"] if s["entry"] in chal[h["table"]])
        pre = [e for e in h["events"] if e["seat"] == me["chair"] and e["round"] == 0]
        vpip += any(e["kind"] in ("call", "raise", "bet") for e in pre)
        pfr += any(e["kind"] in ("raise", "bet") for e in pre)
        fold = [e["round"] for e in h["events"] if e["seat"] == me["chair"] and e["kind"] == "fold"]
        end = (("fold_preflop", "fold_flop", "fold_turn", "fold_river")[fold[0]] if fold
               else "showdown" if h["showdown"] else "uncontested")
        ends[end] += 1
        nets[end] += me["won"] - me["put"]
    assert {k: st["you"][k] for k in ("hands", "vpip", "pfr")} == {"hands": 80, "vpip": vpip, "pfr": pfr} and 0 < pfr <= vpip < 80
    got = {e["ending"]: e for e in st["endings"]}
    assert list(got) == list(session_dir.ENDINGS)
    assert {k: e["hands"] for k, e in got.items()} == ends and sum(ends.values()) == 80
    assert {k: e["net_bb"] for k, e in got.items()} == {k: round(v / 100, 2) for k, v in nets.items()}
    assert sum(e["net_bb"] for e in st["endings"]) == pytest.approx(sum(p["net_bb"] for p in st["positions"]), abs=0.05)
    assert ends["showdown"] and ends["fold_preflop"]  # the fixture has both


def test_your_net_in_the_pots_you_played_together_is_part_of_your_net_against_it():
    st = SessionDir(FIXTURE).stats("fixture-1")
    for o in st["opponents"]:
        assert (o["together_net"] != 0) <= (o["together"] > 0), o
    # Where nothing was played together the whole of the net against it is blinds and folds.
    assert any(o["together"] for o in st["opponents"]) and any(o["together_net"] != o["challenger_net"] for o in st["opponents"])


def test_a_rows_place_is_by_net_a_hand_in_a_seat_among_the_bots_at_its_tables():
    """The challenger's place: 1 and one more for each bot whose net a
    hand in its seats beat the challenger's net a hand; a tie does not put
    it behind. A bot seated twice is one bot, its two seats' hands counted:
    two copies at +20 each over 100 hands apiece do not beat +30 in 100."""
    def bot(name, net, seat_hands):
        return {"name": name, "net": net, "seat_hands": seat_hands}

    opp = [bot("A", 30.0, 100), bot("B", -5.0, 100), bot("C", 12.5, 100)]
    assert [session_dir.place(x, 100, opp) for x in (40.0, 30.0, 12.0, -5.0, -9.0)] == [1, 1, 3, 3, 4]
    assert session_dir.place(30.0, 100, [bot("X", 40.0, 200), bot("Y", -70.0, 100)]) == 1  # X: two copies
    assert session_dir.place(30.0, 100, [bot("Z", 0.0, 0)]) == 1  # never seated: not ahead
    directory = SessionDir(FIXTURE)
    s, row = directory.read("fixture-1")
    st = directory.stats("fixture-1")
    assert row == directory.summary("fixture-1")
    assert row["place"] == session_dir.place(row["net_bb"], row["hands"], st["opponents"]) and row["players"] == 1 + len(st["opponents"])
    assert row["opponents"] == [o["name"] for o in st["opponents"]]  # those seen playing, not the plan's pool
    assert session_dir.summary_row({**s, "result": None}, st)["place"] is None  # still playing: no place yet
    assert session_dir.summary_row(s, {**st, "partial": True})["place"] is None  # boards of part of the hands
    assert session_dir.summary_row(s, {**st, "hands": st["hands"] - 1})["place"] is None
    none = session_dir.summary_row(s, None)
    assert none["place"] is None and none["chips"] == [] and none["opponents"] == []


def test_a_waves_summary_counts_only_tables_that_played():
    directory = SessionDir(FIXTURE)
    s = directory.session("fixture-1")
    s["plan"] = {**s["plan"], "tables": 0, "hand_cap": 0}
    s["tables"] = [*s["tables"], {"table": 2, "hands": 0, "state": "loading"}]
    row = session_dir.summary_row(s, None)
    assert (row["tables"], row["hands"]) == (2, 80)
    assert "tables started in waves" in run_log(s)[0]["text"]


def test_a_session_still_playing(tmp_path):
    src = FIXTURE / "fixture-1"
    d = tmp_path / "live"
    shutil.copytree(src, d)
    (d / "result.json").unlink()
    rec = json.loads((d / "tables" / "1.json").read_text())
    rec.update(state="running", stop_reason="", hands=10)
    rec["wall"]["elapsed_ms"] = 30_000  # half its minute: further than 10 of 40 hands
    (d / "tables" / "1.json").write_text(json.dumps(rec))
    with open(d / "hands" / "1.jsonl", "ab") as f:
        f.write(b'{"v":1,"session":"fixture-1","tab')  # a line being written
    sd = SessionDir(tmp_path)
    s = sd.session("live")
    assert s["state"] == "running" and s["result"] is None
    row = sd.summary("live")
    assert row["bb_per_100"] is not None and row["hands"] == 50
    assert s["table_progress"] == [1.0, 0.5] and row["progress"] == 0.75
    assert sd.stats("live")["hands"] == 80  # the half line is left for the next read
    log = run_log(s)
    assert not any(x["field"] == "result" for x in log)
    assert sum(x["field"] == "stop_reason" for x in log) == 1


def test_a_session_whose_tables_stopped_is_ending_until_its_result_is_late(tmp_path):
    shutil.copytree(FIXTURE / "fixture-1", tmp_path / "f")
    (tmp_path / "f" / "result.json").unlink()
    last = max((tmp_path / "f" / "tables" / f"{t}.json").stat().st_mtime for t in (0, 1))
    assert SessionDir(tmp_path, clock=lambda: last + 1).session("f")["state"] == "ending"  # merging
    late = last + session_dir.ENDING_S + 1
    assert SessionDir(tmp_path, clock=lambda: late).session("f")["state"] == "unpublished"
    (tmp_path / "f" / "result.json").write_bytes((FIXTURE / "fixture-1" / "result.json").read_bytes())
    assert SessionDir(tmp_path, clock=lambda: late).session("f")["state"] == "done"


def test_the_log_comes_from_record_fields():
    d = SessionDir(FIXTURE)
    s = d.session("fixture-1")
    rec = s["tables"][0]
    rec = json.loads(json.dumps(rec))
    rec["entries"][1].update(fault="trap in hand 7", to=7)
    rec["entries"].append({**rec["entries"][1], "fault": "", "from": 8, "to": 40, "name": "Badger"})
    s = {**s, "tables": [rec, s["tables"][1]]}
    log = run_log(s)
    fields = {x["field"] for x in log}
    assert fields == {"plan", "wall.load_ms", "hands", "wall.clock0", "entries.fault", "entries.from",
                      "stop_reason", "result"}
    hands_in_order = [x["hand"] for x in log]
    assert hands_in_order == sorted(hands_in_order)
    stood = next(x for x in log if x["field"] == "entries.fault")
    sat = next(x for x in log if x["field"] == "entries.from")
    assert (stood["hand"], sat["hand"]) == (7, 8) and "trap in hand 7" in stood["text"]


@pytest.mark.parametrize("bad", ["..", "../x", ".hidden", "a/b", "", "x" * 101])
def test_ids_that_are_not_names(bad):
    d = SessionDir(FIXTURE)
    assert d.session(bad) is None and d.stats(bad) is None and d.summary(bad) is None


def test_stats_are_kept_until_the_files_change(tmp_path):
    shutil.copytree(FIXTURE / "fixture-1", tmp_path / "s")
    d = SessionDir(tmp_path)
    first = d.stats("s")
    assert d.stats("s") is first
    log = tmp_path / "s" / "hands" / "0.jsonl"
    lines = log.read_text().splitlines(keepends=True)
    log.write_text("".join(lines[:10]))
    assert d.stats("s")["hands"] == 50


def test_no_root_no_sessions(tmp_path):
    assert SessionDir(tmp_path / "none").ids() == []


def test_a_growing_log_is_read_on_from_where_it_was(tmp_path):
    shutil.copytree(FIXTURE / "fixture-1", tmp_path / "s")
    log = tmp_path / "s" / "hands" / "1.jsonl"
    whole = log.read_bytes()
    lines = whole.splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:10]) + lines[10][:7])
    d = SessionDir(tmp_path)
    assert d.stats("s")["hands"] == 50
    with open(log, "ab") as f:
        f.write(b"".join(lines[10:25])[7:])
    assert d.stats("s")["hands"] == 65
    with open(log, "ab") as f:
        f.write(b"".join(lines[25:]))
    assert d.stats("s") == SessionDir(FIXTURE).stats("fixture-1")


def test_a_log_taken_away_is_taken_out_of_the_boards(tmp_path):
    shutil.copytree(FIXTURE / "fixture-1", tmp_path / "s")
    d = SessionDir(tmp_path)
    assert d.stats("s")["hands"] == 80
    (tmp_path / "s" / "hands" / "1.jsonl").rename(tmp_path / "1.jsonl")
    assert d.stats("s") == SessionDir(tmp_path).stats("s") and d.stats("s")["hands"] == 40


def test_a_log_replaced_by_a_longer_one_is_read_again(tmp_path):
    shutil.copytree(FIXTURE / "fixture-1", tmp_path / "s")
    log = tmp_path / "s" / "hands" / "0.jsonl"
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:10]))
    d = SessionDir(tmp_path)
    assert d.stats("s")["hands"] == 50
    other = tmp_path / "new.jsonl"
    # Another log, longer, as a new file in its place: read on from byte 10 lines in, it would mix the two.
    other.write_bytes(b"".join(reversed(lines)) + b"".join(lines[:5]))
    other.replace(log)
    assert d.stats("s") == SessionDir(tmp_path).stats("s")


def test_a_line_that_is_not_json_is_passed_over(tmp_path):
    shutil.copytree(FIXTURE / "fixture-1", tmp_path / "s")
    with open(tmp_path / "s" / "hands" / "0.jsonl", "ab") as f:
        f.write(b"not a hand\n")
    assert SessionDir(tmp_path).stats("s")["hands"] == 80


def _hand(button, seats, events, showdown=False, board=(), cards=("2c", "7d")):
    """A hand line: seats (chair, name, put, won), the challenger at entry 0,
    every seat holding cards."""
    return {"v": 1, "table": 0, "hand": 1, "button": button, "events": events, "showdown": showdown, "board": list(board),
            "seats": [{"chair": c, "entry": c, "name": n, "put": p, "won": w, "cards": list(cards)} for c, n, p, w in seats]}


def _timed(table, hand, net, wall_ms):
    """A hand of table's where the challenger (chair 0) nets net, ending wall_ms after its table's hand 1."""
    h = _hand(0, [(0, "Me", max(-net, 0), max(net, 0)), (1, "A", max(net, 0), max(-net, 0))], [])
    return {**h, "table": table, "hand": hand, "wall_ms": wall_ms}


def _hand1(table, at):
    return {"table": table, "entries": [{"challenger": True}, {}], "wall": {"times": {"hand1": at}}}


def test_the_chips_lines_are_in_time():
    """A fast table and a slow one (dealt 2.5 s later): the total counts each
    hand when it ended, in seconds from the first hand dealt, and so does
    each table's line, from its own hand 1; a session that says
    no time is in hand order."""
    recs = [_hand1(0, "2026-12-15T08:00:00Z"), _hand1(1, "2026-12-15T08:00:02.5Z")]
    slow = [_timed(0, k, 100, 1000 * k) for k in (1, 2, 3)]                                  # 1, 2, 3 s
    fast = [_timed(1, k, -100 if k < 5 else 500, 100 * k) for k in (1, 2, 3, 4, 5)]        # 2.6 to 3.0 s
    b = session_dir.Boards(recs)
    for h in slow + fast:  # one table's whole log, then the other's, as the pages read them
        b.add(h)
    chips = b.done(100)["chips"]
    assert chips.pop("order") == "time"
    # In seconds from the first hand 1 dealt (table 0's): slow 1 (1 s), slow 2 (2 s), fast 1-4 (2.6-2.9 s),
    # slow 3 (3 s), fast 5 (3.0 s, after slow 3: same time, table 0 first). Each line starts at 0 bb where
    # it starts: the total at 0 s, table 1 at its hand 1, 2.5 s in.
    assert chips["total"] == [[0, 0.0], [1.0, 1.0], [2.0, 2.0], [2.6, 1.0], [2.7, 0.0], [2.8, -1.0], [2.9, -2.0],
                              [3.0, -1.0], [3.0, 4.0]]
    assert chips["tables"] == {"0": [[0.0, 0.0], [1.0, 1.0], [2.0, 2.0], [3.0, 3.0]],
                               "1": [[2.5, 0.0], [2.6, -1.0], [2.7, -2.0], [2.8, -3.0], [2.9, -4.0], [3.0, 1.0]]}
    # Thinned, each line keeps its start and its last hand.
    thin = b.done(2)["chips"]
    assert thin == {"order": "time", "tables": {"0": [[0.0, 0.0], [2.0, 2.0], [3.0, 3.0]], "1": [[2.5, 0.0], [2.8, -3.0], [3.0, 1.0]]},
                    "total": [[0, 0.0], [2.7, 0.0], [3.0, 4.0]]}, thin
    # A mix of lines with and without a time (one without is enough) is by hand number, as boards were
    # before they said an order: each table at its own hand k, the total at hand k of every table.
    untimed = session_dir.Boards(recs)
    for h in slow + [{k: v for k, v in h.items() if k != "wall_ms"} if h["hand"] == 5 else h for h in fast]:
        untimed.add(h)
    assert untimed.done(100)["chips"] == {"order": "hand", "tables": {"0": [[1, 1.0], [2, 2.0], [3, 3.0]],
                                                                      "1": [[1, -1.0], [2, -2.0], [3, -3.0], [4, -4.0], [5, 1.0]]},
                                          "total": [[1, 0.0], [2, 0.0], [3, 0.0], [4, -1.0], [5, 4.0]]}
    # So is a session where one table's record says no hand-1 time.
    norec = session_dir.Boards([recs[0], {**recs[1], "wall": {}}])
    for h in slow + fast:
        norec.add(h)
    assert norec.done(100)["chips"] == untimed.done(100)["chips"]


def test_the_boards_on_hands_made_by_hand():
    b = session_dir.Boards([{"table": 0, "entries": [{"challenger": True}] + [{}] * 5}])
    ev = lambda seat, kind, rnd=0: {"seat": seat, "round": rnd, "kind": kind}  # noqa: E731
    # Chair 0 (button) raises, Bot A (chair 1, small blind) calls, Bot B twice (chairs 2, 3) one only the big blind;
    # the pot is split between the challenger and A: the blinds' chips go to them in proportion.
    b.add(_hand(0, [(0, "Me", 300, 400), (1, "A", 300, 400), (2, "B", 100, 0), (3, "B", 100, 0),
                    (4, "C", 0, 0), (5, "C", 0, 0)],
                [ev(0, "raise"), ev(1, "call"), ev(2, "fold"), ev(3, "fold"), ev(4, "fold"), ev(5, "fold")], showdown=True))
    # The challenger in the big blind (chair 0, button 4) checks it down and loses its blind to C, who bet.
    b.add(_hand(4, [(0, "Me", 100, 0), (1, "A", 0, 0), (2, "B", 0, 0), (3, "B", 0, 0),
                    (4, "C", 50, 150), (5, "C", 0, 0)],
                [ev(4, "call"), ev(0, "check"), ev(4, "bet", 1), ev(0, "fold", 1)]))
    out = b.done(10)
    opp = {o["name"]: o for o in out["opponents"]}
    assert (opp["B"]["hands"], opp["B"]["copies"], opp["B"]["seat_hands"]) == (2, 2, 4)
    # Each seat-hand's net squared, summed, in chips (the boards' spread): A +100; B -100 twice; C +100.
    assert (opp["A"]["net_sq"], opp["B"]["net_sq"], opp["C"]["net_sq"]) == (10_000, 20_000, 10_000)
    assert (opp["A"]["vpip"], opp["A"]["pfr"], opp["B"]["vpip"], opp["C"]["vpip"]) == (1, 0, 0, 1)
    # Pots with you: both put chips in by choice. A blind alone is not (B), nor the challenger's checked blind (C).
    assert (opp["A"]["together"], opp["B"]["together"], opp["C"]["together"]) == (1, 0, 0)
    assert (opp["A"]["challenger_net"], opp["B"]["challenger_net"], opp["C"]["challenger_net"]) == (0.0, 1.0, -1.0)
    assert sum(o["challenger_net"] for o in opp.values()) == out["chips"]["total"][-1][1] == 0.0
    assert {p["position"]: p["hands"] for p in out["positions"]}["BTN"] == 1
    assert {p["position"]: p["hands"] for p in out["positions"]}["BB"] == 1
    # What moved in the pot played together (A, split: nothing) and what came from blinds and folds (B's, C's).
    assert (opp["A"]["together_net"], opp["B"]["together_net"], opp["C"]["together_net"]) == (0.0, 0.0, 0.0)
    assert {k: out["you"][k] for k in ("hands", "vpip", "pfr")} == {"hands": 2, "vpip": 1, "pfr": 1}
    ends = {e["ending"]: (e["hands"], e["net_bb"]) for e in out["endings"]}
    assert ends["showdown"] == (1, 1.0) and ends["fold_flop"] == (1, -1.0) and ends["uncontested"] == (0, 0.0)


@pytest.mark.parametrize("cards, want", [
    ("Ah Kd", "high_card"),
    ("Ah Ad", "pair"),
    ("Ah Kd 2c 2d 9s", "pair"),  # a pair on the board is every seat's pair
    ("2h 3d 4s 5c 7d", "high_card"),  # four to a straight
    ("2h 9h Jh 4h Kd Kc", "pair"),  # four to a flush
    ("Qh Kd As 2c 3d", "high_card"),  # a straight does not turn the corner
    ("Ah Kd Ac Kc 9s", "two_pair_plus"),
    ("Ah Kd 2c 2d 9s 9h", "two_pair_plus"),  # both pairs on the board
    ("7c 7d 7h 2s 9d", "two_pair_plus"),
    ("7c 7d 7h 7s 9d", "two_pair_plus"),
    ("7c 7d 7h 9s 9d", "two_pair_plus"),
    ("Ah 2d 3s 4c 5d", "two_pair_plus"),  # the ace low
    ("Th Jd Qs Kc Ad", "two_pair_plus"),  # the ace high
    ("2h 3d 4s 5c 9d 7h 6c", "two_pair_plus"),  # five in a row among seven
    ("2h 9h Jh 4h Kh", "two_pair_plus"),
    ("2h 9h Jh 4h Kd 5h", "two_pair_plus"),
])
def test_the_best_made_hand(cards, want):
    assert session_dir._made(cards.split()) == want


@pytest.mark.parametrize("bad", ["??", "1h", "Ax", "A", "Ahh", ""])
def test_a_name_that_is_not_a_card_is_refused(bad):
    with pytest.raises(ValueError):
        session_dir._made(["Ah", bad])


def test_your_results_by_hand_on_hands_made_by_hand():
    """Each hand by the best hand the challenger's cards made with the board
    as dealt when it ended; a hand it folded before the flop is left out."""
    b = session_dir.Boards([{"table": 0, "entries": [{"challenger": True}] + [{}] * 5}])
    ev = lambda seat, kind, rnd=0: {"seat": seat, "round": rnd, "kind": kind}  # noqa: E731
    seats = lambda me, a: [(0, "Me", *me), (1, "A", *a)] + [(c, "B", 0, 0) for c in range(2, 6)]  # noqa: E731
    folds = [ev(c, "fold") for c in range(2, 6)]
    # Folded before the flop, holding aces: not counted.
    b.add(_hand(0, seats((0, 0), (100, 100)), folds + [ev(0, "fold")], cards=("Ah", "Ad")))
    # Raised and everyone folded before the flop: no board, a pocket pair.
    b.add(_hand(0, seats((300, 400), (100, 0)), folds + [ev(0, "raise"), ev(1, "fold")], cards=("9h", "9d")))
    # Folded on the flop with nothing: high card.
    b.add(_hand(0, seats((300, 0), (300, 600)), folds + [ev(0, "raise"), ev(1, "call"), ev(1, "bet", 1), ev(0, "fold", 1)],
                board=("2s", "5d", "Jc"), cards=("Ah", "Kd")))
    # Folded on the flop with nothing; the turn and river dealt after it pair the king and the ace: still high card.
    b.add(_hand(0, seats((300, 0), (300, 600)), folds + [ev(0, "raise"), ev(1, "call"), ev(1, "bet", 1), ev(0, "fold", 1)],
                board=("2s", "5d", "Jc", "Kh", "Ac"), cards=("Ah", "Kd")))
    # Folded on the turn after it paired the king; the river's ace came after: a pair.
    b.add(_hand(0, seats((500, 0), (500, 1000)), folds + [ev(0, "raise"), ev(1, "call"), ev(1, "check", 1), ev(0, "bet", 1),
                ev(1, "call", 1), ev(1, "bet", 2), ev(0, "fold", 2)], board=("2s", "5d", "Jc", "Kh", "Ac"), cards=("Ah", "Kd")))
    # Lost at a showdown with a flush, to a better one: two pair or better.
    b.add(_hand(0, seats((1000, 0), (1000, 2000)), folds + [ev(0, "raise"), ev(1, "call")], showdown=True,
                board=("2h", "5h", "Jh", "3c", "Qh"), cards=("Ah", "4d")))
    out = b.done(10)
    made = {m["made"]: (m["hands"], m["net_bb"]) for m in out["made"]}
    assert list(made) == list(session_dir.MADE)
    assert made == {"high_card": (2, -6.0), "pair": (2, -4.0), "two_pair_plus": (1, -10.0)}
    ends = {e["ending"]: (e["hands"], e["net_bb"]) for e in out["endings"]}
    assert ends["fold_preflop"] == (1, 0.0) and out["hands"] == 6


def test_your_results_by_hand_add_up_to_the_records():
    """The rows count every hand the challenger did not fold before the
    flop, and with those hands' net they make the tables' recorded net."""
    d, chal = SessionDir(FIXTURE), _challengers()
    s, st = d.session("fixture-1"), d.stats("fixture-1")
    want = dict.fromkeys(session_dir.MADE, 0)
    for h in hands():
        me = next(x for x in h["seats"] if x["entry"] in chal[h["table"]])
        if not any(e["seat"] == me["chair"] and e["kind"] == "fold" and e["round"] == 0 for e in h["events"]):
            fold = [e["round"] for e in h["events"] if e["seat"] == me["chair"] and e["kind"] == "fold"]
            want[session_dir._made(me["cards"] + h["board"][:(0, 3, 4, 5)[fold[0]] if fold else 5])] += 1
    made = {m["made"]: m for m in st["made"]}
    assert {k: m["hands"] for k, m in made.items()} == want and all(want.values())  # the fixture has each
    preflop = next(e for e in st["endings"] if e["ending"] == "fold_preflop")
    assert sum(want.values()) == st["hands"] - preflop["hands"]
    recorded = sum(r["chal"]["net"] for r in s["tables"]) / 100
    assert sum(m["net_bb"] for m in st["made"]) + preflop["net_bb"] == pytest.approx(recorded, abs=0.05)


def test_a_pot_played_together_and_lost_counts_against_you_in_those_pots():
    b = session_dir.Boards([{"table": 0, "entries": [{"challenger": True}] + [{}] * 5}])
    ev = lambda seat, kind, rnd=0: {"seat": seat, "round": rnd, "kind": kind}  # noqa: E731
    # The challenger (chair 0, button 3) calls A's raise and folds the flop to A's bet; B (big blind) folds its blind.
    b.add(_hand(3, [(0, "Me", 300, 0), (1, "C", 0, 0), (2, "C", 0, 0), (3, "A", 600, 950), (4, "C", 50, 0), (5, "B", 100, 0)],
                [ev(0, "call"), ev(1, "fold"), ev(2, "fold"), ev(3, "raise"), ev(4, "fold"), ev(5, "fold"), ev(0, "call"),
                 ev(3, "bet", 1), ev(0, "fold", 1)]))
    out = b.done(10)
    opp = {o["name"]: o for o in out["opponents"]}
    assert opp["A"]["together"] == 1 and opp["A"]["together_net"] == opp["A"]["challenger_net"] == -3.0
    assert (opp["B"]["together_net"], opp["C"]["together_net"]) == (0.0, 0.0)
    assert {e["ending"]: e["hands"] for e in out["endings"]}["fold_flop"] == 1


def _cbets_by_rule(events):
    """The continuation-bet counts of a hand by their definitions, chair by
    chair (the board's own code walks the flop once instead)."""
    out = {k: set() for k in session_dir.CBETS}
    raises = [e["seat"] for e in events if e["round"] == 0 and e["kind"] in ("raise", "bet")]
    flop = [e for e in events if e["round"] == 1]
    if not raises:
        return out
    agg = raises[-1]
    first = next((i for i, e in enumerate(flop) if e["seat"] == agg), None)
    if first is None or any(e["kind"] in ("bet", "raise") for e in flop[:first]):
        return out
    out["cbet_chances"].add(agg)
    if flop[first]["kind"] == "bet":
        out["cbet"].add(agg)
        for chair in {e["seat"] for e in flop} - {agg}:
            j = next(j for j, e in enumerate(flop) if e["seat"] == chair and j > first) if any(
                e["seat"] == chair for e in flop[first + 1:]) else None
            if j is not None and not any(e["kind"] == "raise" for e in flop[first + 1:j]):
                out["fcb_chances"].add(chair)
                if flop[j]["kind"] == "fold":
                    out["fcb"].add(chair)
    return out


def test_continuation_bets_counted_from_the_hand_lines():
    """Each opponent's and your continuation bets on the fixture, recounted
    hand by hand from their definitions."""
    st, chal = SessionDir(FIXTURE).stats("fixture-1"), _challengers()
    want = {}
    you = dict.fromkeys(session_dir.CBETS, 0)
    for h in hands():
        got = _cbets_by_rule(h["events"])
        me = next(s for s in h["seats"] if s["entry"] in chal[h["table"]])
        for s in h["seats"]:
            row = you if s is me else want.setdefault(s["name"], dict.fromkeys(session_dir.CBETS, 0))
            for k in session_dir.CBETS:
                row[k] += s["chair"] in got[k]
    assert {k: st["you"][k] for k in session_dir.CBETS} == you
    assert {o["name"]: {k: o[k] for k in session_dir.CBETS} for o in st["opponents"]} == want
    total = {k: sum(r[k] for r in [you, *want.values()]) for k in session_dir.CBETS}
    assert 0 < total["cbet"] < total["cbet_chances"] and 0 < total["fcb"] < total["fcb_chances"], total
    for o in st["opponents"]:
        assert o["cbet"] <= o["cbet_chances"] <= o["pfr"] and o["fcb"] <= o["fcb_chances"]


@pytest.mark.parametrize("events,want", [
    # A (chair 1) raises, B (2) calls; A bets the flop, B folds: a continuation bet folded to.
    ([(1, "raise", 0), (2, "call", 0), (1, "bet", 1), (2, "fold", 1)],
     {"cbet_chances": {1}, "cbet": {1}, "fcb_chances": {2}, "fcb": {2}}),
    # A checks the flop: a chance not taken; nobody faced a continuation bet.
    ([(1, "raise", 0), (2, "call", 0), (2, "check", 1), (1, "check", 1)],
     {"cbet_chances": {1}, "cbet": set(), "fcb_chances": set(), "fcb": set()}),
    # B bets into A first: A had no chance.
    ([(1, "raise", 0), (2, "call", 0), (2, "bet", 1), (1, "call", 1)],
     {"cbet_chances": set(), "cbet": set(), "fcb_chances": set(), "fcb": set()}),
    # A bets, B raises, C folds to the raise: B faced the bet, C faced the raise.
    ([(1, "raise", 0), (2, "call", 0), (3, "call", 0), (1, "bet", 1), (2, "raise", 1), (3, "fold", 1), (1, "fold", 1)],
     {"cbet_chances": {1}, "cbet": {1}, "fcb_chances": {2}, "fcb": set()}),
    # The last raiser counts: A raises, B re-raises, A calls; B bets the flop, A calls.
    ([(1, "raise", 0), (2, "raise", 0), (1, "call", 0), (1, "check", 1), (2, "bet", 1), (1, "call", 1)],
     {"cbet_chances": {2}, "cbet": {2}, "fcb_chances": {1}, "fcb": set()}),
    # No raise before the flop (a limped pot): no continuation bet.
    ([(1, "call", 0), (2, "check", 0), (1, "bet", 1), (2, "fold", 1)],
     {"cbet_chances": set(), "cbet": set(), "fcb_chances": set(), "fcb": set()}),
    # A is all in before the flop and never acts on it: no chance.
    ([(1, "raise", 0), (2, "call", 0)],
     {"cbet_chances": set(), "cbet": set(), "fcb_chances": set(), "fcb": set()}),
])
def test_continuation_bets_by_hand(events, want):
    ev = [{"seat": s, "kind": k, "round": r} for s, k, r in events]
    assert session_dir._cbets(ev) == want == _cbets_by_rule(ev)


def test_every_stop_a_table_record_can_give_reads_as_words():
    """STOPS has words for exactly the runner's StopReasons (read from
    record.go) and "" (no last record), and the runner sets or returns no
    reason as a bare string (a lint over the package's Go source: it sees
    assignments to a stop field and string returns, not every path)."""
    import re

    src = Path(__file__).resolve().parent.parent / "poker" / "arena" / "session"
    block = re.search(r"const \(\n((?:\s*Stop\w+\s*= \"\w+\".*\n)+)\)", (src / "record.go").read_text())
    reasons = set(re.findall(r'= "(\w+)"', block.group(1)))
    assert reasons and set(session_dir.STOPS) == reasons | {""}, set(session_dir.STOPS) ^ (reasons | {""})
    for go in src.glob("*.go"):  # a reason set as a bare string would miss the block, and its words
        if not go.name.endswith("_test.go"):
            for line in go.read_text().splitlines():
                code = line.split("//")[0]
                if re.search(r"(r\.stop|\.Stop|\.Stopped)\b.*=", code):
                    # a state, or "stop" (a table told to stop, which the runner turns into its reason)
                    bare = set(re.findall(r'"(\w+)"', code)) - {"done", "failed", "stop"}
                    assert not bare, (go.name, line)
                # A function giving a reason back (runner.told) returns a constant; only "" (none) as a literal.
                assert not re.search(r'\breturn "\w+"\s*$', code), (go.name, line)


def test_every_stop_a_session_can_give_reads_as_words():
    """SESSION_STOPS has words for each reason the scheduler stops a
    session (session_scheduler.Stop) and for outgrown (session_run)."""
    import typing

    import session_scheduler

    assert set(session_dir.SESSION_STOPS) == set(typing.get_args(session_scheduler.Stop)) | {"outgrown"}
    assert '"outgrown"' in (Path(session_dir.__file__).parent / "session_run.py").read_text()
