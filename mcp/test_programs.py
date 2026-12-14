"""programs.py: program tokens made, shown once, kept hashed, listed,
used, revoked, capped, and rate-limited. In-process, no network."""

import asyncio
import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from oauth.store import MemoryStore
from programs import BURST, CACHE_TTL, LAST_USED_EVERY, MAX_TOKENS, PREFIX, RATE, ProgramTokens, RateLimited, TooMany

A, B = "github:4242", "google:1098765"


def test_a_token_is_shown_once_kept_hashed_and_names_its_account():
    async def go():
        store = MemoryStore()
        p = ProgramTokens(store, clock=lambda: 5000.0)
        made = await p.create(A, "  my   first  bot  ")
        token = made["token"]
        assert token.startswith(PREFIX) and len(token) > 40 and made["label"] == "my first bot"
        # Nowhere in the store in the clear: only its sha256, as a key.
        dump = repr(store._data)
        assert token not in dump and token[len(PREFIX):] not in dump
        assert hashlib.sha256(token.encode()).hexdigest() in store._data["program-tokens"]
        # Reading it back never gives the token.
        assert await p.get(A) == {"id": made["id"], "label": made["label"], "created_at": 5000, "last_used_at": None}
        assert await p.get(B) is None
        prog = await p.check(token)
        assert (prog.account, prog.id, prog.label) == (A, made["id"], made["label"])
        for bad in ("", "obgl_at_" + token[len(PREFIX):], token + "x", token[:-1], PREFIX):
            assert await p.check(bad) is None, bad

    asyncio.run(go())


def test_last_used_is_written_once_a_minute_at_most():
    async def go():
        clock = [1000.0]
        store = MemoryStore()
        p = ProgramTokens(store, clock=lambda: clock[0])
        made = await p.create(A, "bot")
        writes = []
        put = store.put

        async def counting_put(kind, key, value):
            writes.append(kind)
            await put(kind, key, value)

        store.put = counting_put
        for _ in range(500):  # a program playing as fast as its rate allows: 30 s of requests
            assert await p.check(made["token"])
            clock[0] += 0.06
        assert writes == ["program-usage"]
        assert (await p.get(A))["last_used_at"] == 1000
        clock[0] += LAST_USED_EVERY
        await p.check(made["token"])
        assert writes == ["program-usage"] * 2

    asyncio.run(go())


def test_revoke_is_immediate_and_only_for_the_owner():
    async def go():
        p = ProgramTokens(MemoryStore())
        mine, theirs = await p.create(A, "a"), await p.create(B, "b")
        assert await p.check(mine["token"])  # (writes a usage record)
        assert await p.revoke(A)
        assert await p.check(mine["token"]) is None and await p.get(A) is None
        assert not await p.revoke(A)
        assert await p.check(theirs["token"])  # B's is B's
        assert await p.store.get("program-usage", mine["id"]) is None

    asyncio.run(go())


def test_one_token_an_account_regenerated_or_revoked():
    async def go():
        p = ProgramTokens(MemoryStore())
        first = await p.create(A, "bot")
        with pytest.raises(TooMany):
            await p.create(A, "another")
        assert MAX_TOKENS == 1 and (await p.get(A))["id"] == first["id"]
        await p.create(B, "another account's")  # each account its own
        new = await p.regenerate(A)
        assert new["token"] != first["token"] and new["label"] == "bot"
        assert await p.check(first["token"]) is None and (await p.check(new["token"])).id == new["id"]
        assert (await p.get(A))["id"] == new["id"]
        assert len(p.store._data["program-tokens"]) == 2  # A's new one and B's: the old is gone
        assert await p.revoke(A)
        again = await p.create(A, "")
        assert again["label"] == "my bot"  # an empty label gets one
        assert (await p.regenerate(A, "renamed"))["label"] == "renamed"

    asyncio.run(go())


def test_the_rate_limit_lets_a_burst_through_then_the_rate():
    async def go():
        clock = [0.0]
        p = ProgramTokens(MemoryStore(), clock=lambda: clock[0])
        fast, slow = (await p.create(A, "fast"))["token"], (await p.create(B, "slow"))["token"]

        async def gets_through(token):
            try:
                return await p.check(token) is not None
            except RateLimited:
                return False

        assert [await gets_through(fast) for _ in range(int(BURST))] == [True] * int(BURST)
        with pytest.raises(RateLimited) as over:
            await p.check(fast)
        assert 0 < over.value.wait <= 1 / RATE
        assert await gets_through(slow)  # each token its own bucket
        clock[0] += 1  # a second later: RATE more
        assert sum([await gets_through(fast) for _ in range(int(RATE) + 5)]) == int(RATE)

    asyncio.run(go())


class CountingStore(MemoryStore):
    """A store that counts its reads, by kind."""

    def __init__(self):
        super().__init__()
        self.reads = {}

    async def get(self, kind, key):
        self.reads[kind] = self.reads.get(kind, 0) + 1
        return await super().get(kind, key)


def test_lookups_are_cached_and_unknown_tokens_are_limited_before_any_read():
    async def go():
        clock = [0.0]
        store = CountingStore()
        p = ProgramTokens(store, clock=lambda: clock[0])
        made = await p.create(A, "bot")
        store.reads.clear()
        unknown = PREFIX + "made-up-and-never-issued"
        # Requests with one unknown token: one read per CACHE_TTL, and over the rate, none.
        answered = 0
        for _ in range(200):
            try:
                assert await p.check(unknown) is None
                answered += 1
            except RateLimited:
                pass
            clock[0] += 0.01  # 100 a second: well over the rate
        assert store.reads.get("program-tokens") == 1 and answered < 200, (store.reads, answered)
        clock[0] += CACHE_TTL
        assert await p.check(unknown) is None and store.reads["program-tokens"] == 2
        # A real token: one read for many requests, then revoke works at once.
        store.reads.clear()
        for _ in range(30):
            assert (await p.check(made["token"])).id == made["id"]
            clock[0] += 0.1
        assert store.reads.get("program-tokens") == 1, store.reads
        assert await p.revoke(A)
        assert await p.check(made["token"]) is None

    asyncio.run(go())


# ---- two instances at once -------------------------------------------------------------------------


@pytest.fixture(params=["memory", "firestore"])
def slow_store(request):
    """A store whose reads take a moment, as Firestore's do over the network (another instance may
    write meanwhile): memory, or Firestore when an emulator is up."""
    from conftest import _site_store
    store = _site_store(request.param)
    get = store.get

    async def slow_get(kind, key):
        got = await get(kind, key)
        await asyncio.sleep(0.02)
        return got

    store.get = slow_get
    return store


async def _refused(store, made):
    """Each token made, checked by an instance that never saw it: all refused."""
    fresh = ProgramTokens(store)
    return [await fresh.check(m["token"]) is None for m in made]


def test_two_instances_making_a_token_at_once_make_one_and_its_owner_can_revoke_it(slow_store):
    async def go():
        one, two = ProgramTokens(slow_store), ProgramTokens(slow_store)
        got = await asyncio.gather(one.create(A, "a"), two.create(A, "b"), return_exceptions=True)
        made = [g for g in got if isinstance(g, dict)]
        assert len(made) == 1 and sum(isinstance(g, TooMany) for g in got) == 1, got
        assert (await ProgramTokens(slow_store).get(A))["id"] == made[0]["id"]
        assert await ProgramTokens(slow_store).revoke(A)
        assert await _refused(slow_store, made) == [True]

    asyncio.run(go())


def test_two_instances_regenerating_at_once_leave_one_token_and_revoke_ends_every_one(slow_store):
    async def go():
        first = await ProgramTokens(slow_store).create(A, "bot")
        one, two = ProgramTokens(slow_store), ProgramTokens(slow_store)
        made = list(await asyncio.gather(one.regenerate(A), two.regenerate(A)))
        # One of the two is the account's token, the only one the store accepts.
        now = (await ProgramTokens(slow_store).get(A))["id"]
        assert now in [m["id"] for m in made] and all(m["label"] == "bot" for m in made), made
        assert await _refused(slow_store, [first, *made]) == [True] + [m["id"] != now for m in made]
        assert await ProgramTokens(slow_store).revoke(A)
        assert await _refused(slow_store, [first, *made]) == [True, True, True]

    asyncio.run(go())


def test_a_revoke_and_a_make_at_once_on_two_instances_leave_nothing_the_owner_cannot_revoke(slow_store):
    async def go():
        first = await ProgramTokens(slow_store).create(A, "bot")
        one, two = ProgramTokens(slow_store), ProgramTokens(slow_store)
        got = await asyncio.gather(one.revoke(A), two.regenerate(A), return_exceptions=True)
        made = [first] + [g for g in got if isinstance(g, dict)]
        assert not [g for g in got if isinstance(g, BaseException)], got
        await ProgramTokens(slow_store).revoke(A)
        assert await ProgramTokens(slow_store).get(A) is None
        assert all(await _refused(slow_store, made)), made

    asyncio.run(go())


def test_a_change_that_committed_returns_its_token_when_the_old_records_cannot_be_deleted(slow_store, caplog):
    """The transaction marks the old token; the deletes after it fail (the store is unreachable): the change
    still returns its new token, the caller's only copy, and the old one, left marked, is refused."""
    async def go():
        p = ProgramTokens(slow_store)
        first = await p.create(A, "bot")
        real = slow_store.delete

        async def failing_delete(kind, key):
            raise RuntimeError("the store is unreachable")

        slow_store.delete = failing_delete
        made = await p.regenerate(A)
        slow_store.delete = real
        assert made["token"].startswith(PREFIX) and made["label"] == "bot"
        left = await slow_store.get("program-tokens", hashlib.sha256(first["token"].encode()).hexdigest())
        assert left is not None and left.get("revoked") is True and left["account"] == A, left
        fresh = ProgramTokens(slow_store)
        assert await fresh.check(first["token"]) is None
        assert (await fresh.check(made["token"])).id == made["id"]
        assert (await fresh.get(A))["id"] == made["id"]
        slow_store.delete = failing_delete
        assert await p.revoke(A)  # a revoke the same
        slow_store.delete = real
        assert await ProgramTokens(slow_store).check(made["token"]) is None
        assert sum("its records were not deleted" in r.getMessage() for r in caplog.records) == 2

    asyncio.run(go())
