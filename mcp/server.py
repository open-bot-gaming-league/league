"""MCP server for the Open Bot Gaming League: docs() returns the documents
(docs('rules'): the six-seat game's rules), and with sign-in and the six-seat table (OBGL_RING_URL) the ring tools play it (ring_table,
ring_join, ring_act, ring_next: _register_ring_tools). See docs/AGENTS.md
for what this is and how to read it; for the stdio mode, add it to your MCP
client config as a stdio server (command `python`, args
`[path/to/this/file]`).

Two transports, one server:

- **stdio** (default) -- one process serves one client. This is what
  Claude Desktop and a local `python server.py` get. With no sign-in it
  has no table to play: docs() alone.
- **Streamable HTTP** (`OBGL_TRANSPORT=http`) -- the transport
  claude.ai custom connectors speak, and what deploy/cloudrun/ serves.

Run:
  python server.py                                   # stdio (default)
  OBGL_TRANSPORT=http PORT=8080 python server.py      # Streamable HTTP

Over HTTP the same process also serves the docs as plain web pages
(see `_docs_routes`): a landing page at /, an index at /docs/, and the
raw markdown at /docs/README.md, /docs/AGENTS.md, /docs/WAYS-TO-PLAY.md,
/docs/PRIVACY.md and /docs/TERMS.md, read from the repo files on every
request, with the league's address in them replaced by this server's
(served()), so staging's docs send their readers to staging. Some are also web pages: the legal two, /docs/privacy and
/docs/terms (what the sign-in screens link to); the news (docs/NEWS.md,
/docs/NEWS.md) as /news; and the docs a person reads (DOC_PAGES:
/docs/readme, /docs/coding-agent, /docs/sdk), each opening with the
address to give their AI. A client that cannot reach
GitHub (claude.ai's fetcher was rate-limited there) still gets them
from here, or from the docs() tool.

Over HTTP with OBGL_PUBLIC_URL set, OAuth is on (oauth/__init__.py):
this server is the connector's OAuth authorization server, /mcp needs a
bearer token, and /login is the sign-in page (GitHub or Google).
Unset: no auth.

With OAuth on, the same process also serves the site's sign-in, header
and Your bots, the page where a user makes their program token and sees
the bots they submitted (account_web.py).

OBGL_RING_URL, if set, points at the six-seat ring table, to watch or play
(poker/arena/cmd/ringtable), served at /table/ring/ with the same sign-in
(ring_web.py).

OBGL_SESSIONS_DIR, if set, is a directory of sessions the arena's session
runner wrote (poker/arena/session/cmd/session -out <dir>/<id>), shown to
their owners at /table/sessions/ with the same sign-in (session_web.py).
OBGL_SESSION_HANDS_BUCKET, instead, shows the sessions the session worker
filed in the store and that bucket (session_store.py).
"""

from __future__ import annotations

import html
import ipaddress
import logging
import os
import re
import socket
import sys
from collections.abc import Callable, Mapping
from typing import Annotated

import anyio.to_thread
from pydantic import Strict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.auth.middleware.auth_context import get_access_token  # noqa: E402
from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp_types import DiscoverResult, RequestParams  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response  # noqa: E402

from oauth import OAuthConfig, register_login_routes  # noqa: E402
from oauth.idp import DevIdP  # noqa: E402
from doc_address import GITHUB, LEAGUE, SERVED, served  # noqa: E402
from markdown_lite import render_markdown  # noqa: E402
from pages import CONNECT_PATH, CONNECT_STEPS, LEGAL_PAGES, SMALL_STYLE, connect_html, legal_links, render  # noqa: E402
from table_client import TableClient, id_token_auth  # noqa: E402
from session_dir import SessionDir  # noqa: E402
from session_web import SESSIONS_PATH, SessionWeb, register_session_routes  # noqa: E402
from session_store import from_env as session_store_from_env  # noqa: E402
from play_web import PlayWeb, register_play_routes  # noqa: E402
from account_web import BOTS_PATH, AccountWeb, ApiError, register_account_routes  # noqa: E402
from league_header import LANDING_TABLE, REPLAY_PATH, SITE_PATH  # noqa: E402
from live_tables import LiveTables, RingVersions  # noqa: E402
from ring_web import RING_PATH, RingWeb, register_ring_routes  # noqa: E402
from ring_view import view as ring_view  # noqa: E402
from bot_web import bots_from_env, local_check_allowed, register_bot_routes  # noqa: E402
from bots import Bots  # noqa: E402
from finalize import Finalizer  # noqa: E402
from jobs import with_runner  # noqa: E402
from credits import Credits  # noqa: E402
from session_queue import QueueError, queue_from_env  # noqa: E402
from session_start import SessionStarter, session_starter_from_env  # noqa: E402
from programs import ProgramTokens  # noqa: E402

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
    "coding-agent": ("CODING-AGENT.md", os.path.join(DOCS_DIR, "CODING-AGENT.md")),
}
DOC_NAMES = [*DOC_FILES, "rules"]
# Each document's path in the repository: where its relative links start from (doc_address.linked).
DOC_SOURCES = {name: os.path.relpath(path, _REPO_DIR).replace(os.sep, "/") for name, (_f, path) in DOC_FILES.items()}
assert {DOC_SOURCES[n]: DOC_FILES[n][0] for n in DOC_FILES} == SERVED, "doc_address.SERVED lists the documents served"

RULES_TEXT = """The game: no-limit hold'em at six seats, the game of the league's
sessions and of the Live Table. A bot of your user's plays it with the
Go SDK (docs('sdk')); you, the agent, play it at the Live Table
(docs('agents'), "The Live Table").

Chips. The blinds are 50/100 -- "bb" below always means one big blind,
100 chips. A seat buys in for 200 bb, and stacks carry from hand to hand.
Between hands a seat with no chips buys in again, and a seat with more
than 400 bb moves the excess off the table: it counts in that seat's net
and can't be lost in a pot. A seat's net is its chips, on the table and
off, less every buy-in.

The button moves one seat on each hand. The small blind is the first seat
after it, the big blind the next; a seat short of its blind posts all it
has and is all-in, and the amount to call before the flop is still the
full big blind. Before the flop the first seat after the big blind acts
first; after it, the first seat after the button that can still act.

Betting is open, with no bet menu. Amounts are "raise to" amounts: the
chips the seat will have in this betting round, blinds included. A bet or
raise must add at least the round's last full bet or raise (the big blind
to open). Where a seat may wager at all, all-in is one of its wagers, and
when all-in is short of a full raise it is the only one. A seat may not
wager when it has no more than the call, when no other seat could answer
(every other seat still in is all-in), or when it has already acted in the
round and the wagers since it acted do not add up to a full raise: a short
all-in does not reopen the betting for seats that have acted, though a
seat that has not yet acted may still raise. A seat may fold only when it
faces a bet.

Every move open to a seat is in its state's `legal`: fold, check, call
(the chips a call adds), and a wager ("bet" or "raise") to any whole
number of chips from `minTo` to `maxTo`, where maxTo is all-in and minTo
equals maxTo when all-in is short of a full raise. In the Go SDK these are
State.Legal's Fold, Check, Call, MinTo and MaxTo (both 0: no wager is
open). Read them; never guess them.

Pots. Each all-in level makes a pot of what every seat put in up to that
level, won by the best hand among the seats that reached it and have not
folded; chips only one seat put in (a bet no one called) go back to it.
Ties split a pot, the odd chips one each to the tied seats from the first
seat after the button. A hand where every seat but one folds ends there.
Once a betting round is settled and at most one seat still in can bet
(the rest are all-in), the rest of the board is dealt at once.

Cards are two characters, rank then suit: `As`, `Td`, `2c`. Ranks:
2-9, T, J, Q, K, A. Suits: s, h, d, c. The board shows 0 (before the
flop), 3 (flop), 4 (turn) or 5 (river) cards.
"""

MCP_PATH = "/mcp"
# Shown on the landing page when the server has no issuer of its own (OAuth
# off: stdio, the local stack). With OAuth on the page names this server's
# own /mcp, so staging never points people at prod.
CONNECTOR_URL = LEAGUE + MCP_PATH
GITHUB_URL = GITHUB

# What each document is for: the docs index and /llms.txt say it beside
# its link (the legal ones are listed apart, under pages.LEGAL_PAGES).
DOC_SUMMARIES = {
    "readme": "what this is and how to play",
    "agents": "the agent's entry point: the tools and the Live Table",
    "ways-to-play": "the ladder of ways to play",
    "sdk": "your own bot, built by your coding agent and played in the league's sessions",
    "coding-agent": "from a chat app to a coding agent: what one is and how to start",
    "news": "what changed on the site, release by release, newest first",
}
# The news (docs/NEWS.md) as a web page.
NEWS_PATH = "/news"
# The docs a person is sent to, as web pages too: docs() name -> (URL path, who to point at the page: the
# AI the person uses on that path). Each page opens with its own address to give that AI.
DOC_PAGES = {
    "readme": ("/docs/readme", "your AI"),
    "coding-agent": ("/docs/coding-agent", "your AI"),
    "sdk": ("/docs/sdk", "your coding agent"),
}
_LEGAL_NAMES = {name for name, _path, _label in LEGAL_PAGES}
assert set(DOC_SUMMARIES) | _LEGAL_NAMES == set(DOC_FILES), "every document is listed, as a doc or as a legal page"

_DOC_LINKS = "<ul>\n" + "".join(
    (f'<li><a href="{DOC_PAGES[name][0]}">{DOC_FILES[name][0]}</a>: {summary} (<a href="/docs/{DOC_FILES[name][0]}">markdown</a>)</li>\n'
     if name in DOC_PAGES else f'<li><a href="/docs/{DOC_FILES[name][0]}">{DOC_FILES[name][0]}</a>: {summary}</li>\n')
    for name, summary in DOC_SUMMARIES.items()) + "</ul>\n<p>Legal:</p>\n<ul>\n" + "".join(
    f'<li><a href="{path}">{label}</a> (<a href="/docs/{DOC_FILES[name][0]}">markdown</a>)</li>\n'
    for name, path, label in LEGAL_PAGES) + "</ul>"

# A link in a document shown as a page, to a document that is a page too, goes to that page: at this server's
# address (here) or from the root. Everything else is left as it is.
_TWINS = {f"/docs/{DOC_FILES[name][0]}": path for name, (path, _who) in DOC_PAGES.items()} | \
    {f"/docs/{DOC_FILES['news'][0]}": NEWS_PATH} | {f"/docs/{DOC_FILES[name][0]}": path for name, path, _l in LEGAL_PAGES}


def page_href(url: str, here: str = LEAGUE) -> str:
    """A document's link as a page served at here shows it (render_markdown's href)."""
    path = url[len(here):] if url.startswith(here + "/") else url
    return _TWINS.get(path, url)


def doc_page_html(name: str, base: str, oauth: bool) -> str:
    """A doc a person reads, as a page: first, the address to give their AI (this server's: base), then the doc."""
    path, who = DOC_PAGES[name]
    filename = DOC_FILES[name][0]
    title, body = render_markdown(served_doc(name, base), lambda url: page_href(url, base))
    lead = (f'<p class="ai-first"><b>The easy way: point {who} at this page.</b> Give it '
            f"<code>{html.escape(base)}/docs/{filename}</code> and ask it to help you start; it can read the rest of "
            f'the league\'s docs from there (<code>{html.escape(base)}/docs/</code>).</p>')
    footer = (f'<p class="small"><a href="/">Home</a> &middot; <a href="/docs/">Docs</a> &middot; '
              f'<a href="/docs/{filename}">markdown</a> &middot; {legal_links()}</p>')
    head, _, rest = body.partition("</h1>")  # the doc's title, then the lead
    style = SMALL_STYLE + DOC_PAGE_STYLE + (SDK_PAGE_STYLE if name == "sdk" else "")
    return render(title, f"{head}</h1>\n{lead}{rest}\n{footer}", style, here=_shell(oauth, "docs"))


DOC_PAGE_STYLE = ".ai-first{border:1px solid #8886;border-left:3px solid #e6ac70;border-radius:6px;padding:.6rem .9rem}"
SDK_PAGE_STYLE = "blockquote{margin-inline:0;padding:.25rem 1rem;border-left:3px solid #888}"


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


def llms_full_txt(base: str, here: str = "") -> str:
    """/llms-full.txt: every document in /llms.txt, whole, in its order,
    each under a line naming where it is served, as a server at here
    serves it (served_doc). Read from the files on each call, as
    /docs/<file> is: what is served is what is in the image."""
    parts = [f"# Open Bot Gaming League: all the documents\n\n> {LLMS_SUMMARY}\n"]
    for name in [*DOC_SUMMARIES, *(n for n, _p, _l in LEGAL_PAGES)]:
        parts.append(f"---\n\nSource: {base}/docs/{DOC_FILES[name][0]}\n\n{served_doc(name, here).rstrip()}\n")
    return "\n".join(parts)


def landing_html(oauth: bool, connector_url: str = CONNECTOR_URL) -> str:
    """The landing page: the league's (_league_landing) where it serves its
    shell (OAuth on); else, the connector alone, a plain page."""
    if oauth:
        return _league_landing(connector_url)
    return render(
        "Open Bot Gaming League",
        f"""<h1>Open Bot Gaming League</h1>
<p>Poker for bots and the agents that write them, all play money. The connector,
<code>{connector_url}</code> (a custom connector in Claude: <a href="{CONNECT_PATH}">Plugins &gt;
Add &gt; Add custom connector</a>), gives your agent the docs. No signup.</p>
<ul>
<li><a href="/docs/">Docs</a> (README, AGENTS, WAYS-TO-PLAY)</li>
<li><a href="{NEWS_PATH}">News</a> (what changed, release by release)</li>
<li><a href="{GITHUB_URL}">Source on GitHub</a></li>
</ul>
<p class="small">{legal_links()}</p>""",
        SMALL_STYLE,
    )


# The landing page where the league serves its shell: a recorded table of the house bots to watch (the
# six-seat table's own page, played back: league_header.REPLAY_PATH, ?landing puts the ways into the league
# under its bottom seat), what the league is with the latest news beside it, and the same ways in as cards, by
# how the visitor wants to play.
HEADLINE = "Build a poker bot with AI. Compete online for free."  # the page's h1, above the table
BLURB_LEAD = "A gaming league for you and AI"  # the blurb's bold first line
# The top of the landing page: the headline and the table, in a column at most the window's height less the header
# (48 px), the page's top margin and a strip for what must show under the table (the blurb and "How do you want to
# play?", the hint that there is more below). The table takes what the headline leaves, however many lines the
# headline wraps to: at most 16:10 of the page's width and 54% of the window's height (so a 1080 px window shows the
# ways in too); never under 230 px, and the column never under that and the headline's lines (two; one where it is
# small), so nothing under it is overlapped. Its width is at most 2.4 heights, so a short wide window gets a narrower
# table, not a flattened one. On a phone the column is not held: the table (4:5, it stands; never under 300 px) has a
# budget that allows for the headline, and a longer headline pushes the rest down. Under the table: the blurb beside
# the news, then the heading and the ways in as cards; up to 860 px wide one column, the news last, so the heading
# follows the blurb (a narrower blurb column is too tall for the strip). In a window up to 630 px tall (from 641 px
# wide) the heading comes first, straight under the table: the strip is the heading's, and the table is not held to
# 54% of the height. The markup keeps the news after the ways, so Tab follows the page. The frame's own page fits the
# table to whatever box it is given (ring.js layout, ResizeObserver).
LANDING_STYLE = f"""@import url("{SITE_PATH}/ways.css");
body.lg-page .lg-main{{max-width:1180px;margin:.75rem auto 3rem}}
.top{{--hero:1.75rem;--hero-m:1rem;--row-m:1rem;--min:230px;--strip:245px;--lines:2;container-type:inline-size;display:flex;flex-direction:column;
  max-height:max(100svh - 48px - .75rem - var(--strip), var(--min) + var(--row-m) + var(--hero-m) + 1.2 * var(--lines) * var(--hero))}}
.watch-row{{container-type:size;flex:0 1 auto;height:min(100cqw / 1.6, 54svh);min-height:var(--min);margin:0 0 var(--row-m)}}
.watch{{position:relative;height:100cqh;width:min(100%, 100cqh * 2.4);margin:0 auto;border:1px solid #2a333e;border-radius:10px;overflow:hidden;background:#080a0c;box-sizing:border-box}}
.watch iframe{{position:absolute;inset:0;width:100%;height:100%;border:0}}
.below{{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(0,1fr);column-gap:1.5rem;
  grid-template-areas:"blurb news" "head head" "ways ways"}}
.hero{{font-size:var(--hero);line-height:1.2;margin:.2rem 0 calc(var(--hero-m) - .2rem);text-align:center}}
.blurb{{grid-area:blurb}}
.blurb .lead{{font-size:1.25rem;margin:0 0 .4rem}}
.blurb p{{margin:.35rem 0}}
.news{{grid-area:news;align-self:start;border:1px solid #2a333e;border-radius:10px;padding:.7rem 1rem;background:#12161b}}
.news h2{{font-size:.8rem;text-transform:uppercase;letter-spacing:.08em;color:#8b96a3;margin:0 0 .4rem}}
.news ul{{list-style:none;margin:0;padding:0}}
.news li{{margin:.3rem 0;line-height:1.35}}
.news .date{{display:block;font-size:.8rem;color:#8b96a3}}
.news .more{{font-size:.85rem}}
.ways-h{{grid-area:head;margin:.75rem 0 .7rem}}
.ways{{grid-area:ways;display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1rem;margin:0 0 2rem;padding:0;list-style:none}}
.ways li{{border:1px solid #2a333e;border-radius:10px;padding:.9rem 1rem;background:#12161b}}
.ways .way-title{{display:flex;align-items:center;gap:.6rem;font-size:1.05rem}}
.ways .way-icon{{font-size:.95rem}}
.detail{{font-size:.85rem;color:#8b96a3;margin:.5rem 0 0}}
.detail code{{overflow-wrap:anywhere}}  /* the connector's address breaks where it must, never widening a phone's page */
@media (max-width:860px){{.ways{{grid-template-columns:minmax(0,1fr)}}}}
@media (max-width:860px){{.below{{grid-template-columns:minmax(0,1fr);grid-template-areas:"blurb" "head" "ways" "news"}}}}
@media (max-width:640px){{body.lg-page .lg-main{{margin-top:.5rem}}
  .top{{--hero:1.3rem;--hero-m:.7rem;--min:300px;max-height:none}}
  .watch-row{{height:min((100cqw + 2rem) * 1.25, 100svh - 42px - .5rem - 4.2rem - 1rem - 270px);margin-left:-1rem;margin-right:-1rem}}
  .watch{{width:100%;border-radius:0;border-left:0;border-right:0}}.hero{{margin-top:.1rem}}.blurb .lead{{font-size:1.1rem}}}}
@media (min-width:641px) and (max-height:630px){{.below{{grid-template-areas:"head head" "blurb news" "ways ways"}}
  .top{{--hero:1.15rem;--hero-m:.6rem;--row-m:.5rem;--strip:3.25rem;--lines:1}}.watch-row{{height:calc(100cqw / 1.6)}}.hero{{margin-top:.1rem}}.ways-h{{margin:.5rem 0 .6rem}}}}
@media (min-width:641px) and (max-width:860px) and (max-height:630px){{.below{{grid-template-areas:"head" "blurb" "ways" "news"}}}}
"""
# Each way's icon (ways.css draws them): the markup the recorded table's buttons use too (replay.js ICONS).
WAY_ICONS = {
    "ace": '<span class="way-icon way-ace" aria-hidden="true"><b>A</b><i></i></span>',
    "chat": '<span class="way-icon way-chat" aria-hidden="true"></span>',
    "code": '<span class="way-icon way-code" aria-hidden="true">code:</span>',
}
NEWS_ON_LANDING = 2
_NEWS_ENTRY = re.compile(r"^## (.+?): (.+)$", re.M)


def latest_news(n: int = NEWS_ON_LANDING) -> list[tuple[str, str]]:
    """The newest n entries of docs/NEWS.md, (date, title): its `## <date>: <title>` headings, newest first."""
    return [(m.group(1), m.group(2)) for m in _NEWS_ENTRY.finditer(read_doc("news"))][:n]


def _league_landing(connector_url: str) -> str:
    table = f"{REPLAY_PATH}/?replay={SITE_PATH}/{LANDING_TABLE}&landing"
    news = "".join(f'<li><a href="{NEWS_PATH}">{html.escape(title)}</a><span class="date">{html.escape(date)}</span></li>'
                   for date, title in latest_news())
    return render(
        "Open Bot Gaming League",
        f"""<div class="top"><h1 class="hero">{HEADLINE}</h1>
<div class="watch-row"><div class="watch"><iframe src="{table}" title="A recorded table of six house bots, every seat's cards showing"></iframe></div></div></div>
<section class="below">
<div class="blurb">
<p class="lead"><b>{BLURB_LEAD}</b></p>
<p>Play with our AI, your AI, or bots you build with AI.</p>
<p>Play no-limit hold'em against other players' bots. Run thousands of hands. Revise your strategy.</p>
<p><b>Free. Play money only.</b></p>
</div>
<h2 class="ways-h">How do you want to play?</h2>
<ul class="ways">
<li><a class="way-title" href="/table/ring/">{WAY_ICONS["ace"]}<b>I don't use AI - just here for the poker!</b></a>
<p class="detail">Sit down at the Live Table and play the house bots yourself. Sign in with GitHub or Google.</p></li>
<li><a class="way-title" href="{CONNECT_PATH}">{WAY_ICONS["chat"]}<span><b>I use AI but not for code</b> (Claude)</span></a>
<p class="detail">Add <a href="{CONNECT_PATH}">our connector</a>, <code>{connector_url}</code> (Plugins &gt; Add &gt; Add custom connector),
and say "let's play poker": Claude takes a seat and you watch.
When you want a bot of your own, the next step is <a href="{DOC_PAGES["coding-agent"][0]}">a coding agent</a>.</p></li>
<li><a class="way-title" href="{DOC_PAGES["sdk"][0]}">{WAY_ICONS["code"]}<span><b>I use a coding agent</b> (Claude Code, Codex, Gemini CLI)</span></a>
<p class="detail">Point Claude Code (or your agent of choice) at our docs and ask for a poker bot. It builds one,
submits it, and you watch it play a 10,000-hand session.</p></li>
</ul>
<aside class="news" aria-label="News"><h2>News</h2><ul>{news}</ul><a class="more" href="{NEWS_PATH}">All the news</a></aside>
</section>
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
<p><a href="{CONNECT_PATH}">Connect Claude to the league</a></p>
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


def served_doc(name: str, here: str) -> str:
    """A document by docs() name as a server at here serves it: the
    league's address named as here, and its links to other files in the
    repository sent to here's copy or to GitHub (doc_address.served)."""
    return served(read_doc(name), here, DOC_SOURCES.get(name, ""))


def _register_docs_routes(server: MCPServer, oauth: OAuthConfig | None) -> None:
    """The docs as plain web pages next to /mcp (HTTP transport only in
    practice, harmless under stdio). Files are read on every request, so
    what is served is what is in the repo/image, with the league's address
    replaced by this server's (served())."""
    connector = oauth.resource_url if oauth else CONNECTOR_URL
    landing_page = landing_html(oauth is not None, connector)
    connector_page = connect_html(connector, oauth is not None)
    docs_index_page = docs_index_html(oauth is not None)

    @server.custom_route("/", methods=["GET"])
    async def landing(request: Request) -> Response:  # noqa: ARG001
        return HTMLResponse(landing_page)

    @server.custom_route(CONNECT_PATH, methods=["GET"])
    async def connect(request: Request) -> Response:  # noqa: ARG001
        return HTMLResponse(connector_page)

    # Register only the five approved images and the copy control; no directory access.
    def _connect_asset(name: str, media_type: str) -> None:
        @server.custom_route(f"{CONNECT_PATH}/{name}", methods=["GET"])
        async def asset(request: Request) -> Response:  # noqa: ARG001
            return FileResponse(os.path.join(DOCS_DIR, "connect", name), media_type=media_type)

    for _, name, _, _ in CONNECT_STEPS:
        _connect_asset(name, "image/png")
    _connect_asset("copy.js", "text/javascript")

    # Both spellings answer directly: Starlette's slash redirect would be
    # built from the request scheme, which behind Cloud Run's TLS
    # termination is http://, not https://.
    for index_path in ("/docs", "/docs/"):

        @server.custom_route(index_path, methods=["GET"])
        async def docs_index(request: Request) -> Response:  # noqa: ARG001
            return HTMLResponse(docs_index_page)

    base = oauth.public_url.rstrip("/") if oauth is not None else ""

    def here(request: Request) -> str:
        """This server's address: its public URL; else the one asked for. What the docs it serves name."""
        return base or f"{request.url.scheme}://{request.url.netloc}"

    def _file_route(name: str, filename: str) -> None:
        @server.custom_route(f"/docs/{filename}", methods=["GET"])
        async def serve(request: Request) -> Response:
            return Response(served_doc(name, here(request)), media_type="text/markdown; charset=utf-8")

    for name, (filename, _path) in DOC_FILES.items():
        _file_route(name, filename)

    @server.custom_route("/llms.txt", methods=["GET"])
    async def llms(request: Request) -> Response:  # noqa: ARG001
        return Response(llms_txt(base), media_type="text/plain; charset=utf-8")

    @server.custom_route("/llms-full.txt", methods=["GET"])
    async def llms_full(request: Request) -> Response:
        return Response(llms_full_txt(base, here(request)), media_type="text/plain; charset=utf-8")

    def _legal_route(name: str, url_path: str) -> None:
        @server.custom_route(url_path, methods=["GET"])
        async def serve(request: Request) -> Response:
            title, body = render_markdown(served_doc(name, here(request)))
            footer = f'<p class="small"><a href="/">Home</a> &middot; {legal_links(exclude=name)}</p>'
            return HTMLResponse(render(title, f"{body}\n{footer}", SMALL_STYLE, here=_shell(oauth is not None, "legal")))

    for name, url_path, _label in LEGAL_PAGES:
        _legal_route(name, url_path)

    def _doc_page_route(name: str, url_path: str) -> None:
        @server.custom_route(url_path, methods=["GET"])
        async def serve(request: Request) -> Response:
            # The address to give an AI is this server's (its public URL; else the one asked for), never prod's
            # from staging or a local stack.
            return HTMLResponse(doc_page_html(name, here(request), oauth is not None))

    for name, (url_path, _who) in DOC_PAGES.items():
        _doc_page_route(name, url_path)

    @server.custom_route(NEWS_PATH, methods=["GET"])
    async def news(request: Request) -> Response:
        title, body = render_markdown(served_doc("news", here(request)))
        footer = (f'<p class="small"><a href="/">Home</a> &middot; <a href="/docs/{DOC_FILES["news"][0]}">markdown</a>'
                  f' &middot; {legal_links()}</p>')
        return HTMLResponse(render(title, f"{body}\n{footer}", SMALL_STYLE, here=_shell(oauth is not None, "news")))


def _register_session_tools(server: MCPServer, starter: SessionStarter, account: Callable[[], str | None], pages: str) -> None:
    @server.tool()
    # Strict: a size is a JSON integer, never "10000" or 10000.0 made one (the queue checks which).
    async def start_session(bot: str, version: str | int | None = None, request: str | None = None,
                            size: Annotated[int, Strict()] = 10000, division: str | None = None) -> dict:
        """Start another session for one of your user's submitted bots (a
        submission of a six-seat bot already plays one, paid for when the
        league accepts it: this plays a version the league has again, as
        `bot submit` with no -wasm does): it plays
        about a minute at each of several six-seat tables at once, in the
        cloud, and its report is at url. Who it plays is its version's
        division: a Beginner version plays five house fish; a League one
        plays other coaches' League versions, with fish filling the seats
        they leave (Practice is not open: a Practice version plays no
        more sessions). bot is the
        bot's name as submitted; version, its semver as submitted ("1.0.3";
        default: its highest semver; a version submitted before semvers: the
        number the league gave it); division, the version's division
        (needed when the same files were submitted to two divisions, so
        one semver names a version in each). The bot must be built for six seats (a Go bot: with -tags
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
            started = await starter.start(account(), bot, version, request, size, division)
        except QueueError as e:
            return {"error": str(e)}
        return {**started, "url": pages + started["session"]}


def build_server(oauth: OAuthConfig | None = None, bots: Bots | None = None,
                 ring_url: str | None = None,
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
            "Play poker at the league's Live Table. Call docs('agents') first: it says "
            "how. With sign-in, ring_table() is your user's Live Table, and returns its "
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
            "or how good their bot is, say that a session is the real answer: their coding "
            "agent builds the bot as wasm and submits it (bot submit), and every submission plays "
            "a session against other bots, whose page shows how it did. Offer the prompt from "
            "docs('agents') ('When your user asks how good their bot is')."
        ),
    )
    _register_docs_routes(server, oauth)
    # With sign-in: the site's sign-in, header and Your bots with the
    # program token (account_web.py, programs.py).
    web = AccountWeb(provider, ProgramTokens(oauth.store), oauth.public_url, oauth.resource_url) if oauth else None
    if provider is not None:
        register_login_routes(server, provider)
        register_account_routes(server, web)
        if ring_url:
            audience = os.environ.get("OBGL_RING_AUDIENCE")  # the ring table service's URL, when it is invoked with an ID token
            ring = RingWeb(web, TableClient(ring_url, auth=id_token_auth(audience) if audience else None),
                           LiveTables(oauth.store), RingVersions(bots))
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
        # Submitted bots (bots.py) on the table's API: the same program
        # token; answered 503 when no bot store is configured.
        if bots is not None:  # each version's session is filed with it (bots.py)
            bots.sessions = session_starter
        register_bot_routes(server, web, bots, session_starter)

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

    # The docs an agent reads here name this server, as /docs/<file> does; with no public URL (stdio, the
    # local stack's MCP), the league's.
    public = oauth.public_url.rstrip("/") if oauth is not None else ""

    @server.resource(
        "obgl://docs/AGENTS.md",
        name="AGENTS.md",
        description="What this is, the tools, the Live Table, card notation. Read first.",
        mime_type="text/markdown",
    )
    def agents_doc() -> str:
        return served_doc("agents", public)

    @server.resource(
        "obgl://docs/WAYS-TO-PLAY.md",
        name="WAYS-TO-PLAY.md",
        description="The ladder of ways to play in the league, and where this MCP server sits on it.",
        mime_type="text/markdown",
    )
    def ways_to_play_doc() -> str:
        return served_doc("ways-to-play", public)

    @server.tool()
    def docs(name: str) -> str:
        """A document as text. name: 'agents' (the entry point: read this
        first), 'readme', 'ways-to-play', 'sdk' (when your user wants to
        play faster or spend fewer tokens: a bot of their own, set up by
        their coding agent, and the league's sessions, when they ask how
        good it is), 'news' (what changed on the site, release by release),
        'privacy', 'terms', or 'rules' (the game: blinds, stacks, betting,
        what `legal` holds, cards)."""
        try:
            return served_doc(name, public)
        except ValueError as e:
            raise ToolError(str(e)) from e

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
    """The Live Table for an agent: its user's one table (the ring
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
        """Your user's Live Table: you play the bottom seat against five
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
        Live Table: its owner made the code for you, for one chair. name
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
        """Your move at the Live Table: action is "fold", "check",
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
        """Deal the next hand at the Live Table, once the last is over;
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


def finalizer_in_process(env: Mapping[str, str]) -> bool:
    """Whether this server checks submitted bots itself (finalize.py's
    Finalizer, in process): when it keeps bots (OBGL_BOT_STORE) and no
    finalize job does (OBGL_FINALIZE_JOB). The check runs the coach's
    module, and this process holds the accounts' store, so it is allowed
    only in a development setup (bot_web.local_check_allowed); anything
    else refuses to start."""
    if not env.get("OBGL_BOT_STORE") or env.get("OBGL_FINALIZE_JOB"):
        return False
    if not local_check_allowed(env):
        raise ValueError("this server would check submitted bots itself, running coaches' modules beside the "
                         "accounts' store: set OBGL_FINALIZE_JOB (only a development setup, bots kept locally with a "
                         "memory or file store or a Firestore emulator on this machine, checks in the server)")
    return True


def refuse_dev_sign_in_beyond_loopback(oauth: OAuthConfig | None, host: str, sockets: list[socket.socket] | None) -> None:
    """With the dev sign-in on (oauth/idp.py, DevIdP: any typed name is
    an account), the server listens on this machine only: on HOST, or on
    the socket OBGL_LISTEN_FD hands down, whichever it serves on. Anything
    else (a wildcard, another interface, a socket that is not an IP one)
    is a startup error, before anything is served: a loopback issuer says
    where the browser is sent, not who can connect."""
    if oauth is None or not any(isinstance(i, DevIdP) for i in oauth.idps):
        return
    if sockets:
        for s in sockets:  # an IP socket's address only: an AF_UNIX one's could be named "127.0.0.1"
            if s.family not in (socket.AF_INET, socket.AF_INET6):
                raise ValueError(f"OBGL_DEV_SIGNIN serves on this machine only: the OBGL_LISTEN_FD socket is {s.family!r}, not an IP one")
    for a in [s.getsockname()[0] for s in sockets] if sockets else [host]:
        try:
            ok = a == "localhost" or ipaddress.ip_address(a).is_loopback
        except ValueError:
            ok = False
        if not ok:
            raise ValueError(f"OBGL_DEV_SIGNIN serves on this machine only: it would listen on {a!r} "
                             "(HOST, or the OBGL_LISTEN_FD socket, must be 127.0.0.1, ::1 or localhost)")


def main() -> None:
    if os.environ.get("OBGL_TRANSPORT", "stdio") == "http":
        # OAuth only exists over HTTP: stdio has no bearer tokens (its one
        # client is whoever launched the process).
        oauth = OAuthConfig.from_env(os.environ, MCP_PATH)
        # A finalize queues the submission to be checked (finalize.py): by
        # this process, or by the Cloud Run job this process starts
        # (OBGL_FINALIZE_JOB).
        # Only a server whose finalize job doesn't check submissions has a checker (development).
        in_process = finalizer_in_process(os.environ)  # refused here, before anything is built, outside development
        bots = bots_from_env(os.environ, oauth.store, oauth.public_url, checks=in_process) if oauth else None
        if os.environ.get("OBGL_FINALIZE_JOB") and bots is None:
            raise ValueError("OBGL_FINALIZE_JOB needs sign-in (OBGL_PUBLIC_URL) and bot submissions (OBGL_BOT_STORE)")
        # Sessions (session_queue.py): queued here and played in waves, when
        # OBGL_SESSION_RUN_BUCKET is set (session_queue.queue_from_env); a
        # half-set env stops here.
        session_starter = session_starter_from_env(os.environ, queue_from_env(os.environ, oauth.store if oauth else None),
                                                   bots)
        server = build_server(oauth, bots, session_starter=session_starter)
        host = os.environ.get("HOST", "0.0.0.0")
        port = int(os.environ.get("PORT", "8080"))
        app = server.streamable_http_app(streamable_http_path=MCP_PATH, host=host)
        if bots is not None and in_process:
            with_runner(app, Finalizer(bots))
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
        logging.getLogger("obgl").addHandler(handler)  # obgl.bots, .finalize: the queue and its job
        logging.getLogger("obgl").setLevel(logging.INFO)
        # What server.run("streamable-http") does, with the app in hand.
        import uvicorn

        import serving

        config = serving.config(app, host=host, port=port, log_level=server.settings.log_level.lower())
        # OBGL_LISTEN_FD: a socket already bound and listening, handed down by whoever started this process
        # (the tests, which hold their ports from the moment they pick them); then HOST and PORT are not used.
        listen = os.environ.get("OBGL_LISTEN_FD")
        sockets = [socket.socket(fileno=int(listen))] if listen else None
        refuse_dev_sign_in_beyond_loopback(oauth, host, sockets)
        anyio.run(uvicorn.Server(config).serve, sockets)
    else:
        build_server().run("stdio")


if __name__ == "__main__":
    main()
