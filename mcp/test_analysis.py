"""The SDK's analysis folder (poker/engine/sdk/analysis): its README's
tables are the database's, and its starter queries read what the
session's own boards say."""

import importlib.util
import re
import sqlite3
from pathlib import Path

import pytest

import hands_db
from session_dir import SessionDir

FIXTURE = Path(__file__).parent / "testdata" / "sessions"
ANALYSIS = Path(__file__).parent.parent / "poker" / "engine" / "sdk" / "analysis"


def _report():
    spec = importlib.util.spec_from_file_location("analysis_report", ANALYSIS / "report.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def db_path(tmp_path):
    d = SessionDir(FIXTURE)
    path = tmp_path / "hands.sqlite"
    hands_db.build(path, d.session("fixture-1"), hands_db.lines(d.download("fixture-1")))
    return path


def _rows(report, path, query, me=None):
    db = report.open_db(str(path), me)
    cur = db.execute((ANALYSIS / "queries" / f"{query}.sql").read_text())
    return [dict(zip([c[0] for c in cur.description], r)) for r in cur.fetchall()]


def test_the_readme_shows_the_databases_tables():
    readme = (ANALYSIS / "README.md").read_text()
    block = re.search(r"```sql\n(.*?)```", readme, re.S).group(1)
    assert block.strip() == hands_db.SCHEMA.strip()
    assert f"schema {hands_db.SCHEMA_VERSION}" in readme and _report().SCHEMA == hands_db.SCHEMA_VERSION
    listed = re.findall(r"^\| `(\d\d_\w+)` \|", readme, re.M)
    assert listed == sorted(q.stem for q in (ANALYSIS / "queries").glob("*.sql"))


def test_the_starter_queries_say_what_the_boards_say(db_path):
    """Positions and endings, the challenger's and a defender's, as the
    league's own boards count them."""
    report = _report()
    for me in (None, "Badger"):
        st = SessionDir(FIXTURE).stats("fixture-1", focus=me)
        assert [(r["position"], r["hands"], r["net_bb"]) for r in _rows(report, db_path, "10_positions", me)] == [
            (p["position"], p["hands"], p["net_bb"]) for p in st["positions"] if p["hands"]], me
        assert [(r["ending"], r["hands"], r["net_bb"]) for r in _rows(report, db_path, "20_endings", me)] == [
            (e["ending"], e["hands"], e["net_bb"]) for e in st["endings"] if e["hands"]], me
    biggest = _rows(report, db_path, "40_biggest")
    nets = [r["net_bb"] for r in biggest]
    assert len(biggest) == 10 and nets[:5] == sorted(nets[:5], reverse=True) and nets[5:] == sorted(nets[5:]), nets
    showdowns = _rows(report, db_path, "30_showdowns")
    assert showdowns and "Jaguar" not in {r["opponent"] for r in showdowns}  # the challenger is not its own opponent


def test_report_runs_every_query_and_writes_csv(db_path, tmp_path, capsys):
    report = _report()
    report.main([str(db_path), "--csv", str(tmp_path / "out")])
    out = capsys.readouterr().out
    names = sorted(q.stem for q in (ANALYSIS / "queries").glob("*.sql"))
    assert [l[3:] for l in out.splitlines() if l.startswith("== ")] == names
    assert sorted(p.stem for p in (tmp_path / "out").glob("*.csv")) == names
    assert (tmp_path / "out" / "10_positions.csv").read_text().splitlines()[0] == "position,hands,net_bb,bb_per_100"
    report.main([str(db_path), "--me", "Badger", "10_positions"])
    assert capsys.readouterr().out.splitlines()[0] == "== 10_positions"


@pytest.mark.parametrize("args, says", [
    (["nope"], "no query nope"),
    (["--me", "Nobody"], "no hands of yours in this database as Nobody"),
])
def test_report_says_what_is_wrong(db_path, args, says):
    with pytest.raises(SystemExit, match=says):
        _report().main([str(db_path), *args])


def test_report_reads_only_its_schema(db_path, tmp_path):
    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE info SET value = '2' WHERE key = 'schema'")
    with pytest.raises(SystemExit, match="schema 2; this script reads schema 1"):
        _report().main([str(db_path)])
    with pytest.raises(SystemExit, match="no file"):
        _report().main([str(tmp_path / "none.sqlite")])



@pytest.mark.parametrize("make", ["other tables", "not sqlite", "empty"])
def test_report_says_a_file_is_not_a_hand_database(tmp_path, make):
    """A file that is not a session's hand database gets report.py's own
    words, never a traceback."""
    path = tmp_path / "x.sqlite"
    if make == "other tables":
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE x (a)")
    else:
        path.write_bytes(b"" if make == "empty" else b"plain text, not a database\n" * 10)
    with pytest.raises(SystemExit, match="is not a session's hand database"):
        _report().main([str(path)])


@pytest.mark.parametrize("name", ["hands #1.sqlite", "what?.sqlite", "100%.sqlite", "a b%23c.sqlite"])
def test_report_opens_the_file_it_is_given(db_path, tmp_path, capsys, name):
    """Whatever its name, the file named is the one read, and nothing new
    is made beside it."""
    odd = tmp_path / "odd" / name
    odd.parent.mkdir()
    odd.write_bytes(db_path.read_bytes())
    _report().main([str(odd), "10_positions"])
    assert capsys.readouterr().out.startswith("== 10_positions\nposition")
    assert [p.name for p in odd.parent.iterdir()] == [name]
