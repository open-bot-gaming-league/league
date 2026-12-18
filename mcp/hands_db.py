"""A session's hands as one SQLite database: what a coach downloads to
analyze with their own agent (the session page's database link,
GET /table/sessions/api/s/<id>/hands.sqlite). It holds what the hand log
holds (session_dir's lines, every seat's cards), as tables an agent can
query without parsing JSON:

    info     key, value: schema (SCHEMA_VERSION), session, challenger (its
             bot's name), big_blind (chips), hands, skipped (lines of a
             hand-log version this file does not know, left out)
    entries  table_no, entry, name, chair, first_hand, last_hand,
             challenger (1 for the session's challenger, else 0): who sat
             at each table, an entry a stint in a chair
    hands    table_no, hand, button, board ("Ah Kd 7c ..." or ""),
             showdown, wall_ms (when it ended, ms after its table's hand 1
             was dealt), returned_chair, returned_amount (an uncalled bet
             given back, else null)
    seats    table_no, hand, chair, entry, name, cards ("Ah Kd"), start,
             stack (after the hand), off, put, won, net (won - put),
             folded, all_in
    actions  table_no, hand, n (its order in the hand, from 0), street
             (preflop, flop, turn, river), chair, kind (fold, check,
             call, bet, raise), to (the chair's chips in the street after
             it), cost (chips it added), all_in
    blinds   table_no, hand, chair, amount
    pots     table_no, hand, n, amount, eligible (chairs, "0 3 4")

Chips are chips: a big blind is info's big_blind. A hand is
(table_no, hand); a seat in it is (table_no, hand, chair).
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Iterable, Iterator
from pathlib import Path

from session_dir import BIG_BLIND, VERSION

SCHEMA_VERSION = 1
STREETS = ("preflop", "flop", "turn", "river")

SCHEMA = """
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE entries (table_no INTEGER NOT NULL, entry INTEGER NOT NULL, name TEXT NOT NULL, chair INTEGER,
    first_hand INTEGER, last_hand INTEGER, challenger INTEGER NOT NULL, PRIMARY KEY (table_no, entry)) WITHOUT ROWID;
CREATE TABLE hands (table_no INTEGER NOT NULL, hand INTEGER NOT NULL, button INTEGER NOT NULL, board TEXT NOT NULL,
    showdown INTEGER NOT NULL, wall_ms INTEGER, returned_chair INTEGER, returned_amount INTEGER,
    PRIMARY KEY (table_no, hand)) WITHOUT ROWID;
CREATE TABLE seats (table_no INTEGER NOT NULL, hand INTEGER NOT NULL, chair INTEGER NOT NULL, entry INTEGER NOT NULL,
    name TEXT NOT NULL, cards TEXT NOT NULL, start INTEGER NOT NULL, stack INTEGER NOT NULL, off INTEGER NOT NULL,
    put INTEGER NOT NULL, won INTEGER NOT NULL, net INTEGER NOT NULL, folded INTEGER NOT NULL, all_in INTEGER NOT NULL,
    PRIMARY KEY (table_no, hand, chair)) WITHOUT ROWID;
CREATE TABLE actions (table_no INTEGER NOT NULL, hand INTEGER NOT NULL, n INTEGER NOT NULL, street TEXT NOT NULL,
    chair INTEGER NOT NULL, kind TEXT NOT NULL, "to" INTEGER NOT NULL, cost INTEGER NOT NULL, all_in INTEGER NOT NULL,
    PRIMARY KEY (table_no, hand, n)) WITHOUT ROWID;
CREATE TABLE blinds (table_no INTEGER NOT NULL, hand INTEGER NOT NULL, chair INTEGER NOT NULL, amount INTEGER NOT NULL,
    PRIMARY KEY (table_no, hand, chair)) WITHOUT ROWID;
CREATE TABLE pots (table_no INTEGER NOT NULL, hand INTEGER NOT NULL, n INTEGER NOT NULL, amount INTEGER NOT NULL,
    eligible TEXT NOT NULL, PRIMARY KEY (table_no, hand, n)) WITHOUT ROWID;
"""


class Broken(ValueError):
    """The hand log doesn't read whole: a gzip stream or a line cut short."""


def lines(chunks: Iterable[bytes]) -> Iterator[dict]:
    """The hand lines in a download's .jsonl.gz chunks (gzip streams, any
    number of them back to back, split anywhere), one dict a line; raises
    Broken if the last stream or line is cut short."""
    z, rest, open_ = zlib.decompressobj(31), b"", False  # open_: a stream begun and not yet ended
    for chunk in chunks:
        while chunk:
            open_ = True
            try:
                data = z.decompress(chunk)
            except zlib.error as e:
                raise Broken(f"the hand log is not gzip: {e}") from None
            rest += data
            *whole, rest = rest.split(b"\n")
            for raw in whole:
                if raw.strip():
                    try:
                        line = json.loads(raw)
                    except ValueError:
                        raise Broken("the hand log has a line that is not JSON") from None
                    yield line
            if z.eof:  # a stream ended: what follows starts the next
                chunk, z, open_ = z.unused_data, zlib.decompressobj(31), False
            else:
                chunk = b""
    if open_:
        raise Broken("the hand log ends in the middle of a gzip stream")
    if rest.strip():
        raise Broken("the hand log ends in the middle of a line")


def build(path: Path, session: dict, hand_lines: Iterable[dict]) -> int:
    """Write the database to path (which must not exist) from the session
    (session_dir's: its plan and its tables' records) and its hand lines;
    the number of hands written. Raises Broken if a table's lines are
    fewer than its record's hands (a record counts hands already in the
    log: more lines, of hands still to be counted, are fine)."""
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA)
        plan = session.get("plan", {})
        for rec in session.get("tables", []):
            db.executemany("INSERT INTO entries VALUES (?, ?, ?, ?, ?, ?, ?)", [
                (rec["table"], i, e.get("name", ""), e.get("chair"), e.get("from"), e.get("to"), int(bool(e.get("challenger"))))
                for i, e in enumerate(rec.get("entries", []))])
        hands = skipped = 0
        seen: dict[int, int] = {}  # lines read, a table
        for h in hand_lines:
            seen[h.get("table")] = seen.get(h.get("table"), 0) + 1
            if h.get("v") != VERSION:
                skipped += 1
                continue
            t, k, ret = h["table"], h["hand"], h.get("returned")
            db.execute("INSERT INTO hands VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (t, k, h["button"], " ".join(h["board"]), int(h["showdown"]), h.get("wall_ms"),
                        ret["seat"] if ret else None, ret["amount"] if ret else None))
            db.executemany("INSERT INTO seats VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (t, k, s["chair"], s["entry"], s["name"], " ".join(s["cards"]), s["start"], s["stack"], s.get("off", 0),
                 s["put"], s["won"], s["won"] - s["put"], int(s["folded"]), int(s["allIn"])) for s in h["seats"]])
            db.executemany("INSERT INTO actions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (t, k, n, STREETS[e["round"]], e["seat"], e["kind"], e["to"], e["cost"], int(e["allIn"]))
                for n, e in enumerate(h["events"])])
            db.executemany("INSERT INTO blinds VALUES (?, ?, ?, ?)", [(t, k, b["seat"], b["amount"]) for b in h["blinds"]])
            db.executemany("INSERT INTO pots VALUES (?, ?, ?, ?, ?)", [
                (t, k, n, p["amount"], " ".join(map(str, p["eligible"]))) for n, p in enumerate(h["pots"])])
            hands += 1
        for rec in session.get("tables", []):
            if seen.get(rec["table"], 0) < rec.get("hands", 0):
                raise Broken(f"table {rec['table']}'s hand log has {seen.get(rec['table'], 0)} hands; "
                             f"its record says {rec['hands']}")
        db.executemany("INSERT INTO info VALUES (?, ?)", [
            ("schema", str(SCHEMA_VERSION)), ("session", str(session.get("id", plan.get("session", "")))),
            ("challenger", plan.get("challenger", {}).get("name", "")), ("big_blind", str(BIG_BLIND)),
            ("hands", str(hands)), ("skipped", str(skipped))])
        db.commit()
    finally:
        db.close()
    return hands
