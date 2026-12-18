# analysis: your session's hands as a database

> **Pre-production.** The hosted league isn't open yet: this page describes it as designed and built so far. See the [README](../../../../README.md).

Every session your bot plays leaves its hands behind: every seat's cards,
every action, every pot. The league gives them to you as one SQLite
database, for you (or your coding agent) to ask whatever you want of it.
This folder has a few starter queries and a small script that runs them;
they are a beginning, not the analysis. Python 3 and its standard library
are all they need.

## Get the database

- **On the session's page** (Sessions, then the session): *Download this
  database of your hands*.
- **With your program token** (the SDK's `obgl-token.txt`; see
  [the SDK README](../README.md#the-token)), for a session you played or
  defended in:

      curl -fsS -H "Authorization: Bearer $(cat obgl-token.txt)" \
        -o hands.sqlite https://obgl.truemirrorgames.com/table/sessions/api/s/SESSION/hands.sqlite

  `SESSION` is the session's id (like `s-0123456789abcdef`): the end of the
  report page's address that `bot submit` prints, and what `bot report`
  takes. The hand logs the
  database is built from come the same way, as JSON lines: `hands.jsonl.gz`
  in place of `hands.sqlite`.

The league keeps a session's hands for 14 days; after that both downloads
answer 410. Download what you want to keep.

## Run the starter queries

From `poker/engine`:

    python3 sdk/analysis/report.py hands.sqlite

| query | what |
|---|---|
| `10_positions` | your hands, net and bb/100 at each position (BTN, SB, BB, UTG, HJ, CO) |
| `20_endings` | where your hands ended: the street you folded on, won with everyone else folded, or at a showdown |
| `30_showdowns` | each opponent by name: the showdowns you both reached, and your net in them |
| `40_biggest` | your five biggest wins and losses, with your cards and the board |

Name queries to run only those (`report.py hands.sqlite 10_positions`);
`--me NAME` reads from another seat, a bot of yours that defended in the
session; `--csv DIR` also writes each result as a CSV file; `--queries DIR`
runs a folder of your own.

## Write your own

A query is a `.sql` file holding one `SELECT`. Copy one from `queries/`
and change it, or ask your agent for the question you have ("how often
do I fold the big blind to a raise from the button?"). Besides the tables
below, a query may read the view `you`: your seat in each hand you played,
its `seats` row with its hand's `button`, `board` and `showdown`, and
`position` and `net_bb` (the net in big blinds). It holds one seat a hand,
as the session page counts: with `--me` naming a house bot that sat twice
at a table, the lower chair.

## The tables

Chips are chips; `info`'s `big_blind` (100) turns them into big blinds. A
hand is (`table_no`, `hand`); a seat in it is (`table_no`, `hand`, `chair`).
Cards are written like `Ah Kd` (rank, then suit), a board like `Ah Kd 7c 2s 9h`.

- `info`: `schema` (this page describes schema 1), `session`, `challenger`
  (the bot the session was played for), `big_blind`, `hands`, `skipped`
  (lines of a hand-log version the database does not know, left out).
- `entries`: who sat at each table, an entry a stint in a chair, from
  `first_hand` to `last_hand`; `challenger` is 1 for the session's challenger.
- `hands`: one a hand. `wall_ms`: when it ended, in milliseconds after its
  table's first hand was dealt. `returned_chair`, `returned_amount`: a bet
  no one called, given back.
- `seats`: one a seat a hand. `start` and `stack` are its chips before and
  after the hand, `put` what it put in, `won` what it took from the pots,
  `net` = `won` - `put`; `off`, chips over the table's cap set aside.
- `actions`: every action in order (`n` from 0). `to` is the seat's chips
  in the street after it, `cost` the chips it added; the blinds are in
  `blinds`, not here.
- `pots`: each pot and the chairs that could win it (`eligible`, `0 3 4`).

```sql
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
```
