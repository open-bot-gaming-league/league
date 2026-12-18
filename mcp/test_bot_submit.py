"""Bot submission over HTTP (bot_web.py's routes on the table's API, a
local file store, the real wasm check: poker/arena/cmd/botcheck), and the
SDK's client for it, `go run ./sdk/cmd/bot`, as a coach's agent runs it.
Skips without `go` on PATH."""

import hashlib
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio
import anyio.to_thread
import httpx2
import pytest

from bot_files import LocalFiles
from bot_check import BotRefused, GoBotCheck, LocalCheck
from bots import NOT_SIX_SEAT, SEAT_BYTES, Bots, Limits
from conftest import USER_A, USER_B
from test_session_queue import sessionplan  # noqa: F401  (the fixture)
from test_session_start import pool_file  # noqa: F401  (the fixture)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(REPO, "poker", "engine")
ARENA = os.path.join(REPO, "poker", "arena")
EMPTY = b"\0asm\x01\0\0\0"  # the empty module: valid WebAssembly, but not a bot

pytestmark = pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")


def _build(cwd: str, pkg: str, out: str) -> str:
    built = subprocess.run(["go", "build", "-o", out, pkg], cwd=cwd, capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    return out


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    d = tmp_path_factory.mktemp("tools")
    return {"botcheck": _build(ARENA, "./cmd/botcheck", str(d / "botcheck")),
            "bot": _build(ENGINE, "./sdk/cmd/bot", str(d / "bot"))}


@pytest.fixture(scope="module")
def wasm(tmp_path_factory):
    """The SDK's example built as the SDK README says: a bot botcheck passes."""
    out = tmp_path_factory.mktemp("wasm") / "bot.wasm"
    built = subprocess.run(["go", "build", "-buildmode=c-shared", "-o", str(out), "./sdk/example"], cwd=ENGINE,
                           env={**os.environ, "GOOS": "wasip1", "GOARCH": "wasm"}, capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    return out.read_bytes()


@pytest.fixture(scope="module")
def six(tmp_path_factory):
    """The SDK's example built for six seats (-tags obgl_ring): the build the league takes."""
    out = tmp_path_factory.mktemp("six") / "bot.wasm"
    built = subprocess.run(["go", "build", "-buildmode=c-shared", "-tags", "obgl_ring", "-o", str(out), "./sdk/example"],
                           cwd=ENGINE, env={**os.environ, "GOOS": "wasip1", "GOARCH": "wasm"}, capture_output=True,
                           text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    return out.read_bytes()


def test_botcheck_says_the_abi_version(tools, wasm):
    """The SDK example's default build is a heads-up bot: botcheck passes
    it and says abi 1."""
    assert GoBotCheck(tools["botcheck"])(wasm) == 1


def test_botcheck_precompiles_a_bot_it_passes(tools, wasm):
    """botcheck -precompile makes the module's native artifact (its header
    names the module's sha256); for a module the check refuses, none."""
    native = GoBotCheck(tools["botcheck"]).precompile(wasm)
    assert native.startswith(f"obgl-native 1\nmodule {hashlib.sha256(wasm).hexdigest()}\nwasmtime ".encode())
    with pytest.raises(RuntimeError, match=r"botcheck -precompile failed \(exit 1\): the module does not export "):
        GoBotCheck(tools["botcheck"]).precompile(EMPTY)


def test_botcheck_measures_a_ring_bot_against_the_house_bots(tools, wasm, tmp_path):
    """With house bots, botcheck measures a six-seat bot's memory at a table
    against them, with its data (here the rules engine with an animal's,
    and the SDK example with none); a heads-up bot has no measurement; a
    bot that would not start is refused."""
    def ring(pkg, cwd):
        out = tmp_path / (pkg.rsplit("/", 1)[1] + ".wasm")
        built = subprocess.run(["go", "build", "-buildmode=c-shared", "-tags", "obgl_ring", "-o", str(out), pkg], cwd=cwd,
                               env={**os.environ, "GOOS": "wasip1", "GOARCH": "wasm"}, capture_output=True, text=True, timeout=600)
        assert built.returncode == 0, built.stderr
        return out

    tgen, example = ring("./guests/tgen", ARENA), ring("./sdk/example", ENGINE)
    animals = os.path.join(ARENA, "guests", "tgen", "animals")
    check = GoBotCheck(tools["botcheck"], house=[f"{a.title()}={tgen}@{animals}/{a}" for a in ("badger", "jaguar")])
    assert 0 < check.measure(tgen.read_bytes(), os.path.join(animals, "cheetah")) < 512 << 20
    assert 0 < check.measure(example.read_bytes(), None) < 512 << 20
    assert check.measure(wasm, None).startswith("a heads-up bot")
    with pytest.raises(RuntimeError, match="no house"):
        GoBotCheck(tools["botcheck"]).measure(example.read_bytes(), None)
    # A rules bot whose rule file does not parse passes the load-time check
    # but would not start: refused, with the file's mistakes and their lines.
    bad = ring("./sdk/rules/testdata/badbook", ENGINE)
    assert GoBotCheck(tools["botcheck"])(bad.read_bytes()) == 2
    with pytest.raises(BotRefused, match=r'(?s)^it would not start: book\.yaml:3:22: .*\nbook\.yaml:4:11: '):
        check.measure(bad.read_bytes(), None)
    # Whether a module fits beside its data (botcheck -data-bytes): it does
    # with 1 MiB, with no data at all, and not with all but a byte of a seat
    # (exit 3, BotRefused); bytes that are not wasm are botcheck's failure.
    plain = GoBotCheck(tools["botcheck"])
    assert plain.fits(example.read_bytes(), 1 << 20) is None and plain.fits(example.read_bytes(), 0) is None
    with pytest.raises(BotRefused, match=r"^its module starts with \d+ MiB of memory, and its 1024 MiB of data leave it 0 MiB, "):
        plain.fits(example.read_bytes(), SEAT_BYTES - 1)
    with pytest.raises(RuntimeError, match=r"^botcheck -data-bytes failed \(exit 2\): "):
        plain.fits(b"MZ", 0)


def _league(bot_site, tools, tmp_path):
    def bots(base, store):
        return Bots(store, LocalFiles(str(tmp_path / "store"), base), LocalCheck(GoBotCheck(tools["botcheck"])),
                    Limits(wasm_bytes=32 << 20, seat_bytes=8 << 20))
    return bot_site(bots)


@pytest.fixture
def league(bot_site, tools, tmp_path):
    with _league(bot_site, tools, tmp_path) as site:
        yield site


async def _token(site, user=USER_A) -> str:
    async with site.browser(user) as browser:
        return (await browser.post("/table/api/token", json={"label": "bot test"})).json()["token"]


def _entry(data: bytes) -> dict:
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


async def _checked(http, auth, sid: str) -> dict:
    """Finalize, then ask after it until the server has checked it: the submission."""
    r = await http.post(f"/table/api/bots/submissions/{sid}/finalize", headers=auth)
    assert r.status_code == 200 and r.json()["state"] == "checking", r.text
    with anyio.fail_after(120):
        while r.json()["state"] == "checking":
            await anyio.sleep(0.1)
            r = await http.get(f"/table/api/bots/submissions/{sid}", headers=auth)
            assert r.status_code == 200, r.text
    return r.json()


async def _upload(http, session: str, data: bytes) -> None:
    done = await http.put(session, content=data, headers={"Content-Range": f"bytes 0-{len(data) - 1}/{len(data)}"})
    assert done.status_code == 200, done.text


@pytest.mark.asyncio
async def test_the_api_takes_a_bot_and_refuses_what_it_should(league, wasm, six):
    heads_up, wasm = wasm, six  # the league takes the six-seat build only
    token = await _token(league)
    auth = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        assert (await http.get("/table/api/bots")).status_code == 401
        # Over a cap: refused before any upload, every problem named.
        r = await http.post("/table/api/bots/submissions", headers=auth,
                            json={"semver": "1.0.0", "name": "mybot", "wasm": {"size": 64 << 20, "sha256": "0" * 64}, "data": []})
        assert r.status_code == 400 and r.json()["problems"] == ["wasm: 67,108,864 bytes is over the 33,554,432-byte cap"]
        # Bytes that are not the ones declared.
        r = await http.post("/table/api/bots/submissions", headers=auth,
                            json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(wasm), "data": [{"path": "d.bin", **_entry(b"declared")}]})
        assert r.status_code == 200, r.text
        sub = r.json()
        for u in sub["uploads"]:
            await _upload(http, u["session"], wasm if u["sha256"] == _entry(wasm)["sha256"] else b"uploaded")
        done = await _checked(http, auth, sub["id"])
        assert done["state"] == "rejected" and done["problems"] == [
            "data file 'd.bin': its sha256 is not the one declared (the file changed, or the upload was damaged)"], done
        # Not a module botcheck can compile, and a module that is not a bot.
        for refused, reason in [(EMPTY + b"\x01\xff", "wasm: not a valid WebAssembly module"),
                                (EMPTY, "wasm: the module does not export _initialize")]:
            r = await http.post("/table/api/bots/submissions", headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(refused)})
            sub = r.json()
            await _upload(http, sub["uploads"][0]["session"], refused)
            done = await _checked(http, auth, sub["id"])
            assert done["state"] == "rejected" and done["problems"][0].startswith(reason), done
        # A heads-up build (the example's default): refused, with how to build it for six seats.
        r = await http.post("/table/api/bots/submissions", headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(heads_up)})
        sub = r.json()
        await _upload(http, sub["uploads"][0]["session"], heads_up)
        done = await _checked(http, auth, sub["id"])
        assert done["state"] == "rejected" and done["problems"] == [NOT_SIX_SEAT] and "obgl_ring" in NOT_SIX_SEAT, done
        # A good one.
        r = await http.post("/table/api/bots/submissions", headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(wasm)})
        sub = r.json()
        await _upload(http, sub["uploads"][0]["session"], wasm)
        assert (await http.get(f"/table/api/bots/submissions/{sub['id']}", headers=auth)).json()["uploads"][0]["done"]
        done = await _checked(http, auth, sub["id"])
        assert done["state"] == "finalized" and done["bot"]["version"] == 1, done
        listed = (await http.get("/table/api/bots", headers=auth)).json()
        assert [(b["name"], b["version"]) for b in listed["bots"]] == [("mybot", 1)] and listed["open"] is None
        # Another account sees none of it.
        other = {"Authorization": f"Bearer {await _token(league, USER_B)}"}
        assert (await http.get("/table/api/bots", headers=other)).json() == {"bots": [], "open": None, "latest": {}}
        assert (await http.get(f"/table/api/bots/submissions/{sub['id']}", headers=other)).status_code == 404
        # A session's address is the permission for its one file: another address is no session.
        r = await http.post("/table/api/bots/submissions", headers=other, json={"semver": "1.0.0", "name": "b", "wasm": _entry(wasm)})
        session = r.json()["uploads"][0]["session"]
        assert session.startswith(f"{league.base}/bots/upload/")
        wrong = session[:-1] + ("0" if session[-1] != "0" else "1")
        assert (await http.put(wrong, headers={"Content-Range": "bytes */8"})).status_code == 404


@pytest.mark.asyncio
async def test_the_sdk_submits_and_lists(league, tools, six, tmp_path):
    wasm = six
    token = await _token(league)
    work = tmp_path / "work"
    (work / "data" / "tables").mkdir(parents=True)
    (work / "bot.wasm").write_bytes(wasm)
    (work / "data" / "tables" / "t.bin").write_bytes(os.urandom(3 << 20))
    (work / "data" / "small.txt").write_bytes(b"hello")
    env = {**os.environ, "OBGL_TABLE": f"{league.base}/table/", "OBGL_TOKEN": token}

    def bot(*args):
        return subprocess.run([tools["bot"], *args], cwd=work, env=env, capture_output=True, text=True, timeout=120)

    done = await anyio.to_thread.run_sync(lambda: bot("list"))
    assert done.returncode == 0 and done.stdout.startswith("no bots submitted yet"), done.stdout + done.stderr
    done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "mybot", "-version", "1.0.0", "-wasm", "bot.wasm", "-data", "data", "-division", "league"))
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    assert re.fullmatch(r"bot mybot: wasm bot\.wasm [\d.]+ MB; data 2 files 3\.1 MB", lines[0]), lines
    assert any(re.search(r"3 files to upload, [\d.]+ MB$", line) for line in lines), lines
    assert lines[-1].startswith("submitted: mybot 1.0.0  ") and lines[-1].endswith("data 2 files 3.1 MB  League Bot"), lines
    assert "checking: the league reads every file back and checks the module" in lines and \
        any(line.startswith("accepted in ") for line in lines), lines
    sid = next(re.match(r"submission ([0-9a-f]{32}):", line) for line in lines if line.startswith("submission ")).group(1)
    done = await anyio.to_thread.run_sync(lambda: bot("status", sid))
    assert done.returncode == 0 and done.stdout.startswith(f"submission {sid}: accepted: mybot 1.0.0  "), done.stdout + done.stderr
    done = await anyio.to_thread.run_sync(lambda: bot("list"))
    assert done.returncode == 0 and done.stdout.splitlines() == [lines[-1].removeprefix("submitted: ")], done.stdout
    # The same files again, numbered otherwise: a second version (no limit but credits), with the number they first had.
    done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "mybot", "-version", "1.0.1", "-wasm", "bot.wasm", "-data", "data", "-division", "league"))
    lines = done.stdout.splitlines()
    assert done.returncode == 0 and lines[-1].startswith("submitted: mybot 1.0.0  "), done.stdout + done.stderr
    assert "its files are those of mybot 1.0.0, so it is filed as 1.0.0, not 1.0.1: a version's files keep their first number" \
        in lines, lines
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        listed = (await http.get("/table/api/bots", headers={"Authorization": f"Bearer {token}"})).json()
    assert [(b["version"], b["semver"]) for b in listed["bots"]] == [(1, "1.0.0"), (2, "1.0.0")] and listed["latest"] == {"mybot": "1.0.0"}
    # Other files under a number the name has: refused, before anything is uploaded.
    (work / "bot.wasm").write_bytes((work / "bot.wasm").read_bytes() + b"\0")
    done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "mybot", "-version", "1.0.0", "-wasm", "bot.wasm", "-data", "data", "-division", "league"))
    assert done.returncode == 1 and "mybot 1.0.0 is already a version of yours with other files" in done.stderr, done.stderr
    del env["OBGL_TOKEN"]
    done = await anyio.to_thread.run_sync(lambda: bot("list"))
    assert done.returncode == 1 and "no program token" in done.stderr, done.stderr


@pytest.mark.asyncio
async def test_the_sdk_submit_plays_a_session_and_plays_a_stored_version_again(bot_site, tools, tmp_path, sessionplan, pool_file,
                                                                             monkeypatch):
    """A six-seat bot submitted plays its session, paid for; submit with
    no -wasm plays the stored version again, with nothing uploaded."""
    from conftest import Wiring
    from session_queue import GoPlanner, SessionQueue
    from session_start import SessionStarter, load_pool
    from test_session_queue import Ran
    import session_blobs

    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")  # sessions are watched there (as start_site)
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())
    ring = tmp_path / "ring.wasm"
    built = subprocess.run(["go", "build", "-buildmode=c-shared", "-tags", "obgl_ring", "-o", str(ring), "./sdk/example"], cwd=ENGINE,
                           env={**os.environ, "GOOS": "wasip1", "GOARCH": "wasm"}, capture_output=True, text=True, timeout=600)
    assert built.returncode == 0, built.stderr
    ran = Ran()

    def wiring(base, store):
        bots = Bots(store, LocalFiles(str(tmp_path / "store"), base), LocalCheck(GoBotCheck(tools["botcheck"])), Limits())
        queue = SessionQueue(store, GoPlanner(sessionplan), ran.runner(store))
        return Wiring(bots, session_starter=SessionStarter(queue, bots, "tmg-bots", load_pool(pool_file(), "tmg-bots")))

    with bot_site(wiring) as league:
        env = {**os.environ, "OBGL_TABLE": f"{league.base}/table/", "OBGL_TOKEN": await _token(league)}

        def bot(*args):
            return subprocess.run([tools["bot"], *args], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)

        done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "ringbot", "-version", "0.1.0", "-wasm", "ring.wasm", "-division", "beginner"))
        assert done.returncode == 0, done.stdout + done.stderr
        page = re.escape(f"{league.base}/table/sessions/") + r"s-[0-9a-f]{16}"
        assert re.search(r"^session s-[0-9a-f]{16}, filed with this version; its report says how it went and what it cost: " + page + "$", done.stdout, re.M), done.stdout
        for again in ((), ("-version", "0.1.0"), ("-version", "1")):  # its newest; by its semver; by the league's number
            done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "ringbot", "-division", "beginner", *again))
            assert done.returncode == 0 and re.fullmatch(r"session s-[0-9a-f]{16}: queued, and paid for; its report: " + page + "\n",
                                                          done.stdout), (again, done.stdout + done.stderr)
        for args, why in ((("-division", "league"), "you have no bot 'ringbot' in league"),
                          (("-division", "beginner", "-data", "data"), "-data goes with -wasm"),
                          ((), 'division "": beginner, league'),
                          (("-division", "practice"), 'division "practice": beginner, league'),
                          (("-division", "beginner", "-wasm", "ring.wasm"), "-version MAJOR.MINOR.PATCH goes with -wasm"),
                          (("-division", "beginner", "-version", "0.2.0"), "you have no bot 'ringbot' at version 0.2.0 in beginner"),
                          (("-division", "beginner", "-size", "5000"), "size 5000: 10000 or 100000 hands")):
            done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "ringbot", *args))
            assert done.returncode == 1 and why in done.stderr, (args, done.stderr)
        assert len(ran.requests) == 4
        assert (await league.store.get("credits", f"github:{USER_A['id']}"))["balance"] == 600
