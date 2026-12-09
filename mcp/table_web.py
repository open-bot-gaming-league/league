"""The browser table at /table: the Go table's own page (cmd/table/static),
served by this server on the same origin as /mcp, behind the site's
sign-in (account_web.py). Registered by server.py when OAuth is on (an
owner needs an account). Each account has one table (tables.py), played
by whoever moves first: the user here, or their program with a program
token (programs.py), which the user makes on Your bots.

    GET  /table/                     the page (sign-in first if needed)
    GET  /table/watch/<anything>     an old watch link: sent to /table/
    GET  /table/results/<id>         a ranked table's results (no sign-in: anyone with the link)
    GET  /table/<asset>              the page's files (table.js, table.css, cardmotion.js, sizing.js)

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

Every state carries `presence` (tables.py): the last move (who, how long
ago), the programs seen lately, and who moved in each recent
hand.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from account_web import _PAGE_HEADERS, BROWSER, TABLE_PATH, AccountWeb, ApiError, Party, _here
from league_header import with_league_header
from pages import render
from ranked import RankedTables
from table_client import TableClient, TableError
from tables import Tables

ASSETS = ("table.js", "table.css", "cardmotion.js", "sizing.js")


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


class TableWeb:
    def __init__(self, account: AccountWeb, tables: Tables, client: TableClient,
                 ranked: RankedTables | None = None) -> None:
        """ranked: the ranked tables (ranked.py), if this server keeps them:
        the API has the account's (bot_web.py's api/tables), so the page shows
        them, and a results page for a table not yet played says so."""
        self.account = account
        self.ranked = ranked
        self.tables = tables
        self.client = client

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
        account, fresh = await self.account.signed_in(request)
        if account is None:
            return RedirectResponse(self.account.signin_url(_here(request)), status_code=303, headers={"Cache-Control": "no-store"})
        return self.account._finish(Response(await self._page_html(), media_type="text/html; charset=utf-8", headers=_PAGE_HEADERS), fresh)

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

    # ---- the table's API --------------------------------------------------------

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
        info["league"] = {"account": await self.account.who(account), "signIn": self.account.signin_url(TABLE_PATH + "/"),
                          "signOut": TABLE_PATH + "/signout", "ranked": self.ranked is not None}
        return info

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
        return await self._move(account, party, await self.account.json_body(request), self._act_step, deal=False)

    async def next(self, request: Request, account: str, party: Party) -> dict:
        b = await self.account.json_body(request)
        if party.kind != BROWSER and (b.get("seat") is not None or b.get("opponent") is not None):
            raise ApiError(403, "settings are changed on the table page: the bot and the seat are the user's to pick there")
        return await self._move(account, party, b, self._next_step, deal=True)

    async def reset(self, request: Request, account: str, party: Party) -> dict:
        """api/new: a new table for this account (Reset score)."""
        b = await self.account.json_body(request)
        session_id, state = await self.tables.reset(account, seat=b.get("seat") or "alternate", opponent=b.get("opponent"))
        self.tables.moved(session_id, party, {"over": True})
        return self._view(state, session_id)


def register_table_routes(server: MCPServer, web: TableWeb) -> None:
    # Both spellings answer directly (as /docs does): Starlette's slash
    # redirect would be built from the request scheme, http:// behind
    # Cloud Run's TLS termination.
    for path in (TABLE_PATH, TABLE_PATH + "/"):
        server.custom_route(path, methods=["GET"])(web.page)
    server.custom_route(TABLE_PATH + "/watch/{token}", methods=["GET"])(web.old_watch_link)
    server.custom_route(TABLE_PATH + "/results/{id}", methods=["GET"])(web.results)

    def _asset(name: str) -> None:
        @server.custom_route(f"{TABLE_PATH}/{name}", methods=["GET"])
        async def serve(request: Request) -> Response:  # noqa: ARG001
            return await web.asset(name)

    for name in ASSETS:
        _asset(name)
    api = web.account.api
    for (method, name), route in {
        ("GET", "info"): api(web.info, auth=False),
        ("GET", "state"): api(web.state),
        ("POST", "act"): api(web.act),
        ("POST", "next"): api(web.next),
        ("POST", "new"): api(web.reset, browser_only=True),
    }.items():
        server.custom_route(f"{TABLE_PATH}/api/{name}", methods=[method])(route)
