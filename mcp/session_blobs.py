"""Where a session's hand logs are kept: objects by name, each written
once. The validating subscriber files each hand-log chunk as one object
(session_worker.py); the store reader reads them back for the boards and
the download.

    sessions/<id>/hands/<attempt>-<started>/<table>/<chunk>.jsonl.gz

A name is written once. Writing it again with the same bytes is a
redelivery and changes nothing; with other bytes it is refused (Differs),
never overwritten. The bucket deletes hand logs after 14 days (its
lifecycle rule), so a read can find a chunk gone.

Backends: MemoryBlobs (tests, a local run), LocalBlobs (a folder: the
local check job, check_job.py), GcsBlobs (Cloud Run).
"""

from __future__ import annotations

import os
from typing import Protocol


class Differs(Exception):
    """An object already holds other bytes under that name."""


class Blobs(Protocol):
    def put_once(self, name: str, data: bytes) -> bool:
        """File data under name: True if it is new, False if the name
        already held exactly these bytes. Raises Differs if it held others."""
        ...

    def get(self, name: str, limit: int | None = None) -> bytes | None:
        """The object's bytes, or None if there is none (or it expired).
        With a limit, at most limit + 1 of them: more than limit read
        means the object is over it, and nothing past that is read."""
        ...

    def create(self, name: str, data: bytes) -> bool:
        """File data under name if nothing is there: True if it was filed,
        False if the name already held something (not read)."""
        ...


def chunk_name(session_id: str, run: tuple[int, int], table: int, chunk: int) -> str:
    """A chunk's object name; run is (attempt, started), so two runs of one
    session never share a name."""
    return f"sessions/{session_id}/hands/{run[0]}-{run[1]}/{table}/{chunk}.jsonl.gz"


class MemoryBlobs:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_once(self, name: str, data: bytes) -> bool:
        had = self.objects.get(name)
        if had is None:
            self.objects[name] = bytes(data)
            return True
        if had != data:
            raise Differs(name)
        return False

    def create(self, name: str, data: bytes) -> bool:
        if name in self.objects:
            return False
        self.objects[name] = bytes(data)
        return True

    def get(self, name: str, limit: int | None = None) -> bytes | None:
        data = self.objects.get(name)
        return data if data is None or limit is None else data[: limit + 1]


class LocalBlobs:
    """Objects as files under a folder, each written once."""

    def __init__(self, root: str) -> None:
        self.root = root

    def _path(self, name: str) -> str:
        if name.startswith("/") or ".." in name.split("/"):
            raise ValueError(f"not an object name: {name!r}")
        return os.path.join(self.root, *name.split("/"))

    def put_once(self, name: str, data: bytes) -> bool:
        if self.create(name, data):
            return True
        if self.get(name) != data:
            raise Differs(name)
        return False

    def create(self, name: str, data: bytes) -> bool:
        path = self._path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            with open(path, "xb") as f:
                f.write(data)
        except FileExistsError:
            return False
        return True

    def get(self, name: str, limit: int | None = None) -> bytes | None:
        try:
            with open(self._path(name), "rb") as f:
                return f.read() if limit is None else f.read(limit + 1)
        except FileNotFoundError:
            return None


class GcsBlobs:
    """One bucket. A put is a create-only write (if_generation_match=0), so
    two writers of one name cannot both win; the loser compares bytes."""

    def __init__(self, bucket: str, client=None, content_type: str = "application/gzip") -> None:
        if client is None:
            from google.cloud import storage

            client = storage.Client()
        self.bucket, self.content_type = client.bucket(bucket), content_type

    def put_once(self, name: str, data: bytes) -> bool:
        if self.create(name, data):
            return True
        if self.get(name) != data:
            raise Differs(name)
        return False

    def create(self, name: str, data: bytes) -> bool:
        """A create-only write: no read, so it needs no storage.objects.get."""
        from google.api_core.exceptions import PreconditionFailed

        try:
            self.bucket.blob(name).upload_from_string(data, content_type=self.content_type, if_generation_match=0)
            return True
        except PreconditionFailed:
            return False

    def get(self, name: str, limit: int | None = None) -> bytes | None:
        from google.api_core.exceptions import NotFound

        try:
            if limit is None:
                return self.bucket.blob(name).download_as_bytes(raw_download=True)
            return self.bucket.blob(name).download_as_bytes(raw_download=True, start=0, end=limit)  # end is inclusive
        except NotFound:
            return None
