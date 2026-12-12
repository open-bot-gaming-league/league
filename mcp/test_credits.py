"""credits.py: a balance kept with no cap, the daily log-in reward, a
session's charge, and records the revision before (the midnight top-up)
can read."""

import datetime as dt
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import credits
from credits import PACIFIC, Credits
from oauth.store import MemoryStore


def at(y, mo, d, h, mi=0):
    """A unix time given as Pacific wall-clock time."""
    return dt.datetime(y, mo, d, h, mi, tzinfo=PACIFIC).timestamp()


def rec(balance, day):
    return {"balance": balance, "day": day}


def won(day):
    return {"rewarded": day}


def test_the_day_is_pacific():
    assert credits.day(at(2026, 12, 5, 23, 59)) == "2026-12-05"
    assert credits.day(at(2026, 12, 6, 0, 0)) == "2026-12-06"
    # 07:59 UTC on 12-06 is still 12-05 in Pacific standard time (UTC-8).
    assert credits.day(dt.datetime(2026, 12, 6, 7, 59, tzinfo=dt.timezone.utc).timestamp()) == "2026-12-05"
    # In summer Pacific is UTC-7: 06:59 UTC is the day before, 07:00 UTC the day.
    assert credits.day(dt.datetime(2026, 7, 2, 6, 59, tzinfo=dt.timezone.utc).timestamp()) == "2026-07-01"
    assert credits.day(dt.datetime(2026, 7, 2, 7, 0, tzinfo=dt.timezone.utc).timestamp()) == "2026-07-02"


def test_a_new_account_holds_its_first_log_in_s_reward():
    """An account is made by its person signing in: with no record it
    holds one REWARD, counted as the reward of the day its first record
    is written on, so that day gives no second one."""
    assert credits.balance(None) == 1000
    r, w = credits.rewarded(None, None, at(2026, 12, 5, 12))
    assert (r, w) == (rec(1000, "2026-12-05"), won("2026-12-05"))
    assert credits.rewarded(r, w, at(2026, 12, 5, 13)) is None
    # A program's charge first (no log in): the same day gives nothing, the next 1,000.
    r = credits.charged(None, at(2026, 12, 5, 12))
    assert r == rec(900, "2026-12-05") and credits.rewarded(r, None, at(2026, 12, 5, 13)) is None
    assert credits.rewarded(r, None, at(2026, 12, 6, 9)) == (rec(1900, "2026-12-06"), won("2026-12-06"))


def test_the_reward_comes_once_a_pacific_day_and_is_banked():
    r, w = credits.rewarded(None, None, at(2026, 12, 5, 9))
    assert credits.rewarded(r, w, at(2026, 12, 5, 23, 59)) is None  # once a day
    r, w = credits.rewarded(r, w, at(2026, 12, 6, 0, 0))  # the next Pacific day: added to what is left, no cap
    assert (r, w) == (rec(2000, "2026-12-06"), won("2026-12-06"))
    assert credits.rewarded(rec(5000, "2026-12-06"), won("2026-12-01"), at(2026, 12, 6, 9))[0] == rec(6000, "2026-12-06")
    # No midnight top-up: a balance spent out stays spent until a log in.
    assert credits.balance(rec(0, "2026-12-01")) == 0


def test_a_charge_or_refund_never_touches_the_reward_day():
    """The reward's day is the reward record's alone: a charge the same
    day as the last reward, or the day after, leaves the next day's
    reward due."""
    r, w = rec(500, "2026-12-11"), won("2026-12-11")
    r = credits.charged(r, at(2026, 12, 12, 9))
    assert r == rec(400, "2026-12-11")
    assert credits.rewarded(r, w, at(2026, 12, 12, 10)) == (rec(1400, "2026-12-12"), won("2026-12-12"))


def test_a_charge_on_a_record_from_the_top_up_revision_keeps_its_reward_due():
    """The sequence, one revision: a top-up record from yesterday and
    no reward record, a program's charge today, then a log in. The charge
    leaves the day, so the log in is given today's reward, as when the
    log in comes first."""
    t = at(2026, 12, 12, 9)
    charge_first = credits.rewarded(credits.charged(rec(500, "2026-12-11"), t), None, at(2026, 12, 12, 10))
    assert charge_first == (rec(1400, "2026-12-12"), won("2026-12-12"))
    r, w = credits.rewarded(rec(500, "2026-12-11"), None, t)
    assert credits.charged(r, at(2026, 12, 12, 10))["balance"] == charge_first[0]["balance"]


def test_a_record_from_the_top_up_revision():
    """A record the revision before wrote, with no reward record, counts
    its day as its reward day (it was topped up that day)."""
    old = rec(300, "2026-12-12")
    assert credits.balance(old) == 300
    assert credits.rewarded(old, None, at(2026, 12, 12, 15)) is None
    assert credits.rewarded(old, None, at(2026, 12, 13, 8)) == (rec(1300, "2026-12-13"), won("2026-12-13"))
    assert credits.refunded(old) == rec(400, "2026-12-12")


def _previous_revision():
    """credits.py as the revision before this one had it (the midnight
    top-up): testdata/credits_topup.py, a copy, as a module."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "testdata", "credits_topup.py")
    m = types.ModuleType("credits_topup")
    with open(path, encoding="utf-8") as f:
        exec(compile(f.read(), path, "exec"), m.__dict__)
    assert m.TOP_UP == 1000
    return m


def test_the_revision_before_reads_what_this_one_writes():
    """During a rollout, or after a rollback, the top-up revision reads
    and writes the credits records this one wrote: every field it reads
    is there, it reads the balance this one does on a record of today
    (on one whose day has passed, its top-up), and what it writes back
    this one reads."""
    old = _previous_revision()
    t = at(2026, 12, 12, 15)
    for r in (credits.rewarded(None, None, t)[0], credits.charged(rec(500, "2026-12-12"), t),
              credits.rewarded(rec(0, "2026-12-01"), won("2026-12-01"), t)[0], credits.refunded(rec(100, "2026-12-12")),
              credits.charged(rec(500, "2026-12-01"), t)):
        want = r["balance"] if r["day"] == "2026-12-12" else max(r["balance"], 1000)
        assert old.balance(r, t) == want, r
        back = old.charged(r, t)
        assert back == rec(want - 100, "2026-12-12") and credits.balance(back) == back["balance"], back


def test_a_day_the_revision_before_writes_gets_its_top_up():
    """During a rollout's overlap (or after a rollback) both revisions may
    write one account on a day. The revision before tops a record whose
    day has passed up to 1,000, as it always did, and moves its day to
    today. So that day the account gets the old top-up in place of the
    new reward (no reward record: the moved day reads as rewarded), or as
    well as it (a reward record from an earlier day): up to about 1,000
    less or more than with this revision alone. Accepted as the window's
    variance; nothing here makes it exact."""
    old, t, later = _previous_revision(), at(2026, 12, 12, 9), at(2026, 12, 12, 10)
    alone = credits.rewarded(credits.charged(credits.charged(rec(500, "2026-12-11"), t), t), None, later)
    assert alone == (rec(1300, "2026-12-12"), won("2026-12-12"))
    # No reward record: the top-up in place of the reward (two charges).
    r = old.charged(credits.charged(rec(500, "2026-12-11"), t), t)
    assert r == rec(900, "2026-12-12") and credits.rewarded(r, None, later) is None
    # A reward record from yesterday: the top-up and the reward.
    assert credits.rewarded(r, won("2026-12-11"), later) == (rec(1900, "2026-12-12"), won("2026-12-12"))


def test_a_charge():
    t = at(2026, 12, 7, 9)
    r = rec(1000, "2026-12-06")
    assert credits.charged(r, t) == rec(900, "2026-12-06")  # a charge leaves the day
    assert credits.charged(rec(100, "2026-12-06"), t)["balance"] == 0
    assert credits.charged(rec(99, "2026-12-06"), t) is None
    assert credits.charged(r, t, 900)["balance"] == 100
    assert credits.charged(r, t, 1001) is None
    assert credits.short(rec(99, "2026-12-06")) == (
        "A session costs 100 credits and you have 99. "
        "You get 1,000 free credits each day you log in to the league's site (Pacific time).")


@pytest.mark.asyncio
async def test_a_visit_gives_the_day_s_reward_once():
    store, now = MemoryStore(), [at(2026, 12, 5, 22)]
    c = Credits(store, clock=lambda: now[0])
    assert await c.visit("github:1") == 1000  # the first log in: its one reward, written
    assert await store.get("credits", "github:1") == rec(1000, "2026-12-05")
    assert await store.get("credits-reward", "github:1") == won("2026-12-05")
    assert await c.visit("github:1") == 1000
    await store.put("credits", "github:1", rec(300, "2026-12-05"))  # spent 700
    assert await c.visit("github:1") == 300  # the same day: read, nothing given
    now[0] = at(2026, 12, 6, 0, 1)
    assert await c.visit("github:1") == 1300
    assert await c.visit("github:1") == 1300
    assert await store.get("credits-reward", "github:1") == won("2026-12-06")


def test_the_days_never_go_back():
    """A log in that read the clock before midnight and commits after one
    that read it after: the later days are kept and the earlier gives
    nothing."""
    before, after = at(2026, 12, 5, 23, 59), at(2026, 12, 6, 0, 1)
    r, w = credits.rewarded(rec(0, "2026-12-04"), won("2026-12-04"), after)
    assert (r, w) == (rec(1000, "2026-12-06"), won("2026-12-06"))
    assert credits.rewarded(r, w, before) is None
    assert credits.charged(r, before) == rec(900, "2026-12-06")


def test_a_refund():
    assert credits.refunded(rec(900, "2026-12-06")) == rec(1000, "2026-12-06")
    # No record (the account's balance was deleted): nothing comes back.
    assert credits.refunded(None) is None
