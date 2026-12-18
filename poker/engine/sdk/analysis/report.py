#!/usr/bin/env python3
"""Run SQL queries over a session's hand database and print what they find.

    python3 report.py hands.sqlite                  # every query in queries/
    python3 report.py hands.sqlite 10_positions     # one, or a few
    python3 report.py hands.sqlite --me Badger      # from another seat: a bot's name
    python3 report.py hands.sqlite --queries DIR    # your own folder of .sql files
    python3 report.py hands.sqlite --csv OUT        # also each result as OUT/<query>.csv

Each query is a .sql file holding one SELECT. Besides the database's own
tables (README.md) it may read the view `you`: your seat in every hand you
played (one a hand, the lowest chair, if a bot of that name sat twice, as
the session page counts), each `seats` row joined with its hand, plus
    position   BTN, SB, BB, UTG, HJ or CO
    net_bb     the hand's net in big blinds
    button, board, showdown   from `hands`
"You" is the session's challenger, or the bot --me names. Python's
standard library only.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = 1  # the database's info.schema this script reads

YOU = """
CREATE TEMP VIEW you AS
SELECT table_no, hand, chair, entry, name, cards, start, stack, off, put, won, net, folded, all_in,
       button, board, showdown, net_bb, position
FROM (
  SELECT s.*, h.button, h.board, h.showdown,
         s.net * 1.0 / (SELECT CAST(value AS INTEGER) FROM info WHERE key = 'big_blind') AS net_bb,
         rtrim(substr('BTNSB BB UTGHJ CO ', 1 + 3 * ((s.chair - h.button + 6) % 6), 3)) AS position,
         row_number() OVER (PARTITION BY s.table_no, s.hand ORDER BY s.chair) AS nth
  FROM seats s
  JOIN hands h USING (table_no, hand)
  WHERE CASE WHEN EXISTS (SELECT 1 FROM me) THEN s.name IN (SELECT name FROM me)
             ELSE EXISTS (SELECT 1 FROM entries e
                          WHERE e.table_no = s.table_no AND e.entry = s.entry AND e.challenger = 1) END
)
WHERE nth = 1
"""


def open_db(path: str, me: str | None) -> sqlite3.Connection:
    if not Path(path).is_file():
        sys.exit(f"report: no file {path}")
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)  # as_uri escapes # ? %: read only, never made
    try:
        info = dict(db.execute("SELECT key, value FROM info"))
    except sqlite3.DatabaseError:  # not SQLite, or SQLite with no info table: not what the league sends
        sys.exit(f"report: {path} is not a session's hand database (download it as hands.sqlite from the session's page)")
    if info.get("schema") != str(SCHEMA):
        sys.exit(f"report: {path} is schema {info.get('schema')}; this script reads schema {SCHEMA}")
    db.execute("CREATE TEMP TABLE me (name TEXT)")  # the bot --me names; none: the challenger
    if me is not None:
        db.execute("INSERT INTO me VALUES (?)", (me,))
    db.execute(YOU)
    return db


def queries(folder: Path, names: list[str]) -> list[Path]:
    found = sorted(folder.glob("*.sql"))
    if not names:
        return found
    by = {q.stem: q for q in found}
    missing = [n for n in names if n.removesuffix(".sql") not in by]
    if missing:
        sys.exit(f"report: no query {', '.join(missing)} in {folder} (there: {', '.join(by)})")
    return [by[n.removesuffix(".sql")] for n in names]


def table(heads: list[str], rows: list[tuple]) -> str:
    cells = [heads] + [["" if v is None else str(v) for v in r] for r in rows]
    width = [max(len(r[i]) for r in cells) for i in range(len(heads))]
    return "\n".join("  ".join(v.ljust(w) for v, w in zip(r, width)).rstrip() for r in cells)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Run SQL queries over a session's hand database.")
    ap.add_argument("database")
    ap.add_argument("query", nargs="*", help="query names (default: all)")
    ap.add_argument("--me", help="your bot's name, if you are not the session's challenger")
    ap.add_argument("--queries", type=Path, default=HERE / "queries", help="a folder of .sql files")
    ap.add_argument("--csv", type=Path, help="a folder to write each result to as CSV")
    a = ap.parse_intermixed_args(argv)
    db = open_db(a.database, a.me)
    if not db.execute("SELECT count(*) FROM you").fetchone()[0]:
        sys.exit("report: no hands of yours in this database" + (f" as {a.me}" if a.me else " (try --me NAME)"))
    for q in queries(a.queries, a.query):
        cur = db.execute(q.read_text())
        heads, rows = [d[0] for d in cur.description], cur.fetchall()
        print(f"== {q.stem}\n{table(heads, rows)}\n")
        if a.csv:
            a.csv.mkdir(parents=True, exist_ok=True)
            with open(a.csv / f"{q.stem}.csv", "w", newline="") as f:
                csv.writer(f).writerows([heads, *rows])


if __name__ == "__main__":
    main()
