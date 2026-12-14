"""The ring table page in a real (headless) browser against a real ring
table and the real site: a coach seats their own bot from Change Player
and it plays; a visitor's table says it is not saved
(ring_version_browser_check.py, in a subprocess).

Skips itself unless OBGL_BROWSER_PYTHON names a python with Playwright
(OBGL_BROWSER_CHROME: the Chrome to use)."""

import json
import os
import subprocess
import sys

import anyio.to_thread
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conftest import USER_A  # noqa: E402
from test_ring_version_seated import league, parts, ring, submitted  # noqa: E402,F401  (the fixtures)

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ring_version_browser_check.py")

pytestmark = pytest.mark.browser


@pytest.mark.asyncio
@pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
async def test_a_coach_seats_their_bot_from_the_page(league, parts):
    await submitted(league, parts["six"].read_bytes())
    async with league.browser(USER_A) as alice:
        cookies = [{"name": c.name, "value": c.value, "path": c.path} for c in alice.cookies.jar]
    argv = [BROWSER_PYTHON, CHECK, league.base, json.dumps(cookies)]
    r = await anyio.to_thread.run_sync(lambda: subprocess.run(argv, capture_output=True, text=True, timeout=300))
    assert r.returncode == 0, r.stdout + r.stderr
