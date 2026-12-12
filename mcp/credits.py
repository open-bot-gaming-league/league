"""credits.py: compute credits, the balance a signed-in account spends to
queue a session (session_queue.py).

    store "credits"         per account: {balance, day}: its balance,
                            and the Pacific calendar day (YYYY-MM-DD) of
                            its last reward (or, written by the revision
                            before, its last top-up), never going back
    store "credits-reward"  per account: {rewarded}: the Pacific day it
                            was last given the daily reward, never going
                            back

The credits record keeps the shape of the revision before the reward
(the midnight top-up), which reads and rewrites it whole: that revision,
still serving during a rollout or after a rollback, reads what this one
wrote, and the reward's day is in a record it never writes, so nothing
it does loses a reward. A charge or refund here leaves `day` as it is;
only a log in's reward moves it. So an account with no reward record
can count its credits record's day as its reward day: a record from the
revision before was topped up that day, one this revision rewarded was
rewarded that day, and one first made by a program's charge holds that
day's REWARD (an account with no record holds one). The cost: on a
record whose day has passed, the revision before tops up to 1,000 as it
always did and moves the day to today, so on a day both revisions write
an account (a rollout's overlap, or after a rollback) it gets that
top-up in place of the day's reward (no reward record) or as well as it
(one from an earlier day): up to about 1,000 less or more than this
revision alone would give.

A session costs its size's price (SIZES: by its hands; PRICE for the
default size). Each Pacific calendar day a person logs in, their account
is given REWARD credits, added to what it has: unspent credits are kept,
with no cap. Logging in is a signed-in visit to the site (the league's
header asks for the balance on every page: Credits.visit); a program
token's API or MCP call is not. An account with no record holds REWARD:
it was made by its person signing in, a log in, and has spent nothing
(its record, once written, counts that as the reward of the day it is
written on). There
is no way to buy credits here, and no refund for compute a session left
unused: a session is charged when it is queued, in the same transaction
as the queue's records. A session that never ran is given its price back
(session_queue.py: a plan Pub/Sub refused).
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from zoneinfo import ZoneInfo

from oauth.store import AuthStore, Record

KIND = "credits"
REWARD_KIND = "credits-reward"
PRICE = 100  # credits a session of DEFAULT_SIZE hands costs
DEFAULT_SIZE = 10_000
# A session's size (the hands it aims for) and its price in credits: 10K
# for 100, 100K for 900. Its compute budget is its price at
# 1,000 credits a dollar (session_run.Runner).
SIZES = {DEFAULT_SIZE: PRICE, 100_000: 900}
REWARD = 1000  # credits given once each Pacific day an account's person logs in
PACIFIC = ZoneInfo("America/Los_Angeles")


def day(at: float) -> str:
    """The Pacific calendar day of the unix time `at`."""
    return dt.datetime.fromtimestamp(at, PACIFIC).date().isoformat()


def balance(rec: Record | None) -> int:
    """The balance a credits record holds; REWARD with no record."""
    return REWARD if rec is None else int(rec["balance"])


def _written(rec: Record | None, change: int, at: float) -> Record:
    """rec with `change` added to its balance at the unix time `at`: its
    day kept (a first record's, `at`'s: its REWARD is that day's)."""
    return {"balance": balance(rec) + change, "day": rec["day"] if rec else day(at)}


def rewarded_on(rec: Record | None, reward: Record | None) -> str:
    """The Pacific day an account was last given the reward, from its
    credits and reward records: the reward record's; with none, its
    credits record's day (see the module); "" with neither."""
    if reward is not None:
        return reward["rewarded"]
    return rec["day"] if rec is not None else ""


def rewarded(rec: Record | None, reward: Record | None, at: float) -> tuple[Record, Record] | None:
    """The (credits, reward) records after a log in at the unix time `at`:
    REWARD added if none was given on that Pacific day, else None (nothing
    to write). With neither record, the first log in's REWARD, written. A
    log in that read the clock before midnight and committed after one
    that read it after is not given a second reward for the day before."""
    today = day(at)
    if rec is None and reward is None:
        return _written(None, 0, at), {"rewarded": today}
    if rewarded_on(rec, reward) >= today:
        return None
    return {"balance": balance(rec) + REWARD, "day": max(rec["day"], today) if rec else today}, {"rewarded": today}


def charged(rec: Record | None, at: float, price: int = PRICE) -> Record | None:
    """The credits record after paying `price` at the unix time `at`, or
    None if the balance is short of it (nothing is taken)."""
    if balance(rec) < price:
        return None
    return _written(rec, -price, at)


def refunded(rec: Record | None, price: int = PRICE) -> Record | None:
    """The credits record after `price` is given back, for a session that
    was charged and never ran: its day kept. None if there is no record
    (the account's balance was deleted): nothing to give back to."""
    if rec is None:
        return None
    return {**rec, "balance": balance(rec) + price}


def paid(index: Record) -> int:
    """What a session's index records it was charged: its price, or PRICE
    for one filed before sessions had sizes."""
    return int(index.get("price", PRICE))


def short(rec: Record | None, price: int = PRICE) -> str:
    """What to tell an account whose balance is short of `price`."""
    return (f"A session costs {price:,} credits and you have {balance(rec):,}. "
            f"You get {REWARD:,} free credits each day you log in to the league's site (Pacific time).")


class Credits:
    """An account's balance as the pages show it, and the daily reward."""

    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock

    async def visit(self, account: str) -> int:
        """The balance of an account whose person is on the site, signed in:
        the day's reward given first if it has not been, its two records in
        one transaction. A second visit on the same day reads and writes
        nothing."""
        now = self.clock()
        keys = [(KIND, account), (REWARD_KIND, account)]
        rec, reward = await self.store.get(*keys[0]), await self.store.get(*keys[1])
        if rewarded(rec, reward, now) is None:
            return balance(rec)
        given: list[Record | None] = [None]

        def change(got):
            after = rewarded(got[keys[0]], got[keys[1]], now)
            given[0] = after[0] if after else got[keys[0]]
            return dict(zip(keys, after)) if after else None

        await self.store.transact(keys, change)
        return balance(given[0])
