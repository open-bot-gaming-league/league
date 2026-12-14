"""The dev sign-in in a real (headless) browser: our server in-process
with OBGL_DEV_SIGNIN on, dev_signin_browser_check.py driving Chrome in a
subprocess. Skips itself unless OBGL_BROWSER_PYTHON names a python with
Playwright (OBGL_BROWSER_CHROME: the Chrome to use).

    OBGL_BROWSER_PYTHON=... python -m pytest mcp/test_dev_signin_browser.py -q
"""

import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import anyio.to_thread
import pytest

import server as server_module
from oauth import OAuthConfig

BROWSER_PYTHON = os.environ.get("OBGL_BROWSER_PYTHON")
CHECK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dev_signin_browser_check.py")

pytestmark = pytest.mark.browser


@pytest.mark.asyncio
@pytest.mark.skipif(not BROWSER_PYTHON, reason="OBGL_BROWSER_PYTHON (a python with playwright) not set")
async def test_a_person_signs_in_by_name(serve_asgi, free_port):
    base = f"http://127.0.0.1:{free_port}"
    config = OAuthConfig.from_env({"OBGL_PUBLIC_URL": base, "OBGL_AUTH_STORE": "memory", "OBGL_DEV_SIGNIN": "1"}, "/mcp")
    with serve_asgi(server_module.build_server(config).streamable_http_app(), free_port):
        r = await anyio.to_thread.run_sync(lambda: subprocess.run([BROWSER_PYTHON, CHECK, base, "alice"],
                                                                  capture_output=True, text=True, timeout=120))
    assert r.returncode == 0, r.stdout + r.stderr
    assert await config.store.get("accounts", "dev:alice") is not None
