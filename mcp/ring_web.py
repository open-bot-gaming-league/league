"""The six-seat table at /table/ring/ (RingWeb): the arena's ringtable,
proxied behind the site's sign-in (account_web.py), with seat codes for
an AI given one chair."""

from __future__ import annotations

import math
from collections.abc import Callable
from urllib.parse import quote

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

import programs
from account_web import _PAGE_HEADERS, BOTS_PATH, BROWSER, PROGRAM, TABLE_PATH, AccountWeb, ApiError, _here
from league_header import with_league_header
from table_client import TableClient, TableError

RING_PATH = TABLE_PATH + "/ring"
SEAT_PREFIX = "seat_"  # a seat code: the ring table's, for one AI's chair (API.md)
SEAT_CALLS = ("state", "next", "act", "join")  # what a seat code may ask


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

        GET  /table/ring/                the page (sign-in first if needed)
        GET  /table/ring/<file>          the page's files: scripts, card faces, the mark
        GET  /table/ring/api/info        the ring table's api/info
        GET  /table/ring/api/state       ?table=ID
        POST /table/ring/api/new         {seed, play}
        POST /table/ring/api/next        {table, hand}
        POST /table/ring/api/act         {table, hand, step, kind, amount}
        POST /table/ring/api/chair       {table, chair, to}  the owner's page: who holds the chair
        POST /table/ring/api/join        {name}           a seat code's (Authorization: Bearer seat_...)
    """

    def __init__(self, web: AccountWeb, client: TableClient) -> None:
        self.web, self.client = web, client

    async def page(self, request: Request) -> Response:
        account, fresh = await self.web.signed_in(request)
        if account is None:
            return RedirectResponse(self.web.signin_url(_here(request)), status_code=303,
                                    headers={"Cache-Control": "no-store"})
        status, _, body = await anyio.to_thread.run_sync(lambda: self.client.asset(""))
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
        status, ctype, body = await anyio.to_thread.run_sync(lambda: self.client.asset(quote(name)))
        return Response(body, status_code=status, media_type=ctype, headers={"Cache-Control": "no-cache"})

    async def play(self, account: str | None, method: str, name: str, body: dict | None = None,
                   table: str | None = None, seat: str | None = None) -> dict:
        """One call to the ring table for account: owner set to it; or, with
        seat, for the AI holding that seat code, with no owner. table None
        means the account's play table, or the seat code's. The ring
        table's refusals come back as ApiError with their status (502 for
        anything else)."""
        who = {"seat": seat} if seat is not None else {"owner": account}
        if method == "POST":
            # Every spelling of owner, seat and table goes: the ring table would read "Owner" as owner.
            # So does version: a coach's version runs code its caller vouches for, so a page never names one.
            body = {k: v for k, v in (body or {}).items() if k.casefold() not in ("owner", "seat", "table", "version")}
            body = {**body, **who, **({"table": table} if table is not None else {})}
            call = lambda: self.client.request_json("POST", "api/" + name, body=body)  # noqa: E731
        else:
            query = dict(who) if seat is not None or name in ("state", "info") else {}
            if table is not None:
                query["table"] = table
            call = lambda: self.client.request_json("GET", "api/" + name, query=query)  # noqa: E731
        try:
            s = await anyio.to_thread.run_sync(call)
        except TableError as e:
            raise ApiError(e.status if e.status in (400, 404, 409) else 502, e.message) from e
        if seat is not None and method == "POST" and name == "join":
            s = {**s, "next": self.joined_next()}
        return s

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
