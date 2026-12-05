"""The session pages at /table/sessions/: an account's sessions, each one
watched while it plays and read as an after-action report once it is
done. They are read from a session directory (session_dir.py: the files
the arena's session runner writes), registered by server.py only when
$OBGL_SESSIONS_DIR names one. They sit under /table for its sign-in
cookies, and are for the signed-in browser only: a program token is
refused (403), a session that is not the account's is no session (404).
An account's sessions are those whose plan names it as owner.

    GET /table/sessions/                    the list (sign-in first if needed)
    GET /table/sessions/<id>                one session: live while it plays, then its report
    GET /table/sessions/static/<file>       the pages' files
    GET /table/sessions/api/list            {sessions: [row, ...] newest first, league}
    GET /table/sessions/api/s/<id>          {session, log}: plan, tables' latest records, result, state
    GET /table/sessions/api/s/<id>/stats    the report's boards (session_dir.Boards)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response

from session_dir import SessionDir, run_log
from table_web import _PAGE_HEADERS, COOKIE_PATH, ApiError, TableWeb, _here
from tables import BROWSER

SESSIONS_PATH = COOKIE_PATH + "/sessions"
STATIC = Path(__file__).parent / "sessions"
FILES = ("sessions.js", "sessions.css")


class SessionWeb:
    def __init__(self, web: TableWeb, sessions: SessionDir) -> None:
        self.web, self.dir = web, sessions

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
        rows = [self.dir.summary(i) for i in self.dir.ids() if self._mine(account, i)]
        return {"sessions": [r for r in rows if r is not None]}

    def one(self, account: str, request: Request) -> dict:
        sid = request.path_params["id"]
        s = self.dir.session(sid) if self._mine(account, sid) else None
        if s is None:
            raise ApiError(404, "no such session")
        return {"session": s, "log": run_log(s)}

    def stats(self, account: str, request: Request) -> dict:
        sid = request.path_params["id"]
        st = self.dir.stats(sid) if self._mine(account, sid) else None
        if st is None:
            raise ApiError(404, "no such session")
        return st

    def api(self, handler: Callable[[str, Request], dict], *, league: bool = False) -> Callable[[Request], Awaitable[Response]]:
        async def route(request: Request) -> Response:
            fresh, headers = None, {"Cache-Control": "no-store"}
            try:
                account, fresh, party = await self.web.caller(request)
                if account is None:
                    raise ApiError(401, "sign in first", signIn=self.web.signin_url(SESSIONS_PATH + "/"))
                if party is None or party.kind != BROWSER:
                    raise ApiError(403, "the session pages are for the browser, signed in")
                result = await anyio.to_thread.run_sync(lambda: handler(account, request))
                if league:  # who is signed in, for the pages' header
                    result["league"] = {"account": await self.web.who(account), "signOut": COOKIE_PATH + "/signout"}
                response = JSONResponse(result, headers=headers)
            except ApiError as e:
                response = JSONResponse(e.body, status_code=e.status, headers={**headers, **e.headers})
            return self.web._finish(response, fresh)

        return route


def register_session_routes(server, sessions: SessionWeb) -> None:
    """The session pages' routes: the API and files before the page of one session."""
    server.custom_route(SESSIONS_PATH + "/api/list", methods=["GET"])(sessions.api(sessions.list, league=True))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}", methods=["GET"])(sessions.api(sessions.one))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}/stats", methods=["GET"])(sessions.api(sessions.stats))
    server.custom_route(SESSIONS_PATH + "/static/{name}", methods=["GET"])(sessions.asset)
    for path in (SESSIONS_PATH, SESSIONS_PATH + "/"):
        server.custom_route(path, methods=["GET"])(sessions._page("index.html"))
    server.custom_route(SESSIONS_PATH + "/{id}", methods=["GET"])(sessions._page("session.html"))
