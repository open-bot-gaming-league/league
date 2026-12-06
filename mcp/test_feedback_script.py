"""deploy/cloudrun/feedback.py against the Firestore emulator: counts by
default (nothing of what was said), the text with --text, oldest first,
control characters escaped."""

import os
import subprocess
import sys
import time
import uuid

import pytest

from feedback import Feedback
from oauth.store import FirestoreStore

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "deploy", "cloudrun", "feedback.py")


def _run(project, *args):
    env = dict(os.environ, GOOGLE_CLOUD_PROJECT=project)
    return subprocess.run([sys.executable, SCRIPT, "--project", project, *args], capture_output=True, text=True, env=env, timeout=60)


@pytest.mark.asyncio
async def test_counts_by_default_and_the_text_on_request():
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    project = f"demo-obgl-{uuid.uuid4().hex[:12]}"
    store = FirestoreStore(project)
    now = time.time()
    await Feedback(store, lambda: now - 3 * 86400).send("old news", "https://x/a", "github:1", None)
    await Feedback(store, lambda: now - 60).send("the slider\nis fiddly", "https://x/table/ring/", "github:1", None)
    await Feedback(store, lambda: now - 30).send("hello", "", None, "1.2.3.4")
    await Feedback(store, lambda: now - 20).send("red \x1b[31mtext\r\nnext", "https://x/\x07", None, "1.2.3.4")
    counts = _run(project)
    assert counts.returncode == 0, counts.stderr
    assert counts.stdout.startswith("3 in the last 1 day(s)\n") and "slider" not in counts.stdout and "hello" not in counts.stdout
    text = _run(project, "--days", "7", "--text")
    assert text.returncode == 0, text.stderr
    out = text.stdout
    assert out.startswith("4 in the last 7 day(s)\n")
    assert out.index("old news") < out.index("the slider") < out.index("hello")  # oldest first
    assert "github:1  https://x/table/ring/\n    the slider\n    is fiddly" in out and "anonymous  (no page)\n    hello" in out
    # What a sender typed reaches the terminal escaped: no escape sequence, no bell; its lines stay lines.
    assert "\x1b" not in out and "\x07" not in out and "\r" not in out
    assert "anonymous  https://x/\\x07\n    red \\x1b[31mtext\\r\n    next" in out
