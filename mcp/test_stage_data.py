"""deploy/local/stage-data.sh fails when either manifest does not match the
staged data: the heads-up bots' (bot-data.sha256) and the ring table's
(ring-data.sha256). Run on a copy of the script with synthetic data and
manifests, so the case where only one of them is wrong can be built."""

import hashlib
import os
import shutil
import subprocess

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
STAGED = ["abs-200-200-200.bin", "abs-2000-2000-2000-p3.bin", "turtle-k200-1500.bp", "ox-k2000-1e9.bp"]
SOURCES = ["abs-200-200-200.bin", "abs-2000-2000-2000-p3.bin", "cfrbr-k200-1500.bp", "plain-k2000-1000000000.bp"]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _stage(tmp_path, heads_up_ok, ring_ok):
    local = tmp_path / "repo" / "deploy" / "local"
    cloudrun = tmp_path / "repo" / "deploy" / "cloudrun"
    local.mkdir(parents=True)
    cloudrun.mkdir(parents=True)
    for f in ("stage-data.sh", "common.sh"):
        shutil.copy(os.path.join(ROOT, "deploy", "local", f), local / f)
    example = os.path.join(ROOT, "deploy", "cloudrun", "served.example.json")
    shutil.copy(example, cloudrun / "served.example.json")
    src, pilot = tmp_path / "src", tmp_path / "pilot1"
    src.mkdir()
    pilot.mkdir()
    lines = []
    for staged, source in zip(STAGED, SOURCES):
        body = f"bytes of {staged}".encode()
        (src / source).write_bytes(body)
        lines.append(f"{_sha(body)}  {staged}")
    lines.append(f"{_sha(open(example, 'rb').read())}  served.json")
    if not heads_up_ok:
        lines[0] = f"{'0' * 64}  {STAGED[0]}"
    (local / "bot-data.sha256").write_text("\n".join(lines) + "\n")
    weights = b"weights"
    (pilot / "pilot1.bin").write_bytes(weights)
    (local / "ring-data.sha256").write_text(f"{_sha(weights) if ring_ok else '0' * 64}  pilot1/pilot1.bin\n")
    env = dict(os.environ, OBGL_LOCAL_ROOT=str(tmp_path / "root"), OBGL_BOT_SRC=str(src), OBGL_PILOT1_DATA=str(pilot))
    env.pop("OBGL_LOCAL_DATA", None)
    return subprocess.run(["bash", str(local / "stage-data.sh")], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("heads_up_ok,ring_ok,code", [(True, True, 0), (False, True, 1), (True, False, 1)])
def test_stage_data_fails_when_either_manifest_does_not_match(tmp_path, heads_up_ok, ring_ok, code):
    r = _stage(tmp_path, heads_up_ok, ring_ok)
    assert r.returncode == code, (r.stdout, r.stderr)
    if code == 0:
        assert "matches bot-data.sha256" in r.stdout and "matches ring-data.sha256" in r.stdout
