"""Thin sync HTTP client for a table server's API: the six-seat ring
table's (poker/arena/cmd/ringtable/API.md), for ring_web.RingWeb. No game
logic lives here -- just request/response plumbing and error mapping.

Each call may carry a Cookie header and answers what the server set
(Set-Cookie): Cloud Run's session affinity cookie, which the web keeps per
table (ring_web.py) because the ring table service's only client is the
web. With `auth`, each request also carries what it gives (a Google ID
token for a service that only the web may invoke).
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

DEFAULT_TIMEOUT = 90.0  # a cold instance of the ring table service, a restore there, and its first answer


class TableError(Exception):
    """A table API call answered with a non-2xx status.

    status: the HTTP status (400 bad input, 404 unknown session, 409 not
    possible right now -- stale hand/step or hand-over mismatch, 503 busy).
    message: the server's own `error` text, when it sent JSON; otherwise
    a short description. busy: the server said it has no room (503 with
    `busy`). cookies: the Set-Cookie headers it answered with.
    """

    def __init__(self, status: int, message: str, busy: bool = False, cookies: list[str] | None = None):
        super().__init__(f"table API error {status}: {message}")
        self.status = status
        self.message = message
        self.busy = busy
        self.cookies = cookies or []


@dataclass
class Answer:
    """A JSON answer and the cookies it set."""

    body: dict
    cookies: list[str] = field(default_factory=list)


class TableClient:
    """Talks to one table server. Stateless: every call is a full request."""

    def __init__(self, base_url: str, timeout: float = DEFAULT_TIMEOUT,
                 auth: Callable[[], dict[str, str]] | None = None):
        self.base_url = base_url if base_url.endswith("/") else base_url + "/"
        self.timeout = timeout
        self.auth = auth

    def _headers(self, cookie: str | None) -> dict[str, str]:
        return {**(self.auth() if self.auth else {}), **({"Cookie": cookie} if cookie else {})}

    def call(self, method: str, path: str, *, query: dict | None = None, body: dict | None = None,
             cookie: str | None = None) -> Answer:
        """Any JSON call, with a Cookie header if given: the answer and the
        cookies it set. TableError for any status but 2xx."""
        url = self.base_url + path
        if method == "GET":
            qs = "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in (query or {}).items() if v is not None)
            req = urllib.request.Request(url + ("?" + qs if qs else ""), headers=self._headers(cookie), method="GET")
        else:
            data = json.dumps({k: v for k, v in (body or {}).items() if v is not None}).encode()
            req = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": "application/json", **self._headers(cookie)})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return Answer(json.load(resp), resp.headers.get_all("Set-Cookie") or [])
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            busy = False
            try:
                got = json.loads(raw)
                message, busy = got.get("error", raw), got.get("busy") is True
            except (json.JSONDecodeError, AttributeError):
                message = raw or e.reason
            raise TableError(e.code, message, busy, e.headers.get_all("Set-Cookie") or []) from e
        except urllib.error.URLError as e:
            raise TableError(0, f"table unreachable: {e.reason}") from e

    def asset(self, path: str) -> tuple[int, str, bytes]:
        """A file of the table's page ("" is index.html): (status, content
        type, body). For the MCP server's /table/ring/, which serves the page
        the table binary embeds rather than a copy of it."""
        req = urllib.request.Request(self.base_url + path, headers=self._headers(None), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.status, resp.headers.get("Content-Type", "application/octet-stream"), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, "text/plain; charset=utf-8", b""
        except urllib.error.URLError as e:
            raise TableError(0, f"table unreachable: {e.reason}") from e


def id_token_auth(audience: str, fetch: Callable[[str], str] | None = None,
                  clock: Callable[[], float] | None = None) -> Callable[[], dict[str, str]]:
    """An Authorization header with a Google ID token for `audience` (the
    ring table service's URL): from the metadata server on Cloud Run (the
    web's own service account, the only one that may invoke the service),
    fetched again five minutes before it expires."""
    import base64
    import threading
    import time

    if fetch is None:
        def fetch(aud: str) -> str:
            import google.auth.transport.requests
            import google.oauth2.id_token

            return google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), aud)
    clock = clock or time.time
    held: dict[str, Any] = {"token": None, "exp": 0.0}
    lock = threading.Lock()

    def header() -> dict[str, str]:
        with lock:
            if held["token"] is None or clock() > held["exp"] - 300:
                token = fetch(audience)
                payload = token.split(".")[1]
                held["exp"] = float(json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["exp"])
                held["token"] = token
            return {"Authorization": "Bearer " + held["token"]}

    return header
