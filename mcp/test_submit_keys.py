"""Submit keys (submit_keys.py): the New Bot Version dialog's short-lived key
for a coach's agent, on the bot submission routes (bot_web.py, bots.py)
with the real wasm check and the SDK's `bot` command. What a key may do,
what spends it, and everything it may not do. Skips without `go` on PATH."""

import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio
import anyio.to_thread
import httpx2
import pytest

import submit_keys
from conftest import USER_A, USER_B
from test_bot_submit import EMPTY, _checked, _entry, _token, _upload, league, six, tools, wasm  # noqa: F401  (fixtures)

pytestmark = pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")

ALICE = f"github:{USER_A['id']}"
SUBS = "/table/api/bots/submissions"


async def _key(site, user=USER_A) -> str:
    async with site.browser(user) as browser:
        r = await browser.post("/table/api/submit-key", json={})
        assert r.status_code == 200, r.text
        got = r.json()
        assert set(got) == {"key", "use_until"} and abs(got["use_until"] - (time.time() + submit_keys.LIFE)) < 60, got
        return got["key"]


async def _submit(http, auth, data: bytes, name="mybot") -> dict:
    """Start, upload and finalize a submission: what the check made of it."""
    r = await http.post(SUBS, headers=auth, json={"semver": "1.0.0", "name": name, "wasm": _entry(data)})
    assert r.status_code == 200, r.text
    sub = r.json()
    for u in sub["uploads"]:
        await _upload(http, u["session"], data)
    return await _checked(http, auth, sub["id"])


@pytest.mark.asyncio
async def test_a_submit_key_files_one_version_and_does_nothing_else(league, six):
    key = await _key(league)
    assert key.startswith("obgl_sk_") and len(key) >= 8 + 43
    record = await league.store.get("submit-keys", submit_keys.key_of(key))
    assert record["account"] == ALICE and record["use_until"] - record["created_at"] == submit_keys.LIFE \
        and record["expires_at"] - record["created_at"] == submit_keys.READ_FOR and key not in repr(record), record
    auth = {"Authorization": f"Bearer {key}"}
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        # Nothing but the submission routes: the rest of the API refuses it, and says what does.
        for method, path, body in [("GET", "/table/api/bots", None), ("POST", "/table/api/bots/sessions", {"bot": "mybot"}),
                                   ("GET", "/table/api/token", None), ("POST", "/table/api/token", {}),
                                   ("POST", "/table/api/token/regenerate", {}), ("POST", "/table/api/token/revoke", {}),
                                   ("POST", "/table/api/submit-key", {}), ("GET", "/table/api/info", None)]:
            r = await http.request(method, path, headers=auth, json=body)
            assert r.status_code == 403 and r.json()["error"].startswith("a submit key only submits a bot"), (path, r.text)
        # A page is the browser's: the key is not a sign-in.
        r = await http.get("/table/bots/", headers=auth)
        assert r.status_code == 303 and "/table/signin" in r.headers["location"], r.status_code
        # A submission the account's program made is not the key's to read or finalize.
        program = {"Authorization": f"Bearer {await _token(league)}"}
        theirs = (await http.post(SUBS, headers=program, json={"semver": "1.0.0", "name": "other", "wasm": _entry(six)})).json()
        for method, path in [("GET", f"{SUBS}/{theirs['id']}"), ("POST", f"{SUBS}/{theirs['id']}/finalize")]:
            r = await http.request(method, path, headers=auth)
            assert r.status_code == 404, (path, r.text)
        # Nor is it the key's by declaring the same files: the key starts its own (the account's open one gives way).
        mine = await http.post(SUBS, headers=auth, json={"semver": "1.0.0", "name": "other", "wasm": _entry(six)})
        assert mine.status_code == 200 and mine.json()["id"] != theirs["id"], mine.text
        # A module the check rejects does not spend it: the agent fixes the bot and submits again.
        done = await _submit(http, auth, EMPTY)
        assert done["state"] == "rejected", done
        assert "spent_at" not in await league.store.get("submit-keys", submit_keys.key_of(key))
        done = await _submit(http, auth, six)
        assert done["state"] == "finalized" and done["bot"]["version"] == 1, done
        record = await league.store.get("submit-keys", submit_keys.key_of(key))
        assert record["version"] == 1 and record["spent_at"] >= record["created_at"], record
        # Spent: it submits no more, but still reads what it submitted.
        r = await http.post(SUBS, headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(six)})
        assert r.status_code == 403 and r.json()["problems"] == ["that submit key was used: it filed version 1"], r.text
        r = await http.get(f"{SUBS}/{done['id']}", headers=auth)
        assert r.status_code == 200 and r.json()["state"] == "finalized", r.text
        # The version is the account's, as any other.
        listed = (await http.get("/table/api/bots", headers=program)).json()
        assert [(b["name"], b["version"]) for b in listed["bots"]] == [("mybot", 1)], listed
        # Another account's key reads none of it; a made-up key is no key.
        other = {"Authorization": f"Bearer {await _key(league, USER_B)}"}
        assert (await http.get(f"{SUBS}/{done['id']}", headers=other)).status_code == 404
        for made_up in ("obgl_sk_" + "A" * 43, key[:-1] + ("A" if key[-1] != "A" else "B"), "obgl_sk_"):
            r = await http.get(f"{SUBS}/{done['id']}", headers={"Authorization": f"Bearer {made_up}"})
            assert r.status_code == 401 and "New Bot Version" in r.json()["error"], (made_up, r.text)


@pytest.mark.asyncio
async def test_a_submit_key_past_its_hour_submits_no_more_and_reads_until_its_end(league, six):
    key = await _key(league)
    at = submit_keys.key_of(key)
    auth = {"Authorization": f"Bearer {key}"}
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        r = await http.post(SUBS, headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(six)})
        sub = r.json()
        for u in sub["uploads"]:
            await _upload(http, u["session"], six)
        # Its hour ends with the submission uploaded: finalizing it is refused, the submission left open.
        record = await league.store.get("submit-keys", at)
        await league.store.put("submit-keys", at, {**record, "use_until": int(time.time()) - 1})
        r = await http.post(f"{SUBS}/{sub['id']}/finalize", headers=auth)
        assert r.status_code == 403 and r.json()["problems"] == ["that submit key has expired"], r.text
        r = await http.post(SUBS, headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(six)})
        assert r.status_code == 403 and r.json()["problems"] == ["that submit key has expired"], r.text
        r = await http.get(f"{SUBS}/{sub['id']}", headers=auth)
        assert r.status_code == 200 and r.json()["state"] == "open", r.text
        # Past its reading time it is no key at all.
        await league.store.put("submit-keys", at, {**record, "use_until": int(time.time()) - 2, "expires_at": int(time.time()) - 1})
        r = await http.get(f"{SUBS}/{sub['id']}", headers=auth)
        assert r.status_code == 401, r.text


@pytest.mark.asyncio
async def test_a_submit_key_files_at_most_one_version(league, six):
    """Spent while a submission of its was being checked (another of its
    versions filed): the check rejects the second, in the transaction that
    would have filed it."""
    key = await _key(league)
    at = submit_keys.key_of(key)
    auth = {"Authorization": f"Bearer {key}"}
    async with httpx2.AsyncClient(base_url=league.base, timeout=60) as http:
        sub = (await http.post(SUBS, headers=auth, json={"semver": "1.0.0", "name": "mybot", "wasm": _entry(six)})).json()
        for u in sub["uploads"]:
            await _upload(http, u["session"], six)
        record = await league.store.get("submit-keys", at)
        await league.store.put("submit-keys", at, submit_keys.spent(record, 7, time.time()))
        r = await http.post(f"{SUBS}/{sub['id']}/finalize", headers=auth)
        assert r.status_code == 403 and r.json()["problems"] == ["that submit key was used: it filed version 7"], r.text
        # Spent between the finalize and the check: the check rejects it.
        await league.store.put("submit-keys", at, record)
        assert (await http.post(f"{SUBS}/{sub['id']}/finalize", headers=auth)).json()["state"] == "checking"
        await league.store.put("submit-keys", at, submit_keys.spent(record, 7, time.time()))
        with anyio.fail_after(120):
            while (got := (await http.get(f"{SUBS}/{sub['id']}", headers=auth)).json())["state"] == "checking":
                await anyio.sleep(0.1)
        assert got["state"] == "rejected" and got["problems"] == [submit_keys.SPENT_AGAIN], got
        program = {"Authorization": f"Bearer {await _token(league)}"}
        assert (await http.get("/table/api/bots", headers=program)).json()["bots"] == []


@pytest.mark.asyncio
async def test_only_the_signed_in_browser_mints_a_key_and_not_too_fast(league):
    async with httpx2.AsyncClient(base_url=league.base, timeout=30) as http:
        r = await http.post("/table/api/submit-key", json={})
        assert r.status_code == 401, r.text
        program = {"Authorization": f"Bearer {await _token(league)}"}
        r = await http.post("/table/api/submit-key", headers=program, json={})
        assert r.status_code == 403, r.text
    async with league.browser(USER_A) as browser:
        r = await browser.post("/table/api/submit-key", json={}, headers={"Origin": "https://elsewhere.example"})
        assert r.status_code == 403, r.text
        keys = set()
        for _ in range(int(submit_keys.BURST)):  # the refusals above minted none
            r = await browser.post("/table/api/submit-key", json={})
            assert r.status_code == 200, (len(keys), r.text)
            keys.add(r.json()["key"])
        assert len(keys) == int(submit_keys.BURST)  # each one new
        r = await browser.post("/table/api/submit-key", json={})
        assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1, r.text


@pytest.mark.asyncio
async def test_the_sdk_submits_with_a_submit_key(league, tools, six, tmp_path):
    key = await _key(league)
    work = tmp_path / "work"
    work.mkdir()
    (work / "bot.wasm").write_bytes(six)
    env = {**os.environ, "OBGL_TABLE": f"{league.base}/table/", "OBGL_TOKEN": key}

    def bot(*args):
        return subprocess.run([tools["bot"], *args], cwd=work, env=env, capture_output=True, text=True, timeout=120)

    done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "mybot", "-version", "1.0.0", "-wasm", "bot.wasm", "-division", "beginner"))
    assert done.returncode == 0 and done.stdout.splitlines()[-1].startswith("submitted: mybot 1.0.0  "), done.stdout + done.stderr
    done = await anyio.to_thread.run_sync(lambda: bot("submit", "-name", "mybot", "-version", "1.0.0", "-wasm", "bot.wasm", "-division", "beginner"))
    assert done.returncode == 1 and "403 that submit key was used: it filed version 1" in done.stderr \
        and "program token" not in done.stderr, done.stderr
    done = await anyio.to_thread.run_sync(lambda: bot("list"))
    assert done.returncode == 1 and "403 a submit key only submits a bot" in done.stderr, done.stderr
