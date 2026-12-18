"""store_probe.py: passes only when the store refuses every ask, and logs no body."""

import json

import pytest

from store_probe import probe

ASKS = ["get", "list", "create", "update", "delete"]
SECRET = "a record's words"


DENIED = json.dumps({"error": {"code": 403, "message": SECRET, "status": "PERMISSION_DENIED"}})
DISABLED = json.dumps({"error": {"code": 403, "message": SECRET, "status": "PERMISSION_DENIED",
                                 "details": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "SERVICE_DISABLED"}]}})


def _answers(answers, token=200, refusal=DENIED):
    calls = []

    def call(url, method="GET", headers=None, body=None):
        if "token" in url:
            return token, json.dumps({"access_token": "t"})
        calls.append((method, url, headers))
        status = answers[len(calls) - 1]
        return status, refusal if status == 403 else json.dumps({"documents": [{"name": SECRET}]})
    return call, calls


@pytest.mark.parametrize("let", [None] + ASKS)
def test_only_every_ask_refused_passes(let, capsys):
    answers = [200 if a == let else 403 for a in ASKS]
    call, calls = _answers(answers)
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == (0 if let is None else 1)
    assert [m for m, _, _ in calls] == ["GET", "GET", "POST", "PATCH", "DELETE"]
    base = "https://firestore.googleapis.com/v1/projects/p/databases/(default)/documents/oauth_store-probe"
    assert all(u.startswith(base) and h["Authorization"] == "Bearer t" for _, u, h in calls)  # its own collection only
    out = capsys.readouterr().out
    assert out.splitlines() == ["project: p"] + [f"{a}: {s} {'PERMISSION_DENIED' if s == 403 else '-'}" for a, s in zip(ASKS, answers)]
    assert SECRET not in out


@pytest.mark.parametrize("status", [404, 500, 401])
def test_anything_but_a_refusal_fails(status):
    call, _ = _answers([403, 403, status, 403, 403])
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == 1


def test_no_token_fails_and_logs_no_body(capsys):
    call, _ = _answers([403] * 5, token=404)
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == 1
    assert SECRET not in capsys.readouterr().out


@pytest.mark.parametrize("refusal", [DISABLED, "not json", json.dumps({"error": {"status": "UNAUTHENTICATED"}}), "{}"])
def test_a_403_that_is_not_this_projects_refusal_fails(refusal, capsys):
    """A 403 from a project with no Firestore (SERVICE_DISABLED), or one
    that does not say PERMISSION_DENIED, tests nothing: it fails, and its
    body is not printed."""
    call, _ = _answers([403] * 5, refusal=refusal)
    assert probe({"GOOGLE_CLOUD_PROJECT": "p"}, call) == 1
    assert SECRET not in capsys.readouterr().out
