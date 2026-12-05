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
import sys
from collections import Counter

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ring_browser_check import unexpected_errors

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ring_browser_check.py")


@pytest.mark.browser
@pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
def test_the_ring_page_sleeps_when_nobody_is_watching():
    r = subprocess.run([BROWSER_PYTHON, CHECK], capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stdout + r.stderr


GONE = "http://127.0.0.1:1/api/state?table=t1"


def test_a_404_for_a_closed_table_is_passed_over_whenever_chrome_logs_it():
    """The REPLACED step's expected 404 can be logged after the step has
    ended: the line is matched by the URL it is about, not by when it
    came."""
    late = [("other line", ""), ("Failed to load resource: the server responded with a status of 404 (Not Found)", GONE)]
    assert unexpected_errors(late, Counter({GONE: 1})) == ["other line"]


def test_only_as_many_404s_as_the_closed_table_got_are_passed_over():
    line = "Failed to load resource: the server responded with a status of 404 (Not Found)"
    other = "http://127.0.0.1:1/ring.css"
    assert unexpected_errors([(line, GONE), (line, GONE)], Counter({GONE: 1})) == [line]
    assert unexpected_errors([(line, other)], Counter({GONE: 1})) == [line]
    assert unexpected_errors([(line, GONE)], Counter()) == [line]
