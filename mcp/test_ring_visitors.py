"""End to end: someone signed out at the ring table, with a real ringtable
(-snapshots, as the ring table service runs) behind the real web. A
visitor's table is the ring table's alone: the web keeps nothing of it,
others can't reach it, it can't seat an agent or a version, new ones are
limited per address, and on sign-in it goes on as the account's table
(stack, net and hands as they were), unless the account has one."""

import os
import sys

import httpx2
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oauth_testing as ot  # noqa: E402
import visitors  # noqa: E402
from conftest import USER_A, _site  # noqa: E402
from oauth.store import MemoryStore  # noqa: E402
from test_ring_version_seated import parts, ring  # noqa: E402,F401  (the fixtures)

API = "/table/ring/api/"


@pytest.fixture
def league(ring, serve_asgi, free_port, monkeypatch):
    monkeypatch.setenv("OBGL_RING_URL", ring[0])
    with _site(serve_asgi, free_port, MemoryStore()) as s:
        yield s


async def _visit(http, hands=3):
    """A visitor's play table, stood up so bots play it, `hands` hands on."""
    r = await http.post(API + "new", json={"play": True})
    assert r.status_code == 200, r.text
    st = r.json()
    st = (await http.post(API + "chair", json={"table": st["table"], "chair": 0, "to": "bot"})).json()
    while st["hand"] < hands:
        r = await http.post(API + "next", json={"table": st["table"], "hand": st["hand"]})
        assert r.status_code == 200, r.text
        st = r.json()
    return st


@pytest.mark.asyncio
async def test_a_visitors_table_is_theirs_alone_and_the_web_keeps_none(league):
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http, \
            httpx2.AsyncClient(base_url=league.base, timeout=60) as other:
        st = await _visit(http)
        assert http.cookies.get(visitors.TOKEN_COOKIE) and "seed" not in str(st) and "snapshot" not in st
        info = (await http.get(API + "info")).json()
        assert info["visitor"] is True and info["mine"] == st["table"]
        assert (await http.get(API + "state", params={"table": st["table"]})).json()["hand"] == st["hand"]
        r = await other.get(API + "state", params={"table": st["table"]})
        assert r.status_code == 404  # another browser, no table of its own
        theirs = await _visit(other, 1)
        r = await other.get(API + "state", params={"table": st["table"]})  # with one: its own, whatever it names
        assert r.status_code == 200 and r.json()["table"] == theirs["table"] != st["table"]
        for to in ("agent", "both", "version"):
            r = await http.post(API + "chair", json={"table": st["table"], "chair": 2, "to": to,
                                                     **({"version": {"name": "x", "version": 1}} if to == "version" else {})})
            assert r.status_code == 403 and r.json()["signIn"].startswith("/table/signin"), (to, r.text)
        assert (await http.post(API + "chair", json={"table": st["table"], "chair": 2, "to": "bot"})).status_code == 200
    assert league.store._data["live-tables"] == {}  # nothing kept, of either


@pytest.mark.asyncio
async def test_new_visitor_tables_are_limited_per_address(league):
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        for _ in range(visitors.VISITOR_TABLES):
            assert (await http.post(API + "new", json={"play": True})).status_code == 200
        r = await http.post(API + "new", json={"play": True})
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0 and "signIn" in r.json()
        assert (await http.get(API + "info")).status_code == 200  # the table it has plays on


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["page", "api"])
async def test_on_sign_in_a_visitors_table_goes_on_as_the_accounts(league, first):
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        st = await _visit(http)
        league.fake.userinfo = USER_A
        assert await ot.table_sign_in(http, league.base, "github", next_path="/table/ring/") == "/table/ring/"
        if first == "page":  # where sign-in comes back to; or an open page's next call
            assert (await http.get("/table/ring/")).status_code == 200
        info = (await http.get(API + "info")).json()
        assert not http.cookies.get(visitors.TOKEN_COOKIE)
        assert info.get("visitor") is None and info["mine"] == st["table"]
        got = (await http.get(API + "state")).json()
        assert (got["table"], got["hand"]) == (st["table"], st["hand"])
        assert [(x["name"], x["stack"], x["net"], x["hands"]) for x in got["seats"]] == \
            [(x["name"], x["stack"], x["net"], x["hands"]) for x in st["seats"]]
        kept = league.store._data["live-tables"]
        assert list(kept) == [f"github:{USER_A['id']}"] and kept[f"github:{USER_A['id']}"]["table"] == st["table"]
        r = await http.post(API + "next", json={"hand": got["hand"]})  # it goes on, the account's
        assert r.status_code == 200 and r.json()["hand"] == got["hand"] + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("back", ["/table/ring/", "/table/ring/?keep=1"])  # signed in from the page's line, or not
async def test_an_account_with_a_table_keeps_it_over_a_visitors(league, back):
    """ring_web.visitor_wins: the account's table, either way."""
    async with league.browser(USER_A) as alice:
        mine = (await alice.post(API + "new", json={"play": True})).json()["table"]
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        st = await _visit(http, 1)
        league.fake.userinfo = USER_A
        await ot.table_sign_in(http, league.base, "github", next_path=back)
        await http.get(back)
        assert not http.cookies.get(visitors.TOKEN_COOKIE)
        assert (await http.get(API + "info")).json()["mine"] == mine != st["table"]
