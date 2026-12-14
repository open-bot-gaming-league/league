"""The ring table for someone signed out (ring_web.py): a throwaway table
of the house fish, kept only by the ring table service in its memory,
never in the store (LIVE-TABLE-DESIGN, "Visitors"). A browser's visitor
token, a random one in a cookie, names its table: the ring table sees it
as the owner `visitor:<sha256 of the token>`, so the token itself never
leaves the site. Its affinity cookie, which the store holds for an
account's table, rides in a second cookie. Losing either loses the
table: the page opens another.

On sign-in the visitor's table becomes the account's (RingWeb.hand_over),
unless the account already has one, which is kept.

New visitor tables are limited per address, VISITOR_TABLES an hour,
counted in the store as the Feedback box's rate is (feedback.py): one
record per address with a TTL (expires_at), the address kept only as its
sha256.

    ring-visitor-rate  "ip:<sha256 of the address>"  {start, n, expires_at}
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from oauth.store import AuthStore

TOKEN_COOKIE = "obgl_visitor"  # the visitor token
RING_COOKIE = "obgl_visitor_ring"  # the ring table service's affinity cookie for the visitor's table, base64url
RATE_KIND = "ring-visitor-rate"
WINDOW = 3600  # seconds: the rate is per hour
VISITOR_TABLES = 10  # new tables an hour from one address
OWNER_PREFIX = "visitor:"
_TOKEN = re.compile(r"[0-9a-f]{32}")


@dataclass
class Visitor:
    """Someone signed out at the ring table: token, from their cookie (or
    new), and the ring table's affinity cookie for their table, which play
    updates as answers set it."""

    token: str
    cookie: str | None = None
    new: bool = False  # the token was made for this request: set it

    @property
    def owner(self) -> str:
        return OWNER_PREFIX + hashlib.sha256(self.token.encode()).hexdigest()[:32]

    @classmethod
    def of(cls, cookies) -> Visitor | None:
        """The visitor a request's cookies name, or None."""
        token = cookies.get(TOKEN_COOKIE, "")
        if not _TOKEN.fullmatch(token):
            return None
        return cls(token, _unpack(cookies.get(RING_COOKIE, "")))

    @classmethod
    def make(cls) -> Visitor:
        return cls(secrets.token_hex(16), None, new=True)

    def set_cookies(self, response, path: str, secure: bool) -> None:
        common = {"path": path, "httponly": True, "samesite": "lax", "secure": secure}
        if self.new:
            response.set_cookie(TOKEN_COOKIE, self.token, **common)  # for this browser's session only
        if self.cookie:
            response.set_cookie(RING_COOKIE, base64.urlsafe_b64encode(self.cookie.encode()).decode(), **common)
        else:
            response.delete_cookie(RING_COOKIE, **common)


def clear_cookies(response, path: str, secure: bool) -> None:
    for name in (TOKEN_COOKIE, RING_COOKIE):
        response.delete_cookie(name, path=path, httponly=True, samesite="lax", secure=secure)


def _unpack(packed: str) -> str | None:
    try:
        return base64.urlsafe_b64decode(packed.encode()).decode() or None
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None


class TooMany(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many new tables from this address")
        self.retry_after = retry_after


class VisitorRate:
    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock

    async def take(self, address: str | None) -> None:
        """Count one new visitor table from address: TooMany if it has had
        VISITOR_TABLES this hour."""
        key = "ip:" + hashlib.sha256((address or "unknown").encode()).hexdigest()
        now = self.clock()

        def change(r):
            if r is None or now >= r["start"] + WINDOW:
                r = {"start": now, "n": 0, "expires_at": now + WINDOW}
            if r["n"] >= VISITOR_TABLES:
                raise TooMany(max(1, int(r["start"] + WINDOW - now)))
            return {**r, "n": r["n"] + 1}

        await self.store.update(RATE_KIND, key, change)
