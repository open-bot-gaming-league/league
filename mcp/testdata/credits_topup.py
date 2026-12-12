# credits.py as the revision before the daily log-in reward had it (the
# midnight top-up), copied from the league repo at c1e7f6fe, unchanged
# below this header. test_credits.py loads it to check that the previous
# revision, serving during a rollout or after a rollback, reads and writes
# the records the current one writes. Not imported by the server.
"""credits.py: compute credits, the balance a signed-in account spends to
queue a session (session_queue.py).

    store "credits"   per account: {balance, day}: its balance as of the
                      Pacific calendar day `day` (YYYY-MM-DD)

A session costs its size's price (SIZES: by its hands; PRICE for the
default size). At midnight Pacific every balance below
TOP_UP is topped up to TOP_UP, however much was spent. Nothing runs at
midnight: a balance is topped up when it is next read, from the day its
record was last written. An account with no record has TOP_UP. There is
no way to buy credits here, and no refund for compute a session left
unused: a session is charged
when it is queued, in the same transaction as the queue's records. A
session that never ran is given its price back (session_queue.py: a plan
Pub/Sub refused).
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable
from zoneinfo import ZoneInfo

from oauth.store import AuthStore, Record

KIND = "credits"
PRICE = 100  # credits a session of DEFAULT_SIZE hands costs
DEFAULT_SIZE = 10_000
# A session's size (the hands it aims for) and its price in credits: 10K
# for 100, 100K for 900. Its compute budget is its price at
# 1,000 credits a dollar (session_run.Runner).
SIZES = {DEFAULT_SIZE: PRICE, 100_000: 900}
TOP_UP = 1000  # credits a balance is topped up to at midnight Pacific
PACIFIC = ZoneInfo("America/Los_Angeles")


def day(at: float) -> str:
    """The Pacific calendar day of the unix time `at`."""
    return dt.datetime.fromtimestamp(at, PACIFIC).date().isoformat()


def balance(rec: Record | None, at: float) -> int:
    """The balance a credits record holds at the unix time `at`: topped up
    to TOP_UP if a midnight Pacific has passed since its day. A time from
    before its day (a request that read the clock before midnight and
    committed after one that read it after) is that day's balance."""
    if rec is None:
        return TOP_UP
    if rec["day"] < day(at):
        return max(rec["balance"], TOP_UP)
    return rec["balance"]


def _moved(rec: Record | None, at: float, change: int) -> Record:
    """rec with `change` added to its balance at `at`. Its day never goes
    back: a write with an earlier clock keeps the later day, so the next
    read does not top it up again."""
    return {"balance": balance(rec, at) + change, "day": max(day(at), rec["day"] if rec else "")}


def charged(rec: Record | None, at: float, price: int = PRICE) -> Record | None:
    """The credits record after paying `price` at the unix time `at`, or
    None if the balance is short of it (nothing is taken)."""
    if balance(rec, at) < price:
        return None
    return _moved(rec, at, -price)


def refunded(rec: Record | None, price: int = PRICE) -> Record | None:
    """The credits record after `price` is given back, for a session that
    was charged and never ran: the charge undone on the record as it is,
    on its own day (a midnight since then tops it up as it would have
    without the charge). None if there is no record (the account's
    balance was deleted): nothing to give back to."""
    if rec is None:
        return None
    return {**rec, "balance": rec["balance"] + price}


def paid(index: Record) -> int:
    """What a session's index records it was charged: its price, or PRICE
    for one filed before sessions had sizes."""
    return int(index.get("price", PRICE))


def short(rec: Record | None, at: float, price: int = PRICE) -> str:
    """What to tell an account whose balance is short of `price`."""
    return (f"A session costs {price:,} credits and you have {balance(rec, at):,}. "
            f"Your balance tops up to {TOP_UP:,} credits at midnight Pacific time.")


class Credits:
    """An account's balance as the pages show it."""

    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock

    async def balance(self, account: str) -> int:
        return balance(await self.store.get(KIND, account), self.clock())
