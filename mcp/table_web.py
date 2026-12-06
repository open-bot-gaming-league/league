"""The browser table at /table: the Go table's own page (cmd/table/static),
served by this server on the same origin as /mcp, with sign-in. Registered
by server.py when OAuth is on (an owner needs an account). Each account
has one table (tables.py), played by whoever moves first: the user here,
or their program with a program token (programs.py).

    GET  /table/                     the page (sign-in first if needed)
    GET  /table/watch/<anything>     an old watch link: sent to /table/
    GET  /table/results/<id>         a ranked table's results (no sign-in: anyone with the link)
    GET  /table/<asset>              the page's files (table.js, table.css, cardmotion.js, sizing.js)
    GET  /table/site/<file>          the league's header (league.js, league.css), on every page of the site
    POST /table/site/api/feedback    {text, page}: the Feedback box (feedback.py), signed in or not: 204
    GET  /table/feedback/            the Feedback box on a page of its own (?from=<the page it was opened from>)
    GET  /table/site/api/header      for the header: {account: {name}, signOut, nav: {sessions, ring}[, credits]}:
                                     credits, the account's balance, where sessions are queued here (credits.py);
                                     signed out, 401 {signIn, nav}
    GET  /table/signin?next=<path>   sign in (GitHub or Google), then back to <path>
    GET  /table/signin/callback      where /login sends the browser back
    POST /table/signout

    the table's API (JSON; every route but info needs the signed-in user's
    cookies or a program token, `Authorization: Bearer obgl_pt_...`: 401
    otherwise, with `signIn` for a browser). `session` is optional: the
    account's table is meant either way, and any other id is 404.
    GET  /table/api/info             the table's api/info + `league` (who is signed in)
    GET  /table/api/state            [?session=ID][&brief=1][&hand=H&over=0|1 | &since=H]: your table's state;
                                     since: with the finished hands after H, events and all (the latest 200)
    POST /table/api/act              {hand, step, kind[, amount]} or {hand, step, action}
    POST /table/api/next             {hand[, seat, opponent]}: seat and opponent from the page only (403 otherwise)
    POST /table/api/new              {seat, opponent}: reset: a new table, the score from zero (page only)
    GET  /table/api/token            your program token, without the token itself, or null (page only)
    POST /table/api/token            {label}: make your program token, shown this once; 409 if you have one (page only)
    POST /table/api/token/regenerate [{label}]: revoke it and make a new one, shown this once (page only)
    POST /table/api/token/revoke     revoke it (page only)

Every state carries `presence` (tables.py): the last move (who, how long
ago), the programs seen lately, and who moved in each recent
hand. A program over its rate (programs.py) gets 429 with Retry-After.

Sign-in. The table is an OAuth client of this same server ("Bot Poker
table", registered here at start, public, PKCE): /table/signin sends the
browser through the SDK's /authorize to the sign-in page every connector
user sees (oauth/web.py), and the callback redeems the code in-process.
The tokens go in two HttpOnly, SameSite=Lax cookies for the whole site
(Path=/): the access token (1 h) and the refresh token (30 days, rotated
through the provider when the access token runs out). So a browser and an
agent that sign in with the same GitHub or Google account are the same
owner, and any page of the site can know who is signed in.

The browser sends the cookies with every request to the site, but only
what calls TableWeb.signed_in reads them; the MCP endpoint, the OAuth
endpoints and the sign-in pages do not. A route that acts for a browser by
its cookies and changes anything must take its body through
TableWeb.json_body: a POST with a JSON body, refused if the browser says it
comes from another origin. With SameSite=Lax cookies that keeps other
sites from acting for a signed-in user. A program's token is sent by the
program itself, never by a browser on its own, so it needs no such check;
a request carrying one is judged by it alone. Its body is at most BODY_MAX bytes
(413), counted before it is parsed: the feedback route takes one from
anyone, signed in or not.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import secrets
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, unquote, urlencode

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

import programs
from credits import Credits
from oauth.provider import LeagueOAuthProvider, pkce_pair
import feedback
from feedback import Feedback
from league_header import FEEDBACK_PAGE, FEEDBACK_PATH, SITE_FILES, SITE_PATH, with_league_header
from oauth.web import SITE_CLIENT_ID, league_page
from pages import render
from programs import ProgramTokens
from ranked import RankedTables
from table_client import TableClient, TableError
from tables import BROWSER, PROGRAM, Party, Tables

TABLE_CLIENT_ID = SITE_CLIENT_ID  # the sign-in page knows it as the site's own (oauth/web.py)
TABLE_CLIENT_NAME = "Bot Poker table"
ACCESS_COOKIE = "obgl_table_at"
REFRESH_COOKIE = "obgl_table_rt"
SIGNIN_COOKIE = "obgl_table_signin"
TABLE_PATH = "/table"
# The sign-in cookies are the whole site's: any page of the league's knows
# who is signed in, wherever it is served. Before, they were /table's
# alone; a browser may still hold those, and they are cleared whenever the
# tokens are set or cleared (OLD_TOKEN_PATH).
TOKEN_PATH = "/"
OLD_TOKEN_PATH = "/table"
# The longest place sign-in returns a browser to (a table link with its query).
NEXT_MAX = 2048
ASSETS = ("table.js", "table.css", "cardmotion.js", "sizing.js")
SIGNIN_TTL = 10 * 60
REFRESH_MAX_AGE = 30 * 24 * 60 * 60

_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    # A watch link carries its token in the path: never hand it on.
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    ),
}


# The most a JSON request body may be (json_body): every one is a few
# fields; read whole before it is parsed, so it is bounded first.
BODY_MAX = 64 << 10


class ApiError(Exception):
    def __init__(self, status: int, message: str, *, headers: dict[str, str] | None = None, **extra: Any):
        super().__init__(message)
        self.status = status
        self.headers = headers or {}
        self.body = {"error": message, **extra}


def _not_yet(table: dict) -> tuple[str, str]:
    """A ranked table's results page while it waits or plays: its title and
    body, saying there are no results yet and where they will be."""
    if table["state"] == "queued":
        ahead = table.get("position", 1) - 1  # 1: it plays next
        where = ("" if "position" not in table else
                 {0: " It plays next.", 1: " One table plays before it."}.get(ahead, f" {ahead} tables play before it."))
        title, what = "Waiting to play", f"This ranked table is waiting its turn: tables play one at a time.{where}"
    else:
        title, what = "Playing now", "This ranked table is playing now."
    return title, f"<h1>{title}</h1><p>{what} Its results will be on this page when it finishes: reload it later.</p>"


def _safe_next(path: str | None) -> str:
    """Only a path on the table, with its query and fragment if it has
    them: no open redirect, no . or .. segment (plain or %-encoded: the
    browser would resolve them off /table/), no control characters, nothing over NEXT_MAX
    characters (it rides in a cookie). Anything else is the table."""
    if (path and len(path) <= NEXT_MAX and path.startswith(TABLE_PATH + "/") and not path.startswith("//")
            and "\\" not in path and not any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in path)
            and not {".", ".."} & set(unquote(path.split("?", 1)[0].split("#", 1)[0]).split("/"))):
        return path
    return TABLE_PATH + "/"


def _here(request: Request) -> str:
    """The path and query the browser asked for: where sign-in returns it."""
    q = request.url.query
    return request.url.path + ("?" + q if q else "")


def _b64(obj: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode()


def _unb64(value: str) -> dict | None:
    try:
        return json.loads(base64.urlsafe_b64decode(value.encode()))
    except (ValueError, json.JSONDecodeError):
        return None


def _pending_signin(value: str) -> dict | None:
    """The sign-in cookie as {state, verifier, next}, or None unless it has
    a string state and verifier; `next` is made safe (default: the table)."""
    pending = _unb64(value)
    if not isinstance(pending, dict) or not all(isinstance(pending.get(k), str) and pending[k] for k in ("state", "verifier")):
        return None
    next_path = pending.get("next")
    return {"state": pending["state"], "verifier": pending["verifier"],
            "next": _safe_next(next_path if isinstance(next_path, str) else None)}


class TableWeb:
    def __init__(
        self,
        provider: LeagueOAuthProvider,
        tables: Tables,
        programs: ProgramTokens,
        client: TableClient,
        public_url: str,
        resource_url: str,
        ranked: RankedTables | None = None,
    ) -> None:
        """ranked: the ranked tables (ranked.py), if this server keeps them:
        the API has the account's (bot_web.py's api/tables), so the page shows
        them, and a results page for a table not yet played says so."""
        self.ranked = ranked
        self.provider = provider
        self.tables = tables
        self.programs = programs
        self.client = client
        self.public_url = public_url.rstrip("/")
        self.resource_url = resource_url
        self.redirect_uri = self.public_url + TABLE_PATH + "/signin/callback"
        self.secure = self.public_url.startswith("https://")
        self._client_info: OAuthClientInformationFull | None = None
        # What the league's header links to besides the heads-up table: set as those pages are registered.
        self.nav = {"sessions": False, "ring": False}
        # The account's compute credits, for the header: set where sessions are queued (server.py).
        self.credits: Credits | None = None
        self.feedback = Feedback(provider.store)

    # ---- sign-in ----------------------------------------------------------------

    async def oauth_client(self) -> OAuthClientInformationFull:
        """The table's own OAuth client, registered with this server once
        per process (a put: the same record every time)."""
        if self._client_info is None:
            info = OAuthClientInformationFull(
                client_id=TABLE_CLIENT_ID,
                client_name=TABLE_CLIENT_NAME,
                redirect_uris=[self.redirect_uri],
                token_endpoint_auth_method="none",
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
            )
            await self.provider.register_client(info)
            self._client_info = info
        return self._client_info

    def _set_tokens(self, response: Response, tok: OAuthToken) -> None:
        self._clear_tokens(response, (OLD_TOKEN_PATH,))
        common = {"path": TOKEN_PATH, "httponly": True, "samesite": "lax", "secure": self.secure}
        response.set_cookie(ACCESS_COOKIE, tok.access_token, max_age=tok.expires_in, **common)
        if tok.refresh_token:
            response.set_cookie(REFRESH_COOKIE, tok.refresh_token, max_age=REFRESH_MAX_AGE, **common)

    def _clear_tokens(self, response: Response, paths: tuple[str, ...] = (TOKEN_PATH, OLD_TOKEN_PATH)) -> None:
        for path in paths:
            for name in (ACCESS_COOKIE, REFRESH_COOKIE):
                response.delete_cookie(name, path=path, secure=self.secure, httponly=True, samesite="lax")

    async def signed_in(self, request: Request) -> tuple[str | None, OAuthToken | None]:
        """(account, fresh tokens to set or None). The access cookie if it is
        still good, else one refresh through the provider (both rotate)."""
        access = request.cookies.get(ACCESS_COOKIE)
        if access:
            tok = await self.provider.load_access_token(access)
            if tok is not None and tok.client_id == TABLE_CLIENT_ID and tok.subject:
                return tok.subject, None
        refresh = request.cookies.get(REFRESH_COOKIE)
        if refresh:
            client = await self.oauth_client()
            rt = await self.provider.load_refresh_token(client, refresh)
            if rt is not None and rt.subject and (rt.expires_at is None or rt.expires_at >= self.provider.clock()):
                try:
                    return rt.subject, await self.provider.exchange_refresh_token(client, rt, rt.scopes)
                except Exception:  # noqa: BLE001  (a concurrent refresh used it first: signed out)
                    return None, None
        return None, None

    def signin_url(self, next_path: str) -> str:
        return f"{TABLE_PATH}/signin?{urlencode({'next': next_path})}"

    async def signin(self, request: Request) -> Response:
        await self.oauth_client()
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(16)
        next_path = _safe_next(request.query_params.get("next"))
        params = {
            "response_type": "code",
            "client_id": TABLE_CLIENT_ID,
            "redirect_uri": self.redirect_uri,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": state,
            "resource": self.resource_url,
        }
        response = RedirectResponse(f"/authorize?{urlencode(params)}", status_code=303, headers={"Cache-Control": "no-store"})
        response.set_cookie(
            SIGNIN_COOKIE,
            _b64({"state": state, "verifier": verifier, "next": next_path}),
            max_age=SIGNIN_TTL,
            path=TABLE_PATH + "/signin",
            httponly=True,
            samesite="lax",
            secure=self.secure,
        )
        return response

    async def callback(self, request: Request) -> Response:
        pending = _pending_signin(request.cookies.get(SIGNIN_COOKIE, ""))
        q = request.query_params
        if not pending or not q.get("state") or q.get("state") != pending.get("state"):
            return self._signin_failed("This sign-in was not started here, or it took too long.")
        if q.get("error") or not q.get("code"):
            return self._signin_failed("Sign-in was cancelled.", next_path=pending["next"])
        client = await self.oauth_client()
        code = await self.provider.load_authorization_code(client, q["code"])
        # The checks the SDK's /token makes, in-process: this client's code,
        # unexpired, for this redirect URI, and the PKCE verifier we hold.
        challenge = base64.urlsafe_b64encode(hashlib.sha256(pending["verifier"].encode()).digest()).decode().rstrip("=")
        if (
            code is None
            or code.expires_at < self.provider.clock()
            or str(code.redirect_uri) != self.redirect_uri
            or code.code_challenge != challenge
        ):
            return self._signin_failed("That sign-in link has expired or was already used.", next_path=pending["next"])
        try:
            tok = await self.provider.exchange_authorization_code(client, code)
        except Exception:  # noqa: BLE001  (TokenError: redeemed twice)
            return self._signin_failed("That sign-in link was already used.", next_path=pending["next"])
        response = RedirectResponse(pending["next"], status_code=303, headers={"Cache-Control": "no-store"})
        self._set_tokens(response, tok)
        response.delete_cookie(SIGNIN_COOKIE, path=TABLE_PATH + "/signin")
        return response

    def _signin_failed(self, why: str, next_path: str = TABLE_PATH + "/") -> Response:
        again = html.escape(self.signin_url(_safe_next(next_path)))
        return league_page("Sign-in failed", f'<h1>Not signed in</h1><p class="who">{html.escape(why)}</p>'
                                             f'<p class="small"><a href="{again}">Sign in again</a></p>', status=400)

    async def signout(self, request: Request) -> Response:
        self.check_origin(request)
        access = request.cookies.get(ACCESS_COOKIE)
        if access:
            tok = await self.provider.load_access_token(access)
            if tok is not None and tok.client_id == TABLE_CLIENT_ID:
                await self.provider.revoke_token(tok)
        response = JSONResponse({"signedOut": True}, headers={"Cache-Control": "no-store"})
        self._clear_tokens(response)
        return response

    # ---- the page -------------------------------------------------------------

    async def _page_html(self) -> bytes:
        status, _, body = await anyio.to_thread.run_sync(lambda: self.client.asset(""))
        if status != 200:
            raise TableError(status, "the table did not serve its page")
        # The page's URLs are relative (API.md): one <base> makes them resolve
        # under /table/ from /table/watch/<token> too.
        head = b"<head>"
        assert body.count(head) == 1, "the table page has no single <head>"
        return with_league_header(body.replace(head, head + f'\n<base href="{TABLE_PATH}/">'.encode(), 1), "hu")

    async def page(self, request: Request) -> Response:
        account, fresh = await self.signed_in(request)
        if account is None:
            return RedirectResponse(self.signin_url(_here(request)), status_code=303, headers={"Cache-Control": "no-store"})
        return self._finish(Response(await self._page_html(), media_type="text/html; charset=utf-8", headers=_PAGE_HEADERS), fresh)

    async def old_watch_link(self, request: Request) -> Response:  # noqa: ARG002
        """/table/watch/<token>, from before one table per login: the table
        itself (the owner's own, after sign-in), whatever the token."""
        return RedirectResponse(TABLE_PATH + "/", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    async def results(self, request: Request) -> Response:
        """/table/results/<id>: a ranked table's results page, as the table
        serves it, with the league's header (its Feedback too). Open to
        anyone with the link, signed in or not."""
        table_id = request.path_params["id"]
        status, ctype, body = await anyio.to_thread.run_sync(
            lambda: self.client.asset("results/" + quote(table_id, safe="")))
        if status == 404:
            table = await self.ranked.view(table_id) if self.ranked is not None else None
            if table is not None and table["state"] in ("queued", "running"):
                return self._results_page(*_not_yet(table))
            if table is not None and table["state"] == "failed":
                return self._results_page("Did not finish", "<h1>Did not finish</h1><p>This ranked table stopped before "
                                          "it finished, so it has no results.</p>")
            return self._results_page("No such table", "<h1>No such table</h1><p>There are no results for that ranked table.</p>",
                                      status=404)
        if status != 200:
            raise TableError(status, "the table did not serve the results")
        return Response(with_league_header(body, "results"), media_type=ctype, headers=_PAGE_HEADERS)

    @staticmethod
    def _results_page(title: str, body: str, status: int = 200) -> Response:
        """A results page this server writes (no results yet, or none), in
        the league's shell."""
        return HTMLResponse(render(title, body, here="results"), status_code=status, headers=_PAGE_HEADERS)

    async def asset(self, name: str) -> Response:
        status, ctype, body = await anyio.to_thread.run_sync(lambda: self.client.asset(name))
        return Response(body, status_code=status, media_type=ctype, headers={"Cache-Control": "no-cache"})

    def _finish(self, response: Response, fresh: OAuthToken | None) -> Response:
        if fresh is not None:
            self._set_tokens(response, fresh)
        return response

    # ---- the page's API ---------------------------------------------------------

    def check_origin(self, request: Request) -> None:
        origin = request.headers.get("origin")
        if origin is not None and origin.rstrip("/") != self.public_url:
            raise ApiError(403, "cross-origin request refused")

    async def json_body(self, request: Request) -> dict:
        self.check_origin(request)
        if not request.headers.get("content-type", "").startswith("application/json"):
            raise ApiError(415, "send JSON")
        # Measured before it is parsed, and as it arrives (a chunked body has no length).
        length = request.headers.get("content-length")
        if length is not None and length.isdigit() and int(length) > BODY_MAX:
            raise ApiError(413, f"a request body is at most {BODY_MAX} bytes")
        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > BODY_MAX:
                raise ApiError(413, f"a request body is at most {BODY_MAX} bytes")
        try:
            body = json.loads(raw)
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ApiError(400, "bad JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "send a JSON object")
        return body

    async def caller(self, request: Request) -> tuple[str | None, OAuthToken | None, Party | None]:
        """(account, fresh tokens to set or None, party). A request with an
        Authorization header is a program's: its program token, and nothing
        else, says who it is (cookies are not looked at). Otherwise the
        browser's sign-in cookies. (None, None, None): neither."""
        auth = request.headers.get("authorization")
        if auth is not None:
            scheme, _, token = auth.partition(" ")
            try:
                program = await self.programs.check(token.strip()) if scheme.lower() == "bearer" else None
            except programs.RateLimited as e:
                raise ApiError(429, f"slow down: at most {programs.RATE:g} requests a second per program token "
                                    "(for volume, play bot against bot with the SDK's local runner)",
                               headers={"Retry-After": str(max(1, math.ceil(e.wait)))}) from None
            if program is None:
                raise ApiError(401, "that is not a program token for this table, or it was revoked: "
                                    "make one on the table page (Programs)")
            return program.account, None, Party.program(program.id, program.label)
        account, fresh = await self.signed_in(request)
        return account, fresh, Party.browser() if account else None

    def api(self, handler: Callable, *, auth: bool = True, browser_only: bool = False) -> Callable:
        async def route(request: Request) -> Response:
            fresh, headers = None, {"Cache-Control": "no-store"}
            try:
                account, fresh, party = await self.caller(request)
                if auth and account is None:
                    raise ApiError(401, "sign in first", signIn=self.signin_url(TABLE_PATH + "/"))
                if browser_only and party is not None and party.kind != BROWSER:
                    raise ApiError(403, "only the table page can do this, signed in")
                body = await handler(request, account, party)
                response = JSONResponse(body, headers=headers)
            except ApiError as e:
                response = JSONResponse(e.body, status_code=e.status, headers={**headers, **e.headers})
            return self._finish(response, fresh)

        return route

    def _view(self, state: dict, session_id: str, *, history: bool = True) -> dict:
        out = dict(state)
        if not history:
            out.pop("history", None)
        out["presence"] = self.tables.presence(session_id)
        return out

    async def _table(self, account: str, party: Party, session_param: Any = None) -> tuple[str, dict]:
        """(session id, state) of the account's table, made if it has none.
        A session id other than the table's is 404, as for any session that
        is not this account's."""
        try:
            session_id, state = await self.tables.ensure(account)
        except TableError as e:
            raise ApiError(e.status if e.status in (400, 404, 409) else 502, e.message) from e
        if session_param not in (None, "") and session_param != session_id:
            raise ApiError(404, "no such session")
        self.tables.seen(session_id, party)
        self.tables.observe(session_id, state)
        return session_id, state

    async def _call(self, fn: Callable[[], Any]) -> Any:
        try:
            return await anyio.to_thread.run_sync(fn)
        except TableError as e:
            raise ApiError(e.status if e.status in (400, 404, 409) else 502, e.message) from e

    async def info(self, request: Request, account: str | None, party: Party | None) -> dict:
        info = await self._call(self.client.info)
        info["league"] = {"account": await self.who(account), "signIn": self.signin_url(TABLE_PATH + "/"),
                          "signOut": TABLE_PATH + "/signout", "ranked": self.ranked is not None,
                          "ring": self.nav["ring"]}
        return info

    async def header(self, request: Request) -> Response:
        """/table/site/api/header: what the league's header shows of the
        signed-in browser, and which pages the site has."""
        account, fresh = await self.signed_in(request)
        if account is None:  # the nav too: the header is on public pages, for anyone
            return JSONResponse({"error": "sign in first", "signIn": self.signin_url(TABLE_PATH + "/"), "nav": dict(self.nav)},
                                status_code=401, headers={"Cache-Control": "no-store"})
        body = {"account": await self.who(account), "signOut": TABLE_PATH + "/signout", "nav": dict(self.nav)}
        if self.credits is not None:
            body["credits"] = await self.credits.balance(account)
        return self._finish(JSONResponse(body, headers={"Cache-Control": "no-store"}), fresh)

    async def send_feedback(self, request: Request) -> Response:
        """/table/site/api/feedback {text, page}: the Feedback box's send
        (feedback.py), from a page of this site; signed in or not. 204, or
        400/413/429 (Retry-After) with why."""
        headers = {"Cache-Control": "no-store"}
        try:
            body = await self.json_body(request)
        except ApiError as e:
            return JSONResponse(e.body, status_code=e.status, headers=headers)
        # A refresh rotates the sign-in cookies: every answer from here sets them.
        account, fresh = await self.signed_in(request)
        address = feedback.client_address(request.headers, request.client.host if request.client else None)
        try:
            await self.feedback.send(body.get("text"), body.get("page"), account, address)
        except feedback.Refused as e:
            if e.retry_after is not None:
                headers["Retry-After"] = str(e.retry_after)
            return self._finish(JSONResponse({"error": str(e)}, status_code=e.status, headers=headers), fresh)
        return self._finish(Response(status_code=204, headers=headers), fresh)

    async def feedback_page(self, request: Request) -> Response:  # noqa: ARG002
        """/table/feedback/: the Feedback box on a page of its own, with the
        league's header, for the pages that have no header (the landing
        page, the docs, the news); ?from= is the page it was opened from."""
        return FileResponse(FEEDBACK_PAGE, headers=_PAGE_HEADERS)

    async def who(self, account: str | None) -> dict | None:
        """The signed-in player as the pages show them in their header:
        {name}, or None when no one is signed in."""
        if account is None:
            return None
        rec = await self.provider.account(account) or {}
        return {"name": rec.get("display_name") or "you"}

    async def state(self, request: Request, account: str, party: Party) -> dict:
        q = request.query_params
        session_id, state = await self._table(account, party, q.get("session"))
        if "since" in q:
            # A page replaying hands: the finished hands after `since`, with
            # their events, as many as the table keeps (the latest 200).
            try:
                since = int(q["since"])
            except ValueError:
                raise ApiError(400, "since must be a hand number") from None
            state = await self._call(lambda: self.client.state(session_id, since=max(since, 0)))
            return self._view(state, session_id)
        try:
            shown = int(q["hand"])
        except (KeyError, ValueError):
            shown = None
        if shown is not None and shown < state["hand"] and q.get("over") != "1":
            # The page is still on a hand that has since ended: show it how,
            # from the final state this server saw, before the hand after it.
            final = self.tables.final_state(session_id, shown)
            if final is not None:
                return {**self._view(final, session_id, history=False), "catchUp": True}
        # The history only when asked for all of it, or on a new hand (the
        # page adds the hands it missed).
        history = q.get("brief") != "1" or (shown is not None and shown != state["hand"])
        return self._view(state, session_id, history=history)

    async def _move(self, account: str, party: Party, b: dict, step: Callable[[str, dict], dict], *, deal: bool) -> dict:
        """act / next on the account's table: whoever sends it first makes
        the pending decision; the Go table refuses (409) one meant for a
        decision already made. `deal`: the step deals the next hand."""
        session_id = await self._own_table(account, b.get("session"))
        async with self.tables.lock(session_id):
            state = await self._call(lambda: step(session_id, b))
            self.tables.moved(session_id, party, {"hand": b.get("hand"), "step": b.get("step"), "over": deal})
        self.tables.observe(session_id, state)
        return self._view(state, session_id)

    async def _own_table(self, account: str, session_param: Any) -> str:
        try:
            return await self.tables.resolve(account, session_param)
        except LookupError:
            raise ApiError(404, "no such session") from None

    def _act_step(self, session_id: str, b: dict) -> dict:
        # Either api/act form (cmd/table/API.md): a menu button's `action`
        # index, or a `kind` with an `amount` ("raise to" chips).
        return self.client.act(session_id, b.get("hand"), b.get("step"),
                               action=b.get("action"), kind=b.get("kind"), amount=b.get("amount"))

    def _next_step(self, session_id: str, b: dict) -> dict:
        return self.client.next(session_id, b.get("hand"), seat=b.get("seat"), opponent=b.get("opponent"))

    async def act(self, request: Request, account: str, party: Party) -> dict:
        return await self._move(account, party, await self.json_body(request), self._act_step, deal=False)

    async def next(self, request: Request, account: str, party: Party) -> dict:
        b = await self.json_body(request)
        if party.kind != BROWSER and (b.get("seat") is not None or b.get("opponent") is not None):
            raise ApiError(403, "settings are changed on the table page: the bot and the seat are the user's to pick there")
        return await self._move(account, party, b, self._next_step, deal=True)

    async def reset(self, request: Request, account: str, party: Party) -> dict:
        """api/new: a new table for this account (Reset score)."""
        b = await self.json_body(request)
        session_id, state = await self.tables.reset(account, seat=b.get("seat") or "alternate", opponent=b.get("opponent"))
        self.tables.moved(session_id, party, {"over": True})
        return self._view(state, session_id)

    async def token(self, request: Request, account: str, party: Party) -> dict:
        return {"token": await self.programs.get(account)}

    @staticmethod
    def _label(b: dict) -> str | None:
        label = b.get("label")
        return label if isinstance(label, str) else None

    async def make_token(self, request: Request, account: str, party: Party) -> dict:
        b = await self.json_body(request)
        try:
            async with self.tables.lock("token:" + account):  # one token: no two made at once
                return await self.programs.create(account, self._label(b) or "")
        except programs.TooMany as e:
            raise ApiError(409, str(e)) from None

    async def regenerate_token(self, request: Request, account: str, party: Party) -> dict:
        b = await self.json_body(request)
        async with self.tables.lock("token:" + account):
            return await self.programs.regenerate(account, self._label(b))

    async def revoke_token(self, request: Request, account: str, party: Party) -> dict:
        await self.json_body(request)
        async with self.tables.lock("token:" + account):
            revoked = await self.programs.revoke(account)
        if not revoked:
            raise ApiError(404, "you have no program token")
        return {"revoked": True}


def register_table_routes(server: MCPServer, web: TableWeb) -> None:
    # Both spellings answer directly (as /docs does): Starlette's slash
    # redirect would be built from the request scheme, http:// behind
    # Cloud Run's TLS termination.
    for path in (TABLE_PATH, TABLE_PATH + "/"):
        server.custom_route(path, methods=["GET"])(web.page)
    server.custom_route(TABLE_PATH + "/watch/{token}", methods=["GET"])(web.old_watch_link)
    server.custom_route(TABLE_PATH + "/results/{id}", methods=["GET"])(web.results)
    server.custom_route(TABLE_PATH + "/signin", methods=["GET"])(web.signin)
    server.custom_route(TABLE_PATH + "/signin/callback", methods=["GET"])(web.callback)

    async def signout(request: Request) -> Response:
        try:
            return await web.signout(request)
        except ApiError as e:
            return JSONResponse(e.body, status_code=e.status)

    server.custom_route(TABLE_PATH + "/signout", methods=["POST"])(signout)
    def _asset(name: str) -> None:
        @server.custom_route(f"{TABLE_PATH}/{name}", methods=["GET"])
        async def serve(request: Request) -> Response:  # noqa: ARG001
            return await web.asset(name)

    for name in ASSETS:
        _asset(name)

    async def site_file(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in SITE_FILES:
            return Response(b"", status_code=404)
        return FileResponse(SITE_FILES[name], headers={"Cache-Control": "no-cache"})

    server.custom_route(SITE_PATH + "/api/header", methods=["GET"])(web.header)
    server.custom_route(SITE_PATH + "/api/feedback", methods=["POST"])(web.send_feedback)
    for path in (FEEDBACK_PATH, FEEDBACK_PATH + "/"):  # both spellings answer directly, as the table's do
        server.custom_route(path, methods=["GET"])(web.feedback_page)
    server.custom_route(SITE_PATH + "/{name}", methods=["GET"])(site_file)
    api = {
        ("GET", "info"): web.api(web.info, auth=False),
        ("GET", "state"): web.api(web.state),
        ("POST", "act"): web.api(web.act),
        ("POST", "next"): web.api(web.next),
        ("POST", "new"): web.api(web.reset, browser_only=True),
        ("GET", "token"): web.api(web.token, browser_only=True),
        ("POST", "token"): web.api(web.make_token, browser_only=True),
        ("POST", "token/regenerate"): web.api(web.regenerate_token, browser_only=True),
        ("POST", "token/revoke"): web.api(web.revoke_token, browser_only=True),
    }
    for (method, name), route in api.items():
        server.custom_route(f"{TABLE_PATH}/api/{name}", methods=[method])(route)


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
    arena's cmd/ringtable and its API.md). Its page and API are proxied as
    the heads-up table's are, behind the same sign-in: any signed-in account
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

    def __init__(self, web: TableWeb, client: TableClient) -> None:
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
            body = {k: v for k, v in (body or {}).items() if k.casefold() not in ("owner", "seat", "table")}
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
                     "your user makes a program token on their table page (side panel, Programs), which downloads "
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
