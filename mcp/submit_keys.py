"""Submit keys: a short-lived bearer key the New Bot Version dialog mints
for a signed-in coach to paste into their coding agent's prompt, so the
agent can submit that coach's next bot version, and nothing else, without
the coach making a program token first (programs.py).

    submit-keys   sha256(key) -> {account, created_at, use_until, expires_at[, spent_at, version]}

A key (`obgl_sk_` + 256 random bits) is shown once, in the answer that
mints it, and stored only as its sha256. What it may do (account_web.py's
caller with submit=True, bot_web.py): start a submission, upload it,
finalize it and read it, on the bot submission routes only, as its
account; and read only the submissions it started. Every other route of
the league's API refuses it (403), and so does every page.

It submits until use_until (LIFE after it is minted) and until a version
it submitted is filed: that spends it (bots.py, in the transaction that
files the version). A submission the check rejects does not spend it, so
the agent can fix the bot and submit again. Spent or past use_until, it
still reads the submissions it started until expires_at (READ_FOR after
it is minted), so an agent waiting on a check finalized near the end of
the hour hears how it went; after that it is no key at all (Firestore's TTL
policy on expires_at removes the record, CLOUDRUN.md).

Minting: each mint is one record, at most BURST at once per account and
then one every 1/RATE seconds (an in-process bucket: one Cloud Run
instance), so a page reloaded in a loop writes no more than that.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from oauth.store import AuthStore

KIND = "submit-keys"
PREFIX = "obgl_sk_"
LIFE = 3600  # seconds a key submits for
READ_FOR = 2 * 3600  # seconds a key reads the submissions it started
RATE, BURST = 1 / 30, 20.0  # mints a second per account, on average; at once
MAX_TRACKED = 10_000  # accounts' buckets kept before the full ones are dropped


def key_of(token: str) -> str:
    """A key's record key: its sha256."""
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class SubmitKey:
    """A submit key, as a request presents it (`key`: its sha256)."""

    account: str
    key: str


class TooFast(Exception):
    """An account minting keys faster than RATE; `wait`: seconds until the next."""

    def __init__(self, wait: float):
        super().__init__(f"too many submit keys at once: wait {wait:.0f} s")
        self.wait = wait


def unusable(record: Mapping | None, now: float) -> str | None:
    """Why a key's record may not submit now, in words for the coach's
    agent; None if it may."""
    if record is None or record["expires_at"] <= now:
        return "that submit key has expired"
    if "spent_at" in record:
        return f"that submit key was used: it filed version {record['version']}"
    if record["use_until"] <= now:
        return "that submit key has expired"
    return None


SPENT_AGAIN = "this submit key already filed a version"


def spent(record: Mapping, version: int, now: float) -> dict:
    """The key's record once a version it submitted is filed."""
    return {**record, "spent_at": int(now), "version": version}


class SubmitKeys:
    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self.clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}  # account -> (mints left, at)

    async def mint(self, account: str) -> dict:
        """A new key for the account: {key, use_until}. The only time the
        key is ever returned. TooFast past the account's rate."""
        now = self.clock()
        wait = self._take(account, now)
        if wait:
            raise TooFast(wait)
        token = PREFIX + secrets.token_urlsafe(32)
        at = int(now)
        await self.store.put(KIND, key_of(token), {"account": account, "created_at": at,
                                                   "use_until": at + LIFE, "expires_at": at + READ_FOR})
        return {"key": token, "use_until": at + LIFE}

    async def check(self, token: str) -> SubmitKey | None:
        """The key a bearer token is, while it may still read (before its
        expires_at), or None. Read fresh every time (no cache): whether it
        is spent is decided where it is used, in the store's transactions."""
        if not token.startswith(PREFIX):
            return None
        key = key_of(token)
        record = await self.store.get(KIND, key)
        if record is None or record["expires_at"] <= self.clock():
            return None
        return SubmitKey(record["account"], key)

    def _take(self, account: str, now: float) -> float:
        if len(self._buckets) >= MAX_TRACKED:  # full buckets are the same as none
            self._buckets = {a: v for a, v in self._buckets.items() if v[0] + (now - v[1]) * RATE < BURST}
        left, at = self._buckets.get(account, (BURST, now))
        left = min(BURST, left + (now - at) * RATE)
        if left < 1:
            self._buckets[account] = (left, now)
            return (1 - left) / RATE
        self._buckets[account] = (left - 1, now)
        return 0.0
