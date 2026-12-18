"""The Lightweight pool (division_pool.py; bots.Bots filing; session_start's
defender draw; the session's pool in session_queue): which coaches'
versions defend in a Lightweight session, how the fish fill the chairs they
leave, and that a Beginner session is as it was. The plan is drawn by the
real sessionplan, and each table by Go's Plan.Draw (sessionplan -table)."""

import asyncio
import collections
import json
import os
import random
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import credits
import division_pool as dp
from bot_files import LocalFiles
from bot_check import LocalCheck
from bots import Bots, Limits, Refused
from oauth.store import MemoryStore
from session_blobs import MemoryBlobs
from session_queue import Conflict, GoPlanner, QueueError, SessionQueue
import session_run
import session_scheduler as ss
from session_start import LEAGUE_MAX, SessionStarter, load_pool
from test_bots import WASM, submit
from test_session_queue import sessionplan  # noqa: F401  (the fixture)
from test_session_run import FakeWaves

NOW = 1_800_000_000.0
ME = "github:1"
FISH = ("Bass", "Piranha", "Sturgeon", "Archerfish", "Stickleback")  # the Beginner five: no Perch


@pytest.fixture
def fish_file(tmp_path):
    root = tmp_path / "fish"
    (root / "ring").mkdir(parents=True)
    bots = []
    for f in FISH:
        (root / "ring" / f"{f}.wasm").write_bytes(b"\0asm\x01\0\0\0" + f.encode())
        bots.append({"name": f, "module": f"ring/{f}.wasm", "peak_bytes": 10 << 20})
    (root / "pool.json").write_text(json.dumps({"bots": bots}))
    return str(root / "pool.json")


class World:
    """A store, the bots (filed at NOW), an open queue (waves) and a starter
    on the five fish, all on one clock."""

    def __init__(self, sessionplan, fish_file, tmp_path, seed=1):
        self.now = [NOW]
        clock = lambda: self.now[0]  # noqa: E731
        self.store = MemoryStore()
        self.bots = Bots(self.store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), LocalCheck(lambda wasm: 2),
                         Limits(), clock)
        self.planned = []
        planner = GoPlanner(sessionplan)
        runner = session_run.Runner(self.store, MemoryBlobs(), FakeWaves(), clock=clock)
        self.queue = SessionQueue(self.store, lambda req: self.planned.append(req) or planner(req), runner, clock=clock,
                                  secret=lambda: "5" * 64)
        self.starter = SessionStarter(self.queue, self.bots, "tmg-bots", load_pool(fish_file, "tmg-bots"), random.Random(seed))

    def submit(self, account, name="mybot", wasm=WASM, **body):
        return asyncio.run(submit(self.bots, account, wasm=wasm + name.encode() + account.encode() + os.urandom(4), name=name, **body))

    def practice(self, account, name="mybot"):
        """A Practice version, as one filed before Practice closed: filed
        (to Beginner, as none is now filed to Practice), then kept as a
        Practice one."""
        bot = self.submit(account, name, division="beginner")["bot"]

        def moved(i):
            return {**i, "versions": [{**e, "division": "practice"} if e == bot else e for e in i["versions"]]}
        asyncio.run(self.store.update("account-bots", account, moved))
        return {**bot, "division": "practice"}

    def start(self, account=ME, bot="mybot", **kw):
        started = asyncio.run(self.starter.start(account, bot, **kw))
        return started, asyncio.run(self.store.get("sessions", started["session"]))

    def pool(self):
        return asyncio.run(self.store.get(*dp.KEY))


def draw(sessionplan, plan, tables=40):
    """Each table's defenders, as the session job seats them (Go's Plan.Draw)."""
    out = subprocess.run([sessionplan, "-draw", str(tables)], input=json.dumps(plan).encode(), capture_output=True, check=True)
    return [[plan["pool"][e]["name"] for e in seats if e >= 0] for seats in json.loads(out.stdout)]


# ---- division_pool -----------------------------------------------------------

def v(name="b", version=1, created_at=NOW, division="league"):
    return {"name": name, "version": version, "created_at": created_at, "division": division}


def test_only_a_league_version_enters_and_a_week_old_one_leaves():
    doc = dp.entered(None, "a", v(), NOW)
    assert doc == {"entries": [{"account": "a", "name": "b", "version": 1, "created_at": NOW}]}
    assert dp.entered(doc, "a", v(), NOW) == doc  # once
    for other in (v("c", division="beginner"), v("c", division="practice"), {"name": "c", "version": 1, "created_at": NOW}):
        assert dp.entered(doc, "a", other, NOW) == doc  # Beginner, Practice, or from before divisions: not in it
    doc = dp.entered(doc, "z", v("old", created_at=NOW - dp.WINDOW), NOW)
    assert len(doc["entries"]) == 2  # exactly a week old: still in
    assert len(dp.entered(doc, "q", v("new"), NOW + 1)["entries"]) == 2  # a second later every write drops it
    assert dp.without_account(doc, "z", NOW) == {"entries": [doc["entries"][1]]}
    assert [e["account"] for e in dp.eligible(doc, NOW, "a")] == ["z"] and dp.eligible(doc, NOW + 1, "q") == [doc["entries"][1]]


def test_divisions_and_their_pools():
    assert dp.division_of({}) == "beginner"  # a version from before divisions
    assert [dp.pool_of(t) for t in dp.DIVISIONS] == ["beginner", "lightweight", "lightweight"]


# ---- submitting --------------------------------------------------------------

def test_a_submission_names_its_division_league_if_none_and_only_league_is_pooled(sessionplan, fish_file, tmp_path):
    w = World(sessionplan, fish_file, tmp_path)
    w.submit("github:3", "b0", division="beginner")
    assert w.pool() is None  # a Beginner filing leaves the pool record alone (every filing would contend for it)
    assert w.submit("github:2")["bot"]["division"] == "league"
    assert w.pool() == {"entries": [{"account": "github:2", "name": "mybot", "version": 1, "created_at": int(NOW)}]}
    assert w.submit("github:3", "b", division="beginner")["bot"]["division"] == "beginner"
    assert len(w.pool()["entries"]) == 1  # Beginner: filed, not pooled
    with pytest.raises(Refused) as e:
        w.submit("github:3", "p", division="practice")
    assert e.value.status == 400 and e.value.problems == ["Practice is not open: submit to beginner or league"]
    for bad in ({"division": "lightweight"}, {"division": None}, {"division": ["league"]}, {"division": 1}):
        with pytest.raises(Refused) as e:
            w.submit("github:2", "bad", **bad)
        assert e.value.status == 400 and e.value.problems == ["division: beginner or league"]


def test_a_heads_up_version_never_enters_the_pool(sessionplan, fish_file, tmp_path):
    w = World(sessionplan, fish_file, tmp_path)
    w.bots.checker.wasm = lambda wasm: 1  # abi 1: heads-up, refused at the check
    with pytest.raises(Refused):
        w.submit("github:2")
    assert w.pool() is None


# ---- the draw ----------------------------------------------------------------

def _league(w, n, start=10):
    for i in range(n):
        w.submit(f"github:{start + i}")


@pytest.mark.parametrize("n", [0, 2, 7])
def test_a_lightweight_session_seats_five_defenders_the_pool_first_and_fish_fill_never_perch(sessionplan, fish_file, tmp_path, n):
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, n)
    w.submit(ME, division="league")
    _, ix = w.start()
    plan = ix["plan"]
    assert ix["pool"] == "lightweight" and plan.get("league", 0) == n
    coaches = [e for e in plan["pool"] if e.get("account")]
    assert len(coaches) == n and all(e["version"] == 1 and e["account"] != ME for e in coaches)
    assert [e["name"] for e in plan["pool"][n:]] == list(FISH) and "Perch" not in json.dumps(plan)
    for seats in draw(sessionplan, plan):
        assert len(seats) == 5 and len(set(seats)) == 5
        assert sum(s in FISH for s in seats) == max(0, 5 - n)  # coaches first; fish fill what they leave
    # Only the challenger pays.
    assert asyncio.run(w.store.get("credits", ME))["balance"] == credits.REWARD - credits.PRICE
    assert all(asyncio.run(w.store.get("credits", f"github:{10 + i}")) is None for i in range(n))


def test_no_two_bots_of_one_coach_at_a_table(sessionplan, fish_file, tmp_path):
    """The rule, no two bots of one coach at a table: one coach with ten League versions and
    two with one each: every table seats each of the three coaches once,
    and two fish; the challenger's own League versions never sit."""
    w = World(sessionplan, fish_file, tmp_path)
    for k in range(10):
        w.submit("github:2", f"f{k}")
    w.submit("github:3", "a")
    w.submit("github:4", "b")
    w.submit(ME, "other")  # the challenger's coach's other League version
    w.submit(ME)
    _, ix = w.start()
    plan = ix["plan"]
    of = {e["name"]: e.get("account") for e in plan["pool"]}
    assert plan["league"] == 12 and ME not in of.values()
    for seats in draw(sessionplan, plan, 200):
        coaches = collections.Counter(of[s] for s in seats if of[s])
        assert coaches == {"github:2": 1, "github:3": 1, "github:4": 1}, seats
        assert sum(s in FISH for s in seats) == 2


def test_a_beginner_session_is_as_it_was(sessionplan, fish_file, tmp_path):
    """No league in the request, the fish as the pool, and Go's draw is
    DrawTable's: the plan request is today's, key for key."""
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, 3)
    w.submit(ME, division="beginner")
    _, ix = w.start()
    req = w.planned[0]
    assert ix["pool"] == "beginner" and "league" not in req and "league" not in ix["plan"]
    assert [e["name"] for e in req["pool"]] == list(FISH) and not any("account" in e for e in req["pool"])
    assert set(req) == {"session", "owner", "tables", "memory_bytes", "hands", "seed", "challenger", "pool", "open"}


def test_a_version_from_before_divisions_plays_beginner(sessionplan, fish_file, tmp_path):
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, 2)
    w.submit(ME)
    i = asyncio.run(w.store.get("account-bots", ME))
    del i["versions"][0]["division"]
    asyncio.run(w.store.put("account-bots", ME, i))
    _, ix = w.start()
    assert ix["pool"] == "beginner" and "league" not in ix["plan"]


def test_practice_old_and_own_versions_are_never_drawn(sessionplan, fish_file, tmp_path):
    w = World(sessionplan, fish_file, tmp_path)
    w.submit("github:2", "league")
    w.practice("github:3", "practice")
    w.submit(ME, "mine")
    w.now[0] = NOW + dp.WINDOW + 1
    w.submit("github:4", "fresh")  # NOW + a week + 1: github:2's is past the window
    w.submit(ME)
    _, ix = w.start()
    assert [e["name"] for e in ix["plan"]["pool"] if e.get("account")] == ["fresh v1"]


def test_a_version_gone_since_it_was_pooled_is_left_out(sessionplan, fish_file, tmp_path):
    """The version decides, not a pool record that lags: deleted, or not a
    League one in its own record, it is not drawn."""
    w = World(sessionplan, fish_file, tmp_path)
    w.submit("github:2", "a")
    w.submit("github:3", "b")
    i = asyncio.run(w.store.get("account-bots", "github:2"))
    i["versions"][0]["division"] = "practice"
    asyncio.run(w.store.put("account-bots", "github:2", i))
    asyncio.run(w.store.delete("account-bots", "github:3"))
    w.submit(ME)
    _, ix = w.start()
    assert ix["plan"].get("league", 0) == 0


def test_the_pool_draws_at_most_league_max_each_version_as_likely(sessionplan, fish_file, tmp_path):
    """A coach with ten versions in the pool is drawn about ten times as
    often as one with one: every version is as likely."""
    w = World(sessionplan, fish_file, tmp_path, seed=7)
    for k in range(10):
        w.submit("github:2", f"f{k}")
    for i in range(LEAGUE_MAX + 5):
        w.submit(f"github:{100 + i}")
    count = collections.Counter()
    for _ in range(30):
        picked = asyncio.run(w.starter.defenders(ME, "mybot v1", "lightweight"))
        assert len(picked) == LEAGUE_MAX and len({s.name for s in picked}) == LEAGUE_MAX
        count.update(s.account for s in picked)
    flooder, each = count["github:2"], sum(count[f"github:{100 + i}"] for i in range(LEAGUE_MAX + 5)) / (LEAGUE_MAX + 5)
    assert 6 < flooder / each < 15, (flooder, each)


def test_same_labels_get_names_of_their_own(sessionplan, fish_file, tmp_path):
    w = World(sessionplan, fish_file, tmp_path)
    for a in ("github:2", "github:3"):
        w.submit(a, "mybot")
    w.submit(ME)  # the challenger is "mybot v1" too
    _, ix = w.start()
    names = [e["name"] for e in ix["plan"]["pool"] if e.get("account")]
    assert sorted(names) == ["mybot v1 #2", "mybot v1 #3"] and ix["plan"]["challenger"]["name"] == "mybot v1"


@pytest.mark.parametrize("division", ["league", "beginner"])
def test_the_index_names_the_division_and_each_coachs_bot_and_version(sessionplan, fish_file, tmp_path, division):
    """What the boards read from a session's index: the challenger's
    division (Practice and League share a pool), and each coach's version
    by its name in the plan -> account, bot, version, label suffix or not;
    the house fish are not in it, and the plan request is as before."""
    w = World(sessionplan, fish_file, tmp_path)
    for a in ("github:2", "github:3"):
        w.submit(a, "mybot")
    w.submit(ME, "other")
    w.submit(ME, "other", division=division)  # its version 2
    _, ix = w.start(bot="other")
    assert ix["division"] == division
    seats = {"other v2": {"account": ME, "bot": "other", "version": 2}}
    if division != "beginner":
        coaches = [e for e in ix["plan"]["pool"] if e.get("account")]
        assert sorted(e["account"] for e in coaches) == ["github:2", "github:3"]
        seats |= {e["name"]: {"account": e["account"], "bot": "mybot", "version": 1} for e in coaches}
    assert ix["seats"] == seats
    assert "bot" not in json.dumps(w.planned[0]["challenger"]) and all("bot" not in e for e in w.planned[0]["pool"])


def test_a_repeated_start_is_the_same_session(sessionplan, fish_file, tmp_path):
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, 2)
    w.submit(ME)
    key = "k" * 20
    first, ix = w.start(request=key, size=100_000)
    assert w.start(request=key, size=100_000)[0] == first and ix["pool"] == "lightweight"
    with pytest.raises(Conflict):
        w.start(request=key)  # another size


def test_the_queue_refuses_coaches_where_they_can_not_sit(sessionplan, fish_file, tmp_path):
    """Coaches' versions only in a Lightweight session, and never the
    owner's own."""
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, 2)
    w.submit(ME)
    challenger = asyncio.run(w.bots.version(ME, "mybot"))
    seat = w.starter._seat(ME, challenger, "mybot v1")
    coaches = asyncio.run(w.starter.defenders(ME, "mybot v1", "lightweight"))
    import dataclasses
    for ch, pool, why in ((dataclasses.replace(seat, division="beginner"), coaches, "Lightweight"),
                          (dataclasses.replace(seat, division="league"), [dataclasses.replace(coaches[0], account=ME)], "one coach"),
                          (dataclasses.replace(seat, division="heavy"), [], "division")):
        with pytest.raises(QueueError, match=why):
            asyncio.run(w.queue.add(ME, ch, [*pool, *w.starter.pool]))


# ---- the data a task holds ---------------------------------------------------

def test_a_huge_data_version_in_the_pool_still_places_and_beginner_numbers_are_the_same():
    """A task holds the challenger's data and that of the defenders its
    tables seat: one 16 GiB version is no reason no class holds a table.
    With the five fish every task can seat them all: every bot's data, as before."""
    fish = {"Piranha": 50 << 20, "Sturgeon": 120 << 20}
    plan = {"limits": {"memory_bytes": 1 << 30}, "challenger": {"name": "C", "data_sha": "c"},
            "pool": [{"name": "Piranha", "data_sha": "p"}, {"name": "Sturgeon", "data_sha": "s"}, {"name": "Bass"}]}
    beginner = session_run.field_of(plan, {"c": 1 << 20, "p": fish["Piranha"], "s": fish["Sturgeon"]})
    old = ss.Field(beginner.table_bytes, beginner.data_bytes, beginner.rate)  # every bot's data on each task
    assert all(beginner.data(k) == old.data(k) == beginner.data_bytes for k in range(1, 9))
    assert all(c.tables(beginner) == c.tables(old) for c in ss.CLASSES)
    pool = [{"name": f"v{i}", "data_sha": f"v{i}"} for i in range(20)] + plan["pool"]
    # One version with 16 GiB of data: a table may seat it, so every task holds it, and still one places.
    data = {"c": 1 << 20, "p": fish["Piranha"], "s": fish["Sturgeon"], "v0": 16 << 30} | {f"v{i}": 1 << 20 for i in range(1, 20)}
    f = session_run.field_of({**plan, "pool": pool}, data)
    assert f.data(1) == (1 << 20) + (16 << 30) + (120 << 20) + (50 << 20) + 2 * (1 << 20)
    assert ss.place(1, f) is not None and ss.first_wave(f, 0.0) is not None
    # Twenty versions of 2 GiB each: 40 GiB in all, on no task; a task of one table seats five of them.
    data = {"c": 1 << 20, "p": fish["Piranha"], "s": fish["Sturgeon"]} | {f"v{i}": 2 << 30 for i in range(20)}
    f = session_run.field_of({**plan, "pool": pool}, data)
    assert f.data(1) == (1 << 20) + 5 * (2 << 30) and f.data(2) == (1 << 20) + 10 * (2 << 30)
    assert ss.place(1, f) is not None and ss.first_wave(f, 0.0) is not None
    assert ss.place(1, ss.Field(f.table_bytes, f.data_bytes, f.rate)) is None  # every bot's data on each task: none placed
    assert session_run.field_from({"table_bytes": f.table_bytes, "data_bytes": f.data_bytes, "rate": 45,
                                   "defender_data": [{"data": list(g)} for g in f.defender_data],
                                   "own_data": f.own_data}).data(1) == f.data(1)


def _coach_plan(sizes):
    """A Lightweight plan: the coaches' versions ({account: [data bytes]}),
    then the five fish (no data); the challenger with 1 MiB."""
    pool, data = [], {"c": 1 << 20}
    for a, vs in sizes.items():
        for k, b in enumerate(vs):
            pool.append({"name": f"{a} v{k}", "data_sha": f"{a}-{k}", "account": a, "version": k + 1})
            data[f"{a}-{k}"] = b
    return {"limits": {"memory_bytes": 1 << 30}, "challenger": {"name": "C", "data_sha": "c"},
            "pool": pool + [{"name": n} for n in FISH]}, data


def test_a_coachs_versions_count_once_a_table_in_the_data_bound():
    """A table seats one version of a coach, so one coach's five 7 GiB
    versions put 7 GiB on a task of one table (35 GiB if counted as five
    coaches': no class holds that), and k on a task of k tables."""
    plan, data = _coach_plan({"github:2": [7 << 30] * 5})
    f = session_run.field_of(plan, data)
    assert f.data(1) == (1 << 20) + (7 << 30) and f.data(3) == (1 << 20) + 3 * (7 << 30)
    assert ss.place(1, f) is not None and ss.first_wave(f, 0.0) is not None
    # Two coaches of 16 GiB each may sit at one table: both count.
    plan, data = _coach_plan({"github:2": [16 << 30], "github:3": [16 << 30]})
    assert session_run.field_of(plan, data).data(1) == (1 << 20) + (32 << 30)


def test_the_session_page_names_no_other_account():
    from session_web import public_plan
    plan = {"owner": ME, "pool": [{"name": "theirs v1", "account": "github:2", "version": 1}, {"name": "Bass"}]}
    assert public_plan(plan, ME)["pool"] == [{"name": "theirs v1", "version": 1}, {"name": "Bass"}]
    assert public_plan(plan, "github:2")["pool"][0]["account"] == "github:2"
    assert plan["pool"][0]["account"] == "github:2"  # the stored plan keeps it (its sha is over it)


def test_a_lightweight_session_starts_whatever_data_other_coaches_filed(sessionplan, fish_file, tmp_path):
    """Five coaches with a 16 GiB version each, filed before a seat held a
    bot's memory and data together in 1 GiB: no seat holds any of them, so
    each is left out of the draw, and the session queues all the same."""
    w = World(sessionplan, fish_file, tmp_path)
    for i in range(5):
        _big(w, f"github:{10 + i}")
    w.submit(ME)
    _, ix = w.start()
    assert ix["plan"].get("league", 0) == 0 and ix["pool"] == "lightweight"
    assert ix["left_out"] == [f"mybot v1 #{i}" for i in range(2, 7)]  # named apart from the challenger


def test_the_draw_leaves_out_the_data_no_seat_holds(sessionplan, fish_file, tmp_path):
    """Two coaches with 16 GiB and four with little: the two are left out,
    the four sit."""
    w = World(sessionplan, fish_file, tmp_path)
    for i in range(6):
        a = f"github:{10 + i}"
        if i < 2:
            _big(w, a, f"big{i}")
        else:
            w.submit(a, data={"w.bin": os.urandom(64)})
    w.submit(ME)
    _, ix = w.start()
    accounts = {e["account"] for e in ix["plan"]["pool"] if e.get("account")}
    assert ix["plan"]["league"] == 4 and accounts == {f"github:{12 + i}" for i in range(4)}
    assert sorted(ix["left_out"]) == ["big0 v1", "big1 v1"]


def _big(w, account, name="mybot"):
    """Files the account's version with one data file, then makes it 16 GiB in the record the bound reads."""
    w.submit(account, name, data={"w.bin": os.urandom(64)})
    sid = asyncio.run(w.store.get("account-bots", account))["versions"][-1]["submission"]
    sub = asyncio.run(w.store.get("bot-submissions", sid))
    sub["data"][0]["size"] = 16 << 30
    asyncio.run(w.store.put("bot-submissions", sid, sub))


def test_a_challenger_whose_data_no_seat_holds_is_refused(sessionplan, fish_file, tmp_path):
    """A 16 GiB challenger, filed before a seat held a bot's memory and data
    together in 1 GiB: it can sit at no table, so its session is refused,
    saying why."""
    w = World(sessionplan, fish_file, tmp_path)
    _big(w, ME)
    with pytest.raises(QueueError, match=r"mybot v1's data, 17,179,869,184 bytes, leaves it no memory: a seat holds"):
        w.start()


def test_a_data_file_two_coaches_share_counts_in_both():
    """Coach A's versions hold 10 GiB and 8 GiB; coach B's holds the same
    8 GiB file: one table may seat A's 10 and B's 8, so a task of one table
    holds 18 GiB (counted once, the bound would say 10)."""
    plan = {"limits": {"memory_bytes": 1 << 30}, "challenger": {"name": "C", "data_sha": "c"},
            "pool": [{"name": "a1", "data_sha": "x", "account": "A", "version": 1},
                     {"name": "a2", "data_sha": "s", "account": "A", "version": 2},
                     {"name": "b1", "data_sha": "s", "account": "B", "version": 1}] + [{"name": n} for n in FISH]}
    f = session_run.field_of(plan, {"c": 1 << 20, "x": 10 << 30, "s": 8 << 30})
    assert f.data(1) == (1 << 20) + (18 << 30)


def test_a_defense_session_is_in_each_defending_coachs_list(sessionplan, fish_file, tmp_path):
    """The filing transaction puts the session in the list of every coach
    whose version the plan seats, with its queued time (the header's
    week), and in no one else's; only the owner is charged."""
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, 2)
    w.practice("github:30")  # never defends
    w.submit(ME)
    started, ix = w.start()
    sid = started["session"]
    for a in ("github:10", "github:11", ME):
        got = asyncio.run(w.store.get("account-sessions", a))
        assert got["ids"] == [sid] and got["queued"] == {sid: ix["queued_at"]}, a
    assert asyncio.run(w.store.get("account-sessions", "github:30")) is None
    assert asyncio.run(w.store.get("credits", "github:10")) is None


def test_a_practice_version_plays_no_more_sessions(sessionplan, fish_file, tmp_path):
    """Practice is not open: a version filed to it before keeps its record
    (listed as Practice) but a session for it is refused, charging
    nothing, and none is started in Practice by name."""
    w = World(sessionplan, fish_file, tmp_path)
    _league(w, 2)
    kept = w.practice(ME)
    credits = asyncio.run(w.store.get("credits", ME))
    with pytest.raises(QueueError, match=r"mybot 1\.0\.\d+ is a Practice version, and Practice is not open: "
                                         "submit it again to beginner or league"):
        w.start()
    with pytest.raises(QueueError, match="^Practice is not open: submit to beginner or league$"):
        w.start(division="practice")
    assert asyncio.run(w.store.get("credits", ME)) == credits
    assert [(v["version"], v["division"]) for v in asyncio.run(w.bots.list(ME))["bots"]] == [(kept["version"], "practice")]
