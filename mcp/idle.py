"""The ring table's idle rule, kept by the site (LIVE-TABLE-DESIGN,
"Idle"): a table deals only while someone is there. The page's own asks
for the next hand never count; real input does: the page's api/touch (at
most one each 30 s, on a pointer, key, wheel or touch, and on Resume), a
move, a seat change, Reset stats, a new table, and anything a program or
an AI holding a seat code asks. The page's api/next past IDLE_WATCHING
since the last input (IDLE_PLAYING while the person holds a chair) deals
nothing and answers {asleep: true}; the page shows its pause screen.

The last input is kept in the store, not in a site instance, so input
that reached another instance counts; for a visitor's table too, whose
table the store otherwise keeps nothing of. One record per owner (an
account, or a visitor's owner), keyed by its sha256, expiring a day after
its last input:

    ring-input  <sha256 of the owner>  {at, playing, expires_at}
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable

from oauth.store import AuthStore

KIND = "ring-input"
IDLE_WATCHING = 30 * 60  # seconds without input before a watched table sleeps (ring.js: 30 minutes)
IDLE_PLAYING = 5 * 60  # ... and one where the person holds a chair (ring.js: 5)
KEEP = 24 * 3600  # a record lasts this long after its last input


def _key(owner: str) -> str:
    return hashlib.sha256(owner.encode()).hexdigest()


def playing(state: dict) -> bool:
    """Whether the owner holds a chair at the table a state is of."""
    return state.get("you") is not None and not state.get("stood")


class Idle:
    def __init__(self, store: AuthStore, clock: Callable[[], float] = time.time) -> None:
        self.store, self.clock = store, clock

    async def input(self, owner: str, is_playing: bool | None = None) -> None:
        """Input now at owner's table; is_playing: whether they hold a chair
        there now, if known (else as last kept)."""
        now = self.clock()

        def change(r):
            p = (r or {}).get("playing", False) if is_playing is None else is_playing
            return {"at": now, "playing": p, "expires_at": now + KEEP}

        await self.store.update(KIND, _key(owner), change)

    async def asleep(self, owner: str) -> bool:
        """Whether owner's table has had no input for its limit. A table
        with no record yet (kept from before the rule) counts as input now."""
        r = await self.store.get(KIND, _key(owner))
        if r is None:
            await self.input(owner)
            return False
        return self.clock() - r["at"] > (IDLE_PLAYING if r.get("playing") else IDLE_WATCHING)
