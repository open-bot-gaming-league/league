"""The six-seat table's keeping (live_tables.py): the snapshot's shape and
owner, which snapshot is kept, the seat codes' records, the service's
cookie, and coaches' versions with signed URLs.

    python -m pytest mcp/test_live_tables.py -q
"""

import asyncio
import base64
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import live_tables as lt
from oauth.store import MemoryStore
from session_queue import data_sha
from table_client import id_token_auth

A, B = "github:1", "github:2"
MOD, DATA = "a" * 64, "b" * 64


def snap(seq=1, copy_="0123456789abcdef", base=0, table="feedfacefeedface", owner=A, codes=()):
    """A snapshot as the ring table service writes one (snapshot.go)."""
    rand = base64.b64encode(b"\x00" * 40).decode()
    return {
        "seq": seq, "from": seq - 1, "copy": copy_, "base": base, "table": table, "owner": owner, "owned": True,
        "you": 0, "me": 0, "swapped": 0, "names": ["Bass", "Host", "You"],
        "players": [{"name": "You", "owner": True}] + [{"name": f"Bass {i}", "bot": "Bass"} for i in range(5)],
        "chairs": [0, 1, 2, 3, 4, 5],
        "ais": [{"chair": 1 + i, "code": c, "made": 1, "seat": -1} for i, c in enumerate(codes)],
        "session": {"deck": 1, "seed": "12345", "hands": 3, "button": 2, "replaced": 0, "entries": 6,
                    "chairs": [{"entry": i, "rand": rand, "from": 0, "to": 0, "stack": 10000, "bought": 10000,
                                "rebuys": 0, "off": 0} for i in range(6)],
                    "current": {"hand": 4, "button": 2, "stacks": [10000] * 6,
                                "actions": [{"kind": 3, "to": 300}, {"kind": 1}]}},
    }


def test_a_snapshot_as_the_service_writes_it_is_kept():
    lt.check(snap(), A)
    lt.check(snap(codes=["seat_abcdefgh12345678"]), A)
    s = snap()  # with a reset, its hand log and a chair's notice
    s.update(reset={"hand": 3, "bases": [{"from": 1, "hands": 3, "net": -40, "rebuys": 0}] * 6},
             log=[{"hand": 3, "board": ["As", "Kd", "2c"], "wins": [{"name": "You", "owner": True, "got": 300,
                                                                     "holds": "a pair", "cards": ["Ah", "7d"]}]},
                  {"hand": 4, "note": "Mine v3 stopped: fuel at decision 2 (hand 1): ..."}],
             left=["", "Mine v3 stopped: ...", "", "", "", ""])
    lt.check(s, A)
    s.update(left=["\u00e9" * 600] + [""] * 5, log=[{"hand": 4, "note": "\u00e9" * 600}])  # the most characters a note may have
    lt.check(s, A)
    # The ring table's longest: notes of maxNote (600) bytes, in 4-byte characters, a log up to maxLogBytes (16 KiB) of
    # them and six chair notices. Kept: the bound on a snapshot is its bytes as UTF-8, not \u-escaped.
    note = "\U0001F600" * 150
    s.update(left=[note] * 6, log=[{"hand": h, "note": note} for h in range(1, 27)])
    assert len(json.dumps(s["log"], separators=(",", ":"), ensure_ascii=False).encode()) <= 16 << 10
    lt.check(s, A)
    s.update(log=[{"hand": h, "note": "\u00e9" * 300} for h in range(1, 61)])  # 36 KB as UTF-8; over 100 KB \u-escaped
    lt.check(s, A)


@pytest.mark.parametrize("spoil, why", [
    (lambda s: s.update(extra=1), "keys a snapshot has none of"),
    (lambda s: s["players"][1].update(files={"module": "https://x"}), "keys a snapshot has none of"),
    (lambda s: s.update(seq="2"), "whole number"),
    (lambda s: s.update(copy="XYZ"), "text"),
    (lambda s: s["session"].update(seed=12345), "text"),
    (lambda s: s.update(owner=B), "does not own"),
    (lambda s: s.pop("owned"), "does not own"),
    (lambda s: s["session"]["chairs"][0].update(rand="not base64!"), "base64"),
    (lambda s: s.update(chairs=[0, 1, 2, 3, 4, 9]), "name no player"),
    (lambda s: s.update(chairs=[0, 1, 2]), "name no player"),
    (lambda s: s.update(base=5), "don't follow"),
    (lambda s: s.update(**{"from": 7}), "don't follow"),
    (lambda s: s.pop("session"), "no session"),
    (lambda s: s["players"].append({"name": "x" * 70000}), "bytes"),
    (lambda s: s.update(log=[{"hand": 1, "board": ["1x"]}]), "text"),
    (lambda s: s.update(log=[{"hand": 1}] * 61), "list"),
    (lambda s: s.update(reset={"hand": 1}), "no bases"),
    (lambda s: s.update(left=["x" * 601] + [""] * 5), "text"),
    (lambda s: s.update(log=[{"hand": 1, "note": "x" * 601}]), "text"),
])
def test_a_snapshot_not_as_the_service_writes_it_or_not_the_accounts_is_refused(spoil, why):
    s = snap()
    spoil(s)
    with pytest.raises(lt.Refused, match=why):
        lt.check(s, A)


def test_which_snapshot_is_kept():
    kept = {"table": "feedfacefeedface", "copy": "0123456789abcdef", "seq": 5}
    assert lt.decide(None, snap(9), False) == lt.SAVE
    assert lt.decide(kept, snap(6), False) == lt.SAVE  # the kept copy, moving on
    assert lt.decide(kept, snap(8), False) == lt.SAVE  # its later change, reaching the web first
    assert lt.decide(kept, snap(5), False) == lt.SUPERSEDED  # an earlier change of that copy, reaching it after
    other = "fedcba9876543210"
    assert lt.decide(kept, snap(6, other, 5), False) == lt.SAVE  # a copy made from exactly the kept table, its first change
    assert lt.decide(kept, snap(1, table="0000000000000000"), True) == lt.SAVE  # a new table
    with pytest.raises(lt.Conflict):
        lt.decide(kept, snap(6, table="0000000000000000"), False)  # another table, not opened anew
    with pytest.raises(lt.Conflict):  # the stale instance's Reset at the same seq
        lt.decide(kept, snap(5, other, 2), False)
    with pytest.raises(lt.Conflict):  # a copy made from the kept table, at its second change
        lt.decide(kept, snap(7, other, 5), False)


def test_a_copy_that_fell_behind_never_overwrites_the_kept_table_where_compare_and_set_would():
    """Copies X and Y of one table, both made at seq 4. Y's change 5 is
    kept; X's change 5 is refused, and the drop misses X (cookie routing is
    best effort). X's next change starts from 5, the kept seq: plain
    compare-and-set on `from` keeps it, a table that diverged at 5."""
    kept = {"table": "feedfacefeedface", "copy": "1111111111111111", "seq": 5}  # Y's 5
    x6 = snap(6, "2222222222222222", 4)
    assert x6["from"] == kept["seq"]  # what plain compare-and-set would keep
    with pytest.raises(lt.Conflict):
        lt.decide(kept, x6, False)


def test_only_new_keeps_a_table_only_for_an_account_with_none_in_the_same_transaction():
    store = MemoryStore()
    live = lt.LiveTables(store)
    assert asyncio.run(live.save(A, snap(1), new=True, cookie="c1", only_new=True)) == lt.SAVE
    other = snap(1, "fedcba9876543210", table="0123456789abcdef")
    assert asyncio.run(live.save(A, other, new=True, cookie="c2", only_new=True)) == lt.HELD
    kept = asyncio.run(live.get(A))
    assert (kept["table"], kept["cookie"]) == ("feedfacefeedface", "c1")

def test_a_seat_code_record_left_behind_by_a_failed_delete_is_ignored():
    """The save that takes a code off the table commits, then its delete of
    the code's record fails: the save still answers SAVE (it was kept), and
    account_of ignores the record, whose code the kept table no longer has."""
    class NoDeletes(MemoryStore):
        async def delete(self, kind, key):
            raise RuntimeError("delete failed (a test)")

    store = NoDeletes()
    live = lt.LiveTables(store)

    async def go():
        assert await live.save(A, snap(1, codes=["seat_aaaaaaaa11111111", "seat_bbbbbbbb22222222"]),
                               new=True, cookie=None) == lt.SAVE
        assert await live.save(A, snap(2, codes=["seat_bbbbbbbb22222222"]), new=False, cookie=None) == lt.SAVE
        assert len(store._data[lt.SEATS]) == 2  # the left code's record is still there
        assert await live.account_of("seat_aaaaaaaa11111111") is None
        assert await live.account_of("seat_bbbbbbbb22222222") == A
        # A new table for the account: the old table's codes are not its.
        await live.save(A, snap(1, "fedcba9876543210", table="0123456789abcdef"), new=True, cookie=None)
        assert await live.account_of("seat_bbbbbbbb22222222") is None

    asyncio.run(go())


def test_saves_keep_the_seat_codes_records_and_drop_those_that_left():
    store = MemoryStore()
    live = lt.LiveTables(store, clock=lambda: 7.0)

    async def go():
        assert await live.save(A, snap(1, codes=["seat_aaaaaaaa11111111"]), new=True, cookie="GAESA=x") == lt.SAVE
        assert await live.account_of("seat_aaaaaaaa11111111") == A
        rec = await live.get(A)
        assert (rec["seq"], rec["cookie"], rec["saved_at"]) == (1, "GAESA=x", 7.0)
        assert await live.save(A, snap(2, codes=["seat_bbbbbbbb22222222"]), new=False, cookie=None) == lt.SAVE
        assert await live.account_of("seat_aaaaaaaa11111111") is None  # left the table: its record goes
        assert await live.account_of("seat_bbbbbbbb22222222") == A
        assert await live.save(A, snap(2), new=False, cookie=None) == lt.SUPERSEDED
        assert (await live.get(A))["seq"] == 2 and await live.account_of("seat_bbbbbbbb22222222") == A
        # Another account's table claiming B's code is refused, and keeps nothing.
        await live.save(B, snap(1, owner=B, table="beefbeefbeefbeef", codes=["seat_cccccccc33333333"]), new=True, cookie=None)
        with pytest.raises(lt.Refused):
            await live.save(A, snap(3, codes=["seat_cccccccc33333333"]), new=False, cookie=None)
        assert (await live.get(A))["seq"] == 2 and await live.account_of("seat_cccccccc33333333") == B
        with pytest.raises(lt.Conflict):
            await live.save(A, snap(3, "fedcba9876543210", 1), new=False, cookie=None)
        await live.keep_cookie(A, "feedfacefeedface", "GAESA=y")
        await live.keep_cookie(A, "0000000000000000", "GAESA=z")  # another table's: not kept
        assert (await live.get(A))["cookie"] == "GAESA=y"
        assert all(":" not in k and "seat_" not in k for k in store._data["live-seats"])  # keyed by hash

    asyncio.run(go())


def test_the_services_cookie_is_its_names_and_values():
    assert lt.ring_cookie(["GAESA=abc; Path=/; HttpOnly", "other=1; Max-Age=30"]) == "GAESA=abc; other=1"
    assert lt.ring_cookie([]) is None
    assert lt.ring_cookie(["x=" + "y" * 5000]) is None


class Files:
    def __init__(self, natives=()):
        self.natives, self.signed = set(natives), []

    def size(self, key):
        return 1 if key in self.natives else None

    def signed_url(self, key, seconds):
        self.signed.append((key, seconds))
        return f"https://storage.example/{key}?s={seconds}"


class Bots:
    def __init__(self, versions, files):
        self.versions, self.files = versions, files

    async def list(self, account):
        return {"bots": [v for v in self.versions.get(account, [])]}

    async def version(self, account, name, version=None):
        for v in self.versions.get(account, []):
            if v["name"] == name and v["version"] == version:
                return copy.deepcopy(v)
        return None


FILES = [{"path": "w.bin", "size": 3, "sha256": DATA}]


def versions():
    return {A: [{"name": "Mine", "version": 3, "abi": 2, "memory_bytes": 1 << 20, "wasm": {"sha256": MOD}, "files": FILES},
                {"name": "Mine", "version": 1, "abi": 1, "memory_bytes": 1 << 20, "wasm": {"sha256": "c" * 64}, "files": []},
                {"name": "Mine", "version": 2, "abi": 2, "memory_bytes": "too big", "wasm": {"sha256": "d" * 64}, "files": []}]}


def test_a_version_sits_with_signed_urls_for_its_files_only():
    files = Files(natives=[f"bots/{A}/{MOD}.native"])
    rv = lt.RingVersions(Bots(versions(), files), seconds=60)
    v = asyncio.run(rv.seat(A, "Mine", 3))
    assert v == {"name": "Mine v3", "module": MOD, "data": data_sha(FILES), "peak": 1 << 20,
                 "files": {"module": f"https://storage.example/bots/{A}/{MOD}?s=60",
                           "native": f"https://storage.example/bots/{A}/{MOD}.native?s=60",
                           "data": {"w.bin": f"https://storage.example/bots/{A}/{DATA}?s=60"}}}
    for n, why in ((1, "six-seat"), (2, "never measured"), (9, "no version 9")):
        with pytest.raises(lt.Refused, match=why):
            asyncio.run(rv.seat(A, "Mine", n))
    with pytest.raises(lt.Refused, match="no version"):
        asyncio.run(rv.seat(B, "Mine", 3))  # another account's is no version of yours
    old = {k: v for k, v in versions()[A][0].items() if k != "abi"} | {"version": 4}  # filed before versions had an ABI
    with pytest.raises(lt.Refused, match="six-seat"):
        asyncio.run(lt.RingVersions(Bots({A: [old]}, files)).seat(A, "Mine", 4))
    with pytest.raises(lt.Refused, match="keeps no bots"):
        asyncio.run(lt.RingVersions(None).seat(A, "Mine", 3))


def test_a_kept_table_restores_only_the_accounts_own_versions():
    files = Files()
    rv = lt.RingVersions(Bots(versions(), files))
    mine = {"name": "Mine v3", "module": MOD, "data": data_sha(FILES), "peak": 1 << 20}
    s = snap()
    s["players"][1] = {"name": "Mine v3", "version": mine}
    s["players"][2] = {"name": "Mine v3 (2)", "version": dict(mine)}
    got = asyncio.run(rv.for_snapshot(A, s))
    assert [v["name"] for v in got] == ["Mine v3"] and got[0]["files"]["module"].endswith(MOD + "?s=600")
    for spoil in ({"module": "e" * 64}, {"peak": 2 << 20}, {"data": "f" * 64}, {"name": "Mine v4"}):
        s["players"][1]["version"] = {**mine, **spoil}
        files.signed.clear()
        with pytest.raises(lt.Refused, match="not one of this account's"):
            asyncio.run(rv.for_snapshot(A, s))
        assert files.signed == []  # never signed for
    s["players"][1]["version"] = mine
    with pytest.raises(lt.Refused):
        asyncio.run(rv.for_snapshot(B, s))  # A's versions are not B's


def test_the_id_token_is_fetched_once_until_it_nears_expiry():
    now = [1000.0]
    fetched = []

    def token(exp):
        body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
        return f"h.{body}.s"

    def fetch(aud):
        fetched.append(aud)
        return token(now[0] + 3600)

    auth = id_token_auth("https://ring.example", fetch, lambda: now[0])
    first = auth()
    assert first["Authorization"].startswith("Bearer h.") and auth() == first and fetched == ["https://ring.example"]
    now[0] += 3600 - 299
    assert auth() != first and len(fetched) == 2

