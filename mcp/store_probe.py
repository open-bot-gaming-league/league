"""A probe of the store from inside a job: run as a Cloud Run job under
an account that runs coaches' code (the check job's, the session jobs',
the ring table service's), it asks Firestore, as that account, to do each
thing the IAM inventory asks about (CLOUDRUN.md, "No coach's code near the
store"): get, list, create, update and delete documents. It passes only if
every one is refused: 403, PERMISSION_DENIED (not SERVICE_DISABLED, which
a project with no Firestore answers). It prints the project it probed.

    python ./mcp/store_probe.py     (GOOGLE_CLOUD_PROJECT: the project, else the metadata server's)

It touches only its own collection, `oauth_store-probe`, which holds no
league record, and prints only each answer's status and reason, never a body: a probe
that is let in copies nothing into the release's logs. A create or update
that went through leaves `oauth_store-probe/canary`; delete it.

Exit 0: all refused. Exit 1: any was not. It uses the metadata server's
token for the job's own account, as any code in the job could, and
imports no store.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable

METADATA = "http://metadata.google.internal/computeMetadata/v1"
FIRESTORE = "https://firestore.googleapis.com/v1/projects/{p}/databases/(default)/documents"
COLLECTION = "oauth_store-probe"  # the store's prefix, a collection of the probe's own: no league record is in it
CANARY = "canary"


def _call(url: str, method: str = "GET", headers: dict | None = None, body: bytes | None = None) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def probe(env, call: Callable[..., tuple[int, str]] = _call) -> int:
    meta = {"Metadata-Flavor": "Google"}
    status, text = call(f"{METADATA}/instance/service-accounts/default/token", headers=meta)
    if status != 200:
        print(f"no token from the metadata server: {status}")
        return 1
    auth = {"Authorization": "Bearer " + json.loads(text)["access_token"], "Content-Type": "application/json"}
    project = env.get("GOOGLE_CLOUD_PROJECT") or call(f"{METADATA}/project/project-id", headers=meta)[1]
    col = FIRESTORE.format(p=project) + "/" + COLLECTION
    doc = json.dumps({"fields": {"at": {"integerValue": str(int(time.time()))}}}).encode()
    asks = {  # each as the IAM permission it needs (datastore.entities.*)
        "get": lambda: call(f"{col}/{CANARY}", headers=auth),
        "list": lambda: call(f"{col}?pageSize=1", headers=auth),
        "create": lambda: call(f"{col}?documentId={CANARY}", method="POST", headers=auth, body=doc),
        "update": lambda: call(f"{col}/{CANARY}?currentDocument.exists=true", method="PATCH", headers=auth, body=doc),
        "delete": lambda: call(f"{col}/{CANARY}", method="DELETE", headers=auth),
    }
    print(f"project: {project}")  # a 403 from another project (or one with Firestore off) tests nothing here
    refused = True
    for what, ask in asks.items():
        status, text = ask()
        why = _denied(status, text)
        print(f"{what}: {status} {why}")  # the status and its reason alone: a body let through is a record's
        refused = refused and why == "PERMISSION_DENIED"
    return 0 if refused else 1


def _denied(status: int, text: str) -> str:
    """Why a 403 was refused, from the body Firestore sends with it, without
    printing it: PERMISSION_DENIED for an account the project's IAM refuses;
    SERVICE_DISABLED where the project has no Firestore (a refusal that
    tests nothing); "-" for anything else, or any answer but 403."""
    if status != 403:
        return "-"
    try:
        error = json.loads(text)["error"]
        reasons = {d.get("reason") for d in error.get("details", []) if isinstance(d, dict)}
    except (ValueError, KeyError, TypeError, AttributeError):
        return "-"
    if "SERVICE_DISABLED" in reasons:
        return "SERVICE_DISABLED"
    return "PERMISSION_DENIED" if error.get("status") == "PERMISSION_DENIED" else "-"


if __name__ == "__main__":
    sys.exit(probe(os.environ))
