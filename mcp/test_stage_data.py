"""deploy/local/stage-data.sh fails when the staged data does not match
ring-data.sha256, and when a bot's directory is not named. Run on a copy
of the script with synthetic data and manifest."""

import hashlib
import os
import shutil
import subprocess

import pytest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
# The six-seat bots' data: (the variable naming its directory, its staged directory, its file).
RING = [("OBGL_PIRANHA_DATA", "piranha", "piranha.bin"), ("OBGL_STURGEON_DATA", "sturgeon", "cfr6.bp")]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _stage(tmp_path, ring_ok, drop=None):
    local = tmp_path / "repo" / "deploy" / "local"
    local.mkdir(parents=True)
    for f in ("stage-data.sh", "common.sh"):
        shutil.copy(os.path.join(ROOT, "deploy", "local", f), local / f)
    ring, dirs = [], {}
    for var, sub, name in RING:
        d = tmp_path / sub
        d.mkdir()
        body = f"bytes of {name}".encode()
        (d / name).write_bytes(body)
        ring.append(f"{_sha(body)}  {sub}/{name}")
        dirs[var] = str(d)
    if not ring_ok:
        ring[-1] = f"{'0' * 64}  {RING[-1][1]}/{RING[-1][2]}"
    (local / "ring-data.sha256").write_text("\n".join(ring) + "\n")
    env = dict(os.environ, OBGL_LOCAL_ROOT=str(tmp_path / "root"), **dirs)
    env.pop("OBGL_LOCAL_DATA", None)
    if drop:
        env.pop(drop)
    return subprocess.run(["bash", str(local / "stage-data.sh")], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("ring_ok,code", [(True, 0), (False, 1)])
def test_stage_data_fails_when_the_manifest_does_not_match(tmp_path, ring_ok, code):
    r = _stage(tmp_path, ring_ok)
    assert r.returncode == code, (r.stdout, r.stderr)
    if code == 0:
        assert "matches ring-data.sha256" in r.stdout
        assert sorted(os.listdir(tmp_path / "root" / "data")) == ["piranha", "sturgeon"]  # nothing else staged


@pytest.mark.parametrize("var", [v for v, _, _ in RING])
def test_stage_data_needs_every_ring_bots_directory(tmp_path, var):
    r = _stage(tmp_path, True, drop=var)
    assert r.returncode == 1 and f"{var} is not set" in r.stderr, (r.stdout, r.stderr)
