"""session_jobs.py: the session job's definition for each size class.

A session's tables are played by waves, each one execution of one size
class's job (session_scheduler.CLASSES): the same image and command, the
same account and environment, and only the vCPU and memory differ. A wave
sets the rest of what its tasks need as env overrides on its execution
(WAVE_ENV; jobs.run with overrides), with its taskCount and timeout:
the session, its first table number, how many tables, how many to a
task, the deadline every table stops by, and the reservations raised
since the plan. sessionjob (wave.go) reads
them; test_session_jobs checks that the two lists agree.

    python mcp/session_jobs.py --image IMAGE --project PROJECT [--bucket BUCKET] [--out DIR]

writes one definition per class to DIR (default .): obgl-session-<class>.yaml,
for `gcloud run jobs replace <file> --project PROJECT --region REGION`. The
definitions are JSON, which is YAML. BUCKET is the run bucket, where the
queue files each session's request, secret and stop (default
<PROJECT>-session-run).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from session_scheduler import CLASSES, GIB, SizeClass

JOB_PREFIX = "obgl-session-"
COMMAND = "/app/arena/bin/sessionjob"
RECORDS_TOPIC = "session-records"
# The env each wave's execution sets on its tasks (sessionjob's wave.go).
WAVE_ENV = ("OBGL_SESSION_ID", "OBGL_SESSION_FIRST", "OBGL_SESSION_TABLES", "OBGL_SESSION_PER_TASK", "OBGL_SESSION_DEADLINE",
            "OBGL_SESSION_MEMORY")
# A job's own timeout: each wave's execution overrides it with its own.
TIMEOUT_S = 900


def job_name(size: SizeClass) -> str:
    return JOB_PREFIX + size.name


def definition(size: SizeClass, image: str, project: str, bucket: str) -> dict:
    """The Cloud Run job for one size class (run.googleapis.com/v1 Job)."""
    memory = size.memory // GIB
    return {
        "apiVersion": "run.googleapis.com/v1",
        "kind": "Job",
        "metadata": {"name": job_name(size), "annotations": {"run.googleapis.com/launch-stage": "GA"}},
        "spec": {"template": {"spec": {
            # taskCount is each wave's own (an override). parallelism is
            # left out, so a wave's tasks all run at once: a wave's
            # tables play together, and an execution can't override it.
            "taskCount": 1,
            "template": {"spec": {
                # A task that dies is not retried: the scheduler replaces
                # its tables under new numbers (a retry would play the
                # same numbers twice).
                "maxRetries": 0,
                "timeoutSeconds": TIMEOUT_S,
                "serviceAccountName": f"obgl-session@{project}.iam.gserviceaccount.com",
                "containers": [{
                    "image": image,
                    "command": [COMMAND],
                    "resources": {"limits": {"cpu": str(size.cpu), "memory": f"{memory}Gi"}},
                    "env": [
                        {"name": "GOOGLE_CLOUD_PROJECT", "value": project},
                        {"name": "OBGL_SESSION_RECORDS", "value": RECORDS_TOPIC},
                        {"name": "OBGL_SESSION_RUN_BUCKET", "value": bucket},
                    ],
                }],
            }},
        }}},
    }


def main(argv: Sequence[str]) -> int:
    a = argparse.ArgumentParser(description="Write the session job's definition for each size class.")
    a.add_argument("--image", required=True)
    a.add_argument("--project", required=True)
    a.add_argument("--bucket", default="")
    a.add_argument("--out", default=".")
    args = a.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for size in CLASSES:
        path = out / f"{job_name(size)}.yaml"
        path.write_text(json.dumps(definition(size, args.image, args.project, args.bucket or f"{args.project}-session-run"),
                                   indent=2) + "\n")
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
