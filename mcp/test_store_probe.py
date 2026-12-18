"""store_probe.py: passes only when the store refuses every ask, and logs no body."""

import json

import pytest

from store_probe import COLLECTION, probe

ASKS = ["get", "list", "create", "update", "delete"]
SECRET = "a record's words"


def _answers(answers, token=200):
    calls = []

    def call(url, method="GET", headers=None, body=None):
        if "token" in url:
            return token, json.dumps({"access_token": "t"})
        calls.append((method, url, headers))
        return answers[len(calls) - 1], json.dumps({"documents": [{"name": SECRET}]})
    return call, calls


@pytest.mark.parametrize("let", [None] + ASKS)
def test_only_every_ask_refused_passes(let, capsys):
    answers = [200 if a == let else 403 for a in ASKS]
    call, calls = _answers(answers)
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == (0 if let is None else 1)
    assert [m for m, _, _ in calls] == ["GET", "GET", "POST", "PATCH", "DELETE"]
    base = f"https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/{COLLECTION}"
    assert all(u.startswith(base) and h["Authorization"] == "Bearer t" for _, u, h in calls)  # its own collection only
    out = capsys.readouterr().out
    assert out.splitlines() == [f"{a}: {s}" for a, s in zip(ASKS, answers)] and SECRET not in out


@pytest.mark.parametrize("status", [404, 500, 401])
def test_anything_but_a_refusal_fails(status):
    call, _ = _answers([403, 403, status, 403, 403])
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == 1


def test_no_token_fails_and_logs_no_body(capsys):
    call, _ = _answers([403] * 5, token=404)
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == 1
    assert SECRET not in capsys.readouterr().out
