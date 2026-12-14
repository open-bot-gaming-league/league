"""The six-seat table at /table/ring/ (RingWeb): the arena's ringtable,
proxied behind the site's sign-in (account_web.py), with seat codes for
an AI given one chair."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from urllib.parse import quote

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

import programs
from bot_files import NoSignedURLs
from live_tables import Conflict, LiveTables, Refused, RingVersions, check, ring_cookie
from account_web import _PAGE_HEADERS, BOTS_PATH, BROWSER, PROGRAM, TABLE_PATH, AccountWeb, ApiError, _here
from league_header import with_league_header
from table_client import TableClient, TableError

RING_PATH = TABLE_PATH + "/ring"
SEAT_PREFIX = "seat_"  # a seat code: the ring table's, for one AI's chair (API.md)
SEAT_CALLS = ("state", "next", "act", "join")  # what a seat code may ask
RING_THREADS = 16  # worker threads ring table calls may hold at once, of anyio's 40 (RingWeb._ring)
_GONE = object()  # a kept table that can't be restored (RingWeb._restore)

log = logging.getLogger("obgl.ring")


def _seat_code(request: Request) -> str | None:
    """The seat code a request's bearer token is, if it is one."""
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    token = token.strip()
    return token if scheme.lower() == "bearer" and token.startswith(SEAT_PREFIX) else None


class RingWeb:
    """/table/ring/: the six-seat table, to watch or to play at (the
    arena's cmd/ringtable and its API.md). Its page and API are proxied,
    behind the site's sign-in (account_web.py): any signed-in account
    may open tables there from the page. Every API call names the signed-in
    account as the owner, replacing any owner the caller sent: a table the
    account opens, to play at or to watch, belongs to it (it may sit down at
    one it watches), and to another account is no table at all (404); a
    table only watched (one opened with a seed) is open to whoever has its
    id. An account has one table, the last it opened.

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
    closed since, because the owner opened a new one, or a table only
    watched) is no table (404), so a move decided at an old table is never
    played at its successor. It cannot open a table to watch (403).
    The MCP tools reach the same table through play().

    The web keeps each account's table, not the ring table (live_tables.py):
    every call goes through play(), which takes each answer's snapshot off
    before anything else sees it and keeps it, restores a kept table the
    ring table no longer has, and carries the ring table service's
    affinity cookie for the table. A chair given to one of the owner's
    versions names it ({name, version}); the web gives the ring table the
    version with signed URLs to its files, and nothing a client puts in
    `version` reaches it.

        GET  /table/ring/                the page (sign-in first if needed)
        GET  /table/ring/<file>          the page's files: scripts, card faces, the mark
        GET  /table/ring/api/info        the ring table's api/info
        GET  /table/ring/api/state       ?table=ID
        POST /table/ring/api/new         {seed, play}
        POST /table/ring/api/next        {table, hand}
        POST /table/ring/api/act         {table, hand, step, kind, amount}
        POST /table/ring/api/chair       {table, chair, to, version}  the owner's page: who holds the chair
        POST /table/ring/api/join        {name}           a seat code's (Authorization: Bearer seat_...)
    """

    def __init__(self, web: AccountWeb, client: TableClient, live: LiveTables, versions: RingVersions) -> None:
        self.web, self.client, self.live, self.versions = web, client, live, versions
        self._threads: anyio.CapacityLimiter | None = None
        self._versions = False  # the ring table seats versions (seats_versions)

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
        account, fresh = await self.web.signed_in(request)
        if account is None:
            return RedirectResponse(self.web.signin_url(_here(request)), status_code=303,
                                    headers={"Cache-Control": "no-store"})
        status, _, body = await self._ring(lambda: self.client.asset(""))
        if status != 200:
            raise TableError(status, "the ring table did not serve its page")
        head = b"<head>"
        assert body.count(head) == 1, "the ring table page has no single <head>"
        body = with_league_header(body.replace(head, head + f'\n<base href="{RING_PATH}/">'.encode(), 1), "ring")
        return self.web._finish(Response(body, media_type="text/html; charset=utf-8", headers=_PAGE_HEADERS), fresh)

    async def asset(self, request: Request) -> Response:
        name = request.path_params["name"]
        if ".." in name.split("/") or name.startswith("api/"):
            return Response(b"", status_code=404)
        status, ctype, body = await self._ring(lambda: self.client.asset(quote(name)))
        return Response(body, status_code=status, media_type=ctype, headers={"Cache-Control": "no-cache"})

    async def play(self, account: str | None, method: str, name: str, body: dict | None = None,
                   table: str | None = None, seat: str | None = None) -> dict:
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
        who = {"seat": seat} if seat is not None else {"owner": account}
        wanted = (body or {}).get("version") if method == "POST" else None
        if method == "POST":
            # Every spelling of owner, seat, table and version goes: the ring table would read "Owner" as owner,
            # and a version is the web's to give, with its files (version()), never a client's.
            body = {k: v for k, v in (body or {}).items() if k.casefold() not in ("owner", "seat", "table", "version")}
            body = {**body, **who, **({"table": table} if table is not None else {})}
            query = None
        else:
            query = dict(who) if seat is not None or name in ("state", "info") else {}
            if table is not None:
                query["table"] = table
        keeper = account if seat is None else await self.live.account_of(seat)
        if method == "POST" and name == "chair" and body.get("to") == "version":
            body["version"] = await self.version(account, wanted)
        kept = await self.live.get(keeper) if keeper else None
        cookie = (kept or {}).get("cookie")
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
            if snap is not None and keeper is not None:
                try:
                    check(snap, keeper)
                    await self.live.save(keeper, snap, new=name == "new", cookie=now)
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
                except Refused as e:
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
            break
        if seat is not None and method == "POST" and name == "join":
            s = {**s, "next": self.joined_next()}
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
                    raise ApiError(503, "The six-seat tables are full right now; try again in a minute.") from None
                log.warning("table of %s: the ring table did not restore it: %s %s", account, e.status, e.message)
                return _GONE
            now = ring_cookie(got.cookies) or cookie
            if now != kept.get("cookie"):
                await self.live.keep_cookie(account, kept["table"], now)
            return now
        return _GONE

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
            fresh, headers = None, {"Cache-Control": "no-store"}
            try:
                code = _seat_code(request)
                if code is not None:
                    result = await self.as_seat(request, method, name, code)
                else:
                    account, fresh, party = await self.web.caller(request)
                    if account is None:
                        raise ApiError(401, "sign in first", signIn=self.web.signin_url(RING_PATH + "/"))
                    program = party is not None and party.kind == PROGRAM
                    if party is None or party.kind != BROWSER and not program:
                        raise ApiError(403, "only the ring table page or a program token can do this")
                    if name == "join":
                        raise ApiError(400, "join with the seat code your user gave you: Authorization: Bearer seat_...")
                    if program and name == "chair":
                        raise ApiError(403, "only the ring table page says who holds a chair")
                    body = await self.web.json_body(request) if method == "POST" else None
                    if program and name == "new" and not (body or {}).get("play"):
                        raise ApiError(403, "a program token plays its owner's table: open one with play, "
                                            "not a table to watch")
                    table = body.get("table") if method == "POST" else request.query_params.get("table")
                    if program and name in ("state", "next", "act") and table is not None \
                            and table != (await self.play(account, "GET", "info")).get("mine"):
                        raise ApiError(404, "no such table to play at: a program token plays its owner's table, "
                                            "api/info's mine (the table named has closed, or was opened with a seed, only to watch)")
                    result = await self.play(account, method, name, body, table)
                response = JSONResponse(result, headers=headers)
            except ApiError as e:
                response = JSONResponse(e.body, status_code=e.status, headers={**headers, **e.headers})
            return self.web._finish(response, fresh)

        return route


def register_ring_routes(server: MCPServer, ring: RingWeb) -> None:
    """The ring table's routes, its API before the catch-all for its files."""
    ring.web.nav["ring"] = True
    for path in (RING_PATH, RING_PATH + "/"):
        server.custom_route(path, methods=["GET"])(ring.page)
    for method, name in (("GET", "info"), ("GET", "state"), ("POST", "new"), ("POST", "next"), ("POST", "act"),
                         ("POST", "chair"), ("POST", "join")):
        server.custom_route(f"{RING_PATH}/api/{name}", methods=[method])(ring.api(method, name))
    server.custom_route(RING_PATH + "/{name:path}", methods=["GET"])(ring.asset)
