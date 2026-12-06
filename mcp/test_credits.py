"""credits.py: a balance topped up at midnight Pacific, read lazily, and a
session's charge."""

import datetime as dt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import credits
from credits import PACIFIC, Credits
from oauth.store import MemoryStore


def at(y, mo, d, h, mi=0):
    """A unix time given as Pacific wall-clock time."""
    return dt.datetime(y, mo, d, h, mi, tzinfo=PACIFIC).timestamp()


def test_the_day_is_pacific():
    assert credits.day(at(2026, 12, 5, 23, 59)) == "2026-12-05"
    assert credits.day(at(2026, 12, 6, 0, 0)) == "2026-12-06"
    # 07:59 UTC on 12-06 is still 12-05 in Pacific standard time (UTC-8).
    assert credits.day(dt.datetime(2026, 12, 6, 7, 59, tzinfo=dt.timezone.utc).timestamp()) == "2026-12-05"
    # In summer Pacific is UTC-7: 06:59 UTC is the day before, 07:00 UTC the day.
    assert credits.day(dt.datetime(2026, 7, 2, 6, 59, tzinfo=dt.timezone.utc).timestamp()) == "2026-07-01"
    assert credits.day(dt.datetime(2026, 7, 2, 7, 0, tzinfo=dt.timezone.utc).timestamp()) == "2026-07-02"


def test_a_new_account_has_the_top_up():
    assert credits.balance(None, at(2026, 12, 5, 12)) == 1000


def test_the_top_up_comes_at_midnight_pacific_however_much_was_spent():
    rec = {"balance": 0, "day": "2026-12-05"}
    assert credits.balance(rec, at(2026, 12, 5, 23, 59)) == 0
    assert credits.balance(rec, at(2026, 12, 6, 0, 0)) == 1000
    assert credits.balance({"balance": 700, "day": "2026-12-01"}, at(2026, 12, 6, 9)) == 1000
    # It tops up to 1,000; it never takes away what is over it.
    assert credits.balance({"balance": 1200, "day": "2026-12-01"}, at(2026, 12, 6, 9)) == 1200


def test_a_charge():
    t = at(2026, 12, 6, 9)
    assert credits.charged(None, t) == {"balance": 900, "day": "2026-12-06"}
    assert credits.charged({"balance": 100, "day": "2026-12-06"}, t) == {"balance": 0, "day": "2026-12-06"}
    assert credits.charged({"balance": 99, "day": "2026-12-06"}, t) is None
    # Spent out yesterday: topped up before the charge, and the day moves on.
    assert credits.charged({"balance": 0, "day": "2026-12-05"}, t) == {"balance": 900, "day": "2026-12-06"}
    assert credits.short({"balance": 99, "day": "2026-12-06"}, t) == (
        "A session costs 100 credits and you have 99. Your balance tops up to 1,000 credits at midnight Pacific time.")


@pytest.mark.asyncio
async def test_the_balance_a_page_shows_is_read_not_written():
    store, now = MemoryStore(), [at(2026, 12, 5, 22)]
    c = Credits(store, clock=lambda: now[0])
    assert await c.balance("github:1") == 1000 and await store.get("credits", "github:1") is None
    await store.put("credits", "github:1", {"balance": 300, "day": "2026-12-05"})
    assert await c.balance("github:1") == 300
    now[0] = at(2026, 12, 6, 0, 1)
    assert await c.balance("github:1") == 1000
    assert await store.get("credits", "github:1") == {"balance": 300, "day": "2026-12-05"}


def test_the_day_never_goes_back():
    """Two queue requests: one reads the clock before midnight and commits
    after one that read it after midnight. The record keeps the later day,
    so the next read does not top it up a second time."""
    before, after = at(2026, 12, 5, 23, 59), at(2026, 12, 6, 0, 1)
    rec = {"balance": 300, "day": "2026-12-05"}
    rec = credits.charged(rec, after)  # after midnight: topped up, then charged
    assert rec == {"balance": 900, "day": "2026-12-06"}
    rec = credits.charged(rec, before)  # the request from before midnight, committed second
    assert rec == {"balance": 800, "day": "2026-12-06"}
    assert credits.balance(rec, at(2026, 12, 6, 0, 2)) == 800


def test_a_refund():
    # The charge undone on the record's own day.
    assert credits.refunded({"balance": 900, "day": "2026-12-06"}) == {"balance": 1000, "day": "2026-12-06"}
    # Charged at 23:59 and refunded after midnight: the next read tops up to
    # 1,000, as it would have with no charge, not to 1,100.
    rec = credits.refunded(credits.charged(None, at(2026, 12, 5, 23, 59)))
    assert rec == {"balance": 1000, "day": "2026-12-05"} and credits.balance(rec, at(2026, 12, 6, 0, 1)) == 1000
    # A balance under 1,000 left by yesterday's charges is still topped up today.
    assert credits.balance(credits.refunded({"balance": 0, "day": "2026-12-05"}), at(2026, 12, 6, 9)) == 1000
    # No record (the account's balance was deleted): nothing comes back.
    assert credits.refunded(None) is None
