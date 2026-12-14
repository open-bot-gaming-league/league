"""End to end: the ring table deals only while someone is there (idle.py),
and Reset stats; a real ringtable (-snapshots) behind the real web. The
last input's time is set back in the store to stand for a while gone."""

import hashlib
import os
import sys
import time

import httpx2
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import idle  # noqa: E402
from conftest import USER_A  # noqa: E402
from test_ring_version_seated import parts, ring  # noqa: E402,F401  (the fixtures)
from test_ring_visitors import API, league  # noqa: E402,F401  (the fixture)

ME = f"github:{USER_A['id']}"


def away(store, owner, seconds):
    """owner's last input `seconds` ago."""
    rec = store._data[idle.KIND][hashlib.sha256(owner.encode()).hexdigest()]
    rec["at"] = time.time() - seconds


async def _token(league):
    async with league.browser(USER_A) as alice:
        return (await alice.post("/table/api/token", json={"label": "idle"})).json()["token"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sits", [False, True])
async def test_the_pages_next_deals_nothing_once_no_one_has_been_there(league, sits):
    limit = idle.IDLE_PLAYING if sits else idle.IDLE_WATCHING
    async with league.browser(USER_A) as alice:
        st = (await alice.post(API + "new", json={"play": True})).json()
        if not sits:
            st = (await alice.post(API + "chair", json={"table": st["table"], "chair": 0, "to": "bot"})).json()
        else:  # the person sits: a hand stops at their turn, so look only between hands
            st = (await alice.get(API + "state")).json()
        away(league.store, ME, limit - 30)
        r = (await alice.post(API + "next", json={"table": st["table"], "hand": st["hand"]})).json()
        assert not r.get("asleep") and r["hand"] == st["hand"] + 1  # still within its limit
        rec = league.store._data[idle.KIND][hashlib.sha256(ME.encode()).hexdigest()]
        assert time.time() - rec["at"] > limit - 60  # the page's own ask is not someone there
        away(league.store, ME, limit + 1)
        r = await alice.post(API + "next", json={"table": st["table"], "hand": r["hand"]})
        assert r.status_code == 200 and r.json() == {"asleep": True}
        assert (await alice.get(API + "state")).json()["hand"] == st["hand"] + 1  # nothing dealt
        assert (await alice.post(API + "touch", json={})).status_code == 200  # someone came back
        r = (await alice.post(API + "next", json={"table": st["table"], "hand": st["hand"] + 1})).json()
        assert "asleep" not in r  # it asks the ring table again (which, with the person to act, refuses: 409)
        if not sits:
            assert r["hand"] == st["hand"] + 2


@pytest.mark.asyncio
async def test_a_program_or_a_move_is_someone_there(league):
    token = await _token(league)
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        st = (await http.post(API + "new", json={"play": True}, headers=auth)).json()
        away(league.store, ME, idle.IDLE_WATCHING + 60)
        r = await http.post(API + "next", json={"table": st["table"], "hand": st["hand"]}, headers=auth)
        assert r.status_code == 200 and "asleep" not in r.json()  # a program is never the page's own ask
        rec = league.store._data[idle.KIND][hashlib.sha256(ME.encode()).hexdigest()]
        assert time.time() - rec["at"] < 30 and rec["playing"] is True  # and counts as someone there
        for name in ("reset", "touch"):
            assert (await http.post(API + name, json={}, headers=auth)).status_code == 403


@pytest.mark.asyncio
async def test_a_visitors_table_sleeps_too(league):
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        assert (await http.post(API + "touch", json={})).status_code == 404  # no table, no one to be there for
        st = (await http.post(API + "new", json={"play": False})).json()
        owner = next(iter(league.store._data[idle.KIND]))
        league.store._data[idle.KIND][owner]["at"] = time.time() - idle.IDLE_WATCHING - 1
        assert (await http.post(API + "next", json={"table": st["table"], "hand": 0})).json() == {"asleep": True}
        await http.post(API + "touch", json={})
        assert (await http.post(API + "next", json={"table": st["table"], "hand": 0})).json()["hand"] == 1


@pytest.mark.asyncio
async def test_reset_stats_counts_from_0_and_the_table_goes_on(league):
    async with league.browser(USER_A) as alice:
        st = (await alice.post(API + "new", json={"play": True})).json()
        st = (await alice.post(API + "chair", json={"table": st["table"], "chair": 0, "to": "bot"})).json()
        for _ in range(3):
            st = (await alice.post(API + "next", json={"table": st["table"], "hand": st["hand"]})).json()
        r = (await alice.post(API + "reset", json={"table": st["table"]})).json()
        assert r["reset"] == st["hand"] and r["hand"] == st["hand"]
        assert [(x["hands"], x["net"]) for x in r["seats"]] == [(0, 0)] * 6
        assert [x["stack"] for x in r["seats"]] == [x["stack"] for x in st["seats"]]
        kept = league.store._data["live-tables"][ME]["snapshot"]
        assert kept["reset"]["hand"] == st["hand"]  # kept, so a restored table keeps it
