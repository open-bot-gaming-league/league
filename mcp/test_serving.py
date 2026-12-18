"""serving.py: the image's web servers keep idle connections past the
front end's 600 s, and each is started through it."""

import os
import re

import serving

HERE = os.path.dirname(os.path.abspath(__file__))


def test_idle_connections_are_kept_past_the_front_ends_600_s():
    c = serving.config(lambda scope, receive, send: None, host="127.0.0.1", port=0)
    assert c.timeout_keep_alive == serving.KEEP_ALIVE_S > 600
    assert c.host == "127.0.0.1"


def test_each_served_module_starts_uvicorn_through_serving():
    """server.py and session_worker.py (the image's two web servers) build
    their config with serving.config, and no module starts uvicorn without it."""
    for name in ("server.py", "session_worker.py"):
        assert "serving.config(" in open(os.path.join(HERE, name)).read(), name
    for name in sorted(os.listdir(HERE)):
        if name.endswith(".py") and name not in ("serving.py", "conftest.py") and not name.startswith("test_"):
            text = open(os.path.join(HERE, name)).read()
            assert not re.search(r"uvicorn\.(Config|run)\(", text), name


def test_the_image_has_serving():
    dockerfile = open(os.path.join(HERE, "..", "deploy", "cloudrun", "Dockerfile")).read()
    assert "mcp/serving.py" in dockerfile
