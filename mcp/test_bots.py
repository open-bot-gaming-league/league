"""Bot submission (bots.py) on a local file store (bot_files.LocalFiles):
the rules, run directly, with uploads made through LocalFiles' side of the
upload protocol. The HTTP routes and the SDK's client are test_bot_submit.py's."""

import hashlib
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio
import anyio.to_thread
import pytest

from bot_files import UPLOAD_PATH, LocalFiles, bot_key, native_key, upload_key
from bot_web import bots_from_env
import bots as bots_module
from bots import BUSY_CHECKING, DAY, HOUR, RING, Bots, GoBotCheck, Limits, Refused
from finalize import Finalizer
from oauth.store import MemoryStore

ALICE, BOB = "github:1001", "github:2002"
WASM = b"\0asm\x01\0\0\0"  # the empty module: valid WebAssembly


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def accept(wasm: bytes) -> str | int:
    """The wasm check: a six-seat bot (abi 2), but a module with "refuse" in it."""
    return RING if b"refuse" not in wasm else "it exports no bot (a test module)"


@pytest.fixture
def env(tmp_path):
    clock = Clock()
    files = LocalFiles(str(tmp_path / "bots"), "http://league.test")
    return Bots(MemoryStore(), files, accept, Limits(wasm_bytes=1 << 20, seat_bytes=1 << 20, data_files=4), clock), clock


def entry(data: bytes) -> dict:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def manifest(name="mybot", wasm=WASM, data=None) -> dict:
    return {"name": name, "wasm": entry(wasm), "data": [{"path": p, **entry(b)} for p, b in (data or {}).items()]}


def session_id(session: str) -> str:
    assert session.startswith("http://league.test" + UPLOAD_PATH), session
    return session.rsplit("/", 1)[1]


def upload(files: LocalFiles, session: str, data: bytes, chunk: int = 5) -> None:
    """The client's side of the protocol: PUT the bytes to the session in chunks."""
    for a in range(0, len(data), chunk):
        piece = data[a:a + chunk]
        status, _, error = files.put(session_id(session), f"bytes {a}-{a + len(piece) - 1}/{len(data)}", iter([piece]))
        assert status in (200, 308), error
    assert status == 200


def upload_all(bots: Bots, sub: dict, blobs: dict[str, bytes]) -> None:
    for u in sub["uploads"]:
        if not u["done"]:
            upload(bots.files, u["session"], blobs[u["sha256"]])


def by_sha(*blobs: bytes) -> dict[str, bytes]:
    return {hashlib.sha256(b).hexdigest(): b for b in blobs}


async def checked(bots: Bots, account: str, sid: str) -> dict:
    """Finalize, and the check it queues done (finalize.py's runner, here):
    the submission as it ends, or Refused(422) with why it was rejected."""
    asked = await bots.finalize(account, sid)
    assert asked["state"] == "checking" and await bots.queue.submissions() == [sid]
    await Finalizer(bots).drain()
    assert await bots.queue.submissions() == []
    done = await bots.status(account, sid)
    if done["state"] == "rejected":
        raise Refused(422, done["problems"])
    assert done["state"] == "finalized", done
    return done


async def submit(bots: Bots, account: str, wasm=WASM, data=None, name="mybot", **body) -> dict:
    sub = await bots.create(account, manifest(name, wasm, data) | body)
    upload_all(bots, sub, by_sha(wasm, *(data or {}).values()))
    return await checked(bots, account, sub["id"])


@pytest.mark.asyncio
async def test_a_version_too_big_to_measure_or_that_the_league_could_not_measure_is_filed_unmeasured(tmp_path, monkeypatch, caplog):
    """A bot whose data is over what a check stages is not measured (the
    measurement is not run); one whose measurement fails or times out is
    filed too, unmeasured, not rejected. Each is logged, so they can be counted."""
    ran = []

    def broken(wasm, folder):
        ran.append(folder)
        raise RuntimeError("botcheck could not measure (exit 2): no house")

    monkeypatch.setattr(bots_module, "MEASURE_DATA_MAX", 10)
    caplog.set_level("INFO", logger="obgl.bots")
    store = MemoryStore()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), lambda wasm: 2, Limits(per_hour=0), measure=broken)
    big = (await submit(bots, ALICE, data={"w.bin": b"x" * 11}))["bot"]
    assert big["memory_unmeasured"] == "its data, 0 MiB, is more than the 0 MiB a check stages" and not ran
    assert "memory_bytes" not in big
    small = (await submit(bots, ALICE, data={"w.bin": b"x" * 10}, name="small"))["bot"]
    assert small["memory_unmeasured"] == "the league could not measure it" and len(ran) == 1
    bots.measure = lambda wasm, folder: (_ for _ in ()).throw(subprocess.TimeoutExpired("botcheck", 120))
    slow = (await submit(bots, ALICE, data={"w.bin": b"x" * 10}, name="slow"))["bot"]
    assert slow["memory_unmeasured"] == "its measurement timed out"
    unmeasured = [r for r in caplog.records if "bot memory unmeasured" in r.getMessage()]
    assert len(unmeasured) == 3


@pytest.mark.asyncio
async def test_every_six_seat_bot_is_asked_whether_its_module_fits_beside_its_data_measured_or_not(tmp_path, monkeypatch):
    """fits asks, with the module and its data's size, whether the module
    can start beside that data, for every six-seat bot, before (and apart
    from) its measurement: refused (no version, the reason its problem, no
    measurement) if not; else a bot over what a check stages is filed
    unmeasured and one under it measured. A server with no measurement
    wired asks it all the same."""
    asked, ran = [], []

    def fits(wasm, data_bytes):
        asked.append((wasm, data_bytes))
        if data_bytes in (5, 12):
            raise bots_module.BotRefused("its module starts with 4 MiB of memory, and its 1021 MiB of data leave it 3 MiB, "
                                         "of the 1024 MiB a table gives a bot's memory and data together: it could start at no table")

    def measure(wasm, folder):
        ran.append(folder)
        return 1 << 20

    monkeypatch.setattr(bots_module, "MEASURE_DATA_MAX", 10)
    store = MemoryStore()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), lambda wasm: 2, Limits(per_hour=0),
                measure=measure, fits=fits)
    for size in (12, 5):  # too big to measure, then measurable: neither fits, neither measured
        with pytest.raises(Refused) as refused:
            await submit(bots, ALICE, data={"w.bin": b"x" * size})
        assert refused.value.problems == ["its module starts with 4 MiB of memory, and its 1021 MiB of data leave it 3 MiB, "
                                          "of the 1024 MiB a table gives a bot's memory and data together: it could start at no table"]
    assert asked == [(WASM, 12), (WASM, 5)] and not ran and (await bots.list(ALICE))["bots"] == []
    big = (await submit(bots, ALICE, data={"w.bin": b"x" * 11}, name="big"))["bot"]
    assert big["memory_unmeasured"] == "its data, 0 MiB, is more than the 0 MiB a check stages" and asked[-1] == (WASM, 11)
    small = (await submit(bots, ALICE, data={"w.bin": b"x" * 10}, name="small"))["bot"]
    assert small["memory_bytes"] == 1 << 20 and asked[-1] == (WASM, 10) and len(ran) == 1
    bots.measure = None  # no measurement wired: still asked
    with pytest.raises(Refused):
        await submit(bots, ALICE, data={"w.bin": b"x" * 12}, name="unmeasured")
    assert asked[-1] == (WASM, 12)


@pytest.mark.asyncio
async def test_a_bot_that_would_not_start_at_the_measurement_is_rejected_with_its_reasons(tmp_path):
    """A module the load-time check passes but that would not start where it
    is measured (its constructor's error: a rule file with mistakes) gets no
    version: the submission is rejected, each line of the reason a problem."""
    def refuse(wasm, folder):
        raise bots_module.BotRefused("it would not start: book.yaml:3:22: rule \"open\": bad position\nbook.yaml:4:11: rule \"open\": bad row")

    store = MemoryStore()
    bots = Bots(store, LocalFiles(str(tmp_path / "bots"), "http://league.test"), lambda wasm: 2, Limits(per_hour=0), measure=refuse)
    with pytest.raises(Refused) as refused:
        await submit(bots, ALICE)
    assert refused.value.problems == ['it would not start: book.yaml:3:22: rule "open": bad position', 'book.yaml:4:11: rule "open": bad row']
    assert (await bots.list(ALICE))["bots"] == []


@pytest.mark.asyncio
async def test_a_submission_becomes_a_version_and_its_files_are_kept_by_sha256(env):
    bots, _ = env
    data = {"tables/a.bin": b"alpha" * 7, "b.bin": b"beta"}
    sub = await bots.create(ALICE, manifest(data=data))
    assert sub["state"] == "open" and [f["path"] for f in sub["data"]] == ["b.bin", "tables/a.bin"]
    assert {u["sha256"] for u in sub["uploads"]} == set(by_sha(WASM, *data.values())) and not any(u["done"] for u in sub["uploads"])
    upload_all(bots, sub, by_sha(WASM, *data.values()))
    assert all(u["done"] and "session" not in u for u in (await bots.status(ALICE, sub["id"]))["uploads"])
    bot = (await checked(bots, ALICE, sub["id"]))["bot"]
    assert (bot["name"], bot["version"], bot["data_files"], bot["data_bytes"]) == ("mybot", 1, 2, 39)
    assert bot["wasm"] == entry(WASM)
    for blob in by_sha(WASM, *data.values()):
        assert bots.files.size(bot_key(ALICE, blob)) is not None
    assert not os.path.exists(os.path.join(bots.files.root, "uploads"))  # nothing unchecked left behind
    listed = await bots.list(ALICE)
    assert listed == {"bots": [bot], "open": None}
    assert await bots.list(BOB) == {"bots": [], "open": None}
    assert (await bots.status(ALICE, sub["id"]))["state"] == "finalized"
    with pytest.raises(Refused) as e:
        await bots.status(BOB, sub["id"])  # someone else's submission is no submission
    assert e.value.status == 404


@pytest.mark.asyncio
async def test_the_list_gives_each_version_its_division_and_one_from_before_divisions_is_beginner(env):
    bots, _ = env
    sub = await bots.create(ALICE, {**manifest(), "division": "practice"})
    upload_all(bots, sub, by_sha(WASM))
    bot = (await checked(bots, ALICE, sub["id"]))["bot"]
    assert bot["division"] == "practice"
    old = {k: v for k, v in bot.items() if k != "division"} | {"name": "older"}  # as a version filed before divisions is kept
    await bots.store.update("account-bots", ALICE, lambda i: {**i, "versions": [*i["versions"], old]})
    assert [(v["name"], v["division"]) for v in (await bots.list(ALICE))["bots"]] == [("mybot", "practice"), ("older", "beginner")]
    kept = (await bots.store.get("account-bots", ALICE))["versions"]
    assert "division" not in kept[-1]  # read as Beginner, not written


@pytest.mark.asyncio
async def test_the_next_version_uploads_only_what_the_account_does_not_have(env):
    bots, clock = env
    data = {"big.bin": b"x" * 1000}
    await submit(bots, ALICE, data=data)
    clock.t += HOUR
    wasm2 = WASM + b"\0\x04name"  # another valid module (a custom section)
    sub = await bots.create(ALICE, manifest(wasm=wasm2, data=data))
    assert [u["sha256"] for u in sub["uploads"]] == [entry(wasm2)["sha256"]]
    upload_all(bots, sub, by_sha(wasm2))
    assert (await checked(bots, ALICE, sub["id"]))["bot"]["version"] == 2
    # Bob's identical data is his to upload: no account sees another's files.
    sub = await bots.create(BOB, manifest(data=data))
    assert len(sub["uploads"]) == 2


@pytest.mark.asyncio
async def test_finalize_refuses_a_file_whose_bytes_are_not_the_ones_declared(env):
    bots, _ = env
    good, bad = b"the declared bytes", b"the uploaded bytes"  # same length, other sha256
    sub = await bots.create(ALICE, manifest(data={"d.bin": good}))
    for u in sub["uploads"]:
        upload(bots.files, u["session"], bad if u["sha256"] == entry(good)["sha256"] else WASM)
    with pytest.raises(Refused) as e:
        await checked(bots, ALICE, sub["id"])
    assert e.value.status == 422 and e.value.problems == [
        "data file 'd.bin': its sha256 is not the one declared (the file changed, or the upload was damaged)"]
    assert (await bots.status(ALICE, sub["id"]))["state"] == "rejected"
    assert bots.files.size(bot_key(ALICE, entry(WASM)["sha256"])) is None  # nothing of it kept
    assert (await bots.list(ALICE)) == {"bots": [], "open": None}
    with pytest.raises(Refused) as e:
        await bots.finalize(ALICE, sub["id"])
    assert e.value.status == 409 and "rejected" in e.value.problems[0]


@pytest.mark.asyncio
async def test_finalize_names_what_is_missing_or_short(env):
    bots, _ = env
    data = {"a.bin": b"a" * 20, "b.bin": b"b" * 20}
    sub = await bots.create(ALICE, manifest(data=data))
    sessions = {u["sha256"]: u["session"] for u in sub["uploads"]}
    upload(bots.files, sessions[entry(WASM)["sha256"]], WASM)
    half = session_id(sessions[entry(data["a.bin"])["sha256"]])
    assert bots.files.put(half, "bytes 0-9/20", iter([b"a" * 10]))[:2] == (308, {"Range": "bytes=0-9"})
    with pytest.raises(Refused) as e:
        await checked(bots, ALICE, sub["id"])
    assert e.value.problems == ["data file 'a.bin': not uploaded", "data file 'b.bin': not uploaded"]


@pytest.mark.asyncio
async def test_finalize_refuses_what_is_not_a_bot_module(env):
    bots, clock = env
    for wasm, problem in ((b"MZ\x90\0 a program for another machine", "wasm: not a WebAssembly module (it does not start with \\0asm)"),
                          (WASM + b"\0\x07refuse", "wasm: it exports no bot (a test module)")):
        clock.t += HOUR  # each a new hour: a refused one counts
        with pytest.raises(Refused) as e:
            await submit(bots, ALICE, wasm=wasm)
        assert e.value.status == 422 and e.value.problems == [problem]
    assert (await bots.list(ALICE))["bots"] == []


@pytest.mark.asyncio
async def test_data_must_leave_its_bot_memory_in_a_seat(env):
    """A seat holds a bot's memory and its data together (SEAT_BYTES, here
    1 MiB): data of a whole seat leaves no memory and is refused before any
    upload; a byte less is taken."""
    bots, _ = env
    body = manifest(data={"a": b"1"})
    body["data"][0]["size"] = 1 << 20
    with pytest.raises(Refused) as e:
        await bots.create(ALICE, body)
    assert e.value.status == 400 and e.value.problems == [
        "data: 1,048,576 bytes in all leaves the bot no memory: its memory and its data together are at most "
        "1,048,576 bytes (1 MiB)"]
    body["data"][0]["size"] = (1 << 20) - 1
    await bots.create(ALICE, body)


@pytest.mark.asyncio
async def test_the_caps_and_the_manifest_are_checked_before_any_upload(env):
    bots, _ = env
    body = manifest(data={"a": b"1"})
    body["wasm"]["size"] = (1 << 20) + 1
    body["data"] += [{"path": p, "size": 1 << 19, "sha256": "0" * 64} for p in ("b", "c", "d", "e")]
    body["data"].append({"path": "../escape", "size": 1, "sha256": "f" * 64})
    with pytest.raises(Refused) as e:
        await bots.create(ALICE, body)
    assert e.value.status == 400
    assert e.value.problems == [
        "wasm: 1,048,577 bytes is over the 1,048,576-byte cap",
        "data: 6 files is over the 4-file cap",
        "data: 1,572,865 bytes in all leaves the bot no memory: its memory and its data together are at most "
        "1,048,576 bytes (1 MiB)",
    ]
    bad = {"name": "My Bot", "wasm": {"size": 8, "sha256": "ABC"},
           "data": [{"path": ".hidden", "size": 1, "sha256": "0" * 64}, {"path": "x", "size": -1, "sha256": "0" * 64},
                    {"path": "x", "size": 1, "sha256": "0" * 64}]}
    with pytest.raises(Refused) as e:
        await bots.create(ALICE, bad)
    assert [p.split(":")[0] for p in e.value.problems] == ["name", "wasm", "data file '.hidden'", "data file 'x'", "data file 'x'"]
    assert e.value.problems[-1] == "data file 'x': listed twice"
    with pytest.raises(Refused) as e:
        await bots.create(ALICE, manifest(data={"t": b"1", "t/u/v.bin": b"2", "w/x": b"3"}))
    assert e.value.problems == ["data file 't/u/v.bin': its folder is also a file of the bot's"]
    assert (await bots.list(ALICE))["open"] is None


@pytest.mark.asyncio
async def test_a_filed_version_queues_no_ranked_table(env):
    """The league plays no ranked tables: a version is filed with none,
    and none of their records is written."""
    bots, _ = env
    done = await submit(bots, ALICE)
    assert done["state"] == "finalized" and "table" not in done and "table" not in await bots.store.get("bot-submissions", done["id"])
    for kind, key in (("ranked-queue", "queue"), ("account-ranked", ALICE), ("ranked-tables", done["id"])):
        assert await bots.store.get(kind, key) is None


@pytest.mark.asyncio
async def test_one_version_an_hour_per_account(env):
    bots, clock = env
    await submit(bots, ALICE)
    clock.t += HOUR - 60
    with pytest.raises(Refused) as e:
        await bots.create(ALICE, manifest(name="other"))
    assert e.value.status == 429 and e.value.problems == ["You can submit one bot an hour, refused ones included: try again at 09:00 UTC"]
    assert e.value.extra == {"retry_at": int(clock.t + 60)}
    await submit(bots, BOB)  # the limit is per account
    clock.t += 60
    sub = await bots.create(ALICE, manifest(name="other"))
    upload_all(bots, sub, by_sha(WASM))
    assert (await checked(bots, ALICE, sub["id"]))["bot"]["name"] == "other"


@pytest.mark.asyncio
async def test_a_submission_the_check_refuses_still_counts_for_the_hour(env):
    bots, clock = env
    with pytest.raises(Refused):
        await submit(bots, ALICE, wasm=WASM + b"\0\x07refuse")
    await bots.create(BOB, manifest())  # Bob's hour is his own
    with pytest.raises(Refused) as e:
        await bots.create(ALICE, manifest())
    assert e.value.status == 429 and "refused ones included" in e.value.problems[0]
    clock.t += HOUR
    assert (await submit(bots, ALICE))["bot"]["version"] == 1


@pytest.mark.asyncio
async def test_a_refused_finalize_over_the_limit_leaves_the_submission_open(env, tmp_path):
    clock = Clock()
    bots = Bots(MemoryStore(), LocalFiles(str(tmp_path / "b2"), "http://league.test"), accept, Limits(per_hour=1), clock)
    sub = await bots.create(ALICE, manifest())
    upload_all(bots, sub, by_sha(WASM))
    await bots.store.put("account-bots", ALICE, {**await bots.store.get("account-bots", ALICE),
                                                "asked": [int(clock.t)]})
    with pytest.raises(Refused) as e:
        await bots.finalize(ALICE, sub["id"])
    assert e.value.status == 429
    assert (await bots.status(ALICE, sub["id"]))["state"] == "open"
    assert await bots.queue.submissions() == []  # refused before it was queued
    unlimited = Bots(bots.store, bots.files, accept, Limits(per_hour=0), clock)
    assert (await checked(unlimited, ALICE, sub["id"]))["bot"]["version"] == 1


@pytest.mark.asyncio
async def test_the_same_files_again_pick_up_the_open_submission_and_others_replace_it(env):
    bots, _ = env
    data = {"a.bin": b"a" * 30}
    first = await bots.create(ALICE, manifest(data=data))
    sessions = {u["sha256"]: u["session"] for u in first["uploads"]}
    upload(bots.files, sessions[entry(WASM)["sha256"]], WASM)
    a_bin = entry(data["a.bin"])["sha256"]
    bots.files.put(session_id(sessions[a_bin]), "bytes 0-9/30", iter([b"a" * 10]))
    again = await bots.create(ALICE, manifest(data=data))
    assert again["id"] == first["id"]
    # The same session for the file part sent: the client resumes it.
    assert again["uploads"] == [{"sha256": entry(WASM)["sha256"], "size": len(WASM), "done": True},
                                {"sha256": a_bin, "size": 30, "done": False, "session": sessions[a_bin]}]
    assert bots.files.put(session_id(sessions[a_bin]), "bytes */30", None)[:2] == (308, {"Range": "bytes=0-9"})
    other = await bots.create(ALICE, manifest(data={"a.bin": b"b" * 30}))
    assert other["id"] != first["id"]
    assert (await bots.status(ALICE, first["id"]))["state"] == "superseded"
    assert not os.path.exists(os.path.join(bots.files.root, "uploads", ALICE, first["id"]))
    assert (await bots.list(ALICE))["open"] == other["id"]


@pytest.mark.asyncio
async def test_an_open_submission_expires(env):
    bots, clock = env
    sub = await bots.create(ALICE, manifest())
    clock.t += 7 * DAY
    with pytest.raises(Refused) as e:
        await bots.finalize(ALICE, sub["id"])
    assert e.value.status == 409 and "expired" in e.value.problems[0]


def test_local_upload_sessions_resume_and_keep_to_their_size(tmp_path):
    files = LocalFiles(str(tmp_path), "http://league.test")
    key = "uploads/github:1001/" + "cd" * 16 + "/" + "ab" * 32
    upload_id = session_id(files.start_upload(key, 10))
    assert files.put("0" * 32, "bytes */10", None)[0] == 404  # no such session
    put = lambda rng, body=None: files.put(upload_id, rng, None if body is None else iter([body]))[:2]
    assert put("bytes */10") == (308, {})
    assert put("bytes 0-5/10", b"012345") == (308, {"Range": "bytes=0-5"})
    assert put("bytes 0-5/10", b"012345") == (308, {"Range": "bytes=0-5"})  # a resent chunk: the bytes it has are skipped
    assert put("bytes 8-9/10", b"89")[0] == 400  # past what it has: refused
    assert put("bytes 4-11/12", b"45678901")[0] == 400  # not the size it was started for
    assert put("bytes 4-9/10", b"4567890")[0] == 400  # more bytes than the range
    assert put("bytes 4-9/10", b"456789") == (200, {})
    assert files.size(key) == 10 and b"".join(files.read(key)) == b"0123456789"
    assert put("bytes */10")[0] == 404  # the session is over
    other = session_id(files.start_upload(key.replace("ab", "ef"), 4))
    files.put(other, "bytes 0-1/4", iter([b"01"]))
    files.delete(key.replace("ab", "ef"))  # ends the session too
    assert files.put(other, "bytes */4", None)[0] == 404
    assert os.listdir(os.path.join(files.root, ".sessions")) == []


class Racing(MemoryStore):
    """A store that runs `before` (once) just before its next transaction
    on an account's record (between a finalize's look and its write)."""

    before = None

    async def transact(self, keys, change):
        if any(kind == "account-bots" for kind, _ in keys) and self.before is not None:
            before, self.before = self.before, None
            await before()
        return await super().transact(keys, change)


@pytest.mark.asyncio
async def test_the_hourly_limit_is_counted_when_finalize_is_asked_on_any_server(tmp_path):
    clock, store = Clock(), Racing()
    files = LocalFiles(str(tmp_path / "bots"), "http://league.test")
    one, two = (Bots(store, files, accept, Limits(per_hour=3), clock) for _ in "12")  # two servers, one store
    await submit(one, ALICE)
    b = await one.create(ALICE, manifest(name="b"))
    upload_all(one, b, by_sha(WASM))
    assert (await one.finalize(ALICE, b["id"]))["state"] == "checking"
    c = await two.create(ALICE, manifest(name="c"))
    upload_all(two, c, by_sha(WASM))
    with pytest.raises(Refused) as e:
        await two.finalize(ALICE, c["id"])  # one at a time per account
    assert e.value.status == 409 and e.value.problems == [BUSY_CHECKING]
    await Finalizer(one).drain()
    assert (await checked(two, ALICE, c["id"]))["bot"]["name"] == "c"
    with pytest.raises(Refused) as e:
        await one.create(ALICE, manifest(name="e"))  # three asked this hour, on either server
    assert e.value.status == 429 and e.value.problems == ["You can submit 3 bots an hour, refused ones included: try again at 09:00 UTC"]
    assert await two.queue.submissions() == []

    # Two servers asking at once: the store's transaction lets one in.
    clock.t += HOUR
    d = await one.create(ALICE, manifest(name="d"))
    upload_all(one, d, by_sha(WASM))
    store.before = lambda: two.finalize(ALICE, d["id"])  # server two asks between one's look and its write
    assert (await one.finalize(ALICE, d["id"]))["state"] == "checking"  # asked already: the same answer
    assert await one.queue.submissions() == [d["id"]]  # queued once, by server two


def test_the_hourly_limit_comes_from_the_environment(tmp_path):
    base = {"OBGL_BOT_STORE": f"local:{tmp_path}", "OBGL_BOTCHECK": "/bin/false"}
    assert bots_from_env(base, MemoryStore(), "http://league.test").limits.per_hour == 1
    assert bots_from_env({**base, "OBGL_BOT_SUBMITS_PER_HOUR": "3"}, MemoryStore(), "http://league.test").limits.per_hour == 3
    assert bots_from_env({**base, "OBGL_BOT_SUBMITS_PER_HOUR": "0"}, MemoryStore(), "http://league.test").limits.per_hour == 0


def test_a_server_with_house_bots_measures_and_checks_a_bot_too_big_to_measure_with_botcheck(tmp_path):
    """With house bots in the environment, versions are measured with
    botcheck, and a bot whose data is too big to measure is checked against
    the memory its data leaves with botcheck too."""
    env = {"OBGL_BOT_STORE": f"local:{tmp_path}", "OBGL_BOTCHECK": "/bin/false", "OBGL_BOTCHECK_HOUSE": "Badger=a.wasm@d"}
    bots = bots_from_env(env, MemoryStore(), "http://league.test")
    assert bots.measure.__func__ is GoBotCheck.measure and bots.fits.__func__ is GoBotCheck.fits
    assert bots.fits.__self__ is bots.measure.__self__ is bots.wasm_check


class Counting(LocalFiles):
    """LocalFiles that counts the calls made on it."""

    calls = 0

    def __getattribute__(self, name):
        if name in ("size", "stat", "read", "start_upload", "promote", "delete"):
            type(self).calls += 1
        return super().__getattribute__(name)


@pytest.mark.asyncio
async def test_asking_after_a_submission_being_checked_touches_no_file(tmp_path):
    files = Counting(str(tmp_path / "bots"), "http://league.test")
    bots = Bots(MemoryStore(), files, accept, Limits(), Clock())
    sub = await bots.create(ALICE, manifest(data={"d.bin": b"data"}))
    upload_all(bots, sub, by_sha(WASM, b"data"))
    await bots.finalize(ALICE, sub["id"])
    Counting.calls = 0
    for _ in range(3):
        assert (await bots.status(ALICE, sub["id"]))["state"] == "checking"
    assert Counting.calls == 0
    await Finalizer(bots).drain()
    assert Counting.calls > 0  # the check reads them


class Swapping(LocalFiles):
    """LocalFiles where another upload session writes a file again just as
    the check starts reading it."""

    def read(self, key, generation=None):
        if key.startswith("uploads/") and generation is not None:
            path = self._path(key)
            with open(path + ".new", "wb") as f:
                f.write(b"x" * os.path.getsize(path))
            os.replace(path + ".new", path)  # a whole new file, as a finished session leaves it
        return super().read(key, generation)


@pytest.mark.asyncio
async def test_a_file_written_again_while_it_is_checked_is_not_kept(tmp_path):
    files = Swapping(str(tmp_path / "bots"), "http://league.test")
    bots = Bots(MemoryStore(), files, accept, Limits(), Clock())
    data = {"d.bin": b"the data"}
    with pytest.raises(Refused) as e:
        await submit(bots, ALICE, data=data)
    assert e.value.problems == ["a file was uploaded again while the league checked it: submit the bot again"]
    assert files.size(bot_key(ALICE, entry(b"the data")["sha256"])) is None
    assert (await bots.list(ALICE))["bots"] == []


@pytest.mark.asyncio
async def test_a_six_seat_version_gets_the_leagues_native_artifact_beside_its_module(tmp_path, caplog):
    """A checked six-seat module is compiled to its native artifact, kept
    at native_key beside it; a heads-up one gets none; a module the compile
    fails for is filed all the same, with no artifact, and that is logged.
    An artifact already there is kept when it is this checker's (its key
    lines match), and replaced when an older wasmtime made it."""
    caplog.set_level("INFO", logger="obgl.bots")
    made, wasmtime = [], [b"v51"]

    def precompile(wasm):
        made.append(wasm)
        return b"obgl-native 1\nmodule m\nwasmtime " + wasmtime[0] + b"\ntarget x86\nsha256 " + str(len(made)).encode() + b"\n\n" + wasm

    files = LocalFiles(str(tmp_path / "bots"), "http://league.test")
    bots = Bots(MemoryStore(), files, lambda wasm: 2, Limits(per_hour=0), precompile=precompile)
    key = native_key(ALICE, hashlib.sha256(WASM).hexdigest())
    await submit(bots, ALICE)
    first = b"".join(files.read(key))
    assert first.startswith(b"obgl-native 1\nmodule m\nwasmtime v51") and len(made) == 1
    await submit(bots, ALICE, name="again")  # the same module, the same wasmtime: kept as it was
    assert len(made) == 2 and b"".join(files.read(key)) == first
    wasmtime[0] = b"v52"  # an upgrade: the same module resubmitted gets this wasmtime's artifact
    await submit(bots, ALICE, name="upgraded")
    assert b"wasmtime v52" in b"".join(files.read(key))
    assert any("made by another wasmtime" in r.getMessage() for r in caplog.records)
    assert not files.create(key, b"other")  # create never writes over one

    bots.wasm_check = lambda wasm: 1  # heads-up: refused, and nothing is made for it
    with pytest.raises(Refused):
        await submit(bots, BOB)
    assert files.size(native_key(BOB, hashlib.sha256(WASM).hexdigest())) is None and len(made) == 3

    bots.wasm_check = lambda wasm: 2
    bots.precompile = lambda wasm: (_ for _ in ()).throw(RuntimeError("botcheck -precompile failed (exit 2)"))
    other = WASM + b"\0\x01\x00"  # a custom section: another module
    assert (await submit(bots, BOB, wasm=other, name="broken"))["state"] == "finalized"
    assert files.size(native_key(BOB, hashlib.sha256(other).hexdigest())) is None
    assert any("no native artifact was made" in r.getMessage() for r in caplog.records)


def test_no_upload_can_be_kept_as_a_native_artifact():
    """A coach's file is uploaded to an upload key and kept at a bot key,
    and neither can name a native artifact's key, whatever sha is declared."""
    sha = "ab" * 32
    assert native_key(ALICE, sha) == bot_key(ALICE, sha) + ".native"
    for bad in (sha + ".native", sha + "/x.native", "../" + sha):
        with pytest.raises(ValueError):
            bot_key(ALICE, bad)
        with pytest.raises(ValueError):
            upload_key(ALICE, "1234", bad)
