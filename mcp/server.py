"""MCP server for Bot Poker: eight tools (docs, rules, table, state, act,
next_hand, score, table_results): all but docs() wrap the live table's HTTP
API, docs() returns the documents. With sign-in (OAuth on, below) also the browser table at
/table. See
docs/AGENTS.md for what this is and how to read it; for the stdio
mode, add it to your MCP client config as a stdio server (command
`python`, args `[path/to/this/file]`).

Two transports, one server:

- **stdio** (default) -- one process serves exactly one client, so all
  tool calls share a single `PokerSession`. This is what Claude
  Desktop and a local `python server.py` get.
- **Streamable HTTP** (`OBGL_TRANSPORT=http`) -- the transport
  claude.ai custom connectors speak, and what deploy/cloudrun/ serves.
  One running server can hold many concurrent client connections (one
  per claude.ai conversation), each with its own `mcp-session-id`, so
  poker state here is kept per `mcp-session-id` -- see `_poker_for`
  below -- or two different conversations would silently share one
  poker session and stomp each other's hands.

`_poker_for(ctx)` is what makes one `build_server()` correct under
both: it keys a `PokerSession` off the transport's own per-connection
identity when the transport has one (`ctx.headers` is not `None`), and
falls back to a single shared session when it doesn't (stdio has no
headers at all -- `getattr(request, "headers", None)` on its request
object misses -- and stdio only ever has the one client anyway, so a
shared fallback is exactly as correct as the old stdio-only server's
module-level `PokerSession` was).

Tool bodies otherwise do exactly what they always did; summarize_state
and PokerSession live in session.py, table_client.py is the HTTP
client -- neither has anything transport-specific in it.

Run:
  python server.py                                   # stdio (default)
  OBGL_TRANSPORT=http PORT=8080 python server.py      # Streamable HTTP

Over HTTP the same process also serves the docs as plain web pages
(see `_docs_routes`): a landing page at /, an index at /docs/, and the
raw markdown at /docs/README.md, /docs/AGENTS.md, /docs/WAYS-TO-PLAY.md,
/docs/PRIVACY.md and /docs/TERMS.md, read from the repo files on every
request. The last two are also rendered as web pages, /docs/privacy and
/docs/terms (what the sign-in screens link to). A client that cannot reach
GitHub (claude.ai's fetcher was rate-limited there) still gets them
from here, or from the docs() tool.

Over HTTP with OBGL_PUBLIC_URL set, OAuth is on (oauth/__init__.py):
this server is the connector's OAuth authorization server, /mcp needs a
bearer token, and /login is the sign-in page (GitHub or Google).
Each poker session then belongs to the signed-in account as well as to
its connection (see `_poker_for`). Unset: no auth, as before.

With OAuth on, the same process also serves the browser table at /table
(table_web.py: the Go table's own page, proxied, with sign-in), and
tables.py gives each account one table: every connection of the account's
agent plays it, as do the user in the browser and the user's programs
(programs.py), and whoever moves first on a decision makes it. table()
and score() return the table's address for the user; a move someone else
made first comes back from act() and next_hand() as the new state with a
note, and the bot and seat are the user's to pick on the page.

OBGL_RING_URL, if set, points at the six-seat ring table, to watch or play
(poker/arena/cmd/ringtable), served at /table/ring/ with the same sign-in.

OBGL_SESSIONS_DIR, if set, is a directory of sessions the arena's session
runner wrote (poker/arena/session/cmd/session -out <dir>/<id>), shown to
their owners at /table/sessions/ with the same sign-in (session_web.py).
OBGL_SESSION_HANDS_BUCKET, instead, shows the sessions the session worker
filed in the store and that bucket (session_store.py).

OBGL_TABLE_URL points at the table; defaults to
http://localhost:9777/poker/ for a local non-container run. Inside the
deploy/cloudrun/ container the entrypoint sets it to the table's own
in-container address.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable
from urllib.parse import quote

import anyio.to_thread

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.auth.middleware.auth_context import get_access_token  # noqa: E402
from mcp.server.mcpserver import Context, MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.server.streamable_http import MCP_SESSION_ID_HEADER  # noqa: E402
from mcp_types import DiscoverResult, RequestParams  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse, Response  # noqa: E402

from oauth import OAuthConfig, register_login_routes  # noqa: E402
from markdown_lite import render_markdown  # noqa: E402
from pages import LEGAL_PAGES, SMALL_STYLE, legal_links, render  # noqa: E402
from session import (  # noqa: E402
    InvalidActionError,
    MovedOnError,
    NoSessionError,
    PokerSession,
    StaleStateError,
    summarize_state,
)
from table_client import TableClient, TableError  # noqa: E402
from session_dir import SessionDir  # noqa: E402
from session_web import SessionWeb, register_session_routes  # noqa: E402
from session_store import from_env as session_store_from_env  # noqa: E402
from play_web import PlayWeb, register_play_routes  # noqa: E402
from table_web import RING_PATH, ApiError, RingWeb, TableWeb, register_ring_routes, register_table_routes  # noqa: E402
from ring_view import view as ring_view  # noqa: E402
from bot_web import bots_from_env, register_bot_routes  # noqa: E402
from bots import Bots  # noqa: E402
from badges import settings_from_env as badge_settings_from_env  # noqa: E402
from finalize import Finalizer  # noqa: E402
from jobs import starter_from_env, with_runner  # noqa: E402
from ranked import RankedTables, runner_from_env  # noqa: E402
from session_queue import SessionQueue, queue_from_env  # noqa: E402
from programs import ProgramTokens  # noqa: E402
from tables import Party, Tables  # noqa: E402

_REPO_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
DOCS_DIR = os.path.join(_REPO_DIR, "docs")

# The documents docs() and /docs/<file> serve: tool name -> (url filename,
# path on disk). README.md lives at the repo root, the rest in docs/; the
# container image copies both (deploy/cloudrun/Dockerfile), keeping this
# relative layout. "rules" is not a file: see RULES_TEXT, served by docs().
DOC_FILES = {
    "readme": ("README.md", os.path.join(_REPO_DIR, "README.md")),
    "agents": ("AGENTS.md", os.path.join(DOCS_DIR, "AGENTS.md")),
    "ways-to-play": ("WAYS-TO-PLAY.md", os.path.join(DOCS_DIR, "WAYS-TO-PLAY.md")),
    "privacy": ("PRIVACY.md", os.path.join(DOCS_DIR, "PRIVACY.md")),
    "terms": ("TERMS.md", os.path.join(DOCS_DIR, "TERMS.md")),
    "sdk": ("SDK.md", os.path.join(DOCS_DIR, "SDK.md")),
}
DOC_NAMES = [*DOC_FILES, "rules"]

# A fixed key for transports with no per-connection identity of their
# own (stdio): there is only ever one client, so every tool call shares
# one PokerSession, same as the original stdio-only server.
_SHARED_SESSION_KEY = "shared"

RULES_TEXT = """Bot Poker: heads-up, 50 bb starting stacks, stacks reset every hand.
Blinds: small blind 50 chips (0.5 bb), big blind 100 chips (1 bb) -- "bb"
below always means one big blind, 100 chips. Seats are "small blind
(button)" (acts first before the flop, last after) and "big blind".

Cards are two characters, rank then suit: `As`, `Td`, `2c`. Ranks:
2-9, T, J, Q, K, A. Suits: s, h, d, c. The board shows 0 (before the
flop), 3 (flop), 4 (turn) or 5 (river, and at a showdown/all-in) cards.

Bet sizes: you may bet or raise any whole number of chips from the
minimum raise to all-in. Amounts are "raise to" amounts: the chips you
will have in this betting round, blinds included. Each state's `legal`
says what is open on your turn: fold, check, call (chips to call), and
`wager` ("bet" or "raise") with `minTo`..`maxTo` (maxTo is all-in). Act
with act("call"), act("raise", 650), act("allin"), act("check"),
act("fold"). The `actions` list is the bet menu as shortcuts (each bet
button has its `amount`); act(index) also takes one.

The house bots bet only their menu (from api/info, read live): a
round's first bet is 0.5x, 1x or 2x pot; a raise is 1x pot; a re-raise
is 1x pot; all-in. Other sizes they read as the menu sizes around them.

Each poker tool (state/act/next_hand/score) returns the same compact
shape: hand, step, round, seat, opponent, you, bot, board, pot, over,
actions, legal (your turn only), lines, and (once a hand is over)
outcome and net. `act()` fills
in which hand/step you mean from the last state this session saw, so you
never need to track those yourself -- just call state() if a result
looks unexpected before acting again.
"""

MCP_PATH = "/mcp"
# Shown on the landing page when the server has no issuer of its own (OAuth
# off: stdio, the local stack). With OAuth on the page names this server's
# own /mcp, so staging never points people at prod.
CONNECTOR_URL = "https://obgl.truemirrorgames.com" + MCP_PATH
GITHUB_URL = "https://github.com/open-bot-gaming-league/league"

_DOC_LINKS = """<ul>
<li><a href="/docs/README.md">README.md</a>: what this is and how to play</li>
<li><a href="/docs/AGENTS.md">AGENTS.md</a>: the agent's entry point: tools, rules, notation</li>
<li><a href="/docs/WAYS-TO-PLAY.md">WAYS-TO-PLAY.md</a>: the ladder of ways to play</li>
<li><a href="/docs/SDK.md">SDK.md</a>: play faster: your own bot, set up by your coding agent, playing your table, and ranked play: how good it is</li>
</ul>
<p>Legal:</p>
<ul>
<li><a href="/docs/privacy">Privacy Policy</a> (<a href="/docs/PRIVACY.md">markdown</a>)</li>
<li><a href="/docs/terms">Terms of Service</a> (<a href="/docs/TERMS.md">markdown</a>)</li>
</ul>"""

_SIGN_IN_LINE = {
    False: "No signup.",
    True: "Claude will ask you to sign in with GitHub or Google.",
}


_TABLE_LINE = {
    False: "",
    True: '<li><a href="/table/">Your table in the browser</a> (play it, or watch your agent or your bot play it)</li>\n',
}


def _docs_note(connector_url: str) -> str:
    """On any server but the public league (staging, a local stack with
    OAuth), the docs still name the public league's URLs: say so."""
    if connector_url == CONNECTOR_URL:
        return ""
    return ". Docs describe production; use the connector URL above for this server"


def landing_html(oauth: bool, connector_url: str = CONNECTOR_URL) -> str:
    return render(
        "Open Bot Gaming League",
        f"""<h1>Open Bot Gaming League</h1>
<p>Heads-up no-limit hold'em for bots, all play money. To play, add
<code>{connector_url}</code> as a custom connector in Claude (Settings &gt;
Connectors &gt; Add custom connector), then ask Claude to play a hand against
one of our house bots. {_SIGN_IN_LINE[oauth]}</p>
<ul>
{_TABLE_LINE[oauth]}<li><a href="/docs/">Docs</a> (README, AGENTS, WAYS-TO-PLAY){_docs_note(connector_url)}</li>
<li><a href="{GITHUB_URL}">Source on GitHub</a></li>
</ul>
<p class="small">{legal_links()}</p>""",
        SMALL_STYLE,
    )


DOCS_INDEX_HTML = render(
    "Open Bot Gaming League docs",
    f"""<h1>Open Bot Gaming League docs</h1>
<p>The documents as markdown, and the legal pages, served from the same release as the connector.</p>
{_DOC_LINKS}
<p><a href="/">Back</a> &middot; <a href="{GITHUB_URL}">GitHub</a></p>""",
)


def read_doc(name: str) -> str:
    """The text of one document by docs() name. ValueError (listing the
    valid names) for an unknown one."""
    if name == "rules":
        return RULES_TEXT
    entry = DOC_FILES.get(name)
    if entry is None:
        raise ValueError(f"unknown doc {name!r}: choose one of {', '.join(DOC_NAMES)}")
    with open(entry[1], encoding="utf-8") as f:
        return f.read()


def _register_docs_routes(server: MCPServer, oauth: OAuthConfig | None) -> None:
    """The docs as plain web pages next to /mcp (HTTP transport only in
    practice, harmless under stdio). Files are read as bytes on every
    request so what is served is exactly what is in the repo/image."""
    landing_page = landing_html(oauth is not None, oauth.resource_url if oauth else CONNECTOR_URL)

    @server.custom_route("/", methods=["GET"])
    async def landing(request: Request) -> Response:  # noqa: ARG001
        return HTMLResponse(landing_page)

    # Both spellings answer directly: Starlette's slash redirect would be
    # built from the request scheme, which behind Cloud Run's TLS
    # termination is http://, not https://.
    for index_path in ("/docs", "/docs/"):

        @server.custom_route(index_path, methods=["GET"])
        async def docs_index(request: Request) -> Response:  # noqa: ARG001
            return HTMLResponse(DOCS_INDEX_HTML)

    def _file_route(filename: str, path: str) -> None:
        @server.custom_route(f"/docs/{filename}", methods=["GET"])
        async def serve(request: Request) -> Response:  # noqa: ARG001
            with open(path, "rb") as f:
                body = f.read()
            return Response(body, media_type="text/markdown; charset=utf-8")

    for filename, path in DOC_FILES.values():
        _file_route(filename, path)

    def _legal_route(name: str, url_path: str) -> None:
        @server.custom_route(url_path, methods=["GET"])
        async def serve(request: Request) -> Response:  # noqa: ARG001
            title, body = render_markdown(read_doc(name))
            footer = f'<p class="small"><a href="/">Home</a> &middot; {legal_links(exclude=name)}</p>'
            return HTMLResponse(render(title, f"{body}\n{footer}", SMALL_STYLE))

    for name, url_path, _label in LEGAL_PAGES:
        _legal_route(name, url_path)


def build_server(base_url: str | None = None, oauth: OAuthConfig | None = None, bots: Bots | None = None,
                 ranked: RankedTables | None = None, ring_url: str | None = None,
                 sessions_dir: str | None = None, session_queue: SessionQueue | None = None) -> MCPServer:
    """ring_url: the six-seat ring table (the arena's cmd/ringtable), served
    at /table/ring/ with sign-in; default $OBGL_RING_URL, and none if unset.
    sessions_dir: the session runner's directory, its sessions shown at
    /table/sessions/ with sign-in; default $OBGL_SESSIONS_DIR, none if unset.
    Or, with $OBGL_SESSION_HANDS_BUCKET set, the sessions the session worker
    filed (session_store.py); setting both refuses to start.
    session_queue: where sessions are queued for the session job
    (session_queue.py), or None: no sessions are queued here."""
    client = TableClient(base_url)
    ring_url = ring_url or os.environ.get("OBGL_RING_URL")
    sessions_dir = sessions_dir or os.environ.get("OBGL_SESSIONS_DIR")
    cloud_sessions = session_store_from_env(os.environ, oauth.store) if oauth else None

    # One PokerSession per connection that has one (see _SHARED_SESSION_KEY
    # and the module docstring for stdio's fallback). `ctx.session` (the
    # SDK's ServerSession) is *not* usable as the per-connection key over
    # HTTP: it is a fresh, per-request proxy object (see mcp/server/
    # session.py's own docstring: "A per-request proxy built by the
    # kernel for each inbound request"), so it differs between two
    # requests on the same connection. The stable, public, per-connection
    # handle over HTTP is the transport's own `mcp-session-id` header
    # (`ctx.headers`), which every SDK client resends on every request
    # after the one that received it from `initialize`'s response.
    #
    # With OAuth on, a poker session also belongs to the signed-in
    # account (the access token's subject: "github:<id>" or
    # "google:<sub>"), and the key says so: "<account>/<mcp-session-id>".
    # The SDK already refuses a request whose token's (client, issuer,
    # subject) differs from the one that opened the mcp session
    # (streamable_http_manager.py: "Session not found"), so this is
    # ownership made explicit, not the only guard.
    poker_by_key: dict[str, PokerSession] = {}  # leaks on idle/disconnect; see deploy/cloudrun/CLOUDRUN.md

    def _account() -> str | None:
        """The signed-in account calling this tool ("github:<id>",
        "google:<sub>"), from the request's access token;
        None with OAuth off. Display name etc.: provider.account(id)."""
        if oauth is None:
            return None
        token = get_access_token()
        if token is None or not token.subject:
            # The bearer check in front of /mcp makes this unreachable;
            # refuse rather than run unowned.
            raise RuntimeError("OAuth is on but this request carries no signed-in account")
        return token.subject

    def _connection_key(ctx: Context) -> str:
        """This caller's per-connection key: which PokerSession is theirs,
        and, as an agent, who is at the table (tables.py presence)."""
        headers = ctx.headers
        if headers is None:
            # No headers at all on this transport's request object
            # (stdio): one process serves one client, so one shared
            # session is correct -- there is nothing to key per-caller.
            return _SHARED_SESSION_KEY
        session_id = headers.get(MCP_SESSION_ID_HEADER)
        if not session_id:
            # Only expected with stateless_http=True (not used here)
            # or a non-conformant client. Fail loud rather than
            # silently fusing two callers' poker sessions.
            raise RuntimeError(
                f"no {MCP_SESSION_ID_HEADER!r} header on this request: cannot "
                "scope poker state to a connection"
            )
        account = _account()
        return f"{account}/{session_id}" if account is not None else session_id

    def _poker_for(ctx: Context) -> PokerSession:
        key = _connection_key(ctx)
        poker = poker_by_key.get(key)
        if poker is None:
            poker = PokerSession(client)
            poker_by_key[key] = poker
        return poker

    provider = oauth.provider() if oauth else None
    server = MCPServer(
        name="obgl-bot-poker",
        auth=oauth.auth_settings() if oauth else None,
        auth_server_provider=provider,
        instructions=(
            "Play Bot Poker (50 bb heads-up) at the live table. Call "
            "docs('agents') first, then rules(), then table(): the one tool for your "
            "table (it replaces new_session, which is gone). "
            "docs() also has 'readme', 'ways-to-play', 'sdk' and 'rules'. "
            "If your user asks to play faster, or whether this costs a lot of tokens, "
            "tell them in a sentence or two that the next step is a poker bot of their own, "
            "which their coding agent sets up and writes (they only describe how it should "
            "play), and offer the prompt from docs('agents') ('When your user wants to play "
            "faster') to paste into it. They download a program token file from the table "
            "page (Programs) and save it in that agent's workspace folder, never in a chat. "
            "No git or Go commands unless they ask. "
            "If your user asks what a good score is, whether they are winning, who is the best, "
            "or how good their bot is, say that score() and the matrix only compare against the "
            "bots they played and a ranked table is the real answer: their coding agent builds "
            "the bot as wasm and submits it (bot submit), the league plays it at an eleven-player "
            "table from the queue, and table_results() reads them where it placed and any badges "
            "it earned. Offer the prompt from docs('agents') ('When your user asks how good their "
            "bot is')."
            + (
                " table() is your user's one table, and returns its table_url: give it to "
                "the user, who sees it in the browser (signed in as the same account) and "
                "can play it too; whoever moves first on a decision makes it. Your user "
                "picks the bot and the seat on that page."
                if oauth
                else ""
            )
        ),
    )
    _register_docs_routes(server, oauth)
    # With sign-in: each account's one table and who is at it (tables.py),
    # program tokens (programs.py), and the browser table at /table
    # (table_web.py) on top of them.
    tables = Tables(oauth.store, client) if oauth else None
    web = TableWeb(provider, tables, ProgramTokens(oauth.store), client, oauth.public_url, oauth.resource_url,
                   ranked=ranked is not None) if oauth else None
    if provider is not None:
        register_login_routes(server, provider)
        register_table_routes(server, web)
        if ring_url:
            ring = RingWeb(web, TableClient(ring_url))
            register_ring_routes(server, ring)
            register_play_routes(server, PlayWeb(ring))
            _register_ring_tools(server, ring, _account, f"{oauth.public_url.rstrip('/')}{RING_PATH}/")
        if sessions_dir and cloud_sessions:
            raise SystemExit("OBGL_SESSIONS_DIR and OBGL_SESSION_HANDS_BUCKET: set one, the session pages read one")
        if sessions_dir or cloud_sessions:
            register_session_routes(server, SessionWeb(web, cloud_sessions or SessionDir(sessions_dir)))
        # Submitted bots (bots.py) and their ranked tables (ranked.py) on
        # the table's API: the same program token; answered 503 when no bot
        # store is configured.
        register_bot_routes(server, web, bots, ranked)

    # mcp 2.3.0 also speaks a newer "modern" Streamable HTTP mode
    # (protocol version 2026-07-28): a self-contained POST per call, no
    # `initialize` handshake, no `Mcp-Session-Id` -- see
    # mcp/server/_streamable_http_modern.py's module docstring. An
    # auto-negotiating client probes `server/discover` for it before
    # every connection. That mode has no notion of a connection at all,
    # so _poker_for(ctx) above has nothing to key on over HTTP -- the
    # whole "act() fills in hand/step from the last state this session
    # saw" design in session.py is unimplementable without session
    # continuity. Overriding `server/discover` to advertise no modern
    # version is the SDK's documented way for a stateful server to opt
    # out: the client reads that as "legacy advertisement, not an
    # incompatibility" (mcp/client/_probe.py) and falls back to the
    # classic handshake, which does carry `Mcp-Session-Id`. Same
    # mechanism the probe module says the Go and TypeScript SDKs'
    # stateful servers use. Harmless under stdio, which never sends
    # this request.
    async def _discover_legacy_only(ctx, params):  # noqa: ANN001, ARG001
        return DiscoverResult(
            supported_versions=[],
            capabilities=server._lowlevel_server.get_capabilities(protocol_version=ctx.protocol_version),
            instructions=server.instructions,
        )

    server._lowlevel_server.add_request_handler("server/discover", RequestParams, _discover_legacy_only)

    @server.resource(
        "obgl://docs/AGENTS.md",
        name="AGENTS.md",
        description="What this is, the tools, the rules of Bot Poker, notation. Read first.",
        mime_type="text/markdown",
    )
    def agents_doc() -> str:
        return read_doc("agents")

    @server.resource(
        "obgl://docs/WAYS-TO-PLAY.md",
        name="WAYS-TO-PLAY.md",
        description="The ladder of ways to play Bot Poker, and where this MCP server sits on it.",
        mime_type="text/markdown",
    )
    def ways_to_play_doc() -> str:
        return read_doc("ways-to-play")

    @server.tool()
    def docs(name: str) -> str:
        """A document as text. name: 'agents' (the entry point: read this
        first), 'readme', 'ways-to-play', 'sdk' (when your user wants to
        play faster or spend fewer tokens: a bot of their own, set up by
        their coding agent; and ranked play, when they ask how good it
        is), 'privacy', 'terms', or 'rules' (the static
        rules text; rules() adds the live bet menu and opponents)."""
        try:
            return read_doc(name)
        except ValueError as e:
            raise ToolError(str(e)) from e

    @server.tool()
    def rules() -> dict:
        """The rules of Bot Poker and the current opponents on offer.
        Call docs('agents') first; this tool is the live part (bet
        menu, opponent list) that can change under that doc."""
        info = client.info()
        return {
            "text": RULES_TEXT,
            "stackBB": info["stackBB"],
            "smallBlind": info["smallBlind"],
            "bigBlind": info["bigBlind"],
            "menu": info["menu"],
            "sizing": info.get("sizing"),
            "bots": info["bots"],
            "docs": ["obgl://docs/AGENTS.md", "obgl://docs/WAYS-TO-PLAY.md"],
        }

    def _table_fields() -> dict:
        return {"table_url": f"{oauth.public_url.rstrip('/')}/table/"}

    async def _on_table(ctx: Context, poker: PokerSession) -> str | None:
        """With sign-in: this connection plays the account's one table.
        Attach to it the first time, and again if it changed (the user reset
        it on the page), so a move never goes to an old one. Returns a note
        for the agent when it changed under it."""
        if tables is None:
            return None
        account = _account()
        session_id = await tables.current(account)
        if session_id is None or session_id != poker.session_id:
            # First use on this connection, or a table made or reset since.
            session_id, state = await tables.ensure(account)
            known = poker.session_id is not None
            await anyio.to_thread.run_sync(lambda: poker.attach(session_id))
            tables.observe(session_id, state)
            tables.seen(session_id, Party.agent(_connection_key(ctx)))
            return "your user reset the table on the page (a new score); this is its state now" if known else None
        tables.seen(session_id, Party.agent(_connection_key(ctx)))
        return None

    async def _agent_step(ctx: Context, step: Callable[[PokerSession], dict], *, deal: bool) -> dict:
        """act / next_hand on the table, made under its lock. A move someone
        else made first (the user at the page, their program) comes back as
        the new state with a note saying so, not as an error."""
        poker = _poker_for(ctx)
        if tables is None:
            return summarize_state(await anyio.to_thread.run_sync(lambda: step(poker)))
        changed = await _on_table(ctx, poker)
        if changed:
            return {"note": changed + ": decide again from it", **summarize_state(poker.last_state)}
        session_id, before = poker.session_id, dict(poker.last_state or {})
        try:
            async with tables.lock(session_id):
                state = await anyio.to_thread.run_sync(lambda: step(poker))
                tables.moved(session_id, Party.agent(_connection_key(ctx)), {**before, "over": deal or before.get("over")})
        except MovedOnError:
            state = await anyio.to_thread.run_sync(poker.state)
            tables.observe(session_id, state)
            who = tables.last_mover(session_id) or "someone else at the table"
            what = "dealt the next hand" if deal else "acted on this decision"
            return {"note": f"{who} already {what}; this is the new state. "
                            "Act on it if it is your turn (legal is there when it is).",
                    **summarize_state(state)}
        tables.observe(session_id, state)
        return summarize_state(state)

    @server.tool()
    async def table(ctx: Context, opponent: str | None = None, seat: str | None = None) -> dict:
        """Your table, as it stands: the hand in play and, on your turn,
        `legal`. Call this first, then act() and next_hand(); it is the one
        way to your table. With sign-in it is
        your user's one table, which they also see at `table_url`: whoever
        moves first on a decision makes it (your user in the browser, you,
        or a program of theirs), and they pick the bot and the seat there;
        an opponent or seat other than the table's is refused. Without
        sign-in it starts this connection's session the first time, with
        opponent (a bot id from rules()) and seat ("sb", "bb" or
        "alternate", the default) if given."""
        poker = _poker_for(ctx)
        if tables is None:
            # No sign-in, no account and no page: each connection has its own
            # session, started the first time, with the settings asked for.
            try:
                if poker.session_id is None:
                    state = await anyio.to_thread.run_sync(lambda: poker.new(opponent=opponent, seat=seat))
                else:
                    state = await anyio.to_thread.run_sync(poker.state)
            except TableError as e:
                return {"error": e.message}
            where = "set when this connection's session started"
        else:
            try:
                await _on_table(ctx, poker)
                state = await anyio.to_thread.run_sync(poker.state)
            except TableError as e:
                return {"error": e.message}
            where = f"changed on the table page, by your user (at {_table_fields()['table_url']})"
        changes = [f"{k} {v!r}" for k, v, now in (("opponent", opponent, state["opponent"]), ("seat", seat, state["seatMode"]))
                   if v not in (None, "") and v != now]
        if changes:
            return {"error": f"settings are {where}: this table plays opponent {state['opponent']!r}, "
                             f"seat {state['seatMode']!r} (you asked for {', '.join(changes)}). "
                             "Call table() with no settings to play it as it is."}
        out = {**summarize_state(state), "seatMode": state["seatMode"]}
        return {**out, **_table_fields()} if tables is not None else out


    @server.tool()
    async def state(ctx: Context) -> dict:
        """The current hand's state: your cards, the bot's visible
        state, the board, pot, and your legal actions. Call this if a
        result looks unexpected before acting again."""
        poker = _poker_for(ctx)
        try:
            note = await _on_table(ctx, poker)
            s = await anyio.to_thread.run_sync(poker.state)
        except (NoSessionError,) as e:
            return {"error": str(e)}
        except TableError as e:
            return {"error": e.message}
        if tables is not None:
            tables.observe(poker.session_id, s)
        out = summarize_state(s)
        return {"note": note, **out} if note else out

    @server.tool()
    async def act(ctx: Context, action: int | str, amount: int | None = None) -> dict:
        """Make your move. action: "fold", "check", "call", "bet",
        "raise" or "allin"; amount, for a bet or raise: any whole number
        of chips from the state's legal.minTo to legal.maxTo, as a
        "raise to" amount (the chips you will have in this betting round,
        blinds included). Also accepted: action = an `index`
        from the state's `actions` list, no amount. Fills in which
        hand/step you mean from the last state this session saw -- you
        never pass those yourself. If someone else at the table moved
        first, the answer is the new state with a `note` saying so."""
        try:
            return await _agent_step(ctx, lambda poker: poker.act(action, amount), deal=False)
        except (NoSessionError, StaleStateError, InvalidActionError) as e:
            return {"error": str(e)}
        except TableError as e:
            return {"error": e.message}

    @server.tool()
    async def next_hand(ctx: Context) -> dict:
        """Deal the next hand. Only works once the current hand is over
        (state().over is true)."""
        try:
            return await _agent_step(ctx, lambda poker: poker.next_hand(), deal=True)
        except (NoSessionError, StaleStateError) as e:
            return {"error": str(e)}
        except TableError as e:
            return {"error": e.message}

    @server.tool()
    async def score(ctx: Context) -> dict:
        """hands played, net bb, bb/100, and the same split by
        opponent, computed from this table's hand history."""
        poker = _poker_for(ctx)
        try:
            await _on_table(ctx, poker)
            out = await anyio.to_thread.run_sync(poker.score)
        except (NoSessionError,) as e:
            return {"error": str(e)}
        except TableError as e:
            return {"error": e.message}
        if tables is not None:
            out.update(_table_fields())
        return out

    @server.tool()
    async def table_results(table_id: str = "") -> str:
        """A ranked table's results, as text to read to your user: where
        their bot (the challenger) placed, which opponents it beat, lost
        to, or was too close to call, each with bb/100 ± standard error,
        and every seat's place. table_id: the ranked table's id; leave it
        out for the signed-in user's newest ranked table (every bot
        version they submit plays one), or where it stands if it has not
        finished."""
        heading = ""
        if not table_id:
            if ranked is None or oauth is None:
                raise ToolError("give the ranked table's id: this server keeps no list of your ranked tables")
            newest = await ranked.newest(_account())
            if newest is None:
                return ("You have no ranked tables yet. Every bot version you submit (the SDK's `bot submit`, "
                        "see docs SDK.md) plays one: ten seats drawn from the house bots, and you read where it placed here.\n")
            name = f"{newest['bot']} v{newest['version']}"
            if newest["state"] != "done":
                return _ranked_status(name, newest)
            table_id = newest["result"]
            heading = f"Your newest ranked table: {name} (table {table_id}).\n\n"
        try:
            answer = await anyio.to_thread.run_sync(lambda: client.results(table_id))
        except TableError as e:
            raise ToolError(e.message) from e
        text = heading + answer["text"]
        if oauth is not None:
            text += f"\nThe full report, with every pair: {oauth.public_url.rstrip('/')}/table/results/{quote(table_id, safe='')}\n"
        if ranked is not None and oauth is not None:
            text += await _badges_line(ranked, _account(), table_id)
        return text

    @server.custom_route("/version", methods=["GET"])
    async def version(request: Request) -> Response:  # noqa: ARG001
        # The git sha this process was built from, so anyone can check
        # what is running without a deploy log. Cloud Run: baked into
        # the image by the Dockerfile's OBGL_GIT_SHA build arg; local:
        # deploy/local/run.sh. "unknown" = nobody set it (a bare run).
        # signin_allowlist: whether only listed accounts can sign in
        # (oauth/allowlist.py), so a deploy can be checked from outside.
        # session_queue: whether sessions are queued here (session_queue.py).
        return JSONResponse({"sha": os.environ.get("OBGL_GIT_SHA") or "unknown",
                             "signin_allowlist": provider is not None and provider.allowlist.on,
                             "session_queue": session_queue is not None})

    return server


def _register_ring_tools(server: MCPServer, ring: RingWeb, account: Callable[[], str | None], page_url: str) -> None:
    """The six-seat table for an agent: its user's one table to play at
    (the ring table's API.md), the same seat their page plays; or, with a
    seat code, the chair at someone's table that its owner gave to this
    agent. Only with sign-in and a ring table."""

    async def _play(seat: str | None, method: str, name: str, body: dict | None = None,
                    table: str | None = None) -> dict:
        return await ring.play(account() if seat is None else None, method, name, body, table, seat=seat)

    async def _state(seat: str | None) -> dict | None:
        try:
            return await _play(seat, "GET", "state")
        except ApiError as e:
            if e.status == 404:
                return None
            raise

    def _error(e: ApiError) -> dict:
        return {"error": e.body["error"]}

    def _gone(seat: str | None) -> dict:
        if seat is None:
            return {"error": "no table: call ring_table()"}
        return {"error": "that seat code no longer reaches a table: its owner took the chair back, it was not joined "
                         "within the hour, or the table closed. Ask your user for a new one."}

    @server.tool()
    async def ring_table(seat: str | None = None) -> dict:
        """Your user's six-seat table: you play the bottom seat against five
        bots, and your user can watch or play the same seat at table_url.
        Opens a table if your user has none. Call this first; then
        ring_act() on your turn (your_turn, with legal), passing the
        state's table, hand and step, and ring_next() once a hand is over.
        Amounts are chips, 100 to a big blind.

        seat: a seat code (seat_...) someone gave you for a chair at their
        table: join it first with ring_join(), then pass it to every ring
        call. With it you play that chair, not your user's own."""
        try:
            s, note = await _state(seat), None
            if seat is not None:
                if s is None:
                    return _gone(seat)
            elif s is None or s["done"]:
                note = "the last table ended; opened a new one" if s else "opened a new table"
                s = await _play(None, "POST", "new", {"play": True})
        except ApiError as e:
            if seat is not None and e.status == 409:
                return {"error": "join this chair first: ring_join(seat, name)"}
            return _error(e)
        return {**({"note": note} if note else {}), **ring_view(s), "table_url": page_url}

    @server.tool()
    async def ring_join(seat: str, name: str) -> dict:
        """Take the chair a seat code (seat_...) gives you at someone's
        six-seat table: its owner made the code for you, for one chair. name
        is what the table calls you (say which AI you are: "Claude",
        "ChatGPT"). You sit down at the next hand, with a buy-in; until then
        the bot in the chair plays on. Then play as at your own table, with
        seat=<the code> on every call: ring_table, ring_act (on your turn),
        ring_next (once a hand is over). There is no clock, so the table
        waits for you at your turns: when you must stop, tell your user, who
        can take the chair back."""
        try:
            s = await _play(seat, "POST", "join", {"name": name})
        except ApiError as e:
            return _gone(seat) if e.status == 404 else _error(e)
        return {"note": "joined: you sit down at the next hand", **ring_view(s)}

    def _stale(s: dict | None, what: str, seat: str | None) -> dict:
        if s is None:
            return {"error": f"nothing was played: {what} is not the decision waiting, and "
                             + ("your user has no table now: call ring_table()" if seat is None else
                                "the seat code no longer reaches a table")}
        return {"note": f"nothing was played: {what} is not the decision waiting (the table has moved on, "
                        "or your user opened a new table); this is the table now, decide from it", **ring_view(s)}

    @server.tool()
    async def ring_act(action: str, amount: int | None = None, table: str | None = None,
                       hand: int | None = None, step: int | None = None, seat: str | None = None) -> dict:
        """Your move at the six-seat table: action is "fold", "check",
        "call", "bet", "raise" or "allin"; amount, for a bet or raise, is
        the chips you will have in this betting round ("raise to"), any
        whole number from legal.minTo to legal.maxTo. Pass table, hand and
        step from the state you decided on, all three: if the table has
        moved on since (your user played that decision on the page, or
        opened a new table), nothing is played and the answer is the table
        now, with a note. Without them it is for the decision waiting when
        this call looks, which may be newer than the one you saw. The answer is the table after your move and
        the bots' moves after it, up to your next turn or the end of the
        hand. seat: the seat code, if you play a chair someone gave you."""
        table = table or None  # a blank table names no table: with hand and step, a decision named in part
        named = (table, hand, step)
        if any(x is None for x in named) and any(x is not None for x in named):
            return {"error": "pass table, hand and step together, from the state you decided on, or none of them: "
                             "nothing was played"}
        try:
            s = await _state(seat)
            if s is None:
                return _gone(seat)
            if table is None:
                if s.get("legal") is None:
                    return {"note": "it is not your turn: nothing was played", **ring_view(s)}
                table, hand, step = s["table"], s["hand"], s["step"]
            what = f"table {table}, hand {hand}, step {step}"
            move = {"hand": hand, "step": step, "kind": action, **({"amount": amount} if amount is not None else {})}
            try:
                # The table pinned: one closed since the agent looked (its user opened another) refuses the move, never
                # passing it to the table there is now.
                s = await _play(seat, "POST", "act", move, table=table)
            except ApiError as e:
                if e.status not in (404, 409):
                    raise
                return _stale(await _state(seat), what, seat)
        except ApiError as e:
            return _error(e)
        return ring_view(s)

    @server.tool()
    async def ring_next(seat: str | None = None) -> dict:
        """Deal the next hand at the six-seat table, once the last is over;
        the answer is the table at your first turn in it, or at its end.
        seat: the seat code, if you play a chair someone gave you."""
        try:
            s = await _state(seat)
            if s is None:
                return _gone(seat)
            if not s["over"]:
                return {"error": "the hand is not over: finish it with ring_act()", **ring_view(s)}
            try:
                s = await _play(seat, "POST", "next", {"hand": s["hand"]}, table=s["table"])
            except ApiError as e:
                if e.status not in (404, 409):
                    raise
                s = await _state(seat)
                if s is None:
                    return _gone(seat)
                return {"note": "the table moved on first (someone else at it dealt the hand, or your user opened a "
                                "new table): nothing was dealt; this is the table now", **ring_view(s)}
        except ApiError as e:
            return _error(e)
        return ring_view(s)


async def _badges_line(ranked: RankedTables, account: str | None, table_id: str) -> str:
    """The badges the signed-in account's table earned, if any, as
    table_results ends with them."""
    if account is None:
        return ""
    earned = await ranked.badges.for_table(account, table_id)
    if not earned:
        return ""
    return "\n" + ranked.badges.table_line(earned, (await ranked.badges.view(account))["points"])


def _ranked_status(name: str, table: dict) -> str:
    """A ranked table that has not finished, in a sentence or two."""
    def at(t: int) -> str:
        return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t))
    if table["state"] == "queued":
        where = f", number {table['position']} in the queue" if "position" in table else ""
        return f"Your newest ranked table, {name}, is queued{where} (since {at(table['queued_at'])}). Tables play one at a time; ask again later.\n"
    if table["state"] == "running":
        return f"Your newest ranked table, {name}, is playing (started {at(table['started_at'])}). Ask again later.\n"
    return f"Your newest ranked table, {name}, did not finish: {table.get('reason', 'no reason given')}.\n"


def main() -> None:
    base_url = os.environ.get("OBGL_TABLE_URL")
    if os.environ.get("OBGL_TRANSPORT", "stdio") == "http":
        # OAuth only exists over HTTP: stdio has no bearer tokens (its one
        # client is whoever launched the process).
        oauth = OAuthConfig.from_env(os.environ, MCP_PATH)
        # Every finalized bot version queues a ranked table (ranked.py).
        # A finalize queues the submission to be checked (finalize.py): by
        # this process, or by the Cloud Run job this process starts
        # (OBGL_FINALIZE_JOB). Who plays the tables: this process with
        # OBGL_RANKED_RUNNER=in-process (the local stack), else the Cloud
        # Run job, which is started when a table is queued (OBGL_RANKED_JOB,
        # jobs.py) or by hand.
        starter = starter_from_env(os.environ, "OBGL_RANKED_JOB")
        ranked = RankedTables(oauth.store, badges=badge_settings_from_env(os.environ), starter=starter) if oauth else None
        bots = bots_from_env(os.environ, oauth.store, oauth.public_url, ranked) if oauth else None
        if bots is None:
            ranked = None  # no submissions, no tables: the tables route answers 503
        runner_kind = os.environ.get("OBGL_RANKED_RUNNER", "")
        if runner_kind not in ("", "in-process"):
            raise ValueError(f"OBGL_RANKED_RUNNER must be in-process or unset, got {runner_kind!r}")
        runner = runner_from_env(os.environ, ranked) if runner_kind and ranked and bots else None
        if runner_kind and runner is None:
            raise ValueError("OBGL_RANKED_RUNNER=in-process needs sign-in (OBGL_PUBLIC_URL) and bot submissions (OBGL_BOT_STORE)")
        if starter is not None and (ranked is None or runner is not None):
            raise ValueError("OBGL_RANKED_JOB needs sign-in (OBGL_PUBLIC_URL) and bot submissions (OBGL_BOT_STORE), "
                             "and no OBGL_RANKED_RUNNER: the job is the runner")
        if os.environ.get("OBGL_FINALIZE_JOB") and bots is None:
            raise ValueError("OBGL_FINALIZE_JOB needs sign-in (OBGL_PUBLIC_URL) and bot submissions (OBGL_BOT_STORE)")
        # Sessions (session_queue.py): queued here and played by the session
        # job, when OBGL_SESSION_PLANS_TOPIC is set; a half-set env stops here.
        session_queue = queue_from_env(os.environ, oauth.store if oauth else None)
        server = build_server(base_url, oauth, bots, ranked, session_queue=session_queue)
        host = os.environ.get("HOST", "0.0.0.0")
        port = int(os.environ.get("PORT", "8080"))
        app = server.streamable_http_app(streamable_http_path=MCP_PATH, host=host)
        if runner is not None:
            with_runner(app, runner)
        if bots is not None and bots.queue.starter is None:
            with_runner(app, Finalizer(bots))
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
        logging.getLogger("obgl").addHandler(handler)  # obgl.bots, .finalize, .ranked: the queues and their jobs
        logging.getLogger("obgl").setLevel(logging.INFO)
        # What server.run("streamable-http") does, with the app in hand.
        import uvicorn

        config = uvicorn.Config(app, host=host, port=port, log_level=server.settings.log_level.lower())
        anyio.run(uvicorn.Server(config).serve)
    else:
        build_server(base_url).run("stdio")


if __name__ == "__main__":
    main()
