"""session_blobs.GcsBlobs against a Cloud Storage emulator (fake-gcs-server,
as deploy/local/emulators.sh starts it): a put is create-only by the
bucket's own precondition, not by a check of ours. Skipped unless
STORAGE_EMULATOR_HOST names one."""

from __future__ import annotations

import os
import uuid

import pytest

from session_blobs import Differs, GcsBlobs

pytestmark = pytest.mark.skipif(not os.environ.get("STORAGE_EMULATOR_HOST"), reason="STORAGE_EMULATOR_HOST not set")


@pytest.fixture
def blobs():
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import storage

    client = storage.Client(project="demo-obgl", credentials=AnonymousCredentials())
    bucket = client.create_bucket(f"hands-{uuid.uuid4().hex[:12]}")
    return GcsBlobs(bucket.name, client)


def test_a_put_is_create_only_at_the_bucket(blobs):
    name = "sessions/s-1/hands/1-5/0/0.jsonl.gz"
    assert blobs.get(name) is None
    assert blobs.put_once(name, b"first") is True
    assert blobs.put_once(name, b"first") is False  # the same bytes again: already there
    with pytest.raises(Differs):
        blobs.put_once(name, b"other")
    assert blobs.get(name) == b"first"
    # The bucket refuses the overwrite itself: bypass put_once's fallback and try the raw create-only write.
    from google.api_core.exceptions import PreconditionFailed

    with pytest.raises(PreconditionFailed):
        blobs.bucket.blob(name).upload_from_string(b"other", if_generation_match=0)


def test_create_never_reads(blobs, monkeypatch):
    """create is the stop marker's write: a name already there is False,
    with no read (the worker's account can't read the run bucket)."""
    name = "sessions/s-1/stop"
    assert blobs.create(name, b"budget\n") is True
    monkeypatch.setattr(blobs, "get", lambda n: pytest.fail("create read the object"))
    assert blobs.create(name, b"start_failed\n") is False


def test_a_limited_get_reads_at_most_one_byte_past_its_limit(blobs):
    """A ranged read: the check job's verdict and native artifact are read
    no further than one byte past what they can be (check_job.py)."""
    blobs.create("a", b"0123456789")
    assert blobs.get("a", 4) == b"01234" and blobs.get("a", 10) == b"0123456789" and blobs.get("a", 0) == b"0"
    assert blobs.get("a") == b"0123456789" and blobs.get("b", 4) is None
