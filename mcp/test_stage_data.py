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
# The six-seat bots' data: (the variable naming its directory, its staged directory, its file).
RING = [("OBGL_PILOT1_DATA", "pilot1", "pilot1.bin"), ("OBGL_PIRANHA_DATA", "piranha", "piranha.bin"),
        ("OBGL_STURGEON_DATA", "sturgeon", "cfr6.bp")]


def _sha(b):
    return hashlib.sha256(b).hexdigest()


def _stage(tmp_path, heads_up_ok, ring_ok, drop=None):
    local = tmp_path / "repo" / "deploy" / "local"
    cloudrun = tmp_path / "repo" / "deploy" / "cloudrun"
    local.mkdir(parents=True)
    cloudrun.mkdir(parents=True)
    for f in ("stage-data.sh", "common.sh"):
        shutil.copy(os.path.join(ROOT, "deploy", "local", f), local / f)
    example = os.path.join(ROOT, "deploy", "cloudrun", "served.example.json")
    shutil.copy(example, cloudrun / "served.example.json")
    src = tmp_path / "src"
    src.mkdir()
    lines = []
    for staged, source in zip(STAGED, SOURCES):
        body = f"bytes of {staged}".encode()
        (src / source).write_bytes(body)
        lines.append(f"{_sha(body)}  {staged}")
    lines.append(f"{_sha(open(example, 'rb').read())}  served.json")
    if not heads_up_ok:
        lines[0] = f"{'0' * 64}  {STAGED[0]}"
    (local / "bot-data.sha256").write_text("\n".join(lines) + "\n")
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
    env = dict(os.environ, OBGL_LOCAL_ROOT=str(tmp_path / "root"), OBGL_BOT_SRC=str(src), **dirs)
    env.pop("OBGL_LOCAL_DATA", None)
    if drop:
        env.pop(drop)
    return subprocess.run(["bash", str(local / "stage-data.sh")], env=env, capture_output=True, text=True)


@pytest.mark.parametrize("heads_up_ok,ring_ok,code", [(True, True, 0), (False, True, 1), (True, False, 1)])
def test_stage_data_fails_when_either_manifest_does_not_match(tmp_path, heads_up_ok, ring_ok, code):
    r = _stage(tmp_path, heads_up_ok, ring_ok)
    assert r.returncode == code, (r.stdout, r.stderr)
    if code == 0:
        assert "matches bot-data.sha256" in r.stdout and "matches ring-data.sha256" in r.stdout


@pytest.mark.parametrize("var", [v for v, _, _ in RING])
def test_stage_data_needs_every_ring_bots_directory(tmp_path, var):
    r = _stage(tmp_path, True, True, drop=var)
    assert r.returncode == 1 and f"{var} is not set" in r.stderr, (r.stdout, r.stderr)
