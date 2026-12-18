"""The league's account surface, served by this server when OAuth is on:
sign-in, the site's header and Feedback, the account's program token,
and Your bots, the page where a user makes that token and sees the bots
they have submitted. Its URLs are under /table, where the heads-up
table's page first had them; the SDK and users' programs call them
there, so they stay. The heads-up table itself has closed: its old
links and API answer as below.

    GET  /table/                     where sign-in lands: on to the account's sessions, or Your bots where this
                                     server has no session pages (home)
    GET  /table/watch/<anything>     an old heads-up watch link: the same
    GET  /table/results/<id>         an old ranked table's link: a page saying ranked tables have ended (410)
    GET  /table/api/info             who is asking, for a program checking its token: {league: {account: {name} or
                                     null, signIn, signOut}}; a token that is not one is 401
    GET  /table/api/state, POST /table/api/{act,next,new}   the heads-up table's: 410, with why

    GET  /table/bots/                Your bots: the program token and the submitted versions (sign-in first if needed)
    GET  /table/bots/new             New Bot Version: the prompt for the coach's coding agent, with a submit key
                                     its new.js mints on each load (sign-in first if needed)
    GET  /table/bots/static/<file>   their files (bots.js, bots.css, new.js)
    GET  /table/site/<file>          the league's header (league.js, league.css), on every page of the site, and the help
                                     bubble (help.js, help.css) for any page that has one
    GET  /table/replay/[<file>]      a recorded table to watch (the six-seat table's page, played back), for the landing page
    POST /table/site/api/feedback    {text, page}: the Feedback box (feedback.py), signed in or not: 204
    GET  /table/feedback/            the Feedback box on a page of its own (?from=<the page it was opened from>)
    GET  /table/site/api/header      for the header: {account: {name}, signOut, nav: {sessions, ring}[, credits]}:
                                     credits, the account's balance, where sessions are queued here (credits.py);
                                     signed out, 401 {signIn, nav}
    GET  /table/signin?next=<path>   sign in (GitHub or Google), then back to <path>
    GET  /table/signin/callback      where /login sends the browser back
    POST /table/signout

    the program token (JSON; the signed-in user's cookies only, never a
    program token: 403):
    GET  /table/api/token            your program token, without the token itself, or null
    POST /table/api/token            {label}: make your program token, shown this once; 409 if you have one
    POST /table/api/token/regenerate [{label}]: revoke it and make a new one, shown this once
    POST /table/api/token/revoke     revoke it
    POST /table/api/submit-key       a new submit key (submit_keys.py), shown this once: {key, use_until}; 429 with
                                     Retry-After for an account minting too fast

The APIs a program plays or submits through take its token as
`Authorization: Bearer obgl_pt_...` by AccountWeb.api and caller: the
bot submissions (bot_web.py) and the six-seat table's (ring_web.py). A program over its rate
(programs.py) gets 429 with Retry-After. A submit key (`obgl_sk_...`) is
taken the same way by the bot submission routes alone (AccountWeb.api with
submit): every other route that reads a bearer token refuses it with 403.

Sign-in. The site is an OAuth client of this same server (registered
here at start as "Open Bot Gaming League", public, PKCE): /table/signin sends the
browser through the SDK's /authorize to the sign-in page every connector
user sees (oauth/web.py), and the callback redeems the code in-process.
The tokens go in two HttpOnly, SameSite=Lax cookies for the whole site
(Path=/): the access token (1 h) and the refresh token (30 days, rotated
through the provider when the access token runs out). So a browser and an
agent that sign in with the same GitHub or Google account are the same
owner, and any page of the site can know who is signed in.

The browser sends the cookies with every request to the site, but only
what calls AccountWeb.signed_in reads them; the MCP endpoint, the OAuth
endpoints and the sign-in pages do not. A route that acts for a browser by
its cookies and changes anything must take its body through
AccountWeb.json_body: a POST with a JSON body, refused if the browser says it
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
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlencode

from mcp.server.mcpserver import MCPServer
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

import feedback
import programs
import submit_keys
from credits import Credits
from feedback import Feedback
from league_header import FEEDBACK_PAGE, FEEDBACK_PATH, REPLAY_FILES, REPLAY_PATH, SITE_FILES, SITE_PATH
from oauth.provider import LeagueOAuthProvider, pkce_pair
from oauth.web import SITE_CLIENT_ID, league_page
from pages import render
from programs import ProgramTokens
from submit_keys import SubmitKeys

TABLE_CLIENT_ID = SITE_CLIENT_ID  # the sign-in page knows it as the site's own (oauth/web.py)
TABLE_CLIENT_NAME = "Open Bot Gaming League"
ACCESS_COOKIE = "obgl_table_at"
REFRESH_COOKIE = "obgl_table_rt"
SIGNIN_COOKIE = "obgl_table_signin"
TABLE_PATH = "/table"
SESSIONS_PATH = TABLE_PATH + "/sessions"  # a session's page is SESSIONS_PATH/<id> (session_web.py)
# The sign-in cookies are the whole site's: any page of the league's knows
# who is signed in, wherever it is served. Before, they were /table's
# alone; a browser may still hold those, and they are cleared whenever the
# tokens are set or cleared (OLD_TOKEN_PATH).
TOKEN_PATH = "/"
OLD_TOKEN_PATH = "/table"
# The longest place sign-in returns a browser to (a table link with its query).
NEXT_MAX = 2048
# Where sign-in sends a browser that names no page of its own to come back to.
SIGNED_IN_HOME = TABLE_PATH + "/"
BOTS_PATH = TABLE_PATH + "/bots"  # Your bots
BOTS_STATIC = Path(__file__).parent / "bots"
BOTS_FILES = ("bots.js", "bots.css", "new.js")
# What an old program or page calling the heads-up table's API is told (410).
HEADS_UP_CLOSED = ("the heads-up table has closed: the league plays six-seat no-limit hold'em now. "
                   "Submit a bot for a session (docs: /docs/sdk), or play the Live Table")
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


BROWSER = "browser"
PROGRAM = "program"
SUBMIT = "submit"  # a submit key (submit_keys.py): the bot submission routes only


@dataclass(frozen=True)
class Party:
    """Who is asking: the owner in the browser, a program (`key`: its
    token id, `label`: what the owner called it), or a submit key (`key`:
    its sha256)."""

    kind: str
    key: str | None = None
    label: str | None = None

    @classmethod
    def browser(cls) -> Party:
        return cls(BROWSER)

    @classmethod
    def program(cls, token_id: str, label: str) -> Party:
        return cls(PROGRAM, token_id, label)

    @classmethod
    def submit(cls, key: str) -> Party:
        return cls(SUBMIT, key)

    @property
    def name(self) -> str:
        """In words, for the owner: "you", "your program “my bot”"."""
        if self.kind == BROWSER:
            return "you"
        if self.kind == SUBMIT:
            return "your agent's submit key"
        return f"your program \u201c{self.label}\u201d"


class ApiError(Exception):
    def __init__(self, status: int, message: str, *, headers: dict[str, str] | None = None, **extra: Any):
        super().__init__(message)
        self.status = status
        self.headers = headers or {}
        self.body = {"error": message, **extra}


def _safe_next(path: str | None) -> str:
    """Only a path under /table/, with its query and fragment if it has
    them: no open redirect, no . or .. segment (plain or %-encoded: the
    browser would resolve them off /table/), no control characters, nothing over NEXT_MAX
    characters (it rides in a cookie). Anything else is SIGNED_IN_HOME."""
    if (path and len(path) <= NEXT_MAX and path.startswith(TABLE_PATH + "/") and not path.startswith("//")
            and "\\" not in path and not any(ord(ch) < 0x20 or ord(ch) == 0x7f for ch in path)
            and not {".", ".."} & set(unquote(path.split("?", 1)[0].split("#", 1)[0]).split("/"))):
        return path
    return SIGNED_IN_HOME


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


class AccountWeb:
    def __init__(self, provider: LeagueOAuthProvider, programs: ProgramTokens, public_url: str, resource_url: str) -> None:
        self.provider = provider
        self.programs = programs
        self.public_url = public_url.rstrip("/")
        self.resource_url = resource_url
        self.redirect_uri = self.public_url + TABLE_PATH + "/signin/callback"
        self.secure = self.public_url.startswith("https://")
        self._client_info: OAuthClientInformationFull | None = None
        # What the league's header links to besides Your bots: set as those pages are registered.
        self.nav = {"sessions": False, "boards": False, "ring": False}
        # The account's compute credits, for the header: set where sessions are queued (server.py).
        self.credits: Credits | None = None
        self.feedback = Feedback(provider.store)
        self.keys = SubmitKeys(provider.store)

    # ---- sign-in ----------------------------------------------------------------

    async def oauth_client(self) -> OAuthClientInformationFull:
        """The site's own OAuth client, registered with this server once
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

    def _signin_failed(self, why: str, next_path: str = SIGNED_IN_HOME) -> Response:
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

    def _finish(self, response: Response, fresh: OAuthToken | None) -> Response:
        if fresh is not None:
            self._set_tokens(response, fresh)
        return response

    # ---- the API ---------------------------------------------------------------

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

    async def caller(self, request: Request, *, submit: bool = False) -> tuple[str | None, OAuthToken | None, Party | None]:
        """(account, fresh tokens to set or None, party). A request with an
        Authorization header is a program's: its program token, or with
        submit (the bot submission routes) a submit key, and nothing else,
        says who it is (cookies are not looked at); a submit key anywhere
        else is refused (403). Otherwise the browser's sign-in cookies.
        (None, None, None): neither."""
        auth = request.headers.get("authorization")
        if auth is not None:
            scheme, _, token = auth.partition(" ")
            token = token.strip()
            if scheme.lower() == "bearer" and token.startswith(submit_keys.PREFIX):
                return await self._submit_key(token, submit)
            try:
                program = await self.programs.check(token) if scheme.lower() == "bearer" else None
            except programs.RateLimited as e:
                raise ApiError(429, f"slow down: at most {programs.RATE:g} requests a second per program token "
                                    "(for volume, play bot against bot with the SDK's local runner)",
                               headers={"Retry-After": str(max(1, math.ceil(e.wait)))}) from None
            if program is None:
                raise ApiError(401, "that is not a program token for this league, or it was revoked: "
                                    f"make one on Your bots, {self.public_url}{BOTS_PATH}/")
            return program.account, None, Party.program(program.id, program.label)
        account, fresh = await self.signed_in(request)
        return account, fresh, Party.browser() if account else None

    async def _submit_key(self, token: str, submit: bool) -> tuple[str, None, Party]:
        """A request with a submit key: counted against the same per-token
        rate as a program token, before anything is read."""
        try:
            self.programs.take(token)
        except programs.RateLimited as e:
            raise ApiError(429, f"slow down: at most {programs.RATE:g} requests a second per key",
                           headers={"Retry-After": str(max(1, math.ceil(e.wait)))}) from None
        key = await self.keys.check(token)
        if key is None:
            raise ApiError(401, "that submit key has expired, or is not one of this league's: "
                                f"open New session, New Bot Version, on {self.public_url}{SESSIONS_PATH}/ for a new one")
        if not submit:
            raise ApiError(403, "a submit key only submits a bot (the bot submission routes): "
                                f"for the rest, a program token from Your bots, {self.public_url}{BOTS_PATH}/")
        return key.account, None, Party.submit(key.key)

    def api(self, handler: Callable, *, auth: bool = True, browser_only: bool = False, submit: bool = False) -> Callable:
        """A route of the league's API; submit: a submit key may call it too
        (the bot submission routes)."""
        async def route(request: Request) -> Response:
            fresh, headers = None, {"Cache-Control": "no-store"}
            try:
                account, fresh, party = await self.caller(request, submit=submit)
                if auth and account is None:
                    raise ApiError(401, "sign in first", signIn=self.signin_url(SIGNED_IN_HOME))
                if browser_only and party is not None and party.kind != BROWSER:
                    raise ApiError(403, "only the league's pages can do this, signed in, not a program token")
                body = await handler(request, account, party)
                response = JSONResponse(body, headers=headers)
            except ApiError as e:
                response = JSONResponse(e.body, status_code=e.status, headers={**headers, **e.headers})
            return self._finish(response, fresh)

        return route

    async def header(self, request: Request) -> Response:
        """/table/site/api/header: what the league's header shows of the
        signed-in browser, and which pages the site has."""
        account, fresh = await self.signed_in(request)
        if account is None:  # the nav too: the header is on public pages, for anyone
            return JSONResponse({"error": "sign in first", "signIn": self.signin_url(SIGNED_IN_HOME), "nav": dict(self.nav)},
                                status_code=401, headers={"Cache-Control": "no-store"})
        body = {"account": await self.who(account), "signOut": TABLE_PATH + "/signout", "nav": dict(self.nav)}
        if self.credits is not None:
            body["credits"] = await self.credits.visit(account)  # a signed-in visit: the day's reward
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


    # ---- /table/ itself, and what the heads-up table left ------------------------

    async def home(self, request: Request) -> Response:  # noqa: ARG002
        """/table/ (and an old /table/watch/<token>): where sign-in lands.
        The account's sessions, or Your bots where this server has none; a
        browser not signed in is sent on to sign in by the page itself."""
        to = SESSIONS_PATH + "/" if self.nav["sessions"] else BOTS_PATH + "/"
        return RedirectResponse(to, status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    async def info(self, request: Request, account: str | None, party: Party | None) -> dict:  # noqa: ARG002
        """/table/api/info: who is asking, so a program can check its token
        (api: a token that is not one is 401 before this)."""
        return {"league": {"account": await self.who(account), "signIn": self.signin_url(SIGNED_IN_HOME),
                           "signOut": TABLE_PATH + "/signout"}}

    @staticmethod
    async def results(request: Request) -> Response:  # noqa: ARG004
        """/table/results/<id>: a link to a ranked table's results, from
        before the league stopped playing them. A page that says so."""
        body = ("<h1>Ranked tables have ended</h1><p>The league no longer plays ranked tables, and their results "
                "are no longer shown. Every bot you submit now plays a session: see "
                f'<a href="{SESSIONS_PATH}/">your sessions</a>.</p>')
        return HTMLResponse(render("Ranked tables have ended", body, here=""), status_code=410, headers=_PAGE_HEADERS)

    @staticmethod
    async def heads_up_closed(request: Request) -> Response:  # noqa: ARG004
        return JSONResponse({"error": HEADS_UP_CLOSED}, status_code=410, headers={"Cache-Control": "no-store"})

    # ---- Your bots -------------------------------------------------------------

    async def bots_page(self, request: Request) -> Response:
        """/table/bots/: the account's program token and its submitted
        versions (bots.js reads them from the API)."""
        account, fresh = await self.signed_in(request)
        if account is None:
            return RedirectResponse(self.signin_url(_here(request)), status_code=303, headers={"Cache-Control": "no-store"})
        return self._finish(FileResponse(BOTS_STATIC / "index.html", media_type="text/html; charset=utf-8",
                                         headers=_PAGE_HEADERS), fresh)

    async def new_bot_page(self, request: Request) -> Response:
        """/table/bots/new: New Bot Version, the prompt for the coach's
        coding agent with a submit key in it (new.js mints the key)."""
        account, fresh = await self.signed_in(request)
        if account is None:
            return RedirectResponse(self.signin_url(_here(request)), status_code=303, headers={"Cache-Control": "no-store"})
        return self._finish(FileResponse(BOTS_STATIC / "new.html", media_type="text/html; charset=utf-8",
                                         headers=_PAGE_HEADERS), fresh)

    async def bots_file(self, request: Request) -> Response:
        name = request.path_params["name"]
        if name not in BOTS_FILES:
            return Response(b"", status_code=404)
        return FileResponse(BOTS_STATIC / name, headers={"Cache-Control": "no-cache"})

    # ---- the program token -----------------------------------------------------

    async def token(self, request: Request, account: str, party: Party) -> dict:
        return {"token": await self.programs.get(account)}

    @staticmethod
    def _label(b: dict) -> str | None:
        label = b.get("label")
        return label if isinstance(label, str) else None

    async def make_token(self, request: Request, account: str, party: Party) -> dict:
        b = await self.json_body(request)
        try:
            return await self.programs.create(account, self._label(b) or "")  # one store transaction (programs.py)
        except programs.TooMany as e:
            raise ApiError(409, str(e)) from None

    async def regenerate_token(self, request: Request, account: str, party: Party) -> dict:
        b = await self.json_body(request)
        return await self.programs.regenerate(account, self._label(b))

    async def revoke_token(self, request: Request, account: str, party: Party) -> dict:
        await self.json_body(request)
        revoked = await self.programs.revoke(account)
        if not revoked:
            raise ApiError(404, "you have no program token")
        return {"revoked": True}

    async def mint_key(self, request: Request, account: str, party: Party) -> dict:
        """A new submit key for the account (submit_keys.py): {key, use_until}."""
        await self.json_body(request)
        try:
            return await self.keys.mint(account)
        except submit_keys.TooFast as e:
            raise ApiError(429, str(e), headers={"Retry-After": str(max(1, math.ceil(e.wait)))}) from None


def register_account_routes(server: MCPServer, web: AccountWeb) -> None:
    """Sign-in, the site's header and Feedback, Your bots, the program
    token's API, and /table/ with what the heads-up table left. Both
    spellings of a page answer directly (as /docs does): Starlette's slash
    redirect would be built from the request scheme, http:// behind Cloud
    Run's TLS termination."""
    for path in (TABLE_PATH, TABLE_PATH + "/"):
        server.custom_route(path, methods=["GET"])(web.home)
    server.custom_route(TABLE_PATH + "/watch/{token}", methods=["GET"])(web.home)
    server.custom_route(TABLE_PATH + "/results/{id}", methods=["GET"])(web.results)
    server.custom_route(TABLE_PATH + "/api/info", methods=["GET"])(web.api(web.info, auth=False))
    server.custom_route(TABLE_PATH + "/api/state", methods=["GET"])(web.heads_up_closed)
    for name in ("act", "next", "new"):
        server.custom_route(f"{TABLE_PATH}/api/{name}", methods=["POST"])(web.heads_up_closed)
    server.custom_route(TABLE_PATH + "/signin", methods=["GET"])(web.signin)
    server.custom_route(TABLE_PATH + "/signin/callback", methods=["GET"])(web.callback)

    async def signout(request: Request) -> Response:
        try:
            return await web.signout(request)
        except ApiError as e:
            return JSONResponse(e.body, status_code=e.status)

    server.custom_route(TABLE_PATH + "/signout", methods=["POST"])(signout)

    async def site_file(request: Request) -> Response:
        name = request.path_params["name"]
        if name not in SITE_FILES:
            return Response(b"", status_code=404)
        return FileResponse(SITE_FILES[name], headers={"Cache-Control": "no-cache"})

    async def replay_file(request: Request) -> Response:
        # Public, like the site's files: a recorded table, framed by this site's pages only.
        name = request.path_params.get("name") or "index.html"
        if name not in REPLAY_FILES:
            return Response(b"", status_code=404)
        return FileResponse(REPLAY_FILES[name], headers={"Cache-Control": "no-cache",
                                                       "Content-Security-Policy": "frame-ancestors 'self'"})

    server.custom_route(REPLAY_PATH + "/", methods=["GET"])(replay_file)
    server.custom_route(REPLAY_PATH + "/{name:path}", methods=["GET"])(replay_file)
    server.custom_route(SITE_PATH + "/api/header", methods=["GET"])(web.header)
    server.custom_route(SITE_PATH + "/api/feedback", methods=["POST"])(web.send_feedback)
    for path in (FEEDBACK_PATH, FEEDBACK_PATH + "/"):
        server.custom_route(path, methods=["GET"])(web.feedback_page)
    server.custom_route(SITE_PATH + "/{name}", methods=["GET"])(site_file)
    for path in (BOTS_PATH, BOTS_PATH + "/"):
        server.custom_route(path, methods=["GET"])(web.bots_page)
    server.custom_route(BOTS_PATH + "/new", methods=["GET"])(web.new_bot_page)
    server.custom_route(BOTS_PATH + "/static/{name}", methods=["GET"])(web.bots_file)
    for (method, name), handler in {
        ("GET", "token"): web.token,
        ("POST", "token"): web.make_token,
        ("POST", "token/regenerate"): web.regenerate_token,
        ("POST", "token/revoke"): web.revoke_token,
        ("POST", "submit-key"): web.mint_key,
    }.items():
        server.custom_route(f"{TABLE_PATH}/api/{name}", methods=[method])(web.api(handler, browser_only=True))
