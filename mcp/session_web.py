"""The session pages at /table/sessions/: an account's sessions, each one
watched while it plays and read as an after-action report once it is
done. They are read from a session directory (session_dir.py: the files
the arena's session runner writes, $OBGL_SESSIONS_DIR) or from the cloud
store the session worker files into (session_store.py,
$OBGL_SESSION_HANDS_BUCKET), registered by server.py only when one of
them is set. They sit under /table for its sign-in
cookies, and are for the signed-in browser, but for one session's two
reads (api/s/<id> and its /stats), which a program token may make too: the
SDK's `bot report` prints them, so the coding agent that submitted a bot
can read its session itself. A program token is refused (403) everywhere
else here. Either way a session that is not the account's is no session
(404): one it owns, or one a version of its defended in (session_dir.seats),
read as the signed-in browser reads it (public_plan, public_tables).
An account's sessions are those whose plan names it as owner.

    GET /table/sessions/                    the list (sign-in first if needed)
    GET /table/sessions/<id>                one session: live while it plays, then its report
    GET /table/sessions/static/<file>       the pages' files
    GET /table/boards/                      the leaderboards (sign-in first if needed), from api below
    GET /table/sessions/api/list[?after=C]  {sessions: [row, ...], next, recent?}: a page of PAGE rows, newest
                                            first; next: the cursor for the page after it (null: none),
                                            C an opaque cursor a page gave; a session started meanwhile
                                            moves no row between pages. The first page (no after) also has
                                            recent, the league header's numbers (recent())
    POST /table/sessions/api/new            {bot, version? (its semver, or a number: one filed before semvers),
                                            division?, request?, size?} -> {session, state, tables, url}: start a
                                            session for one of the account's bots (session_start.py),
                                            where sessions are queued here; 400 for one refused,
                                            403 from another origin, 415 for a body that is not JSON
    GET /table/sessions/api/s/<id>          {session, log, row, stops} (a program token too): plan, tables' latest records, result, state,
                                            how its run went (compute); its row in the list (the two summary lines);
                                            words for why tables and sessions stop (session_dir STOPS, SESSION_STOPS)
    GET /table/sessions/api/s/<id>/stats    the report's boards (session_dir.Boards) (a program token too)
    GET /table/sessions/api/s/<id>/hands.jsonl.gz   its hand logs, for download (a program token too; 410 once deleted)
    GET /table/sessions/api/s/<id>/hands.sqlite     its hands as a SQLite database (hands_db), the same way
    GET /table/boards/api[?board=B]         the leaderboards (boards.Standings.board) (a program token too;
                                            signed out, its signIn comes back to /table/boards/): B bb100 or points;
                                            a row a version, named by its bot's name and number, never its
                                            coach's account; 400 for a board not known
"""

from __future__ import annotations

import base64
import binascii
import datetime
import functools
import inspect
import logging
import shutil
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

import anyio
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse

import hands_db
from boards import Standings
from session_dir import SESSION_STOPS, STOPS, defense_row, run_log, seats, shown, started_iso
from session_queue import QueueError
from session_start import SessionStarter
from session_store import Expired, SessionStore
from account_web import _PAGE_HEADERS, BROWSER, PROGRAM, SESSIONS_PATH, AccountWeb, ApiError, _here

BOARDS_PATH = "/table/boards"
STATIC = Path(__file__).parent / "sessions"
FILES = ("sessions.js", "sessions.css", "boards.js")
PAGE = 25  # rows a page of the list
RECENT_S = 7 * 86400  # the header's numbers cover the sessions started this long ago or since
RECENT_READ = 200  # the most rows read for them: past it they say so (partial)

log = logging.getLogger("obgl.session_web")


class TempFile(FileResponse):
    """A file sent once, then deleted with its folder, and done() called:
    whatever ends the send (all sent, the client gone, an error)."""

    def __init__(self, path: Path, folder: Path, done: Callable[[], None], **kwargs) -> None:
        super().__init__(path, **kwargs)
        self.folder, self.done = folder, done

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.done()



class SessionWeb:
    def __init__(self, web: AccountWeb, sessions: SessionStore, starter: SessionStarter | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        """starter: where a session is started (session_start.py); None:
        sessions are only read here, and api/new is not served. The boards
        are read from the account store, where sessions queued here file
        them (boards.py): with none queued here, they are empty."""
        self.web, self.dir, self.starter, self.clock = web, sessions, starter, clock

    @functools.cached_property
    def held(self) -> anyio.Semaphore:  # made on first use, in the server's event loop
        return anyio.Semaphore(HELD)

    @functools.cached_property
    def standings(self) -> Standings:
        return Standings(self.web.provider.store, self.clock)

    async def boards(self, account: str, request: Request) -> dict:
        q = request.query_params
        try:
            return await self.standings.board(q.get("board", "bb100"))
        except ValueError as e:
            raise ApiError(400, str(e)) from None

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

    def _seats(self, account: str, session_id: str) -> list[str]:
        """The account's names in the session (session_dir.seats): [] if it
        has no part in it (neither its owner nor a coach whose version played there)."""
        s = self.dir.session(session_id)
        return seats(s, account) if s is not None else []

    def _row(self, account: str, session_id: str) -> dict | None:
        """The session's row in the list, if the account has a part in it:
        the owner's, or a defending coach's from its versions' seats
        (defense_row). One read."""
        got = self.dir.read(session_id)
        if got is None:
            return None
        s, row = got
        if s["plan"].get("owner") == account:
            return row
        names = seats(s, account)
        return defense_row(s, names) if names else None

    def list(self, account: str, request: Request) -> dict:
        """A page of the account's sessions, newest first: PAGE rows after
        the cursor given (after), or the newest. The cursor names the last
        session a page read, so sessions started since come before it and
        move nothing after it. Only the page's rows are read."""
        ids, queued = self.dir.owned(account)
        at = 0
        if "after" in request.query_params:
            # No signature: a cursor is valid if it is canonical and names a session of this account's
            # whose record is still there; the account's own list and each row's owner check (_row) are
            # what keep another account's sessions out, as they are for every page.
            last = _uncursor(request.query_params["after"])
            if last not in ids or self._row(account, last) is None:
                raise ApiError(400, "that page of your sessions is gone: load the list again")
            at = ids.index(last) + 1
        rows = []
        while at < len(ids) and len(rows) < PAGE:
            row = self._row(account, ids[at])
            at += 1
            if row is not None:
                rows.append(row)
        out = {"sessions": rows, "next": _cursor(ids[at - 1]) if at < len(ids) else None}
        if "after" not in request.query_params:
            out["recent"] = self.recent(account, ids, rows, queued)
        return out

    def recent(self, account: str, ids: list[str], read: list[dict], queued: dict[str, float]) -> dict:
        """The league header's numbers: the hands and net of the sessions
        done that started in the last RECENT_S seconds, and the latest done
        session (id, net_bb; None if none), over the newest RECENT_READ
        sessions (those the page read, read is, not read again). Each is
        judged by its own start, with no stop at the first older one: the
        list's order is the order sessions were queued in, which near the
        week's edge need not be their start times' order. partial: the
        numbers may be short of the whole, because a session not read
        started in the week, or its start is not known (queued: when each
        was queued, as the account's list keeps it); or none read was done,
        so a latest not found among them is None. It goes by the list's
        times, not its order, so no order is assumed."""
        since, kept = self.clock() - RECENT_S, {r["id"]: r for r in read}
        hands, net, latest = 0, 0.0, None
        for sid in ids[:RECENT_READ]:
            row = kept[sid] if sid in kept else self._row(account, sid)
            if row is None or row["state"] != "done":
                continue
            if _start(row["started"]) >= since:
                hands, net = hands + row["hands"], net + row["net_bb"]
            if latest is None:
                latest = {"id": row["id"], "net_bb": row["net_bb"]}
        unread = ids[RECENT_READ:]
        # An unread one is judged as its row would be: its queued_at as the row says it (started_iso).
        missed = any(i not in queued or _start(started_iso(queued[i])) >= since for i in unread)
        return {"hands": hands, "net_bb": net, "latest": latest, "partial": missed or (bool(unread) and latest is None)}

    def one(self, account: str, request: Request) -> dict:
        sid = request.path_params["id"]
        got = self.dir.read(sid)  # one read, the part's check included: the page's lines and the list's agree
        names = seats(got[0], account) if got is not None else []
        if not names:
            raise ApiError(404, "no such session")
        s, row = got
        if s["plan"].get("owner") != account:
            row = defense_row(s, names)
        s = {**s, "plan": public_plan(s["plan"], account), "tables": public_tables(s, account)}
        return {"session": s, "log": run_log(s), "row": row, "seats": names, "defense": bool(row.get("defense")),
                "stops": {"tables": STOPS, "session": SESSION_STOPS}}

    def stats(self, account: str, request: Request) -> dict:
        """The session's boards from one of the account's seats: ?seat=
        names it (the first if none); a seat not the account's is no
        session of its (404). The owner's are the challenger's boards; a
        defending coach's are from its version's seat (Boards focus)."""
        sid = request.path_params["id"]
        names = self._seats(account, sid)
        seat = request.query_params.get("seat", names[0] if names else "")
        st = s = None
        if seat in names:
            s = self.dir.session(sid)
            st = self.dir.stats(sid) if s["plan"].get("owner") == account else self.dir.stats(sid, focus=seat)
        if st is None:
            raise ApiError(404, "no such session")
        return shown(st, s["state"])  # a page polled while the session plays: no table's own boards

    async def hands(self, request: Request) -> Response:
        """The session's hand logs, one .jsonl.gz."""
        def make(sid: str) -> Response | None:
            chunks = self.dir.download(sid)
            return chunks and StreamingResponse(chunks, media_type="application/gzip", headers={
                "Content-Disposition": f'attachment; filename="{sid}-hands.jsonl.gz"'})
        return await self._download(request, make)

    async def database(self, request: Request) -> Response:
        """The session's hands as one SQLite database (hands_db), built
        for this request in a folder of its own and deleted once sent: at
        most HELD built or being sent at once, as each holds its file (on
        Cloud Run, in the instance's memory: some 75 MB for 100,000 hands)."""
        def make(sid: str) -> Response | None:
            session, chunks = self.dir.session(sid), self.dir.download(sid)
            if session is None or chunks is None:
                return None
            folder = Path(tempfile.mkdtemp(prefix="hands-db-"))
            try:
                path = folder / f"{sid}-hands.sqlite"
                hands_db.build(path, session, hands_db.lines(chunks))
            except BaseException:
                shutil.rmtree(folder, ignore_errors=True)
                raise
            return TempFile(path, folder, self.held.release, media_type="application/vnd.sqlite3", filename=path.name)
        return await self._download(request, make, slot=self.held)

    async def _download(self, request: Request, make: Callable[[str], Response | None],
                        slot: anyio.Semaphore | None = None) -> Response:
        """A download of a session's hands, every seat's cards (each seat
        sees all), for its owner and its defending coaches: in the browser
        or with a program token. make(sid) gives the response, None for no
        such session; raises Expired once its hand logs are gone, or
        hands_db.Broken for logs that don't read whole (410 both). With a
        slot, make runs holding it (waiting at most SLOT_WAIT for it, else
        a 503 with Retry-After); a TempFile it gives keeps it until its
        send ends (TempFile.done); any other answer gives it back here."""
        headers = {"Cache-Control": "no-store"}
        try:
            account, fresh, party = await self.web.caller(request)
        except ApiError as e:  # a token refused (a submit key here, a program token's rate): its words, its status
            return Response(e.body.get("error", ""), status_code=e.status, headers={**headers, **e.headers})
        sid = request.path_params["id"]
        if account is None or party is None or party.kind not in (BROWSER, PROGRAM):
            response = Response("sign in first", status_code=401, headers=headers)
        else:
            def find() -> Response | None:
                return make(sid) if self._seats(account, sid) else None
            made = None
            if slot is not None:
                taken = False
                with anyio.move_on_after(SLOT_WAIT):
                    await slot.acquire()
                    taken = True
                if not taken:
                    return self.web._finish(Response(
                        "the league's server is busy sending other databases: try again in a minute",
                        status_code=503, headers={**headers, "Retry-After": str(SLOT_RETRY)}), fresh)
            try:
                # Not cut short by a cancel: the thread runs on and its answer comes back (the cancel
                # lands at the next await, in the TempFile's send, which then cleans up).
                made = await anyio.to_thread.run_sync(find)
            except Expired:
                response = Response("this session's hand logs were kept for 14 days and have been deleted",
                                    status_code=410, headers=headers)
            except hands_db.Broken:
                response = Response("this session's hand logs can't be read whole", status_code=410, headers=headers)
            else:
                if made is None:
                    response = Response("no such session", status_code=404, headers=headers)
                else:
                    response = made
                    response.headers.update(headers)
            finally:
                if slot is not None and not isinstance(made, TempFile):
                    slot.release()
        return self.web._finish(response, fresh)


    async def new(self, account: str, request: Request) -> dict:
        """Start a session for one of the account's bots: {bot, version?,
        request?, size?}; a request key makes it safe to send again (session_start).
        A start that failed keeps its key: try again with a new one."""
        body = await self.web.json_body(request)  # same origin, JSON, an object: as every browser POST
        try:
            started = await self.starter.start(account, body.get("bot"), body.get("version"), body.get("request"), body.get("size"),
                                               body.get("division"))
        except QueueError as e:
            raise ApiError(getattr(e, "status", 400), str(e)) from None
        return {**started, "url": f"{SESSIONS_PATH}/{started['session']}"}

    def api(self, handler: Callable[[str, Request], dict | Awaitable[dict]], *,
            programs: bool = False, page: str = SESSIONS_PATH + "/") -> Callable[[Request], Awaitable[Response]]:
        """A route of the API: for the signed-in browser, and with programs
        for a program token too (PROGRAM: what the token's account may read
        is what its browser may). Signed out, its signIn comes back to `page`."""
        async def route(request: Request) -> Response:
            fresh, headers = None, {"Cache-Control": "no-store"}
            try:
                account, fresh, party = await self.web.caller(request)
                if account is None:
                    raise ApiError(401, "sign in first", signIn=self.web.signin_url(page))
                if party is None or party.kind != BROWSER and not (programs and party.kind == PROGRAM):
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
    sessions.web.nav["sessions"] = sessions.web.nav["boards"] = True
    server.custom_route(SESSIONS_PATH + "/api/list", methods=["GET"])(sessions.api(sessions.list))
    if sessions.starter is not None:
        server.custom_route(SESSIONS_PATH + "/api/new", methods=["POST"])(sessions.api(sessions.new))
    server.custom_route(BOARDS_PATH + "/api", methods=["GET"])(sessions.api(sessions.boards, programs=True, page=BOARDS_PATH + "/"))
    for path in (BOARDS_PATH, BOARDS_PATH + "/"):
        server.custom_route(path, methods=["GET"])(sessions._page("boards.html"))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}", methods=["GET"])(sessions.api(sessions.one, programs=True))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}/stats", methods=["GET"])(sessions.api(sessions.stats, programs=True))
    server.custom_route(SESSIONS_PATH + "/api/s/{id}/hands.jsonl.gz", methods=["GET"])(sessions.hands)
    server.custom_route(SESSIONS_PATH + "/api/s/{id}/hands.sqlite", methods=["GET"])(sessions.database)
    server.custom_route(SESSIONS_PATH + "/static/{name}", methods=["GET"])(sessions.asset)
    for path in (SESSIONS_PATH, SESSIONS_PATH + "/"):
        server.custom_route(path, methods=["GET"])(sessions._page("index.html"))
    server.custom_route(SESSIONS_PATH + "/{id}", methods=["GET"])(sessions._page("session.html"))


HELD = 2  # hand databases built or being sent at once (SessionWeb.database); a third waits
SLOT_WAIT = 10  # seconds a third waits for one of them before a 503
SLOT_RETRY = 30  # its Retry-After, in seconds

SEEDS = ("seed", "table_seed")  # the plan's, each table's in the plan (table[]), each table record's


def _unseeded(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in SEEDS}


def public_plan(plan: dict, account: str) -> dict:
    """The plan as `account` sees it: a coach's version defending shows its
    label and version, not the account it is of, and a defending coach
    sees no owner (an account id is never in the page's JSON but its own).
    No seed, to anyone, the owner included, playing or done: the session's
    seed and each table's give every card still to be dealt (the deck
    stream, Go session.TableSeed), and the pages have no use for them. They
    stay in the league's store, where a replay reads them."""
    out = {k: v for k, v in _unseeded(plan).items() if k != "owner" or v == account}
    if "pool" in plan:
        out["pool"] = [{k: v for k, v in e.items() if k != "account" or v == account} for e in plan["pool"]]
    if plan.get("table"):  # null in an open plan: its tables are drawn as it plays (Go session.OpenPlan), never filed in it
        out["table"] = [_unseeded(t) for t in plan["table"]]
    return out


DIAGNOSTICS = ("output", "first_error")  # a bot's raw output and its first error, in its entries
HIDDEN_ERROR = "a bot at this table failed (its error is its coach's to read)"
HIDDEN_FAULT = "its bot failed (the detail is its coach's to read)"  # an entry's fault can carry the bot's last words


def _public_entry(e: dict) -> dict:
    """Another coach's bot's entry, for a reader who is not its coach: no
    raw output or first error, and its fault (the bot's own words can be in
    it) said generically; that it stood up stays."""
    e = {k: v for k, v in e.items() if k not in DIAGNOSTICS}
    if e.get("fault"):
        e["fault"] = HIDDEN_FAULT
    return e


def public_tables(s: dict, account: str) -> list[dict]:
    """The session's table records as `account` sees them: the entries of
    another coach's bot (a defending version not the account's, or the
    challenger when the account does not own the session) lose their raw
    output and first error, and its fault is said generically; its own
    bots' and the house fish's keep them.
    A failed table's error, which can carry a seated bot's own error text,
    is said generically to a reader when another coach's bot sat there.
    No record keeps its table_seed (public_plan says why)."""
    plan = s["plan"]
    others = {e["name"] for e in plan.get("pool", []) if e.get("account") and e["account"] != account}
    if plan.get("owner") != account:
        others.add(plan["challenger"]["name"])
    out = []
    for r in s["tables"]:
        entries = r.get("entries", [])
        r = {**_unseeded(r), "entries": [_public_entry(e) if e["name"] in others else e for e in entries]}
        if r.get("error") and any(e["name"] in others for e in entries):  # its text may be that bot's own error
            r["error"] = HIDDEN_ERROR
        out.append(r)
    return out


def _start(started: str) -> float:
    """A row's started, as seconds."""
    return datetime.datetime.fromisoformat(started).timestamp()


def _cursor(session_id: str) -> str:
    """A page's cursor: the last session it read, opaque to the page."""
    return base64.urlsafe_b64encode(session_id.encode()).decode().rstrip("=")


def _uncursor(cursor: str) -> str:
    """The session a cursor names; 400 for one _cursor would not have made
    (any other character, padding, or a spelling that decodes the same)."""
    try:
        sid = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError):
        sid = None
    if sid is None or _cursor(sid) != cursor:
        raise ApiError(400, "that is not a cursor a page of your sessions gave")
    return sid
