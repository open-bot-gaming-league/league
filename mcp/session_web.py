"""The session pages at /table/sessions/: an account's sessions, each one
watched while it plays and read as an after-action report once it is
done. They are read from a session directory (session_dir.py: the files
the arena's session runner writes, $OBGL_SESSIONS_DIR) or from the cloud
store the session worker files into (session_store.py,
$OBGL_SESSION_HANDS_BUCKET), registered by server.py only when one of
them is set. They sit under /table for its sign-in
cookies, and are for the signed-in browser only: a program token is
refused (403), a session that is not the account's is no session (404).
An account's sessions are those whose plan names it as owner.

    GET /table/sessions/                    the list (sign-in first if needed)
    GET /table/sessions/<id>                one session: live while it plays, then its report
    GET /table/sessions/static/<file>       the pages' files
    GET /table/sessions/api/list            {sessions: [row, ...] newest first}
    POST /table/sessions/api/new            {bot, version?} -> {session, state, tables, url}: start a
                                            session for one of the account's bots (session_start.py),
                                            where sessions are queued here; 400 for one refused,
                                            403 from another origin, 415 for a body that is not JSON
    GET /table/sessions/api/s/<id>          {session, log, row, stops}: plan, tables' latest records, result, state,
                                            how its run went (compute); its row in the list (the two summary lines);
                                            words for why tables and sessions stop (session_dir STOPS, SESSION_STOPS)
    GET /table/sessions/api/s/<id>/stats    the report's boards (session_dir.Boards)
    GET /table/sessions/api/s/<id>/hands.jsonl.gz   its hand logs, for download (410 once deleted)
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

from session_dir import SESSION_STOPS, STOPS, run_log
from session_queue import QueueError
from session_start import SessionStarter
from session_store import Expired, SessionStore
from account_web import _PAGE_HEADERS, BROWSER, TABLE_PATH, AccountWeb, ApiError, _here

SESSIONS_PATH = TABLE_PATH + "/sessions"
STATIC = Path(__file__).parent / "sessions"
FILES = ("sessions.js", "sessions.css")

log = logging.getLogger("obgl.session_web")


class SessionWeb:
    def __init__(self, web: AccountWeb, sessions: SessionStore, starter: SessionStarter | None = None) -> None:
        """starter: where a session is started (session_start.py); None:
        sessions are only read here, and api/new is not served."""
        self.web, self.dir, self.starter = web, sessions, starter

    def _page(self, name: str) -> Callable[[Request], Awaitable[Response]]:
        async def page(request: Request) -> Response:
            account, fresh = await self.web.signed_in(request)
            if account is None:
                return RedirectResponse(self.web.signin_url(_here(request)), status_code=303,
                                        headers={"Cache-Control": "no-store"})
            return self.web._finish(FileResponse(STATIC / name, media_type="text/html; charset=utf-8",
                                                 headers=_PAGE_HEADERS), fresh)

        return page

    async def asset(self, request: Request) -> Response:
        name = request.path_params["name"]
        if name not in FILES:
            return Response(b"", status_code=404)
        return FileResponse(STATIC / name, headers={"Cache-Control": "no-cache"})

    def _mine(self, account: str, session_id: str) -> bool:
        s = self.dir.session(session_id)
        return s is not None and s["plan"].get("owner") == account

    def list(self, account: str, _request: Request) -> dict:
        rows = [self.dir.summary(i) for i in self.dir.owned(account) if self._mine(account, i)]
        return {"sessions": [r for r in rows if r is not None]}

    def one(self, account: str, request: Request) -> dict:
        sid = request.path_params["id"]
        got = self.dir.read(sid)  # one read, the owner's check included: the page's lines and the list's agree
        if got is None or got[0]["plan"].get("owner") != account:
            raise ApiError(404, "no such session")
        s, row = got
        return {"session": s, "log": run_log(s), "row": row, "stops": {"tables": STOPS, "session": SESSION_STOPS}}

    def stats(self, account: str, request: Request) -> dict:
        sid = request.path_params["id"]
        st = self.dir.stats(sid) if self._mine(account, sid) else None
        if st is None:
            raise ApiError(404, "no such session")
        return st

    async def hands(self, request: Request) -> Response:
        """The session's hand logs, one .jsonl.gz, for its owner only."""
        headers = {"Cache-Control": "no-store"}
        account, fresh, party = await self.web.caller(request)
        sid = request.path_params["id"]
        if account is None or party is None or party.kind != BROWSER:
            response = Response("sign in first", status_code=401, headers=headers)
        else:
            def find():
                return self.dir.download(sid) if self._mine(account, sid) else None
            try:
                chunks = await anyio.to_thread.run_sync(find)
            except Expired:
                chunks = "expired"
            if chunks is None:
                response = Response("no such session", status_code=404, headers=headers)
            elif chunks == "expired":
                response = Response("this session's hand logs were kept for 14 days and have been deleted",
                                    status_code=410, headers=headers)
            else:
                response = StreamingResponse(chunks, media_type="application/gzip", headers={
                    **headers, "Content-Disposition": f'attachment; filename="{sid}-hands.jsonl.gz"'})
        return self.web._finish(response, fresh)

    async def new(self, account: str, request: Request) -> dict:
        """Start a session for one of the account's bots: {bot, version?}."""
        body = await self.web.json_body(request)  # same origin, JSON, an object: as every browser POST
        try:
            started = await self.starter.start(account, body.get("bot"), body.get("version"))
        except QueueError as e:
            raise ApiError(getattr(e, "status", 400), str(e)) from None
        return {**started, "url": f"{SESSIONS_PATH}/{started['session']}"}

    def api(self, handler: Callable[[str, Request], dict | Awaitable[dict]]) -> Callable[[Request], Awaitable[Response]]:
        async def route(request: Request) -> Response:
            fresh, headers = None, {"Cache-Control": "no-store"}
            try:
                account, fresh, party = await self.web.caller(request)
                if account is None:
                    raise ApiError(401, "sign in first", signIn=self.web.signin_url(SESSIONS_PATH + "/"))
                if party is None or party.kind != BROWSER:
                    raise ApiError(403, "the session pages are for the browser, signed in")
                if inspect.iscoroutinefunction(handler):
                    result = await handler(account, request)
                else:
                    result = await anyio.to_thread.run_sync(lambda: handler(account, request))
                response = JSONResponse(result, headers=headers)
            except ApiError as e:
                response = JSONResponse(e.body, status_code=e.status, headers={**headers, **e.headers})
            except Exception:  # the traceback to the log; the page gets JSON it can say in words
                log.exception("sessions api %s %s", request.method, request.url.path)
                said = ("The league's server failed to read this. It is logged; try again in a minute."
                        if request.method == "GET" else  # a write may have happened: no blind retry
                        "The league's server failed on this. It is logged; look at your sessions before trying again.")
                response = JSONResponse({"error": said}, status_code=500, headers=headers)
            return self.web._finish(response, fresh)

        return route


def register_session_routes(server, sessions: SessionWeb) -> None:
    """The session pages' routes: the API and files before the page of one session."""
    sessions.web.nav["sessions"] = True
    server.custom_route(SESSIONS_PATH + "/api/list", methods=["GET"])(sessions.api(sessions.list))
    if sessions.starter is not None:
        server.custom_route(SESSIONS_PATH + "/api/new", methods=["POST"])(sessions.api(sessions.new))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}", methods=["GET"])(sessions.api(sessions.one))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}/stats", methods=["GET"])(sessions.api(sessions.stats))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}/hands.jsonl.gz", methods=["GET"])(sessions.hands)
    server.custom_route(SESSIONS_PATH + "/static/{name}", methods=["GET"])(sessions.asset)
    for path in (SESSIONS_PATH, SESSIONS_PATH + "/"):
        server.custom_route(path, methods=["GET"])(sessions._page("index.html"))
    server.custom_route(SESSIONS_PATH + "/{id}", methods=["GET"])(sessions._page("session.html"))
