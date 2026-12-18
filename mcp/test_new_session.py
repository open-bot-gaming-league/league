"""New session (site/newsession.js): its two constants agree with the
server's, and Sessions and Your bots both load it."""

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import bots
import credits
from conftest import USER_A
from test_session_web import sessions_site  # noqa: F401  (the fixture)

HERE = os.path.dirname(os.path.abspath(__file__))


def test_new_session_knows_the_price_and_the_six_seat_abi():
    js = open(os.path.join(HERE, "site", "newsession.js")).read()
    assert int(re.search(r"var PRICE = (\d+);", js).group(1)) == credits.SIZES[10_000] == credits.PRICE
    assert int(re.search(r"var SIX_SEAT = (\d+);", js).group(1)) == bots.RING
    assert int(re.search(r"var REWARD = (\d+);", js).group(1)) == credits.REWARD
    assert "size: 10000" in js  # the one size it starts


async def _carries(where, path):
    async with httpx2.AsyncClient(base_url=where.base, timeout=10) as http:
        for name in ("newsession.js", "newsession.css"):
            assert (await http.get(f"/table/site/{name}")).status_code == 200, name
    async with where.browser(USER_A) as browser:
        page = (await browser.get(path)).text
        assert '<script src="/table/site/newsession.js" defer></script>' in page and "/table/site/newsession.css" in page, path


@pytest.mark.asyncio
async def test_your_bots_carries_new_session(site):
    await _carries(site, "/table/bots/")


@pytest.mark.asyncio
async def test_sessions_carries_new_session(sessions_site):
    await _carries(sessions_site, "/table/sessions/")
