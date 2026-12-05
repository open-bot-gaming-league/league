"""The sign-in allowlist: on a server that sets it, only listed accounts
can finish signing in.

    OBGL_SIGNIN_ALLOWLIST   present in the environment = on, whatever its
                            value (empty and whitespace included). Absent =
                            off: anyone with a GitHub or Google account can
                            sign in.

When on, the list is one record in the auth store (kind
"signin-allowlist", key "list"; with Firestore, document
oauth_signin-allowlist/list):

    {"accounts": {"github:<numeric user id>": "<name shown>", ...}}

Entries are account ids, the same ids the provider files accounts under,
so a GitHub account is matched by its numeric id and the name is only
what lists and logs show. An empty list lets nobody in. The list is read
on every check, so a change takes effect without a deploy
(deploy/cloudrun/allowlist.py edits it).

It fails closed: when the allowlist is on and the record is missing,
unreadable or not of that shape, every check refuses. The server also
refuses to start when the setting is on without OAuth, or when the
environment holds a name that looks like a misspelling of the setting
(which would otherwise leave the list off without anyone noticing).
"""

from __future__ import annotations

import difflib
import logging
from collections.abc import Mapping
from dataclasses import dataclass

from .store import AuthStore

logger = logging.getLogger(__name__)

SETTING = "OBGL_SIGNIN_ALLOWLIST"
KIND = "signin-allowlist"
KEY = "list"


class AllowlistUnavailable(Exception):
    """The allowlist is on but cannot be read: refuse, never let anyone in."""


def enabled(env: Mapping[str, str]) -> bool:
    """On if the setting's name is present at all."""
    return SETTING in env


def misspellings(env: Mapping[str, str]) -> list[str]:
    """Names in `env`, other than the setting itself, that look like a
    misspelling of it: case-blind difflib ratio >= 0.8 (case, spaces,
    a dropped or doubled letter, a missing prefix all score 0.8 or more;
    the nearest name the repo really uses scores 0.54)."""
    out = []
    for name in env:
        if name == SETTING:
            continue
        if difflib.SequenceMatcher(None, name.upper(), SETTING).ratio() >= 0.8:
            out.append(name)
    return sorted(out)


def check_env(env: Mapping[str, str], *, oauth_on: bool) -> None:
    """Startup checks. Raises ValueError."""
    bad = misspellings(env)
    if bad:
        raise ValueError(f"{', '.join(map(repr, bad))} looks like a misspelling of {SETTING}: fix the name (or remove it)")
    if enabled(env) and not oauth_on:
        raise ValueError(f"{SETTING} is set but OAuth is off (no OBGL_PUBLIC_URL): there is no sign-in to limit")


def parse(record: object) -> dict[str, str]:
    """The accounts of a list record. Raises AllowlistUnavailable on any
    other shape."""
    if not isinstance(record, dict) or set(record) != {"accounts"}:
        raise AllowlistUnavailable(f"the {KIND} record is not {{'accounts': {{...}}}}")
    accounts = record["accounts"]
    if not isinstance(accounts, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in accounts.items()):
        raise AllowlistUnavailable(f"the {KIND} record's accounts are not account id -> name strings")
    return dict(accounts)


@dataclass
class Allowlist:
    """The check the provider makes. `on` False: everyone passes and the
    store is never read."""

    store: AuthStore
    on: bool

    async def accounts(self) -> dict[str, str]:
        """The listed accounts. Raises AllowlistUnavailable."""
        try:
            record = await self.store.get(KIND, KEY)
        except Exception as e:  # any store failure refuses; it never lets anyone in
            raise AllowlistUnavailable(f"reading the {KIND} record failed: {e!r}") from e
        if record is None:
            raise AllowlistUnavailable(f"no {KIND} record (seed it: deploy/cloudrun/allowlist.py init)")
        return parse(record)

    async def admits(self, account_id: str) -> bool:
        """True if `account_id` may sign in. Raises AllowlistUnavailable
        when on and the list cannot be read."""
        if not self.on:
            return True
        return account_id in await self.accounts()
