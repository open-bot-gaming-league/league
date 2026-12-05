"""The ring table page (poker/arena/cmd/ringtable/static) in a real (headless)
browser: it goes to sleep when its tab is hidden or nobody has touched it, and
Resume starts it again (ring_browser_check.py, with its own fake of the ring
table's API).

Skips itself unless OBGL_BROWSER_PYTHON names a python with Playwright
(OBGL_BROWSER_CHROME: the Chrome to use).

    OBGL_BROWSER_PYTHON=... python -m pytest mcp/test_ring_browser.py -q
"""

import os
import subprocess

import pytest

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ring_browser_check.py")

pytestmark = pytest.mark.browser


@pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
def test_the_ring_page_sleeps_when_nobody_is_watching():
    r = subprocess.run([BROWSER_PYTHON, CHECK], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr
