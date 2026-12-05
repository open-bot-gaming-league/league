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


def _hand(button, seats, events):
    """A hand line: seats (chair, name, put, won), the challenger at entry 0."""
    return {"v": 1, "table": 0, "hand": 1, "button": button, "events": events,
            "seats": [{"chair": c, "entry": c, "name": n, "put": p, "won": w} for c, n, p, w in seats]}


def test_the_boards_on_hands_made_by_hand():
    b = session_dir.Boards([{"table": 0, "entries": [{"challenger": True}] + [{}] * 5}])
    ev = lambda seat, kind, rnd=0: {"seat": seat, "round": rnd, "kind": kind}  # noqa: E731
    # Chair 0 (button) raises, Bot A (chair 1, small blind) calls, Bot B twice (chairs 2, 3) one only the big blind;
    # the pot is split between the challenger and A: the blinds' chips go to them in proportion.
    b.add(_hand(0, [(0, "Me", 300, 400), (1, "A", 300, 400), (2, "B", 100, 0), (3, "B", 100, 0),
                    (4, "C", 0, 0), (5, "C", 0, 0)],
                [ev(0, "raise"), ev(1, "call"), ev(2, "fold"), ev(3, "fold"), ev(4, "fold"), ev(5, "fold")]))
    # The challenger in the big blind (chair 0, button 4) checks it down and loses its blind to C, who bet.
    b.add(_hand(4, [(0, "Me", 100, 0), (1, "A", 0, 0), (2, "B", 0, 0), (3, "B", 0, 0),
                    (4, "C", 50, 150), (5, "C", 0, 0)],
                [ev(4, "call"), ev(0, "check"), ev(4, "bet", 1), ev(0, "fold", 1)]))
    out = b.done(10)
    opp = {o["name"]: o for o in out["opponents"]}
    assert (opp["B"]["hands"], opp["B"]["copies"], opp["B"]["seat_hands"]) == (2, 2, 4)
    assert (opp["A"]["vpip"], opp["A"]["pfr"], opp["B"]["vpip"], opp["C"]["vpip"]) == (1, 0, 0, 1)
    # Pots with you: both put chips in by choice. A blind alone is not (B), nor the challenger's checked blind (C).
    assert (opp["A"]["together"], opp["B"]["together"], opp["C"]["together"]) == (1, 0, 0)
    assert (opp["A"]["challenger_net"], opp["B"]["challenger_net"], opp["C"]["challenger_net"]) == (0.0, 1.0, -1.0)
    assert sum(o["challenger_net"] for o in opp.values()) == out["chips"]["total"][-1][1] == 0.0
    assert {p["position"]: p["hands"] for p in out["positions"]}["BTN"] == 1
    assert {p["position"]: p["hands"] for p in out["positions"]}["BB"] == 1
