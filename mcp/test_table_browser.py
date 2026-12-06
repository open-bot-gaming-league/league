"""The table page in a real (headless) browser: our server and a fake
GitHub in-process (the `site` fixture), a program here over HTTP with a
program token, and table_browser_check.py driving
Chrome in a subprocess, step by step.

Skips itself unless OBGL_BROWSER_PYTHON names a python with Playwright
(OBGL_BROWSER_CHROME: the Chrome to use) and the live table is up.

    OBGL_BROWSER_PYTHON=... python -m pytest mcp/test_table_browser.py -q
"""

import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio.to_thread
import httpx2
import pytest

from table_client import TableClient

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "table_browser_check.py")


def _table_up() -> bool:
    try:
        TableClient().info()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.browser  # headless Chrome: the gate runs these in its Firestore pass only

needs_browser = [
    pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set"),
    pytest.mark.skipif(not _table_up(), reason="live table not reachable at localhost:9777"),
]


class Browser:
    def __init__(self, base):
        self.proc = subprocess.Popen(
            [BROWSER_PYTHON, CHECK, base, os.environ.get("OBGL_BROWSER_SHOTS", "")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )

    async def do(self, command: str) -> list[str]:
        def roundtrip():
            self.proc.stdin.write(command + "\n")
            self.proc.stdin.flush()
            return self.proc.stdout.readline().strip()

        answer = await anyio.to_thread.run_sync(roundtrip)
        assert answer.startswith("OK"), f"{command}: {answer or 'no answer (the browser script died)'}"
        return answer.split()[1:]

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)


class Program:
    """A program at the table, with a program token: the API calls the Go SDK makes."""

    def __init__(self, http, token):
        self.http, self.headers = http, {"Authorization": f"Bearer {token}"}

    async def state(self):
        r = await self.http.get("/table/api/state", params={"brief": "1"}, headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()

    async def move(self, s):
        if s["over"]:
            r = await self.http.post("/table/api/next", json={"hand": s["hand"]}, headers=self.headers)
        else:
            kind = "check" if s["legal"]["check"] else "call"
            r = await self.http.post("/table/api/act", json={"hand": s["hand"], "step": s["step"], "kind": kind}, headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()


@pytest.mark.asyncio
@needs_browser[0]
@needs_browser[1]
async def test_the_table_page_with_a_program_at_it(site):
    browser = Browser(site.base)
    try:
        await browser.do("PLAY")  # the account's table, made and played in the page
        await browser.do("SIZER")  # detents, snap, the bb box, the keys; the bet sent is the amount shown
        await browser.do("KEYS")  # F, C, N, Enter; A no longer goes all-in
        await browser.do("MEMORY")  # one remembered size per spot, across hands
        await browser.do("RAISE")  # the dock at phone width; a bet off the menu, typed in bb
        hand, step = map(int, await browser.do("STATE"))
        # A program with a token, made in the page, plays the same table from where the page left it;
        # every move shows up on the page, in order.
        token = (await browser.do("TOKEN my bot"))[0]
        async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
            prog = Program(http, token)
            p = await prog.state()
            assert (p["hand"], p["step"]) == (hand, step)
            for n in range(6):
                p = await prog.move(p)
                # The first move lands on a quiet page, which polls every 3 s; once someone else is
                # playing it polls every second, and each move shows within EXPECT's 2.5 s.
                await browser.do(f"{'CATCHUP' if n == 0 else 'EXPECT'} {p['hand']} {p['step']}")
            await browser.do("PRESENCE \u201cmy bot\u201d is playing")
            # The page's score is the table's: it moves as the program's hands end.
            assert (await browser.do("SCORE"))[0] == str(p["hand"] - (0 if p["over"] else 1))
            # Asleep: a page that has nothing to show for a while, or whose tab goes to the background,
            # stops asking the server (counted by the browser) until Resume; a game a program keeps
            # playing keeps it awake.
            await browser.do("SLEEPER 4")
            for _ in range(5):  # 10 s of play against a 4 s idle limit
                await anyio.sleep(2)
                p = await prog.move(p)
            await browser.do("AWAKE")
            await browser.do("ASLEEP")  # the program stopped: idle
            p = await prog.move(p)  # what happens while it sleeps shows on Resume
            await browser.do(f"RESUME {p['hand']} {p['step']}")
            await browser.do("HIDE")
            p = await prog.move(p)
            await browser.do("SHOW")
            await browser.do(f"RESUME {p['hand']} {p['step']}")
            await browser.do(f"CATCHUP {p['hand']} {p['step']}")  # the first page is still playing out the moves it was not asked to wait for
            # Regenerate: the old token is refused at once, the new one plays; then revoke it.
            new = (await browser.do("REGENERATE"))[0]
            assert new != token
            assert (await http.get("/table/api/state", headers=prog.headers)).status_code == 401
            prog = Program(http, new)
            await prog.state()
            await browser.do("REVOKE")
            assert (await http.get("/table/api/state", headers=prog.headers)).status_code == 401
        # An old watch link, opened signed out, ends on the account's table after sign-in.
        assert await browser.do("OLDLINK") == [str(p["hand"]), str(p["step"])]
        await browser.do("LINK")  # a table link with a query, through the sign-in page, comes back whole
        await browser.do("DONE")
    finally:
        browser.close()


ENGINE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "poker", "engine")


async def _watch_your_bot(site, tmp_path, hands, jump_hands):
    """Watch your bot: the SDK's example bot plays `hands` hands at full speed with a program token; the
    page replays every one of them, with every move, then catches up; a second run of `jump_hands` is
    skipped with Jump to latest."""
    example = str(tmp_path / "example")
    built = await anyio.to_thread.run_sync(lambda: subprocess.run(
        ["go", "build", "-o", example, "./sdk/example"], cwd=ENGINE, capture_output=True, text=True, timeout=300))
    assert built.returncode == 0, built.stderr
    browser = Browser(site.base)
    try:
        await browser.do("PLAY")
        token = (await browser.do("TOKEN my bot"))[0]
        env = {**os.environ, "OBGL_TABLE": f"{site.base}/table/", "OBGL_TOKEN": token}

        async def bot_plays(n):
            return await anyio.to_thread.run_sync(lambda: subprocess.run(
                [example, "-table", "-hands", str(n)], env=env, capture_output=True, text=True, timeout=600))

        async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
            prog = Program(http, token)
            before = (await prog.state())["hand"]
            run = await bot_plays(hands)
            assert run.returncode == 0, run.stdout + run.stderr
            r = await http.get("/table/api/state", params={"since": str(before - 1)}, headers=prog.headers)
            records = [h for h in r.json()["history"] if h["number"] >= before]
            assert len(records) >= hands, len(records)
            spec = ",".join(f"{h['number']}:{len(h['events'])}" for h in records)
            replayed, shown = map(int, await browser.do(f"SHOWN {spec}"))
            assert shown == len(records) and replayed >= len(records) - 2, (replayed, shown)
            # Again, and this time skip to the end.
            async with anyio.create_task_group() as tg:
                tg.start_soon(bot_plays, jump_hands)
                await browser.do("JUMP")
        await browser.do("DONE")
    finally:
        browser.close()


@pytest.mark.asyncio
@needs_browser[0]
@needs_browser[1]
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
async def test_watch_your_bot(site, tmp_path):
    """The routine check: 5 hands replayed, then a 5-hand run jumped."""
    await _watch_your_bot(site, tmp_path, 5, 5)


@pytest.mark.asyncio
@pytest.mark.many_hands
@needs_browser[0]
@needs_browser[1]
@pytest.mark.skipif(shutil.which("go") is None, reason="no go on PATH")
@pytest.mark.skipif(os.environ.get("OBGL_MANY_HANDS") != "1", reason="the many-hands replay: set OBGL_MANY_HANDS=1")
async def test_watch_your_bot_many_hands(site, tmp_path):
    """The long check, opt in: 50 hands replayed, then a 40-hand run jumped."""
    await _watch_your_bot(site, tmp_path, 50, 40)
