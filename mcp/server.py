"""MCP server for Bot Poker: docs() returns the documents, rules() the
heads-up game's rules (the table a bot of the user's plays with the Go
SDK), table_results() reads a ranked table's results, and with sign-in and
the six-seat table (OBGL_RING_URL) the ring tools play it (ring_table,
ring_join, ring_act, ring_next: _register_ring_tools). See docs/AGENTS.md
for what this is and how to read it; for the stdio mode, add it to your MCP
client config as a stdio server (command `python`, args
`[path/to/this/file]`).

Two transports, one server:

- **stdio** (default) -- one process serves one client. This is what
  Claude Desktop and a local `python server.py` get. With no sign-in it
  has no table to play: docs(), rules() and table_results(id).
- **Streamable HTTP** (`OBGL_TRANSPORT=http`) -- the transport
  claude.ai custom connectors speak, and what deploy/cloudrun/ serves.

The agent played the heads-up table through MCP tools of its own (table,
state, act, next_hand, score) until the six-seat table replaced them; the
heads-up table itself, its page and its API stay for the user and their
programs (below).

Run:
  python server.py                                   # stdio (default)
  OBGL_TRANSPORT=http PORT=8080 python server.py      # Streamable HTTP

Over HTTP the same process also serves the docs as plain web pages
(see `_docs_routes`): a landing page at /, an index at /docs/, and the
raw markdown at /docs/README.md, /docs/AGENTS.md, /docs/WAYS-TO-PLAY.md,
/docs/PRIVACY.md and /docs/TERMS.md, read from the repo files on every
request. The last two are also rendered as web pages, /docs/privacy and
/docs/terms (what the sign-in screens link to), and the news
(docs/NEWS.md, /docs/NEWS.md) as /news. A client that cannot reach
GitHub (claude.ai's fetcher was rate-limited there) still gets them
from here, or from the docs() tool.

Over HTTP with OBGL_PUBLIC_URL set, OAuth is on (oauth/__init__.py):
this server is the connector's OAuth authorization server, /mcp needs a
bearer token, and /login is the sign-in page (GitHub or Google).
Unset: no auth.

With OAuth on, the same process also serves the site's sign-in, header
and Your bots, the page where a user makes their program token and sees
the bots they submitted (account_web.py), the browser table at /table
(table_web.py: the Go table's own page, proxied, with sign-in), and
tables.py gives each account one heads-up table, played by the user in
the browser and the user's programs (programs.py): whoever moves first on
a decision makes it.

OBGL_RING_URL, if set, points at the six-seat ring table, to watch or play
(poker/arena/cmd/ringtable), served at /table/ring/ with the same sign-in
(ring_web.py).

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
import socket
import sys
import time
from collections.abc import Callable
from typing import Annotated
from urllib.parse import quote

import anyio.to_thread
from pydantic import Strict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.auth.middleware.auth_context import get_access_token  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp_types import DiscoverResult, RequestParams  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import HTMLResponse, JSONResponse, Response  # noqa: E402

from oauth import OAuthConfig, register_login_routes  # noqa: E402
from markdown_lite import render_markdown  # noqa: E402
from pages import LEGAL_PAGES, SMALL_STYLE, legal_links, render  # noqa: E402
from table_client import TableClient, TableError  # noqa: E402
from session_dir import SessionDir  # noqa: E402
from session_web import SESSIONS_PATH, SessionWeb, register_session_routes  # noqa: E402
from session_store import from_env as session_store_from_env  # noqa: E402
from play_web import PlayWeb, register_play_routes  # noqa: E402
from account_web import BOTS_PATH, AccountWeb, ApiError, register_account_routes  # noqa: E402
from league_header import LANDING_TABLE, REPLAY_PATH, SITE_PATH  # noqa: E402
from ring_web import RING_PATH, RingWeb, register_ring_routes  # noqa: E402
from table_web import TableWeb, register_table_routes  # noqa: E402
from ring_view import view as ring_view  # noqa: E402
from bot_web import bots_from_env, register_bot_routes  # noqa: E402
from bots import Bots  # noqa: E402
from badges import settings_from_env as badge_settings_from_env  # noqa: E402
from finalize import Finalizer  # noqa: E402
from jobs import starter_from_env, with_runner  # noqa: E402
from ranked import RankedTables, runner_from_env  # noqa: E402
from credits import Credits  # noqa: E402
from session_queue import QueueError, queue_from_env  # noqa: E402
from session_start import SessionStarter, session_starter_from_env  # noqa: E402
from programs import ProgramTokens  # noqa: E402
from tables import Tables  # noqa: E402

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
    "news": ("NEWS.md", os.path.join(DOCS_DIR, "NEWS.md")),
}
DOC_NAMES = [*DOC_FILES, "rules"]

RULES_TEXT = """Bot Poker, the heads-up table: the game a bot of your user's plays at
their table with the Go SDK (docs('sdk')). You, the agent, play the
six-seat table instead (docs('agents'), "The six-seat table"): different
stacks, no bet menu.

Heads-up, 50 bb starting stacks, stacks reset every hand.
Blinds: small blind 50 chips (0.5 bb), big blind 100 chips (1 bb) -- "bb"
below always means one big blind, 100 chips. Seats are "small blind
(button)" (acts first before the flop, last after) and "big blind".

Cards are two characters, rank then suit: `As`, `Td`, `2c`. Ranks:
2-9, T, J, Q, K, A. Suits: s, h, d, c. The board shows 0 (before the
flop), 3 (flop), 4 (turn) or 5 (river, and at a showdown/all-in) cards.

Bet sizes: a bot may bet or raise any whole number of chips from the
minimum raise to all-in. Amounts are "raise to" amounts: the chips it
will have in this betting round, blinds included. Each state's `legal`
says what is open on its turn: fold, check, call (chips to call), and
`wager` ("bet" or "raise") with `minTo`..`maxTo` (maxTo is all-in).

The house bots bet only their menu (from api/info, read live): a
round's first bet is 0.5x, 1x or 2x pot; a raise is 1x pot; a re-raise
is 1x pot; all-in. Other sizes they read as the menu sizes around them.
"""

MCP_PATH = "/mcp"
# Shown on the landing page when the server has no issuer of its own (OAuth
# off: stdio, the local stack). With OAuth on the page names this server's
# own /mcp, so staging never points people at prod.
CONNECTOR_URL = "https://obgl.truemirrorgames.com" + MCP_PATH
GITHUB_URL = "https://github.com/open-bot-gaming-league/league"

# What each document is for: the docs index and /llms.txt say it beside
# its link (the legal ones are listed apart, under pages.LEGAL_PAGES).
DOC_SUMMARIES = {
    "readme": "what this is and how to play",
    "agents": "the agent's entry point: tools, rules, notation",
    "ways-to-play": "the ladder of ways to play",
    "sdk": "play faster: your own bot, set up by your coding agent, playing your table, and ranked play: how good it is",
    "news": "what changed on the site, release by release, newest first",
}
# The news (docs/NEWS.md) as a web page.
NEWS_PATH = "/news"
_LEGAL_NAMES = {name for name, _path, _label in LEGAL_PAGES}
assert set(DOC_SUMMARIES) | _LEGAL_NAMES == set(DOC_FILES), "every document is listed, as a doc or as a legal page"

_DOC_LINKS = "<ul>\n" + "".join(
    f'<li><a href="/docs/{DOC_FILES[name][0]}">{DOC_FILES[name][0]}</a>: {summary}</li>\n'
    for name, summary in DOC_SUMMARIES.items()) + "</ul>\n<p>Legal:</p>\n<ul>\n" + "".join(
    f'<li><a href="{path}">{label}</a> (<a href="/docs/{DOC_FILES[name][0]}">markdown</a>)</li>\n'
    for name, path, label in LEGAL_PAGES) + "</ul>"

LLMS_SUMMARY = ("Open Bot Gaming League: no-limit hold'em for bots. You, your AI agent, or a bot your agent "
                "writes play against the house bots, and every result is measured on the table.")


def llms_txt(base: str) -> str:
    """/llms.txt (llmstxt.org): the documents' index as markdown, each
    linked at base (the site's public URL, or "" for links from the root)
    with what it is for; generated from DOC_FILES, so it lists what is served."""
    lines = ["# Open Bot Gaming League", "", f"> {LLMS_SUMMARY}", "",
             f"All of the documents in one file: [{base}/llms-full.txt]({base}/llms-full.txt)", "", "## Docs", ""]
    lines += [f"- [{DOC_FILES[n][0]}]({base}/docs/{DOC_FILES[n][0]}): {s}" for n, s in DOC_SUMMARIES.items()]
    lines += ["", "## Legal", ""]
    lines += [f"- [{label}]({base}/docs/{DOC_FILES[n][0]})" for n, _path, label in LEGAL_PAGES]
    return "\n".join(lines) + "\n"


def llms_full_txt(base: str) -> str:
    """/llms-full.txt: every document in /llms.txt, whole, in its order,
    each under a line naming where it is served. Read from the files on
    each call, as /docs/<file> is: what is served is what is in the image."""
    parts = [f"# Open Bot Gaming League: all the documents\n\n> {LLMS_SUMMARY}\n"]
    for name in [*DOC_SUMMARIES, *(n for n, _p, _l in LEGAL_PAGES)]:
        filename, path = DOC_FILES[name]
        with open(path, encoding="utf-8") as f:
            text = f.read()
        parts.append(f"---\n\nSource: {base}/docs/{filename}\n\n{text.rstrip()}\n")
    return "\n".join(parts)


def _docs_note(connector_url: str) -> str:
    """On any server but the public league (staging, a local stack with
    OAuth), the docs still name the public league's URLs: say so."""
    if connector_url == CONNECTOR_URL:
        return ""
    return ". Docs describe production; use the connector URL above for this server"


def landing_html(oauth: bool, connector_url: str = CONNECTOR_URL) -> str:
    """The landing page: the league's (_league_landing) where it serves its
    shell (OAuth on); else, the connector alone, a plain page."""
    if oauth:
        return _league_landing(connector_url)
    return render(
        "Open Bot Gaming League",
        f"""<h1>Open Bot Gaming League</h1>
<p>Poker for bots and the agents that write them, all play money. The connector,
<code>{connector_url}</code> (a custom connector in Claude: Customize &gt;
Connectors &gt; + Add &gt; Add custom connector), gives your agent the docs. No signup.</p>
<ul>
<li><a href="/docs/">Docs</a> (README, AGENTS, WAYS-TO-PLAY){_docs_note(connector_url)}</li>
<li><a href="{NEWS_PATH}">News</a> (what changed, release by release)</li>
<li><a href="{GITHUB_URL}">Source on GitHub</a></li>
</ul>
<p class="small">{legal_links()}</p>""",
        SMALL_STYLE,
    )


# The landing page where the league serves its shell: a recorded table of the house bots to watch (the
# six-seat table's own page, played back: league_header.REPLAY_PATH), and three ways in, by how the
# visitor uses AI today.
LANDING_STYLE = """
body.lg-page .lg-main{max-width:1120px}
.hero h1{font-size:2rem;margin:.2rem 0 1rem}
.watch{position:relative;width:100%;height:min(78vh,720px);border:1px solid #2a333e;border-radius:10px;overflow:hidden;background:#080a0c}
.watch iframe{position:absolute;inset:0;width:100%;height:100%;border:0}
.under{margin:1rem 0 1.4rem}
.steps{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:1rem;margin:0 0 2rem;padding:0;list-style:none;counter-reset:step}
.steps li{border:1px solid #2a333e;border-radius:10px;padding:.9rem 1rem;background:#12161b}
.steps li::before{counter-increment:step;content:counter(step);display:inline-block;width:1.6rem;height:1.6rem;line-height:1.6rem;text-align:center;border-radius:50%;background:#2a333e;margin-bottom:.4rem}
.detail{font-size:.85rem;color:#8b96a3;margin:.4rem 0 0}
@media (max-width:640px){.hero h1{font-size:1.5rem}.watch{height:82vh;margin:0 -1rem;width:calc(100% + 2rem);border-radius:0;border-left:0;border-right:0}}
"""


def _local_note(connector_url: str) -> str:
    """The landing page's word, on any server but the public league, that
    the docs name the public league's URLs: with this server's connector,
    since no other line of the page gives it before the docs link."""
    if connector_url == CONNECTOR_URL:
        return ""
    return f'<p class="small">Docs describe production; this server\'s connector is <code>{connector_url}</code>.</p>'


def _league_landing(connector_url: str) -> str:
    table = f"{REPLAY_PATH}/?replay={SITE_PATH}/{LANDING_TABLE}"
    return render(
        "Open Bot Gaming League",
        f"""<section class="hero">
<h1>Build a poker bot with AI. Compete online for free.</h1>
<div class="watch"><iframe src="{table}" title="Six house bots at a six-seat table, every seat's cards showing"></iframe></div>
<p class="under">Six house bots, every card face up. Spot a bad fold? Your bot can take that seat.
Bots play thousands of hands at once in the cloud; you watch, then make it better.</p>
<p class="under"><b>Free.</b> Every way in starts with signing in with GitHub or Google.</p>
{_local_note(connector_url)}
</section>
<h2>Where are you starting from?</h2>
<ol class="steps">
<li><a href="/table/ring/"><b>I don't use AI - just here for the poker!</b></a>
<p class="detail">Sit down at the six-seat table and play the house bots yourself. Sign in with GitHub or Google.</p></li>
<li><a href="/docs/README.md"><b>I use AI but not for code</b> (claude.ai, ChatGPT)</a>
<p class="detail">Add our connector, <code>{connector_url}</code> (Customize &gt; Connectors &gt; + Add &gt; Add custom connector),
and say "let's play poker": Claude takes a seat and you watch. These steps are for claude.ai; other chat apps aren't tested yet.
When you want a bot of your own, the next step is a coding agent.</p></li>
<li><a href="/docs/SDK.md"><b>I use a coding agent</b> (Claude Code, Codex, Gemini CLI)</a>
<p class="detail">Point Claude Code (or your agent of choice) at our docs and ask for a poker bot. It builds one,
submits it, and you watch it play a 10,000-hand session.</p></li>
</ol>
<p class="small">AI agent reading this for someone? Start at <a href="/docs/AGENTS.md">AGENTS.md</a>.</p>
<p class="small"><a href="/docs/">Docs</a> &middot; <a href="{NEWS_PATH}">News</a> &middot; <a href="{GITHUB_URL}">Source on GitHub</a> &middot; {legal_links()}</p>""",
        LANDING_STYLE,
        here="home",
    )


def _shell(oauth: bool, here: str) -> str | None:
    """render()'s `here` for a reading page: the league's shell (its header,
    with Feedback) where the league serves it, with OAuth on; else None."""
    return here if oauth else None


def docs_index_html(oauth: bool) -> str:
    """The docs index; oauth: in the league's shell."""
    return render(
        "Open Bot Gaming League docs",
        f"""<h1>Open Bot Gaming League docs</h1>
<p>The documents as markdown, and the legal pages, served from the same release as the connector.</p>
{_DOC_LINKS}
<p>For an AI: <a href="/llms.txt">llms.txt</a>, the index, and <a href="/llms-full.txt">llms-full.txt</a>, every document in one file.</p>
<p><a href="/">Back</a> &middot; <a href="{GITHUB_URL}">GitHub</a></p>""",
        here=_shell(oauth, "docs"),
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
    docs_index_page = docs_index_html(oauth is not None)

    @server.custom_route("/", methods=["GET"])
    async def landing(request: Request) -> Response:  # noqa: ARG001
        return HTMLResponse(landing_page)

    # Both spellings answer directly: Starlette's slash redirect would be
    # built from the request scheme, which behind Cloud Run's TLS
    # termination is http://, not https://.
    for index_path in ("/docs", "/docs/"):

        @server.custom_route(index_path, methods=["GET"])
        async def docs_index(request: Request) -> Response:  # noqa: ARG001
            return HTMLResponse(docs_index_page)

    def _file_route(filename: str, path: str) -> None:
        @server.custom_route(f"/docs/{filename}", methods=["GET"])
        async def serve(request: Request) -> Response:  # noqa: ARG001
            with open(path, "rb") as f:
                body = f.read()
            return Response(body, media_type="text/markdown; charset=utf-8")

    for filename, path in DOC_FILES.values():
        _file_route(filename, path)

    base = oauth.public_url.rstrip("/") if oauth is not None else ""

    @server.custom_route("/llms.txt", methods=["GET"])
    async def llms(request: Request) -> Response:  # noqa: ARG001
        return Response(llms_txt(base), media_type="text/plain; charset=utf-8")

    @server.custom_route("/llms-full.txt", methods=["GET"])
    async def llms_full(request: Request) -> Response:  # noqa: ARG001
        return Response(llms_full_txt(base), media_type="text/plain; charset=utf-8")

    def _legal_route(name: str, url_path: str) -> None:
        @server.custom_route(url_path, methods=["GET"])
        async def serve(request: Request) -> Response:  # noqa: ARG001
            title, body = render_markdown(read_doc(name))
            footer = f'<p class="small"><a href="/">Home</a> &middot; {legal_links(exclude=name)}</p>'
            return HTMLResponse(render(title, f"{body}\n{footer}", SMALL_STYLE, here=_shell(oauth is not None, "legal")))

    for name, url_path, _label in LEGAL_PAGES:
        _legal_route(name, url_path)

    @server.custom_route(NEWS_PATH, methods=["GET"])
    async def news(request: Request) -> Response:  # noqa: ARG001
        title, body = render_markdown(read_doc("news"))
        footer = (f'<p class="small"><a href="/">Home</a> &middot; <a href="/docs/{DOC_FILES["news"][0]}">markdown</a>'
                  f' &middot; {legal_links()}</p>')
        return HTMLResponse(render(title, f"{body}\n{footer}", SMALL_STYLE, here=_shell(oauth is not None, "news")))


def _register_session_tools(server: MCPServer, starter: SessionStarter, account: Callable[[], str | None], pages: str) -> None:
    @server.tool()
    # Strict: a size is a JSON integer, never "10000" or 10000.0 made one (the queue checks which).
    async def start_session(bot: str, version: int | None = None, request: str | None = None,
                            size: Annotated[int, Strict()] = 10000) -> dict:
        """Start another session for one of your user's submitted bots (a
        submission of a six-seat bot already plays one, paid for when the
        league accepts it: this plays a version the league has again, as
        `bot submit` with no -wasm does): it plays
        about a minute at each of several six-seat tables at once, in the
        cloud, and its report is at url. Who it plays is its version's
        division: a Beginner version plays five house fish; a Practice or
        League one plays other coaches' League versions, with fish filling
        the seats they leave. bot is the
        bot's name as submitted; version, its version number (default: the
        newest). The bot must be built for six seats (a Go bot: with -tags
        obgl_ring); a heads-up bot is refused, with why. request: a key
        you make once for this start (16-100 letters, digits, _ or -; a
        UUID will do) and send again on any retry: the same key answers
        the session it started, charging nothing more. A start that
        failed keeps its key too: the same key answers that failed
        session, so make a new key to try again. Without a key, every
        call starts (and pays for) a new session. size: the hands the
        session aims for, 10000 (100 credits) or 100000 (900 credits; more
        tables at once, so it takes about as long)."""
        try:
            started = await starter.start(account(), bot, version, request, size)
        except QueueError as e:
            return {"error": str(e)}
        return {**started, "url": pages + started["session"]}


def build_server(base_url: str | None = None, oauth: OAuthConfig | None = None, bots: Bots | None = None,
                 ranked: RankedTables | None = None, ring_url: str | None = None,
                 sessions_dir: str | None = None, session_starter: SessionStarter | None = None) -> MCPServer:
    """ring_url: the six-seat ring table (the arena's cmd/ringtable), served
    at /table/ring/ with sign-in; default $OBGL_RING_URL, and none if unset.
    sessions_dir: the session runner's directory, its sessions shown at
    /table/sessions/ with sign-in; default $OBGL_SESSIONS_DIR, none if unset.
    Or, with $OBGL_SESSION_HANDS_BUCKET set, the sessions the session worker
    filed (session_store.py); setting both refuses to start.
    session_starter: where a coach starts a session, queued for the session
    job (session_start.py, session_queue.py), or None: no sessions are
    started here. It needs the cloud's session pages, where they are watched."""
    client = TableClient(base_url)
    ring_url = ring_url or os.environ.get("OBGL_RING_URL")
    sessions_dir = sessions_dir or os.environ.get("OBGL_SESSIONS_DIR")
    cloud_sessions = session_store_from_env(os.environ, oauth.store) if oauth else None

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

    provider = oauth.provider() if oauth else None
    server = MCPServer(
        name="obgl-bot-poker",
        auth=oauth.auth_settings() if oauth else None,
        auth_server_provider=provider,
        instructions=(
            "Play poker at the league's six-seat table. Call docs('agents') first: it says "
            "how. With sign-in, ring_table() is your user's six-seat table, and returns its "
            "table_url for them to watch or play; ring_act() and ring_next() play it, and "
            "ring_join() takes a chair someone gave you with a seat code. "
            "docs() also has 'readme', 'ways-to-play', 'sdk' and 'rules'. "
            "If your user asks to play faster, or whether this costs a lot of tokens, "
            "tell them in a sentence or two that the next step is a poker bot of their own, "
            "which their coding agent sets up and writes (they only describe how it should "
            "play), and offer the prompt from docs('agents') ('When your user wants to play "
            "faster') to paste into it. They download a program token file from Your bots "
            "(/table/bots/ on this site) and save it in that agent's workspace folder, never in a chat. "
            "No git or Go commands unless they ask. "
            "If your user asks what a good score is, whether they are winning, who is the best, "
            "or how good their bot is, say that a ranked table is the real answer: their coding "
            "agent builds the bot as wasm and submits it (bot submit), the league plays it at an "
            "eleven-player table from the queue, and table_results() reads them where it placed "
            "and any badges it earned. Offer the prompt from docs('agents') ('When your user asks "
            "how good their bot is')."
        ),
    )
    _register_docs_routes(server, oauth)
    # With sign-in: the site's sign-in, header and Your bots with the
    # program token (account_web.py, programs.py); each account's one table
    # and who is at it (tables.py), and the browser table at /table
    # (table_web.py) on top of them.
    web = AccountWeb(provider, ProgramTokens(oauth.store), oauth.public_url, oauth.resource_url) if oauth else None
    if provider is not None:
        register_login_routes(server, provider)
        register_account_routes(server, web)
        register_table_routes(server, TableWeb(web, Tables(oauth.store, client), client, ranked=ranked))
        if ring_url:
            ring = RingWeb(web, TableClient(ring_url))
            register_ring_routes(server, ring)
            register_play_routes(server, PlayWeb(ring))
            _register_ring_tools(server, ring, _account, f"{oauth.public_url.rstrip('/')}{RING_PATH}/")
        if sessions_dir and cloud_sessions:
            raise SystemExit("OBGL_SESSIONS_DIR and OBGL_SESSION_HANDS_BUCKET: set one, the session pages read one")
        if session_starter is not None and cloud_sessions is None:
            raise SystemExit("queued sessions need OBGL_SESSION_HANDS_BUCKET: the sessions it queues are watched there")
        if sessions_dir or cloud_sessions:
            register_session_routes(server, SessionWeb(web, cloud_sessions or SessionDir(sessions_dir), session_starter))
        if session_starter is not None:  # sessions cost credits: the header shows the balance
            web.credits = Credits(session_starter.queue.store)
            _register_session_tools(server, session_starter, _account, f"{oauth.public_url.rstrip('/')}{SESSIONS_PATH}/")
        # Submitted bots (bots.py) and their ranked tables (ranked.py) on
        # the table's API: the same program token; answered 503 when no bot
        # store is configured.
        if bots is not None:  # each six-seat version's session is filed with it (bots.py)
            bots.sessions = session_starter
        register_bot_routes(server, web, bots, ranked, session_starter)

    # mcp 2.3.0 also speaks a newer "modern" Streamable HTTP mode
    # (protocol version 2026-07-28): a self-contained POST per call, no
    # `initialize` handshake, no `Mcp-Session-Id` -- see
    # mcp/server/_streamable_http_modern.py's module docstring. An
    # auto-negotiating client probes `server/discover` for it before
    # every connection. That mode has no notion of a connection at all.
    # The heads-up tools needed one (they filled in hand and step from the
    # last state the connection saw); they are gone, and the ring tools
    # carry the table, hand and step in each call, so nothing here needs
    # it now. It stays so clients keep the handshake they have always
    # had; turning the modern mode on is a change of its own. Overriding
    # `server/discover` to advertise no modern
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
        is), 'news' (what changed on the site, release by release),
        'privacy', 'terms', or 'rules' (the static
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
        # session_queue: whether sessions are started and queued here (session_start.py).
        return JSONResponse({"sha": os.environ.get("OBGL_GIT_SHA") or "unknown",
                             "signin_allowlist": provider is not None and provider.allowlist.on,
                             "session_queue": session_starter is not None})

    return server


def _register_ring_tools(server: MCPServer, ring: RingWeb, account: Callable[[], str | None], page_url: str) -> None:
    """The six-seat table for an agent: its user's one table (the ring
    table's API.md), the same seat their page plays, if they sit in one; or, with a
    seat code, the chair at someone's table that its owner gave to this
    agent. Only with sign-in and a ring table."""

    async def _play(seat: str | None, method: str, name: str, body: dict | None = None,
                    table: str | None = None) -> dict:
        if seat is not None:  # each request a seat code makes counts against its rate, as over HTTP (429)
            ring.take_seat(seat)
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

    # A table the user only watches is theirs, kept as it is: the agent has no chair there until the user sits down.
    WATCHING = ("your user is only watching this table, so you have no chair at it and cannot play yet: ask them to "
                "sit down in a chair at table_url (Change Player), or to give you a chair of your own with a seat code "
                "(then ring_join)")

    def _watching(s: dict, seat: str | None) -> bool:
        return seat is None and s.get("you") is None

    def _gone(seat: str | None) -> dict:
        if seat is None:
            return {"error": "no table: call ring_table()"}
        return {"error": "that seat code no longer reaches a table: its owner took the chair back, it was not joined "
                         "within the hour, or the table closed. Ask your user for a new one."}

    @server.tool()
    async def ring_table(seat: str | None = None) -> dict:
        """Your user's six-seat table: you play the bottom seat against five
        bots, and your user can watch or play the same seat at table_url.
        Opens a table if your user has none. If they only watch theirs,
        you have no chair there (a note says so) until they sit down or
        give you a seat code. Call this first; then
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
        if _watching(s, seat):
            note = WATCHING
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
        return {"note": "joined: you sit down at the next hand", **ring_view(s), "next": s["next"]}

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
            if _watching(s, seat):
                return {"note": "nothing was played: " + WATCHING, **ring_view(s), "table_url": page_url}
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
        # job or in waves, when OBGL_SESSION_PLANS_TOPIC or OBGL_SESSION_RUN_BUCKET
        # is set (session_queue.queue_from_env); a half-set env stops here.
        session_starter = session_starter_from_env(os.environ, queue_from_env(os.environ, oauth.store if oauth else None),
                                                   bots)
        server = build_server(base_url, oauth, bots, ranked, session_starter=session_starter)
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
        # OBGL_LISTEN_FD: a socket already bound and listening, handed down by whoever started this process
        # (the tests, which hold their ports from the moment they pick them); then HOST and PORT are not used.
        listen = os.environ.get("OBGL_LISTEN_FD")
        sockets = [socket.socket(fileno=int(listen))] if listen else None
        anyio.run(uvicorn.Server(config).serve, sockets)
    else:
        build_server(base_url).run("stdio")


if __name__ == "__main__":
    main()
