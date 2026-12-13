"""Thin sync HTTP client for a table server's API: the six-seat ring
table's (poker/arena/cmd/ringtable/API.md), for ring_web.RingWeb. No game
logic lives here -- just request/response plumbing and error mapping.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


DEFAULT_TIMEOUT = 10.0


class TableError(Exception):
    """A table API call answered with a non-2xx status.

    status: the HTTP status (400 bad input, 404 unknown session, 409 not
    possible right now -- stale hand/step or hand-over mismatch).
    message: the server's own `error` text, when it sent JSON; otherwise
    a short description.
    """

    def __init__(self, status: int, message: str):
        super().__init__(f"table API error {status}: {message}")
        self.status = status
        self.message = message


class TableClient:
    """Talks to one table server. Stateless: every call is a full request."""

    def __init__(self, base_url: str, timeout: float = DEFAULT_TIMEOUT):
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self.timeout = timeout

    def _get(self, path: str, **params: Any) -> dict:
        url = self.base_url + path
        qs = "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in params.items() if v is not None)
        if qs:
            url += "?" + qs
        return self._request(urllib.request.Request(url, method="GET"))

    def _post(self, path: str, body: dict) -> dict:
        data = json.dumps({k: v for k, v in body.items() if v is not None}).encode()
        req = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self._request(req)

    def _request(self, req: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                message = json.loads(raw).get("error", raw)
            except json.JSONDecodeError:
                message = raw or e.reason
            raise TableError(e.code, message) from e
        except urllib.error.URLError as e:
            raise TableError(0, f"table unreachable: {e.reason}") from e

    def request_json(self, method: str, path: str, *, query: dict | None = None, body: dict | None = None) -> dict:
        """Any JSON call (the ring table, ring_web.RingWeb)."""
        if method == "GET":
            return self._get(path, **(query or {}))
        return self._post(path, body or {})

    def asset(self, path: str) -> tuple[int, str, bytes]:
        """A file of the table's page ("" is index.html): (status, content
        type, body). For the MCP server's /table/ring/, which serves the page
        the table binary embeds rather than a copy of it."""
        req = urllib.request.Request(self.base_url + path, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.headers.get("Content-Type", "application/octet-stream"), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, "text/plain; charset=utf-8", b""
        except urllib.error.URLError as e:
            raise TableError(0, f"table unreachable: {e.reason}") from e
