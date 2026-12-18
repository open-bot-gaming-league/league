"""hands_db: the session database from hand lines."""

import gzip
import json
import sqlite3
from pathlib import Path

import pytest

import hands_db
from session_dir import SessionDir

FIXTURE = Path(__file__).parent / "testdata" / "sessions"


def _chunks():
    """The fixture's download: a gzip stream a table, back to back."""
    return list(SessionDir(FIXTURE).download("fixture-1"))


def test_lines_reads_gzip_streams_back_to_back_split_anywhere():
    want = [json.loads(l) for t in range(2) for l in (FIXTURE / "fixture-1" / "hands" / f"{t}.jsonl").read_text().splitlines()]
    whole = b"".join(_chunks())
    assert len(_chunks()) == 2 and list(hands_db.lines(_chunks())) == want
    for size in (1, 7, 4096):  # every split, even one inside a stream's header or across two streams
        assert list(hands_db.lines(whole[i:i + size] for i in range(0, len(whole), size))) == want, size
    # Cut short anywhere, it is Broken, never fewer lines that look whole: a line, the last stream's
    # trailer (its data all there), its data, a line that is not JSON, bytes that are not gzip.
    with pytest.raises(hands_db.Broken, match="middle of a line"):
        list(hands_db.lines([gzip.compress(b'{"v": 1}\n{"v"')]))
    for cut in (whole[:-8], whole[:-1], whole[:len(_chunks()[0]) + 30]):
        with pytest.raises(hands_db.Broken, match="middle of a gzip stream"):
            list(hands_db.lines([cut]))
    with pytest.raises(hands_db.Broken, match="not JSON"):
        list(hands_db.lines([gzip.compress(b'{"v": 1}\nnot json\n')]))
    with pytest.raises(hands_db.Broken, match="not gzip"):
        list(hands_db.lines([b"plain text\n"]))


def _line(**over):
    h = {"v": 1, "table": 0, "hand": 1, "button": 0, "blinds": [{"seat": 1, "amount": 50}, {"seat": 2, "amount": 100}],
         "board": [], "showdown": False, "wall_ms": 12,
         "seats": [{"chair": c, "entry": c, "name": "Me" if c == 1 else f"B{c}", "start": 20000, "stack": 20000, "put": 0,
                    "won": 0, "folded": c != 2, "allIn": False, "cards": ["Ah", f"{c + 2}c"]} for c in range(6)],
         "events": [{"seat": c, "round": 0, "kind": "fold", "to": 0, "cost": 0, "allIn": False} for c in (3, 4, 5, 0, 1)],
         "pots": [{"amount": 150, "eligible": [2]}], "returned": {"seat": 2, "amount": 50}}
    h["seats"][1].update(stack=19950, put=50)
    h["seats"][2].update(stack=20050, put=100, won=150)
    return {**h, **over}


def test_a_hand_in_rows(tmp_path):
    """Every field of a line lands in its row; an unknown line version is
    left out and counted; entries say who the challenger is."""
    session = {"id": "s-1", "plan": {"challenger": {"name": "Me"}},
               "tables": [{"table": 0, "entries": [{"name": "Me" if i == 1 else f"B{i}", "chair": i, "from": 1, "to": 1,
                                                    **({"challenger": True} if i == 1 else {})} for i in range(6)]}]}
    flop = {"seat": 2, "round": 1, "kind": "check", "to": 0, "cost": 0, "allIn": False}
    assert hands_db.build(tmp_path / "h.sqlite", session, [_line(), _line(hand=2, v=2), _line(hand=3, board=["Ah", "Kd", "7c"],
                          events=[flop], returned=None, wall_ms=None)]) == 2
    db = sqlite3.connect(tmp_path / "h.sqlite")
    assert dict(db.execute("SELECT key, value FROM info")) == {"schema": "1", "session": "s-1", "challenger": "Me", "big_blind": "100",
                                                                 "hands": "2", "skipped": "1"}
    assert db.execute("SELECT * FROM hands").fetchall() == [(0, 1, 0, "", 0, 12, 2, 50), (0, 3, 0, "Ah Kd 7c", 0, None, None, None)]
    assert db.execute("SELECT * FROM seats WHERE hand = 1 AND chair IN (1, 2)").fetchall() == [
        (0, 1, 1, 1, "Me", "Ah 3c", 20000, 19950, 0, 50, 0, -50, 1, 0), (0, 1, 2, 2, "B2", "Ah 4c", 20000, 20050, 0, 100, 150, 50, 0, 0)]
    assert db.execute("SELECT n, street, chair, kind FROM actions WHERE hand = 1").fetchall() == [
        (0, "preflop", 3, "fold"), (1, "preflop", 4, "fold"), (2, "preflop", 5, "fold"), (3, "preflop", 0, "fold"), (4, "preflop", 1, "fold")]
    assert db.execute("SELECT street FROM actions WHERE hand = 3").fetchall() == [("flop",)]
    assert db.execute("SELECT * FROM blinds WHERE hand = 1").fetchall() == [(0, 1, 1, 50), (0, 1, 2, 100)]
    assert db.execute("SELECT * FROM pots").fetchall() == [(0, 1, 0, 150, "2"), (0, 3, 0, 150, "2")]
    assert db.execute("SELECT name FROM entries WHERE challenger = 1").fetchall() == [("Me",)]
    # Every seat's net, summed, is zero: what one put another won (or was given back).
    assert db.execute("SELECT sum(net) FROM seats WHERE hand = 1").fetchone()[0] == 0


def test_a_table_short_of_its_records_hands_is_broken(tmp_path):
    """A record counts hands already in the log: fewer lines (a chunk that
    came back empty) is no database; more (lines still to be counted) is."""
    session = {"plan": {}, "tables": [{"table": 0, "hands": 2, "entries": []}]}
    with pytest.raises(hands_db.Broken, match="table 0's hand log has 1 hands; its record says 2"):
        hands_db.build(tmp_path / "a.sqlite", session, [_line()])
    assert hands_db.build(tmp_path / "b.sqlite", session, [_line(hand=k) for k in (1, 2, 3)]) == 3
