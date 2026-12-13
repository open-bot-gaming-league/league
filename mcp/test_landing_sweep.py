"""The landing page's layout at every window (landing_sweep_check.py), opt in: a few minutes of headless Chrome, for
a change to the landing page's layout. The regular browser check (test_site_browser.py) tries the shapes and the
windows where the layout has broken before.

    OBGL_LAYOUT_SWEEP=1 OBGL_BROWSER_PYTHON=... python -m pytest mcp/test_landing_sweep.py -q
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio.to_thread
import pytest

import server
from conftest import _site
from oauth.store import MemoryStore

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "landing_sweep_check.py")

pytestmark = [pytest.mark.browser, pytest.mark.layout_sweep]


@pytest.mark.asyncio
@pytest.mark.skipif(os.environ.get("OBGL_LAYOUT_SWEEP") != "1", reason="the landing page's layout sweep: set OBGL_LAYOUT_SWEEP=1")
@pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
async def test_the_landing_page_fits_every_window(serve_asgi, free_port):
    with _site(serve_asgi, free_port, MemoryStore()) as site:
        env = dict(os.environ, OBGL_LEAGUE_CONNECTOR=server.CONNECTOR_URL)  # the cards with the league's address
        r = await anyio.to_thread.run_sync(lambda: subprocess.run([BROWSER_PYTHON, CHECK, site.base], capture_output=True,
                                                                  text=True, timeout=1200, env=env))
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]
