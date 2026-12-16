"""The web keeps each account's six-seat table (ring_web.py over
live_tables.py), with a scripted ring table client: what the web sends the
ring table and what it keeps, for the paths the real two-instance test
(test_ring_restore.py) can't reach: a busy instance, a coach's version
given to a chair, a kept table seating a version that is not the account's.

    python -m pytest mcp/test_ring_keep.py -q
"""

import asyncio
import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import live_tables as lt
from account_web import ApiError
from oauth.store import Contended, MemoryStore
from ring_web import RingWeb
from session_queue import data_sha
from table_client import Answer, TableError
from test_live_tables import A, MOD, Bots, Files, snap, versions


class Script:
    """A ring table client that answers from a list of (status or Answer),
    and records each call."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def call(self, method, path, *, query=None, body=None, cookie=None):
        self.calls.append((method, path, query, body, cookie))
        a = self.answers.pop(0)
        if isinstance(a, TableError):
            raise a
        return a


SEATS_VERSIONS = {"seats": 6, "versions": True}  # the ring table service's api/info


def ring(client, bots=None, store=None):
    store = store or MemoryStore()
    return RingWeb(None, client, lt.LiveTables(store), lt.RingVersions(bots)), store


def state(**extra):
    return {"table": "feedfacefeedface", "hand": 1, **extra}


def test_the_snapshot_is_taken_off_and_kept_with_the_services_cookie():
    c = Script(Answer(state(snapshot=snap(1)), ["GAESA=a; Path=/"]), Answer(state(), []))
    rw, store = ring(c)
    s = asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert "snapshot" not in s and s["table"] == "feedfacefeedface"
    kept = asyncio.run(rw.live.get(A))
    assert (kept["seq"], kept["cookie"]) == (1, "GAESA=a")
    asyncio.run(rw.play(A, "GET", "state"))
    assert c.calls[-1][4] == "GAESA=a"  # the table's calls carry its cookie


def test_a_busy_instance_is_asked_once_more_with_no_cookie():
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, snap(1), new=True, cookie="GAESA=a"))
    busy = TableError(503, "full", busy=True)
    c = Script(busy, Answer(state(), ["GAESA=b"]))
    rw, _ = ring(c, store=store)
    asyncio.run(rw.play(A, "GET", "state"))
    assert [x[4] for x in c.calls] == ["GAESA=a", None]
    assert asyncio.run(rw.live.get(A))["cookie"] == "GAESA=b"
    c = Script(busy, busy)
    rw, _ = ring(c, store=store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "GET", "state"))
    assert e.value.status == 503 and len(c.calls) == 2


def test_a_visitors_table_given_while_the_account_opened_one_is_given_back():
    """hand_over races another tab: the account had no table when it
    looked, and has one by the time the given table would be kept. The
    account's stays kept; the given one goes back to the visitor."""
    from visitors import Visitor
    tab = MemoryStore()  # the other tab's table, as it would be kept
    asyncio.run(lt.LiveTables(tab).save(A, snap(1), new=True, cookie="mine"))
    store = MemoryStore()
    live = lt.LiveTables(store)
    given = snap(1, "fedcba9876543210", table="0123456789abcdef")

    class Racing(Script):
        def call(self, method, path, *, query=None, body=None, cookie=None):
            if path == "api/give" and body["to"] == A:  # meanwhile, the other tab's table is kept
                store._data.setdefault(lt.KIND, {}).update(copy.deepcopy(tab._data[lt.KIND]))
            return super().call(method, path, query=query, body=body, cookie=cookie)

    c = Racing(Answer(state(table="0123456789abcdef", snapshot=given), []), Answer(state(), []))
    rw = RingWeb(None, c, live, lt.RingVersions(None))
    v = Visitor("ab" * 16, "GAESA=v")
    asyncio.run(rw.hand_over(A, v))
    assert [(x[1], x[3]) for x in c.calls] == [
        ("api/give", {"owner": v.owner, "to": A, "replace": False}),
        ("api/give", {"table": "0123456789abcdef", "owner": A, "to": v.owner})]
    kept = asyncio.run(live.get(A))
    assert (kept["table"], kept["cookie"]) == ("feedfacefeedface", "mine")

def test_info_names_the_kept_table_where_the_instance_has_none():
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, snap(1), new=True, cookie=None))
    rw, _ = ring(Script(Answer({"seats": 6}, [])), store=store)
    assert asyncio.run(rw.play(A, "GET", "info"))["mine"] == "feedfacefeedface"


def test_a_chair_given_to_a_version_carries_the_webs_version_and_never_the_clients():
    files = Files()
    c = Script(Answer(SEATS_VERSIONS, []), Answer(state(), []), Answer(state(), []))
    rw, _ = ring(c, Bots(versions(), files))
    evil = {"name": "Mine", "version": 3, "files": {"module": "https://evil.example/x", "native": "https://evil.example/n"}}
    with pytest.raises(ApiError) as e:  # a version with anything but its name and number is refused
        asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "version", "version": evil}, table="feedfacefeedface"))
    assert e.value.status == 400 and c.calls == []
    asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "version", "version": {"name": "Mine", "version": 3}},
                        table="feedfacefeedface"))
    sent = c.calls[-1][3]["version"]
    assert sent["name"] == "Mine v3" and sent["module"] == MOD and sent["files"]["module"].startswith("https://storage.example/")
    asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "bot", "Version": evil}, table="feedfacefeedface"))
    assert not {k.casefold() for k in c.calls[-1][3]} & {"version"}  # dropped from any other chair, however spelt
    for n, why in ((1, "six-seat"), (9, "no version")):
        with pytest.raises(ApiError, match=why):
            asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "version", "version": {"name": "Mine", "version": n}}))
    rw, _ = ring(Script(Answer(SEATS_VERSIONS, [])), None)
    with pytest.raises(ApiError, match="keeps no bots"):
        asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "version", "version": {"name": "Mine", "version": 3}}))


def test_a_ring_table_that_seats_no_versions_is_not_given_one_and_nothing_is_signed():
    """The ring table in this server's own container (no -snapshots) seats
    no version: the web refuses a chair given one (404) before signing for
    its files, and asks api/info only once it says it does."""
    files = Files()
    c = Script(Answer({"seats": 6}, []))
    rw, _ = ring(c, Bots(versions(), files))
    with pytest.raises(ApiError, match="seats no versions") as e:
        asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "version", "version": {"name": "Mine", "version": 3}},
                            table="feedfacefeedface"))
    assert e.value.status == 404 and files.signed == [] and [x[1] for x in c.calls] == ["api/info"]
    c = Script(Answer(SEATS_VERSIONS, []), Answer(state(), []), Answer(state(), []))
    rw, _ = ring(c, Bots(versions(), files))
    for _ in range(2):
        asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "version", "version": {"name": "Mine", "version": 3}},
                            table="feedfacefeedface"))
    assert [x[1] for x in c.calls] == ["api/info", "api/chair", "api/chair"] and files.signed


def test_a_kept_table_is_restored_with_fresh_urls_and_the_call_made_again():
    files = Files()
    s1 = snap(1)
    mine = {"name": "Mine v3", "module": MOD, "data": data_sha(versions()[A][0]["files"]), "peak": 1 << 20}
    s1["players"][3] = {"name": "Mine v3", "version": mine}
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, s1, new=True, cookie="GAESA=a"))
    c = Script(TableError(404, "no table"), Answer(state(), ["GAESA=b"]), Answer(state(snapshot=snap(2, "fedcba9876543210", 1)), []))
    rw, _ = ring(c, Bots(versions(), files), store)
    asyncio.run(rw.play(A, "POST", "next", {"hand": 1}, table="feedfacefeedface"))
    assert [x[1] for x in c.calls] == ["api/next", "api/restore", "api/next"]
    restore = c.calls[1][3]
    assert restore["snapshot"] == s1 and [v["name"] for v in restore["versions"]] == ["Mine v3"]
    assert c.calls[2][4] == "GAESA=b"  # asked again where it was restored
    kept = asyncio.run(rw.live.get(A))
    assert (kept["copy"], kept["seq"]) == ("fedcba9876543210", 2)


def test_a_kept_table_seating_another_accounts_version_is_not_restored_and_its_404_stands():
    s1 = snap(1)
    s1["players"][3] = {"name": "Theirs v1", "version": {"name": "Theirs v1", "module": "9" * 64, "peak": 1 << 20}}
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, s1, new=True, cookie=None))
    files = Files()
    c = Script(TableError(404, "no table"))
    rw, _ = ring(c, Bots(versions(), files), store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "GET", "state"))
    assert e.value.status == 404 and [x[1] for x in c.calls] == ["api/state"] and files.signed == []


def test_a_change_to_a_copy_not_kept_drops_that_copy_and_is_made_again_on_the_kept_one():
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, snap(5, "1111111111111111", 0), new=False, cookie="GAESA=kept"))
    stale = snap(5, "2222222222222222", 2)  # another copy's change from 4: not made from the kept table
    c = Script(Answer(state(snapshot=stale), ["GAESA=stale"]), Answer({"dropped": True}, []),
               TableError(404, "no table"), Answer(state(), []), Answer(state(snapshot=snap(6, "3333333333333333", 5)), []))
    rw, _ = ring(c, None, store)
    asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "bot"}, table="feedfacefeedface"))
    assert [x[1] for x in c.calls] == ["api/chair", "api/drop", "api/chair", "api/restore", "api/chair"]
    assert c.calls[1][3] == {"table": "feedfacefeedface", "copy": "2222222222222222", "owner": A}
    assert c.calls[1][4] == "GAESA=stale"
    assert c.calls[2][4] == "GAESA=kept"
    assert asyncio.run(rw.live.get(A))["seq"] == 6
    # Refused again after the drop: the caller is told, nothing more.
    c = Script(Answer(state(snapshot=stale), []), Answer({"dropped": True}, []), Answer(state(snapshot=stale), []))
    rw, _ = ring(c, None, store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "bot"}, table="feedfacefeedface"))
    assert e.value.status == 409


def test_a_snapshot_not_kept_is_never_answered_as_done_and_its_copy_is_dropped():
    """A snapshot the web refuses (here another account's) is not kept, so
    the change it holds would last only as long as that copy: the copy is
    dropped and the caller hears the change didn't happen, with no
    snapshot in what it hears."""
    bad = snap(1, owner="github:2")
    c = Script(Answer(state(snapshot=bad), ["GAESA=here"]), Answer({"dropped": True}, []))
    rw, store = ring(c)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert e.value.status == 503 and "seed" not in str(e.value) and asyncio.run(rw.live.get(A)) is None
    assert [x[1] for x in c.calls] == ["api/new", "api/drop"]
    assert c.calls[1][3] == {"table": bad["table"], "copy": bad["copy"], "owner": A} and c.calls[1][4] == "GAESA=here"
    # A kept table stays as it was when a later change's snapshot is refused.
    asyncio.run(lt.LiveTables(store).save(A, snap(5, "1111111111111111", 0), new=False, cookie="GAESA=kept"))
    big = snap(6, "1111111111111111", 0)
    big["names"] = [f"n{i}" for i in range(65)]
    c = Script(Answer(state(snapshot=big), []), Answer({"dropped": True}, []))
    rw, _ = ring(c, None, store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "POST", "chair", {"chair": 2, "to": "bot"}, table="feedfacefeedface"))
    assert e.value.status == 503 and [x[1] for x in c.calls] == ["api/chair", "api/drop"]
    assert asyncio.run(rw.live.get(A))["seq"] == 5


class Contending(lt.LiveTables):
    """A store whose snapshot saves stay contended past TRANSACT_DEADLINE:
    Contended, and nothing committed."""

    async def save(self, *args, **kwargs):
        raise Contended("a transaction over 2 records still contended after 30 s (3 runs): nothing written")


def test_a_snapshot_save_still_contended_is_never_answered_as_done_and_its_copy_is_dropped():
    """Contended, as Refused: the save did not commit, so the change would
    last only as long as the ring's copy. The copy goes, and the caller
    hears the change didn't happen (503), not a server error."""
    c = Script(Answer(state(snapshot=snap(1)), ["GAESA=here"]), Answer({"dropped": True}, []))
    rw = RingWeb(None, c, Contending(MemoryStore()), lt.RingVersions(None))
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert e.value.status == 503 and [x[1] for x in c.calls] == ["api/new", "api/drop"]


def test_a_visitors_table_whose_save_stays_contended_is_given_back():
    """hand_over: the given table's save stays contended (not committed),
    so the table goes back to the visitor rather than staying with an
    account that doesn't keep it."""
    from visitors import Visitor
    given = snap(1, "fedcba9876543210", table="0123456789abcdef")
    c = Script(Answer(state(table="0123456789abcdef", snapshot=given), []), Answer(state(), []))
    rw = RingWeb(None, c, Contending(MemoryStore()), lt.RingVersions(None))
    v = Visitor("ab" * 16, "GAESA=v")
    asyncio.run(rw.hand_over(A, v))
    assert [(x[1], x[3]) for x in c.calls] == [
        ("api/give", {"owner": v.owner, "to": A, "replace": False}),
        ("api/give", {"table": "0123456789abcdef", "owner": A, "to": v.owner})]


class Unsure(MemoryStore):
    """A store whose next `fail` transactions raise an error that leaves
    it unknown whether they committed: `after` the commit, or before it."""

    def __init__(self, fail=1, after=True):
        super().__init__()
        self.fail, self.after, self.commits = fail, after, 0

    async def transact(self, keys, change):
        if self.fail and not self.after:
            self.fail -= 1
            raise RuntimeError("the store's answer was lost (a test)")
        got = await super().transact(keys, change)
        self.commits += bool(got)  # transactions that wrote
        if self.fail:
            self.fail -= 1
            raise RuntimeError("the store's answer was lost after the commit (a test)")
        return got


def test_a_save_that_committed_before_its_error_is_answered_as_done_and_not_saved_again():
    store = Unsure(after=True)
    c = Script(Answer(state(snapshot=snap(1)), ["GAESA=a"]))
    rw, _ = ring(c, store=store)
    s = asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert s["table"] == "feedfacefeedface" and [x[1] for x in c.calls] == ["api/new"]  # no drop
    assert store.commits == 1 and asyncio.run(rw.live.get(A))["seq"] == 1


def test_a_save_that_failed_before_committing_is_saved_once_more():
    store = Unsure(after=False)
    c = Script(Answer(state(snapshot=snap(1)), ["GAESA=a"]))
    rw, _ = ring(c, store=store)
    s = asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert s["table"] == "feedfacefeedface" and [x[1] for x in c.calls] == ["api/new"]
    assert store.commits == 1 and asyncio.run(rw.live.get(A))["seq"] == 1


def test_a_save_unknown_twice_is_answered_as_not_confirmed_and_nothing_is_undone():
    """Both tries fail with no word whether they committed: the caller
    hears it isn't known (503), and the ring's copy stays (it may be the
    kept table's); the next change on that copy saves past either."""
    store = Unsure(fail=2, after=False)
    c = Script(Answer(state(snapshot=snap(1)), ["GAESA=here"]), Answer(state(snapshot=snap(2)), ["GAESA=here"]))
    rw, _ = ring(c, store=store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert e.value.status == 503 and "confirm" in str(e.value) and [x[1] for x in c.calls] == ["api/new"]
    asyncio.run(rw.play(A, "POST", "act", {"kind": 1}, table="feedfacefeedface"))
    assert asyncio.run(rw.live.get(A))["seq"] == 2


def test_a_save_again_never_replaces_a_newer_state_of_its_copy():
    """The save commits seq 1 of a new table, its answer is lost, and seq 2
    of the same copy is kept before it is saved again: seq 2 stays (the
    save again is conditional; it is not a save of a new table twice)."""
    class Racing(Unsure):
        async def transact(self, keys, change):
            got = await MemoryStore.transact(self, keys, change)
            self.commits += bool(got)
            if self.fail:
                self.fail = 0
                self._data[lt.KIND][A] = {**self._data[lt.KIND][A], "seq": 2}
                raise RuntimeError("the answer was lost after the commit (a test)")
            return got

    store = Racing(fail=1)
    live = lt.LiveTables(store)
    rw = RingWeb(None, Script(), live, lt.RingVersions(None))
    assert asyncio.run(rw._keep(A, snap(1), new=True, cookie=None)) == lt.SAVE
    assert asyncio.run(live.get(A))["seq"] == 2 and store.commits == 1  # the save again wrote nothing


def test_a_save_that_failed_before_reading_never_replaces_a_newer_state_of_its_copy():
    """The first save fails before its transaction reads anything (so it
    wrote nothing), and meanwhile seq 2 of the same copy is kept: the save
    again finds it and keeps it, rather than saving seq 1 of a new table
    over it."""
    class Before(Unsure):
        async def transact(self, keys, change):
            if self.fail:
                self.fail = 0
                await MemoryStore.transact(self, keys, lambda got: {(lt.KIND, A): {
                    **snap(2), "snapshot": snap(2), "table": snap(2)["table"], "copy": snap(2)["copy"], "seq": 2}})
                raise RuntimeError("no answer, before the transaction read (a test)")
            return await super().transact(keys, change)

    store = Before(fail=1)
    live = lt.LiveTables(store)
    rw = RingWeb(None, Script(), live, lt.RingVersions(None))
    assert asyncio.run(rw._keep(A, snap(1), new=True, cookie=None)) == lt.SAVE
    assert asyncio.run(live.get(A))["seq"] == 2


def test_a_save_that_failed_before_reading_where_another_table_was_kept_is_saved_as_new():
    """Failed before it read, so it wrote nothing: the save again is its
    first, and a new table is kept over another, as any new table is."""
    class Before(Unsure):
        async def transact(self, keys, change):
            if self.fail:
                self.fail = 0
                self._data[lt.KIND][A] = {"table": "0123456789abcdef", "copy": "1111111111111111", "seq": 7}
                raise RuntimeError("no answer, before the transaction read (a test)")
            return await super().transact(keys, change)

    live = lt.LiveTables(Before(fail=1))
    rw = RingWeb(None, Script(), live, lt.RingVersions(None))
    assert asyncio.run(rw._keep(A, snap(1), new=True, cookie=None)) == lt.SAVE
    assert asyncio.run(live.get(A))["table"] == "feedfacefeedface"


def test_a_save_again_where_another_table_was_kept_meanwhile_is_a_conflict():
    """The first save's answer is lost before it commits, having read no
    table; meanwhile another table is kept for the account. Saved again,
    it is a Conflict, never a replacement of that table."""
    class Meanwhile(Unsure):
        async def transact(self, keys, change):
            if self.fail:
                self.fail = 0
                change({k: copy.deepcopy(self._data.get(k[0], {}).get(k[1])) for k in keys})  # read, then lost
                self._data[lt.KIND][A] = {"table": "0123456789abcdef", "copy": "1111111111111111", "seq": 7}
                raise RuntimeError("the answer was lost (a test)")
            return await MemoryStore.transact(self, keys, change)

    live = lt.LiveTables(Meanwhile(fail=1))
    rw = RingWeb(None, Script(), live, lt.RingVersions(None))
    with pytest.raises(lt.Conflict):
        asyncio.run(rw._keep(A, snap(1), new=True, cookie=None))
    assert asyncio.run(live.get(A))["table"] == "0123456789abcdef"


def test_a_save_unsure_where_another_copy_moved_on_is_not_taken_as_kept():
    """Read back after an unsure save: the kept record is another copy of
    the table, past snap's seq. That is not snap kept: it is saved once
    more, and that save's Conflict is the caller's, as any."""
    store = Unsure(fail=0)
    live = lt.LiveTables(store)
    asyncio.run(live.save(A, snap(5, "1111111111111111", 0), new=False, cookie=None))
    store.fail, store.after = 1, False
    rw = RingWeb(None, Script(), live, lt.RingVersions(None))
    mine = snap(3, "fedcba9876543210", 2)  # another copy, moved on from seq 2
    with pytest.raises(lt.Conflict):
        asyncio.run(rw._keep(A, mine, new=False, cookie=None))
    assert asyncio.run(live.get(A))["copy"] == "1111111111111111"


def test_a_save_again_that_stays_contended_leaves_it_unconfirmed_not_undone():
    """The save again can't commit for contention: that says nothing of the
    first, so it is not taken as not kept (no drop), but as not confirmed."""
    class ThenContended(Unsure):
        async def transact(self, keys, change):
            if self.fail == 1:
                self.fail = 0
                raise Contended("still contended (a test)")
            return await super().transact(keys, change)

    store = ThenContended(fail=2, after=True)
    store.fail = 2
    c = Script(Answer(state(snapshot=snap(1)), ["GAESA=here"]))
    rw, _ = ring(c, store=store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "POST", "new", {"play": True}))
    assert e.value.status == 503 and "confirm" in str(e.value) and [x[1] for x in c.calls] == ["api/new"]


def test_a_visitors_table_whose_save_is_unknown_twice_is_not_given_back():
    """It may be the account's kept table now: giving it back would split
    it. It stays with the account; its next change settles it."""
    from visitors import Visitor
    given = snap(1, "fedcba9876543210", table="0123456789abcdef")
    c = Script(Answer(state(table="0123456789abcdef", snapshot=given), []))
    rw, _ = ring(c, store=Unsure(fail=2, after=False))
    asyncio.run(rw.hand_over(A, Visitor("ab" * 16, "GAESA=v")))
    assert [x[1] for x in c.calls] == ["api/give"]


def test_a_visitors_table_whose_save_committed_before_its_error_is_kept():
    from visitors import Visitor
    given = snap(1, "fedcba9876543210", table="0123456789abcdef")
    store = Unsure(after=True)
    c = Script(Answer(state(table="0123456789abcdef", snapshot=given), []))
    rw, _ = ring(c, store=store)
    asyncio.run(rw.hand_over(A, Visitor("ab" * 16, "GAESA=v")))
    assert [x[1] for x in c.calls] == ["api/give"] and store.commits == 1
    assert asyncio.run(rw.live.get(A))["table"] == "0123456789abcdef"


def test_a_404_for_a_table_not_the_kept_one_is_not_restored():
    """Only the kept table is restored: a call naming another table (one the
    account had before, or anyone's) gets its 404, and nothing is sent to
    api/restore."""
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, snap(1), new=True, cookie="GAESA=a"))
    c = Script(TableError(404, "no table"))
    rw, _ = ring(c, Bots(versions(), Files()), store)
    with pytest.raises(ApiError) as e:
        asyncio.run(rw.play(A, "GET", "state", table="0000000000000000"))
    assert e.value.status == 404 and [x[1] for x in c.calls] == ["api/state"]


def test_a_restore_answered_409_was_made_by_a_call_at_the_same_moment_and_the_call_goes_on_there():
    """api/restore 409: the table is open there already (another call
    restored it first), so this call is made again, by that answer's cookie,
    with no second restore."""
    store = MemoryStore()
    asyncio.run(lt.LiveTables(store).save(A, snap(1), new=True, cookie="GAESA=a"))
    c = Script(TableError(404, "no table"), TableError(409, "open already", cookies=["GAESA=b"]),
               Answer(state(), []))
    rw, _ = ring(c, Bots(versions(), Files()), store)
    s = asyncio.run(rw.play(A, "GET", "state", table="feedfacefeedface"))
    assert s["hand"] == 1 and [x[1] for x in c.calls] == ["api/state", "api/restore", "api/state"]
    assert c.calls[2][4] == "GAESA=b"


def test_slow_ring_calls_hold_at_most_their_own_threads_and_leave_anyios_to_the_rest():
    """40 ring calls that hang (a cold or stuck instance): at most
    RING_THREADS run at once, the rest wait on the event loop, and other
    work off the loop still gets a thread at once."""
    import threading
    import anyio
    import ring_web
    gate, lock, running = threading.Event(), threading.Lock(), []

    class Slow:
        def call(self, method, path, *, query=None, body=None, cookie=None):
            with lock:
                running.append(1)
            gate.wait(10)
            with lock:
                running.pop()
            return Answer(state(), [])

    rw, _ = ring(Slow())
    most, other = [0], []

    async def main():
        async with anyio.create_task_group() as tg:
            for _ in range(40):
                tg.start_soon(rw.play, A, "GET", "state")
            for _ in range(50):
                await anyio.sleep(0.01)
                most[0] = max(most[0], len(running))
            other.append(await anyio.to_thread.run_sync(lambda: "free"))
            gate.set()

    asyncio.run(main())
    assert most[0] == ring_web.RING_THREADS and other == ["free"]


def test_info_names_the_versions_a_chair_may_hold_where_one_can():
    """api/info's yours: the account's checked six-seat versions with a
    measured peak, newest first, at most ten; absent where the ring table
    seats no versions."""
    vs = [{"name": "Mine", "version": n, "created_at": n, "abi": 2, "memory_bytes": 1 << 20, "wasm": {"sha256": MOD}}
          for n in range(1, 13)]
    vs += [{"name": "Old", "version": 1, "created_at": 99, "abi": 1, "memory_bytes": 1, "wasm": {"sha256": MOD}},
           {"name": "Raw", "version": 1, "created_at": 98, "abi": 2, "wasm": {"sha256": MOD}}]
    rw, _ = ring(Script(Answer(SEATS_VERSIONS, [])), Bots({A: vs}, Files()))
    got = asyncio.run(rw.play(A, "GET", "info"))["yours"]
    assert got == [{"name": "Mine", "version": n} for n in range(12, 2, -1)]
    rw, _ = ring(Script(Answer({"seats": 6}, [])), Bots({A: vs}, Files()))
    assert "yours" not in asyncio.run(rw.play(A, "GET", "info"))

