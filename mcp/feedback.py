"""Feedback: what someone types into the Feedback box on a page of the
site (the league's header, league.js, or the feedback page the other pages
link to), kept for the team to read.

    feedback       id (32 hex) -> {text, page, account (or null), at}
    feedback-rate  "account:<id>" | "ip:<sha256 of the address>" | "anonymous"
                   -> {start, n, expires_at}: the sends in the hour from start

A signed-in browser's feedback names its account; anyone else's is
anonymous. Each send is checked and filed in one transaction with its rate
records, so a send that is refused files nothing. Rates, per hour: an
account ACCOUNT_RATE; anonymous, ADDRESS_RATE from one address and
ANONYMOUS_RATE from everyone without an account together (so a sender who
changes address is still bounded). The address is kept only as its sha256,
in a rate record that expires with its hour.

Which address: the last in X-Forwarded-For, the one the platform's front
end adds (a client can put anything earlier in the header, so earlier ones
are not trusted), else the connection's. Behind one more proxy every
anonymous sender shares that proxy's address: stricter, never looser.

The text is FEEDBACK_MAX characters at most (longer is refused, 413), and
the page's URL is cut to PAGE_MAX. deploy/cloudrun/feedback.py lists what
was sent; delete_account.py removes an account's.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from collections.abc import Callable

from oauth.store import AuthStore

KIND, RATE_KIND = "feedback", "feedback-rate"
FEEDBACK_MAX = 4000  # characters of text
PAGE_MAX = 500  # characters of the page's URL kept
WINDOW = 3600  # seconds: the rates are per hour
ACCOUNT_RATE = 10  # sends an hour by one signed-in account
ADDRESS_RATE = 3  # sends an hour from one address without an account
ANONYMOUS_RATE = 30  # sends an hour from everyone without an account, together


class Refused(Exception):
    """A send not filed: status (400, 413, 429) and why, in words for the page."""

    def __init__(self, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status, self.retry_after = status, retry_after


def client_address(headers, peer: str | None) -> str | None:
    """The sender's address: the last X-Forwarded-For entry (the platform's
    own), else the connection's peer."""
    forwarded = [a.strip() for a in (headers.get("x-forwarded-for") or "").split(",") if a.strip()]
    return forwarded[-1] if forwarded else peer


class Feedback:
    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock

    async def send(self, text: object, page: object, account: str | None, address: str | None) -> str:
        """File one piece of feedback; its id. Refused (nothing filed) for
        empty or too long text, or a sender over its rate."""
        if not isinstance(text, str) or not text.strip():
            raise Refused(400, "write something first")
        if len(text) > FEEDBACK_MAX:
            raise Refused(413, f"that is more than {FEEDBACK_MAX} characters: shorten it, or send it in parts")
        page = page[:PAGE_MAX] if isinstance(page, str) else ""
        if account is not None:
            limits = [("account:" + account, ACCOUNT_RATE)]
        else:
            ip = hashlib.sha256((address or "unknown").encode()).hexdigest()
            limits = [("ip:" + ip, ADDRESS_RATE), ("anonymous", ANONYMOUS_RATE)]
        now = self.clock()
        fid = secrets.token_hex(16)
        keys = [(KIND, fid), *((RATE_KIND, key) for key, _ in limits)]

        def change(records):
            writes = {}
            for key, rate in limits:
                r = records[(RATE_KIND, key)]
                if r is None or now >= r["start"] + WINDOW:
                    r = {"start": now, "n": 0, "expires_at": now + WINDOW}
                if r["n"] >= rate:
                    raise Refused(429, "that is a lot of feedback at once: try again in a while",
                                  retry_after=max(1, int(r["start"] + WINDOW - now)))
                writes[(RATE_KIND, key)] = {**r, "n": r["n"] + 1}
            writes[(KIND, fid)] = {"text": text, "page": page, "account": account, "at": now}
            return writes

        await self.store.transact(keys, change)
        return fid
