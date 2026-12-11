"""The Cloud Run jobs the server starts (jobs.py): which job the
environment names, and the jobs.run calls. (Starting the finalize job when
a submission is queued: test_finalize.py.) A fake HTTP session: no GCP."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from jobs import CloudRunJob, CloudRunWaves, RunApiError, starter_from_env

JOB = "projects/p/locations/us-west1/jobs/obgl-finalize"


def test_the_job_comes_from_the_environment():
    assert starter_from_env({}, "OBGL_FINALIZE_JOB") is None
    assert starter_from_env({"OBGL_FINALIZE_JOB": ""}, "OBGL_FINALIZE_JOB") is None
    job = starter_from_env({"OBGL_FINALIZE_JOB": JOB}, "OBGL_FINALIZE_JOB")
    assert isinstance(job, CloudRunJob) and job.name == JOB
    for bad in ("obgl-finalize", "projects/p/locations/us-west1/jobs/", "projects/p/jobs/obgl-finalize",
                f"https://run.googleapis.com/v2/{JOB}"):
        with pytest.raises(ValueError, match="OBGL_FINALIZE_JOB: .*projects/<project>/locations/<region>/jobs/<name>"):
            starter_from_env({"OBGL_FINALIZE_JOB": bad}, "OBGL_FINALIZE_JOB")


class Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = str(body)

    def json(self):
        return self._body


class Session:
    """An authorized session as CloudRunJob uses one: post(), recorded."""

    def __init__(self, response):
        self.response, self.posts, self.gets = response, [], []

    def request(self, method, url, json=None, timeout=None):
        (self.posts if method == "POST" else self.gets).append((url, json, timeout) if method == "POST" else url)
        return self.response


def test_cloud_run_job_calls_jobs_run():
    op = f"{JOB.rsplit('/jobs/', 1)[0]}/operations/abc"
    session = Session(Response(200, {"name": op, "metadata": {}}))
    assert CloudRunJob(JOB, session).start() == op
    assert session.posts == [(f"https://run.googleapis.com/v2/{JOB}:run", {}, 10)]


def test_cloud_run_job_raises_when_the_api_refuses():
    session = Session(Response(403, {"error": {"code": 403, "message": "Permission 'run.jobs.run' denied"}}))
    with pytest.raises(RuntimeError, match=r"HTTP 403: .*run\.jobs\.run"):
        CloudRunJob(JOB, session).start()


PARENT = "projects/p/locations/us-west1"


def test_a_wave_runs_its_class_job_with_overrides_and_names_its_execution():
    ex = f"{PARENT}/jobs/obgl-session-c2m4/executions/obgl-session-c2m4-x7k2p"
    session = Session(Response(200, {"name": f"{PARENT}/operations/o", "metadata": {"name": ex}}))
    waves = CloudRunWaves(PARENT, session)
    assert waves.run("obgl-session-c2m4", {"OBGL_SESSION_ID": "s-1", "OBGL_SESSION_FIRST": "4"}, 3, 420) == ex
    assert session.posts == [(f"https://run.googleapis.com/v2/{PARENT}/jobs/obgl-session-c2m4:run", {"overrides": {
        "containerOverrides": [{"env": [{"name": "OBGL_SESSION_ID", "value": "s-1"}, {"name": "OBGL_SESSION_FIRST", "value": "4"}]}],
        "taskCount": 3, "timeout": "420s"}}, 10)]
    # an answer that names no execution of that job: unknown, not a wrong name
    for meta in ({}, {"name": f"{PARENT}/jobs/other/executions/e"}, {"name": 7}):
        assert CloudRunWaves(PARENT, Session(Response(200, {"metadata": meta}))).run("obgl-session-c2m4", {}, 1, 60) is None
    waves.execution(ex)
    assert session.gets == [f"https://run.googleapis.com/v2/{ex}"]


def test_a_wave_the_api_refuses_raises_with_its_status():
    session = Session(Response(403, {"error": {"message": "Permission 'run.jobs.runWithOverrides' denied"}}))
    with pytest.raises(RunApiError) as e:
        CloudRunWaves(PARENT, session).run("obgl-session-c1m2", {}, 1, 60)
    assert e.value.status == 403
    with pytest.raises(ValueError):
        CloudRunWaves("projects/p")
