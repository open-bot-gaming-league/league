"""The league's header on the session pages in a real (headless) browser:
our server with a session directory and a fake GitHub in-process,
site_browser_check.py driving Chrome in a subprocess. (The ring and
heads-up pages' header is checked by their own browser checks.)

Skips itself unless OBGL_BROWSER_PYTHON names a python with Playwright
(OBGL_BROWSER_CHROME: the Chrome to use).

    OBGL_BROWSER_PYTHON=... python -m pytest mcp/test_site_browser.py -q
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio.to_thread
import pytest

import server
from conftest import USER_A, _site
from oauth.store import MemoryStore
from test_session_web import _copy

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "site_browser_check.py")

pytestmark = pytest.mark.browser


@pytest.mark.asyncio
@pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
async def test_the_session_pages_have_the_league_header(serve_asgi, free_port, monkeypatch, tmp_path):
    _copy(tmp_path, "alices", f"github:{USER_A['id']}")
    monkeypatch.setenv("OBGL_SESSIONS_DIR", str(tmp_path))
    # A ring table the header links to: the check never opens it, so nothing need answer there.
    monkeypatch.setenv("OBGL_RING_URL", "http://127.0.0.1:1/")
    with _site(serve_asgi, free_port, MemoryStore()) as site:
        argv = [BROWSER_PYTHON, CHECK, site.base] + ([os.environ["OBGL_BROWSER_SHOTS"]] if os.environ.get("OBGL_BROWSER_SHOTS") else [])
        env = dict(os.environ, OBGL_LEAGUE_CONNECTOR=server.CONNECTOR_URL)  # the cards measured with the league's address
        r = await anyio.to_thread.run_sync(lambda: subprocess.run(argv, capture_output=True, text=True, timeout=300, env=env))
    assert r.returncode == 0, r.stdout + r.stderr
