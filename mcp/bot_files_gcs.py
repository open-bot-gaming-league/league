"""Submitted bots' files in Cloud Storage (bot_files.py has the interface
and the layout): one bucket, the keys as object names. Design and setup:
deploy/cloudrun/BOT-STORAGE.md.

The server starts each upload session itself, with the server's own
credentials and the file's declared size (X-Upload-Content-Length), and
hands the client the session's address. Reading back (the check) streams
the object; promoting is a server-side rewrite, then a delete; both pinned
to the generation the check looked at, when given one.
"""

from __future__ import annotations

import datetime
import threading
from collections.abc import Iterator

from google.api_core.exceptions import NotFound, PreconditionFailed

from bot_files import CHUNK, Changed


class GcsFiles:
    def __init__(self, bucket: str, client=None, credentials=None) -> None:
        if client is None:
            from google.cloud import storage

            client = storage.Client()
        self.bucket = client.bucket(bucket)
        self._credentials, self._lock = credentials, threading.Lock()

    def signed_url(self, key: str, seconds: int) -> str:
        # Signed through the IAM API (iamcredentials signBlob, as the service
        # account itself): on Cloud Run there is no key file to sign with. The
        # service account needs roles/iam.serviceAccountTokenCreator on itself
        # (CLOUDRUN.md); what the URL reads is what that account may read.
        with self._lock:
            if self._credentials is None:
                import google.auth

                self._credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
            creds = self._credentials
            if not creds.valid:
                from google.auth.transport.requests import Request

                creds.refresh(Request())
            email, token = creds.service_account_email, creds.token
        return self.bucket.blob(key).generate_signed_url(
            version="v4", expiration=datetime.timedelta(seconds=seconds), method="GET",
            service_account_email=email, access_token=token)

    def start_upload(self, key: str, size: int) -> str:
        # checksum=None: the library computes no hash for an upload it does
        # not make (the client's bytes are checked at finalize, by sha256).
        return self.bucket.blob(key).create_resumable_upload_session(
            content_type="application/octet-stream", size=size, checksum=None)

    def size(self, key: str) -> int | None:
        got = self.stat(key)
        return None if got is None else got[0]

    def stat(self, key: str) -> tuple[int, str] | None:
        blob = self.bucket.get_blob(key)
        return None if blob is None else (blob.size, str(blob.generation))

    def read(self, key: str, generation: str | None = None) -> Iterator[bytes]:
        # A generation is read as that generation only: with versioning off,
        # one written over it is gone (NotFound).
        blob = self.bucket.blob(key, generation=None if generation is None else int(generation))
        try:
            with blob.open("rb", chunk_size=CHUNK) as f:
                while piece := f.read(CHUNK):
                    yield piece
        except NotFound:
            if generation is None:
                raise
            raise Changed(key) from None

    def promote(self, src: str, dst: str, generation: str | None = None) -> None:
        source, target = self.bucket.blob(src), self.bucket.blob(dst)
        match = {} if generation is None else {"if_source_generation_match": int(generation)}
        try:
            token, _, _ = target.rewrite(source, **match)
            while token is not None:  # a big object can take more than one call
                token, _, _ = target.rewrite(source, token=token, **match)
            source.delete(**({} if generation is None else {"if_generation_match": int(generation)}))
        except (PreconditionFailed, NotFound):
            if generation is None:
                raise
            raise Changed(src) from None

    def create(self, key: str, data: bytes) -> bool:
        # if_generation_match=0: written only if no object is there.
        try:
            self.bucket.blob(key).upload_from_string(data, content_type="application/octet-stream", if_generation_match=0)
        except PreconditionFailed:
            return False
        return True

    def delete(self, key: str) -> None:
        # An unfinished upload session to the key is not cancelled: it ends
        # by itself within a week, and anything it finishes lands under
        # uploads/, which the bucket's lifecycle rule clears.
        try:
            self.bucket.blob(key).delete()
        except NotFound:
            pass
