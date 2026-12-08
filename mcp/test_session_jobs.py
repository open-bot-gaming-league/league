"""Tests of session_jobs.py: a definition per size class, and the env a
wave sets agreeing with what sessionjob reads."""

from __future__ import annotations

import json
import re
from pathlib import Path

import session_jobs as sj
from session_scheduler import CLASSES, GIB

WAVE_GO = Path(__file__).resolve().parent.parent / "poker" / "arena" / "session" / "cmd" / "sessionjob" / "wave.go"


def test_one_definition_per_class_differing_only_in_resources(tmp_path):
    assert sj.main(["--image", "img:1", "--project", "p", "--out", str(tmp_path)]) == 0
    files = sorted(tmp_path.iterdir())
    assert [f.name for f in files] == sorted(f"obgl-session-{c.name}.yaml" for c in CLASSES)
    seen = set()
    for c in CLASSES:
        d = json.loads((tmp_path / f"obgl-session-{c.name}.yaml").read_text())
        task = d["spec"]["template"]["spec"]["template"]["spec"]
        box = task["containers"][0]
        assert d["metadata"]["name"] == sj.job_name(c)
        assert box["resources"]["limits"] == {"cpu": str(c.cpu), "memory": f"{c.memory // GIB}Gi"}
        assert task["maxRetries"] == 0 and "parallelism" not in d["spec"]["template"]["spec"]
        assert box["image"] == "img:1" and box["command"] == ["/app/arena/bin/sessionjob"]
        assert {e["name"]: e["value"] for e in box["env"]}["OBGL_SESSION_RUN_BUCKET"] == "p-session-run"
        box.pop("resources")
        d["metadata"].pop("name")
        seen.add(json.dumps(d, sort_keys=True))
    assert len(seen) == 1  # the same job but for its name and resources


def test_the_env_a_wave_sets_is_what_sessionjob_reads():
    read = set(re.findall(r'"((?:OBGL|CLOUD_RUN)_[A-Z_]+)"', WAVE_GO.read_text()))
    fixed = {e["name"] for e in sj.definition(CLASSES[0], "i", "p", "b")["spec"]["template"]["spec"]["template"]["spec"]["containers"][0]["env"]}
    cloud = {n for n in read if n.startswith("CLOUD_RUN_")}
    assert read - cloud == set(sj.WAVE_ENV) | (fixed & read)
    assert not set(sj.WAVE_ENV) & fixed
