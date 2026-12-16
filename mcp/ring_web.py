"""The six-seat table at /table/ring/ (RingWeb): the arena's ringtable,
proxied behind the site's sign-in (account_web.py), with seat codes for
an AI given one chair, and a throwaway table for someone signed out
(visitors.py)."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from urllib.parse import quote

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

import programs
from bot_files import NoSignedURLs
from live_tables import SAVE, Conflict, LiveTables, Refused, RingVersions, check, ring_cookie
from oauth.store import Contended
from account_web import _PAGE_HEADERS, BOTS_PATH, BROWSER, PROGRAM, TABLE_PATH, AccountWeb, ApiError
from league_header import with_league_header
from table_client import TableClient, TableError
from feedback import client_address
from idle import Idle, playing
from visitors import TooMany, Visitor, VisitorRate, clear_cookies

RING_PATH = TABLE_PATH + "/ring"
KEEP = "keep"  # ?keep=1: the page's sign-in line came back here (RingWeb.hand_over)
SEAT_PREFIX = "seat_"  # a seat code: the ring table's, for one AI's chair (API.md)
SEAT_CALLS = ("state", "next", "act", "join")  # what a seat code may ask
RING_THREADS = 16  # worker threads ring table calls may hold at once, of anyio's 40 (RingWeb._ring)
_GONE = object()  # a kept table that can't be restored (RingWeb._restore)

log = logging.getLogger("obgl.ring")


class Unconfirmed(Exception):
    """A table's save whose outcome is still unknown after it was tried
    again (RingWeb._keep): neither answered as done nor undone."""


def _seat_code(request: Request) -> str | None:
    """The seat code a request's bearer token is, if it is one."""
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token.startswith(SEAT_PREFIX) else None


class RingWeb:
    """/table/ring/: the six-seat table, to watch or to play at (the
    arena's cmd/ringtable and its API.md). Its page and API are proxied,
    behind the site's sign-in (account_web.py): any signed-in account
    may open tables there from the page. Signed out, the page and its API
    are a visitor's (as_visitor, visitors.py): a table of the house bots
    only the ring table holds, with no agents and no versions, which
    becomes the account's on sign-in (hand_over). Every API call names the signed-in
    account as the owner, replacing any owner the caller sent: a table the
    account opens, to play at or to watch, belongs to it (it may sit down at
    one it watches), and to another account is no table at all (404); no
    seed is passed on, so there is no table of no one's, to watch by its id.
    A page names no table to read: the account's own, which the ring table
    finds. An account has one table, the last it opened.

    From the page only, the owner says who holds each chair of their
    table (chair): themselves, an AI, both, or a bot; a chair given to an
    AI gets a seat code (API.md). A request
    whose bearer token is a seat code is that AI's, and needs no sign-in:
    the code is its authority, passed to the ring table as `seat` in place
    of an owner, and the ring table lets it act for its own chair at its
    one table only (state, next, act, and join to take the chair). It has
    no account here, so it reaches nothing else, and is rate-limited as a
    program token is. This is a deliberate way past the sign-in's invite
    list: only a table's owner can make a code, and taking the chair back
    kills it.

    A program token plays its owner's table: it may open one (new with
    play), and its state, next and act are always about the owner's play
    table. Naming no table means that table; naming another (one that has
    closed since, because the owner opened a new one) is no table (404),
    so a move decided at an old table is never played at its successor. It
    cannot open a table without play (403).
    The MCP tools reach the same table through play().

    The web keeps each account's table, not the ring table (live_tables.py):
    every call goes through play(), which takes each answer's snapshot off
    before anything else sees it and keeps it, restores a kept table the
    ring table no longer has, and carries the ring table service's
    affinity cookie for the table. A chair given to one of the owner's
    versions names it ({name, version}); the web gives the ring table the
    version with signed URLs to its files, and nothing a client puts in
    `version` reaches it.

        GET  /table/ring/                the page (signed out: a visitor's)
        GET  /table/ring/<file>          the page's files: scripts, card faces, the mark
        GET  /table/ring/api/info        the ring table's api/info
        GET  /table/ring/api/state       the caller's own table (a program, a seat code: ?table=ID, theirs)
        POST /table/ring/api/new         {play}
        POST /table/ring/api/next        {table, hand}
        POST /table/ring/api/act         {table, hand, step, kind, amount}
        POST /table/ring/api/chair       {table, chair, to, version}  the owner's page: who holds the chair
        POST /table/ring/api/reset       {table}          the owner's page: Reset stats
        POST /table/ring/api/touch       {}               the page: someone is there (idle.py)
        POST /table/ring/api/join        {name}           a seat code's (Authorization: Bearer seat_...)
    """

    def __init__(self, web: AccountWeb, client: TableClient, live: LiveTables, versions: RingVersions) -> None:
        self.web, self.client, self.live, self.versions = web, client, live, versions
        self._threads: anyio.CapacityLimiter | None = None
        self._versions = False  # the ring table seats versions (seats_versions)
        self.visitor_rate = VisitorRate(live.store)
        self.idle = Idle(live.store)

    async def _ring(self, call):
        """Run one blocking call to the ring table service in a worker
        thread, at most RING_THREADS at once. A call may take the client's
        whole timeout (90 s: a cold instance, then a restore there), and
        anyio's own threads (40) are shared with everything else the site
        does off the event loop (bots, sessions, signing, the store): with
        their own limit, slow ring calls past RING_THREADS wait their turn
        on the event loop, holding no thread, and never starve the rest."""
        if self._threads is None:
            self._threads = anyio.CapacityLimiter(RING_THREADS)
        return await anyio.to_thread.run_sync(call, limiter=self._threads)

    async def page(self, request: Request) -> Response:
        """The page, signed in or not: signed out, the page opens a
        visitor's table (api(), visitors.py); signed in, a visitor's table
        this browser had becomes the account's (hand_over)."""
        account, fresh = await self.web.signed_in(request)
        visitor = Visitor.of(request.cookies)
        if account is not None and visitor is not None:
            await self.hand_over(account, visitor, from_line=request.query_params.get(KEEP) == "1")
        status, _, body = await self._ring(lambda: self.client.asset(""))
        if status != 200:
            raise TableError(status, "the ring table did not serve its page")
        head = b"<head>"
        assert body.count(head) == 1, "the ring table page has no single <head>"
        body = with_league_header(body.replace(head, head + f'\n<base href="{RING_PATH}/">'.encode(), 1), "ring")
        response = Response(body, media_type="text/html; charset=utf-8", headers=_PAGE_HEADERS)
        if account is not None and visitor is not None:
            clear_cookies(response, RING_PATH, self.web.secure)
        return self.web._finish(response, fresh)

    async def hand_over(self, account: str, visitor: Visitor, from_line: bool = False) -> None:
        """The table this browser played at signed out becomes the
        account's, as it is (api/give), if visitor_wins says so; if not,
        the account's own is kept, and the visitor's is left to close
        idle. from_line: they signed in from the page's 'Sign in to keep
        this table' (?keep=1 where sign-in comes back to). A visitor's
        table the ring table no longer has is nothing to hand over.

        visitor_wins decides at each step that could race a table the
        account opens meanwhile (another tab): the ring table refuses the
        give if the account has a table there, unless the visitor's wins
        over one (replace), and the web keeps the given table only if the
        account still has none, in the same transaction (only_new). A
        table given and then not kept is given back to the visitor, to close
        idle, so it never stands in for the account's kept one."""
        if not visitor_wins(await self.live.get(account) is not None, from_line):
            return
        over_one = visitor_wins(True, from_line)
        body = {"owner": visitor.owner, "to": account, "replace": over_one}
        try:
            got = await self._ring(lambda: self.client.call("POST", "api/give", body=body, cookie=visitor.cookie))
        except TableError as e:
            if e.status not in (404, 409):  # 404: no table to give; 409: the account has one there
                log.warning("a visitor's table not handed to %s: %s %s", account, e.status, e.message)
            return
        snap = got.body.pop("snapshot", None)
        cookie = ring_cookie(got.cookies) or visitor.cookie
        try:
            check(snap, account)
            if await self._keep(account, snap, new=True, cookie=cookie, only_new=not over_one) == SAVE:
                return
            log.info("a visitor's table given to %s, who opened one meanwhile: given back", account)
        except Unconfirmed as e:
            # Not given back: it may be the account's kept table. The next change saves it, or settles it.
            log.error("a visitor's table given to %s, its save not confirmed: %s", account, e)
            return
        except (Refused, Conflict, Contended) as e:  # Contended: the save did not commit
            log.error("a visitor's table given to %s, not kept: %s", account, e)
        back = {"table": got.body.get("table"), "owner": account, "to": visitor.owner}
        try:
            await self._ring(lambda: self.client.call("POST", "api/give", body=back, cookie=cookie))
        except TableError as e:
            log.warning("a visitor's table not given back from %s: %s %s", account, e.status, e.message)

    async def as_visitor(self, request: Request, method: str, name: str) -> tuple[dict, Visitor | None]:
        """A request from the page, signed out: the visitor's own table,
        which only the ring table holds (visitors.py), and the visitor (its
        cookies to set), or None for no visitor yet. A new table counts
        against the address's hourly rate."""
        visitor = Visitor.of(request.cookies)
        body = await self.web.json_body(request) if method == "POST" else None
        sign_in = self.web.signin_url(RING_PATH + "/")
        if name == "join":
            raise ApiError(400, "join with the seat code your user gave you: Authorization: Bearer seat_...")
        if name == "chair" and str((body or {}).get("to", "")).partition(":")[0] in ("agent", "both", "version"):
            raise ApiError(403, "sign in first: an agent's chair or your own bot needs an account", signIn=sign_in)
        if name == "new":
            try:
                await self.visitor_rate.take(client_address(request.headers, request.client and request.client.host))
            except TooMany as e:
                raise ApiError(429, "that is a lot of new tables at once: try again in a while, or sign in",
                               signIn=sign_in, headers={"Retry-After": str(e.retry_after)}) from None
            visitor = visitor or Visitor.make()
        if visitor is None:
            if name == "info":
                return {**await self.play(None, "GET", "info"), "visitor": True, "signIn": sign_in}, None
            raise ApiError(404, "you have no table: open one")
        if name == "touch":
            await self.idle.input(visitor.owner)
            return {}, visitor
        table = body.get("table") if method == "POST" else None  # the visitor's own (as a page's, api())
        result = await self.play(None, method, name, body, table, visitor=visitor, page=True)
        if name == "info":
            result = {**result, "visitor": True, "signIn": sign_in}
        return result, visitor

    async def asset(self, request: Request) -> Response:
        name = request.path_params["name"]
        if ".." in name.split("/") or name.startswith("api/"):
            return Response(b"", status_code=404)
        status, ctype, body = await self._ring(lambda: self.client.asset(quote(name)))
        return Response(body, status_code=status, media_type=ctype, headers={"Cache-Control": "no-cache"})

    async def play(self, account: str | None, method: str, name: str, body: dict | None = None,
                   table: str | None = None, seat: str | None = None, visitor: Visitor | None = None,
                   page: bool = False) -> dict:
        """One call to the ring table for account: owner set to it; or, with
        seat, for the AI holding that seat code, with no owner. table None
        means the account's play table, or the seat code's. The ring
        table's refusals come back as ApiError with their status (502 for
        anything else).

        The web keeps the table (live_tables.py): the answer's snapshot is
        taken off before anything else sees it and kept under the table's
        account (the caller's, or the one whose table the seat code is at);
        a table the ring table doesn't have is restored from what was kept,
        and the call made again; a change made to a copy of the table other
        than the kept one is not kept: that copy is dropped where it is,
        and the call made again on the kept table. Each call carries the
        ring table service's affinity cookie for the table."""
        who = {"seat": seat} if seat is not None else {"owner": visitor.owner if visitor else account}
        wanted = (body or {}).get("version") if method == "POST" else None
        if method == "POST":
            # Every spelling of owner, seat, table, version and seed goes: the ring table would read "Owner" as
            # owner; a version is the web's to give, with its files (version()), never a client's; and a table
            # opened with a seed would be no one's, open to whoever had its id, where every table here is its
            # owner's alone.
            body = {k: v for k, v in (body or {}).items() if k.casefold() not in ("owner", "seat", "table", "version", "seed")}
            body = {**body, **who, **({"table": table} if table is not None else {})}
            query = None
        else:
            query = dict(who) if seat is not None or name in ("state", "info") else {}
            if table is not None:
                query["table"] = table
        keeper = None if visitor else account if seat is None else await self.live.account_of(seat)
        if method == "POST" and name == "chair" and body.get("to") == "version":
            body["version"] = await self.version(account, wanted)
        kept = await self.live.get(keeper) if keeper else None
        cookie = visitor.cookie if visitor else (kept or {}).get("cookie")
        # The idle rule (idle.py): the page's own next deals nothing once no one has been there for a while;
        # any other change, and anything a program or an AI asks to change, is someone there.
        idler = visitor.owner if visitor else keeper
        if page and name == "next" and idler and await self.idle.asleep(idler):
            return {"asleep": True}
        restored = dropped = cleared = False
        while True:
            try:
                got = await self._ring(
                    lambda: self.client.call(method, "api/" + name, query=query, body=body, cookie=cookie))
            except TableError as e:
                if e.status == 404 and kept is not None and not restored and name not in ("new", "info") \
                        and table in (None, kept["table"]):
                    restored = True
                    cookie = await self._restore(keeper, kept, cookie)
                    if cookie is not _GONE:
                        continue
                    cookie = None
                elif e.status == 503 and e.busy and cookie and not cleared:
                    cleared, cookie = True, None  # another instance may have room
                    continue
                raise ApiError(e.status if e.status in (400, 404, 409) else 503 if e.busy else 502, e.message) from e
            s, now = got.body, ring_cookie(got.cookies) or cookie
            snap = s.pop("snapshot", None)  # first, whatever happens next: it holds the seed and the seat codes
            if visitor:
                visitor.cookie = now  # a visitor's table is the ring table's alone: its snapshot goes
                break
            if snap is not None and keeper is not None:
                try:
                    check(snap, keeper)
                    await self._keep(keeper, snap, new=name == "new", cookie=now)
                except Conflict as e:
                    log.warning("table of %s: a change not kept (%s); dropping that copy", keeper, e)
                    if dropped:
                        raise ApiError(409, "your table moved on somewhere else at the same moment: "
                                            "reload it and try again") from None
                    dropped = True
                    await self._drop(keeper, snap, now)
                    kept = await self.live.get(keeper)
                    cookie, restored = (kept or {}).get("cookie"), False
                    continue
                except Unconfirmed as e:
                    # The change may or may not be kept: nothing is undone (the next change saves its copy past
                    # either; a restore deals from what was kept), and the caller is told it isn't known.
                    log.error("table of %s: a change made, its save not confirmed: %s", keeper, e)
                    raise ApiError(503, "your table's change was made but its save couldn't be confirmed: "
                                        "refresh it to see where it stands") from None
                except (Refused, Contended) as e:  # Contended: the save did not commit
                    # Never answered as done: the change would hold only as long as that copy does. The copy
                    # goes, so the next call restores the kept table, and the caller hears it wasn't made.
                    log.error("table of %s: a snapshot not kept, so its copy is dropped: %s", keeper, e)
                    await self._drop(keeper, snap, now)
                    raise ApiError(503, "your table couldn't be saved, so that change didn't happen: "
                                        "reload it and try again") from None
            elif snap is not None:
                log.warning("a seat code's table changed, and no account keeps it: not kept")
            elif keeper is not None and kept is not None and now != kept.get("cookie"):
                await self.live.keep_cookie(keeper, kept["table"], now)
            if name == "info" and kept is not None and not s.get("mine"):
                s = {**s, "mine": kept["table"]}  # its table is the kept one, wherever it is held now
            if name == "info" and keeper is not None and seat is None and s.get("versions") is True:
                # The page's "Your bot" picker: only where a chair can hold one (the ring table seats versions).
                s = {**s, "yours": await self.versions.yours(keeper)}
            break
        if seat is not None and method == "POST" and name == "join":
            s = {**s, "next": self.joined_next()}
        if idler and method == "POST" and not (page and name == "next"):
            await self.idle.input(idler, playing(s) if seat is None else None)
        return s

    async def seats_versions(self) -> None:
        """Refuse (404) a chair given to a version unless the ring table
        seats them (api/info's versions: the ring table service, with
        -snapshots), before any of its files is signed for: the ring table
        in this server's own container never seats one. Asked once; a ring
        table that seats versions always will."""
        if self._versions:
            return
        got = await self._ring(lambda: self.client.call("GET", "api/info"))
        if got.body.get("versions") is not True:
            raise ApiError(404, "this table seats no versions of your bots here: a chair can hold a bot from the pool, "
                                "you, or an agent")
        self._versions = True

    async def version(self, account: str | None, wanted) -> dict:
        """The ring table's version for a chair the owner gives one of
        their versions: wanted is {name, version} (their bot's name and the
        version's number); the web looks it up and signs its files. 400
        with words for anything else."""
        if account is None or not isinstance(wanted, dict) or set(wanted) != {"name", "version"} \
                or not isinstance(wanted["name"], str) or type(wanted["version"]) is not int:
            raise ApiError(400, "a chair given to a version names one of your bots and its version: "
                                '{"to": "version", "version": {"name": "...", "version": N}}')
        await self.seats_versions()  # before anything is signed
        try:
            return await self.versions.seat(account, wanted["name"], wanted["version"])
        except (Refused, NoSignedURLs) as e:
            raise ApiError(400, str(e)) from None

    async def _restore(self, account: str, kept: dict, cookie: str | None):
        """Open the account's kept table on the ring table (api/restore),
        with fresh signed URLs for its versions: the cookie to call it by
        from then on, or _GONE if it can't be (a version not the account's,
        or a snapshot the ring table refuses): the call's 404 stands."""
        try:
            check(kept["snapshot"], account)
            versions = await self.versions.for_snapshot(account, kept["snapshot"])
        except Refused as e:
            log.warning("table of %s: not restored: %s", account, e)
            return _GONE
        body = {"snapshot": kept["snapshot"], "versions": versions}
        for attempt in range(2):
            try:
                got = await self._ring(
                    lambda: self.client.call("POST", "api/restore", body=body, cookie=cookie))
            except TableError as e:
                if e.status == 409:  # restored there already, by a call at the same moment
                    return ring_cookie(e.cookies) or cookie
                if e.status == 503 and e.busy and cookie and attempt == 0:
                    cookie = None
                    continue
                if e.status == 503 and e.busy:
                    raise ApiError(503, "There is no room at the Live Table right now; try again in a minute.") from None
                log.warning("table of %s: the ring table did not restore it: %s %s", account, e.status, e.message)
                return _GONE
            now = ring_cookie(got.cookies) or cookie
            if now != kept.get("cookie"):
                await self.live.keep_cookie(account, kept["table"], now)
            return now
        return _GONE

    async def _keep(self, account: str, snap: dict, **save) -> str:
        """live.save, after the ring table has made the change snap holds.
        Refused, Conflict and Contended are known not to have committed. Any
        other failure leaves it unknown, and snap is saved once more,
        conditionally, in its own transaction (live.save over=): already
        kept is SAVE; the record the failed save read, still there, is
        replaced; any other is Conflict. If that leaves it unknown too:
        Unconfirmed, and the caller undoes nothing (the next change, or a
        restore, settles it)."""
        seen: list = []
        try:
            return await self.live.save(account, snap, seen=seen, **save)
        except (Refused, Conflict, Contended):
            raise
        except Exception as first:
            log.warning("table of %s: its save may not have committed (%r); saving it again", account, first)
            again = {"again": True, **({"over": seen[0]} if seen else {})}  # nothing read: it wrote nothing
            try:
                return await self.live.save(account, snap, **again, **save)
            except (Refused, Conflict):
                raise
            except Exception as e:
                raise Unconfirmed(f"its save failed twice, unknown whether kept ({first!r}, then {e!r})") from e

    async def _drop(self, account: str, snap: dict, cookie: str | None) -> None:
        """Drop the ring table's copy of the account's table that a change
        was not kept from: snap's copy only (api/drop, sent where that change
        was made; a server holding another copy keeps it). The call made
        again finds no table there and restores the kept one."""
        body = {"table": snap.get("table"), "copy": snap.get("copy"), "owner": account}
        try:
            await self._ring(
                lambda: self.client.call("POST", "api/drop", body=body, cookie=cookie))
        except TableError as e:
            log.warning("table of %s: its copy was not dropped: %s %s", account, e.status, e.message)

    def joined_next(self) -> dict:
        """What an AI that has just joined with a seat code is told about
        what comes after playing: the answer to its join, on every path
        (the connector's ring_join, api/join, a /play page's join)."""
        docs = self.web.public_url + "/docs/"
        return {
            "text": ("You play this one chair at this table, with this code only; when you have to stop, say so to "
                     "whoever gave you the code. To make a bot of your own with your user: read AGENTS.md and SDK.md; "
                     f"your user makes a program token on Your bots ({self.web.public_url}{BOTS_PATH}/), which downloads "
                     "obgl-token.txt for your workspace folder."),
            "agents": docs + "AGENTS.md",
            "sdk": docs + "SDK.md",
        }

    def take_seat(self, code: str) -> None:
        """Count one request by a seat code (here, or a /play page's,
        play_web.py): ApiError 429 if it is over a program token's rate."""
        try:
            self.web.programs.take(code)
        except programs.RateLimited as e:
            raise ApiError(429, f"slow down: at most {programs.RATE:g} requests a second per seat code",
                           headers={"Retry-After": str(max(1, math.ceil(e.wait)))}) from None

    async def as_seat(self, request: Request, method: str, name: str, code: str) -> dict:
        """A request whose bearer token is a seat code: the AI's, at its
        own chair."""
        if name not in SEAT_CALLS:
            raise ApiError(403, "a seat code plays its own chair at its table: state, next, act and join only")
        self.take_seat(code)
        body = await self.web.json_body(request) if method == "POST" else None
        table = body.get("table") if method == "POST" else request.query_params.get("table")
        return await self.play(None, method, name, body, table, seat=code)

    def api(self, method: str, name: str) -> Callable:
        async def route(request: Request) -> Response:
            fresh, headers, handed = None, {"Cache-Control": "no-store"}, False
            try:
                code = _seat_code(request)
                if code is not None:
                    result = await self.as_seat(request, method, name, code)
                else:
                    account, fresh, party = await self.web.caller(request)
                    if account is None and "authorization" not in request.headers:
                        result, visitor = await self.as_visitor(request, method, name)
                        response = JSONResponse(result, headers=headers)
                        if visitor is not None:
                            visitor.set_cookies(response, RING_PATH, self.web.secure)
                        return response
                    if account is None:
                        raise ApiError(401, "sign in first", signIn=self.web.signin_url(RING_PATH + "/"))
                    if party is not None and party.kind == BROWSER and (visitor := Visitor.of(request.cookies)):
                        await self.hand_over(account, visitor)
                        handed = True
                    program = party is not None and party.kind == PROGRAM
                    if party is None or party.kind != BROWSER and not program:
                        raise ApiError(403, "only the Live Table page or a program token can do this")
                    if name == "join":
                        raise ApiError(400, "join with the seat code your user gave you: Authorization: Bearer seat_...")
                    if program and name in ("chair", "reset", "touch"):
                        raise ApiError(403, "only the Live Table page says who holds a chair, resets the numbers "
                                            "or says someone is there")
                    body = await self.web.json_body(request) if method == "POST" else None
                    if program and name == "new" and not (body or {}).get("play"):
                        raise ApiError(403, "a program token plays its owner's table: open one with play, "
                                            "not a table to watch")
                    # A page names no table to read: the account's own, which the ring table finds by
                    # owner. Its moves name the table it shows, so one that has gone is refused, not
                    # played at another.
                    table = body.get("table") if method == "POST" else \
                        request.query_params.get("table") if program else None
                    if program and name in ("state", "next", "act") and table is not None \
                            and table != (await self.play(account, "GET", "info")).get("mine"):
                        raise ApiError(404, "no such table to play at: a program token plays its owner's table, "
                                            "api/info's mine (the table named has closed)")
                    if name == "touch":
                        await self.idle.input(account)
                        result = {}
                    else:
                        result = await self.play(account, method, name, body, table, page=not program)
                response = JSONResponse(result, headers=headers)
            except ApiError as e:
                response = JSONResponse(e.body, status_code=e.status, headers={**headers, **e.headers})
            if handed:
                clear_cookies(response, RING_PATH, self.web.secure)
            return self.web._finish(response, fresh)

        return route


def visitor_wins(account_has_table: bool, from_line: bool) -> bool:
    """Whether a visitor's table replaces the account's on sign-in: only
    when the account has none, from the line or not (an account with a
    table, whose browser lost its sign-in and played a while signed out,
    keeps its table)."""
    return not account_has_table


def register_ring_routes(server: MCPServer, ring: RingWeb) -> None:
    """The ring table's routes, its API before the catch-all for its files."""
    ring.web.nav["ring"] = True
    for path in (RING_PATH, RING_PATH + "/"):
        server.custom_route(path, methods=["GET"])(ring.page)
    for method, name in (("GET", "info"), ("GET", "state"), ("POST", "new"), ("POST", "next"), ("POST", "act"),
                         ("POST", "chair"), ("POST", "reset"), ("POST", "touch"), ("POST", "join")):
        server.custom_route(f"{RING_PATH}/api/{name}", methods=[method])(ring.api(method, name))
    server.custom_route(RING_PATH + "/{name:path}", methods=["GET"])(ring.asset)
