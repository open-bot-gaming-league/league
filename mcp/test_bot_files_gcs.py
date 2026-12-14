"""bot_files_gcs.GcsFiles against a stand-in for the Cloud Storage client
(the calls it makes, recorded): no bucket is touched."""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest
from google.api_core.exceptions import NotFound, PreconditionFailed

from bot_files import Changed
from bot_files_gcs import GcsFiles


class FakeBlob:
    def __init__(self, bucket, name, generation=None):
        self.bucket, self.name, self.wanted = bucket, name, generation

    @property
    def size(self):
        return len(self.bucket.objects[self.name])

    @property
    def generation(self):
        return self.bucket.generations[self.name]

    def create_resumable_upload_session(self, content_type=None, size=None, checksum="auto"):
        assert checksum is None
        self.bucket.calls.append(("session", self.name, content_type, size))
        return f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket.name}/o?upload_id=x"

    def open(self, mode, chunk_size=None):
        assert mode == "rb"
        if self.name not in self.bucket.objects or self.wanted not in (None, self.generation):
            raise NotFound("no such object generation")
        return io.BytesIO(self.bucket.objects[self.name])

    def rewrite(self, source, token=None, if_source_generation_match=None):
        self.bucket.calls.append(("rewrite", source.name, self.name, token))
        if if_source_generation_match not in (None, self.bucket.generations[source.name]):
            raise PreconditionFailed("the source is another generation")
        if token is None:
            return "more", 0, 0  # big objects take a second call
        self.bucket.put(self.name, self.bucket.objects[source.name])
        return None, 0, 0

    def upload_from_string(self, data, content_type=None, if_generation_match=None):
        self.bucket.calls.append(("upload", self.name, content_type, if_generation_match))
        if if_generation_match == 0 and self.name in self.bucket.objects:
            raise PreconditionFailed("an object is there")
        self.bucket.put(self.name, data)

    def delete(self, if_generation_match=None):
        if self.name not in self.bucket.objects:
            raise NotFound("no such object")
        if if_generation_match not in (None, self.generation):
            raise PreconditionFailed("another generation")
        del self.bucket.objects[self.name]


class FakeBucket:
    def __init__(self, name):
        self.name, self.objects, self.generations, self.calls, self.next = name, {}, {}, [], 1

    def put(self, name, data):
        """An object written whole: a new generation."""
        self.objects[name], self.generations[name], self.next = data, self.next, self.next + 1

    def blob(self, name, generation=None):
        return FakeBlob(self, name, generation)

    def get_blob(self, name):
        return FakeBlob(self, name) if name in self.objects else None


class FakeClient:
    def __init__(self):
        self.buckets = {}

    def bucket(self, name):
        return self.buckets.setdefault(name, FakeBucket(name))


def test_gcs_files_map_the_interface_onto_the_bucket():
    client = FakeClient()
    files = GcsFiles("obgl-bots", client)
    bucket = client.buckets["obgl-bots"]
    up, kept = "uploads/github:1/" + "a" * 32 + "/" + "b" * 64, "bots/github:1/" + "b" * 64
    assert files.start_upload(up, 1234).startswith("https://storage.googleapis.com/upload/")
    assert bucket.calls == [("session", up, "application/octet-stream", 1234)]
    assert files.size(up) is None
    bucket.put(up, b"x" * (3 << 20))
    assert files.size(up) == 3 << 20
    assert b"".join(files.read(up)) == b"x" * (3 << 20)
    files.promote(up, kept)
    assert bucket.calls[1:] == [("rewrite", up, kept, None), ("rewrite", up, kept, "more")]
    assert list(bucket.objects) == [kept]
    files.delete(kept)
    files.delete(kept)  # gone already: no error
    assert bucket.objects == {}


def test_a_pinned_generation_reads_and_promotes_those_bytes_only():
    client = FakeClient()
    files = GcsFiles("bots", client)
    bucket = client.buckets["bots"]
    up, kept = "uploads/github:1/" + "a" * 32 + "/" + "b" * 64, "bots/github:1/" + "b" * 64
    bucket.put(up, b"checked")
    size, generation = files.stat(up)
    assert size == 7 and b"".join(files.read(up, generation)) == b"checked"
    bucket.put(up, b"swapped")  # another session wrote the key again
    with pytest.raises(Changed):
        b"".join(files.read(up, generation))
    with pytest.raises(Changed):
        files.promote(up, kept, generation)
    assert kept not in bucket.objects and bucket.objects[up] == b"swapped"
    files.promote(up, kept, files.stat(up)[1])
    assert bucket.objects == {kept: b"swapped"}


def test_create_writes_only_where_no_object_is():
    """create (a native artifact) is one create-only upload: it never writes over an object."""
    files = GcsFiles("tmg-bots", client=FakeClient())
    assert files.create("bots/a/b.native", b"one") and not files.create("bots/a/b.native", b"two")
    assert b"".join(files.read("bots/a/b.native")) == b"one"
    assert files.bucket.calls == [("upload", "bots/a/b.native", "application/octet-stream", 0)] * 2


class Creds:
    """Cloud Run's credentials as the library sees them: no key, an email
    and a token once refreshed."""

    def __init__(self):
        self.valid, self.token, self.service_account_email, self.refreshed = False, None, "default", 0

    def refresh(self, request):
        self.valid, self.token, self.service_account_email = True, "ya29.token", "obgl-run@p.iam.gserviceaccount.com"
        self.refreshed += 1


def test_a_signed_url_is_signed_through_iam_as_the_service_account(monkeypatch):
    from google.auth.credentials import AnonymousCredentials
    from google.cloud import storage
    from google.cloud.storage import _signing

    # The client reads STORAGE_EMULATOR_HOST: with it set (a run beside the emulator) the URL names the emulator.
    monkeypatch.delenv("STORAGE_EMULATOR_HOST", raising=False)
    signed = []

    def sign(string_to_sign, access_token, service_account_email, universe_domain="googleapis.com"):
        signed.append((access_token, service_account_email))
        return "c2lnbmVk"  # base64 of the signature IAM's signBlob would answer

    monkeypatch.setattr(_signing, "_sign_message", sign)
    creds = Creds()
    files = GcsFiles("the-bots", storage.Client(project="p", credentials=AnonymousCredentials()), credentials=creds)
    url = files.signed_url("bots/github:1/" + "a" * 64, 600)
    assert url.startswith("https://storage.googleapis.com/the-bots/bots/github%3A1/" + "a" * 64 + "?")
    assert "X-Goog-Algorithm=GOOG4-RSA-SHA256" in url and "X-Goog-Expires=600" in url
    assert "obgl-run%40p.iam.gserviceaccount.com" in url
    assert signed == [("ya29.token", "obgl-run@p.iam.gserviceaccount.com")] and creds.refreshed == 1
    files.signed_url("bots/github:1/" + "b" * 64, 600)
    assert creds.refreshed == 1  # a token still good is used again
