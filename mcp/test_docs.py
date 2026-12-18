"""Tests for the docs layers: the /docs/* web pages and the docs() tool.

Neither needs a table: they pass (and prove it) with none at all.
Run: python -m pytest mcp/test_docs.py -q
"""

import datetime
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

import server as server_module

REPO = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
FILES = {
    "/docs/README.md": os.path.join(REPO, "README.md"),
    "/docs/AGENTS.md": os.path.join(REPO, "docs", "AGENTS.md"),
    "/docs/WAYS-TO-PLAY.md": os.path.join(REPO, "docs", "WAYS-TO-PLAY.md"),
}
FILES["/docs/PRIVACY.md"] = os.path.join(REPO, "docs", "PRIVACY.md")
FILES["/docs/TERMS.md"] = os.path.join(REPO, "docs", "TERMS.md")
FILES["/docs/SDK.md"] = os.path.join(REPO, "docs", "SDK.md")
FILES["/docs/NEWS.md"] = os.path.join(REPO, "docs", "NEWS.md")
FILES["/docs/CODING-AGENT.md"] = os.path.join(REPO, "docs", "CODING-AGENT.md")
# The legal pages: URL path -> (a heading the page must show, the markdown file's name).
# Each legal page's stated date, as its file has it: a change to the text changes it.
UPDATED = {"/docs/privacy": "December 10, 2026", "/docs/terms": "November 27, 2026"}
LEGAL = {
    "/docs/privacy": ("Privacy (interim)", "/docs/PRIVACY.md"),
    "/docs/terms": ("Terms of Service (interim)", "/docs/TERMS.md"),
}
TOOL_NAMES = {
    "readme": FILES["/docs/README.md"],
    "agents": FILES["/docs/AGENTS.md"],
    "ways-to-play": FILES["/docs/WAYS-TO-PLAY.md"],
    "privacy": FILES["/docs/PRIVACY.md"],
    "terms": FILES["/docs/TERMS.md"],
    "sdk": FILES["/docs/SDK.md"],
    "news": FILES["/docs/NEWS.md"],
    "coding-agent": FILES["/docs/CODING-AGENT.md"],
}


@pytest.fixture
def base(run_server):
    with run_server() as b:
        yield b


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()


def _served(path, base):
    """A document's file as this server at base serves it (server.served_doc)."""
    name = next(n for n, (filename, _p) in server_module.DOC_FILES.items() if path == "/docs/" + filename)
    return server_module.served_doc(name, base)


@pytest.mark.parametrize("path", sorted(FILES))
def test_doc_file_is_served_naming_this_server(base, path):
    """The file's text, with the league's address replaced by this server's:
    a document from staging or a local stack sends its reader there."""
    status, ctype, body = _get(base + path)
    assert status == 200
    assert ctype.startswith("text/markdown")
    assert body.decode() == _served(path, base) and server_module.LEAGUE not in body.decode()


def test_served_replaces_only_the_league_s_address():
    text = "See https://obgl.truemirrorgames.com/table/bots/ (the league itself is obgl.truemirrorgames.com)."
    assert server_module.served(text, "https://staging.example") == (
        "See https://staging.example/table/bots/ (the league itself is obgl.truemirrorgames.com).")
    assert server_module.served(text, server_module.LEAGUE) == text and server_module.served(text, "") == text


def test_a_link_to_a_file_in_the_repository_goes_to_the_servers_copy_or_github():
    """Documents link each other relative to where they are in the
    repository, as GitHub reads them. Served, a link goes to this server's
    copy of a served document (or its docs index), to the file on GitHub
    otherwise, and to GitHub for everything when the address is unknown."""
    from doc_address import GITHUB, linked
    here = "https://staging.example"
    assert linked("docs/SDK.md", "README.md", here) == here + "/docs/SDK.md"
    assert linked("SDK.md#the-token", "docs/AGENTS.md", here) == here + "/docs/SDK.md#the-token"
    assert linked("../README.md", "docs/AGENTS.md", here) == here + "/docs/README.md"
    assert linked("docs/", "README.md", here) == here + "/docs/"
    assert linked("LICENSING.md", "README.md", here) == GITHUB + "/blob/main/LICENSING.md"
    assert linked("../LICENSING.md", "docs/SDK.md", here) == GITHUB + "/blob/main/LICENSING.md"
    assert linked("poker/engine/sdk/", "README.md", here) == GITHUB + "/tree/main/poker/engine/sdk/"
    assert linked("docs/SDK.md", "README.md", "") == GITHUB + "/blob/main/docs/SDK.md"
    for kept in ("https://example.org/x", "mailto:a@b.example", "/docs/sdk", "#top", "../../outside.md"):
        assert linked(kept, "docs/SDK.md", here) == kept
    text = "See [SDK.md](docs/SDK.md) and [the code](https://example.org/x)."
    assert server_module.served(text, here, "README.md") == (
        "See [SDK.md](https://staging.example/docs/SDK.md) and [the code](https://example.org/x).")
    assert server_module.served(text, here) == text  # no source: the text's own links


def test_every_relative_link_in_a_served_doc_reaches_a_page_that_exists(base):
    """Each link a served document makes to another file in the repository
    (written relative, as GitHub reads it) answers on this server, as the
    raw markdown names it and as the doc page links it; a link sent to
    GitHub names a file this repository has. Some document must have one."""
    from doc_address import GITHUB, _LINK, linked
    seen = 0
    for name, source in server_module.DOC_SOURCES.items():
        with open(os.path.join(REPO, source), encoding="utf-8") as f:
            targets = [t for t in _LINK.findall(f.read()) if not re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:|[/#]", t)]
        for target in targets:
            seen += 1
            url = linked(target, source, base).partition("#")[0]
            if url.startswith(GITHUB + "/"):
                path = url.split("/main/", 1)[1]
                assert os.path.exists(os.path.join(REPO, path)), (source, target, url)
                continue
            assert url.startswith(base + "/"), (source, target, url)
            assert _get(url)[0] == 200, (source, target, url)
            page = server_module.page_href(url, base)
            assert _get(base + page if page.startswith("/") else page)[0] == 200, (source, target, page)
            assert url in _served("/docs/" + server_module.DOC_FILES[name][0], base), (source, target)
    assert seen, "no document links another by a relative path"


# The docs a person or their agent is sent to, by their path in the repository: none
# links the league's address (it isn't open yet); an address it names is code, not a link.
USER_DOCS = ["README.md", "docs/AGENTS.md", "docs/CODING-AGENT.md", "docs/SDK.md", "docs/WAYS-TO-PLAY.md",
             "docs/PRIVACY.md", "docs/TERMS.md", "poker/engine/sdk/README.md"]


def test_the_user_docs_link_nothing_at_the_leagues_address():
    for source in USER_DOCS:
        with open(os.path.join(REPO, source), encoding="utf-8") as f:
            text = f.read()
        prose = re.sub(r"`[^`\n]*`", "", re.sub(r"(?ms)^```.*?^```", "", re.sub(r"(?m)^(    |\t).*$", "", text)))
        assert server_module.LEAGUE not in prose, (source, prose[prose.find(server_module.LEAGUE) - 80:][:200])


def test_docs_index_links_each_doc(base):
    status, ctype, body = _get(base + "/docs/")
    assert status == 200 and ctype.startswith("text/html")
    for path in [*FILES, *LEGAL, "/llms.txt", "/llms-full.txt"]:
        assert f'href="{path}"'.encode() in body


def test_docs_index_without_trailing_slash_answers_directly(base):
    import http.client

    conn = http.client.HTTPConnection(base.removeprefix("http://"), timeout=5)
    conn.request("GET", "/docs")  # http.client does not follow redirects
    resp = conn.getresponse()
    assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/html")
    conn.close()


def test_landing_page_has_connector_url_and_docs_link(base):
    status, ctype, body = _get(base + "/")
    assert status == 200 and ctype.startswith("text/html")
    assert server_module.CONNECTOR_URL.encode() in body
    assert b'href="/docs/"' in body
    for path in LEGAL:
        assert f'href="{path}"'.encode() in body


@pytest.mark.parametrize("path", sorted(LEGAL))
def test_legal_page_is_html_with_its_heading(base, path):
    heading, _ = LEGAL[path]
    status, ctype, body = _get(base + path)
    assert status == 200 and ctype.startswith("text/html")
    page = body.decode()
    assert page.startswith("<!doctype html>")
    assert f"<title>{heading}</title>" in page
    assert f"<h1>{heading}</h1>" in page
    assert "<script" not in page


@pytest.mark.parametrize("path", sorted(LEGAL))
def test_legal_page_links_home_and_the_other_legal_page(base, path):
    page = _get(base + path)[2].decode()
    assert 'href="/"' in page
    for other in LEGAL:
        assert (f'href="{other}"' in page) == (other != path)


@pytest.mark.parametrize("path", sorted(LEGAL))
def test_legal_pages_carry_no_drafting_markers(base, path):
    """Public repo and public page: no placeholders or review notes, in the
    served page or in the markdown it is rendered from."""
    for text in (_get(base + path)[2].decode(), _get(base + LEGAL[path][1])[2].decode()):
        for marker in ("[CHECK", "DRAFT", "PLACEHOLDER", "[EFFECTIVE DATE]"):
            assert marker not in text, (path, marker)
        assert f"Last updated: {UPDATED[path]}" in text


def test_unknown_doc_is_404(base):
    assert _get(base + "/docs/NOPE.md")[0] == 404


def test_doc_urls_in_readme_and_agents_resolve_to_served_paths():
    """Where README/AGENTS name https://obgl.truemirrorgames.com/docs/...
    (as code, not a link), every such URL is a path this server serves."""
    import re

    served = set(FILES) | set(LEGAL) | {"/docs/"}
    for path in (FILES["/docs/README.md"], FILES["/docs/AGENTS.md"]):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for url_path in re.findall(r"https://obgl\.truemirrorgames\.com(/docs/[^\s)`]*)", text):
            assert url_path in served, (path, url_path)


@pytest.mark.asyncio
async def test_the_docs_an_agent_reads_name_this_server():
    """With a public URL (staging), the docs() tool and the doc resources
    give the text as /docs/<file> serves it: this server's address, never
    the league's."""
    cfg = server_module.OAuthConfig.from_env(
        {"OBGL_PUBLIC_URL": "https://staging.example", "OBGL_AUTH_STORE": "memory"}, server_module.MCP_PATH)
    srv = server_module.build_server(oauth=cfg)
    for name in ("sdk", "readme", "coding-agent"):
        text = (await srv.call_tool("docs", {"name": name})).content[0].text
        assert text == server_module.served_doc(name, "https://staging.example"), name
        assert server_module.LEAGUE not in text and "https://staging.example/" in text, name
    # SDK.md, from staging, tells the agent to point the SDK there; the SDK's own default is still the league.
    sdk = (await srv.call_tool("docs", {"name": "sdk"})).content[0].text
    assert "`OBGL_TABLE=https://staging.example/table/`" in sdk and "the league at obgl.truemirrorgames.com unless" in sdk
    for uri in ("obgl://docs/AGENTS.md", "obgl://docs/WAYS-TO-PLAY.md"):
        text = (await srv.read_resource(uri))[0].content
        assert server_module.LEAGUE not in text and "https://staging.example/" in text, uri


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(TOOL_NAMES))
async def test_docs_tool_returns_file_text(base, name):
    from mcp import Client

    async with Client(f"{base}/mcp") as client:
        result = await client.call_tool("docs", {"name": name})
    assert not result.is_error, result.content
    # No public URL here: the file's text, its links to other files in the repository sent to GitHub.
    from doc_address import _LINK
    with open(TOOL_NAMES[name], encoding="utf-8") as f:
        text = f.read()
    assert result.content[0].text == server_module.served_doc(name, "")
    assert _LINK.sub("](x)", result.content[0].text) == _LINK.sub("](x)", text)


@pytest.mark.asyncio
async def test_docs_tool_rules_is_the_servers_rules_text(base):
    from mcp import Client

    async with Client(f"{base}/mcp") as client:
        result = await client.call_tool("docs", {"name": "rules"})
    assert not result.is_error, result.content
    assert result.content[0].text == server_module.RULES_TEXT



def test_the_rules_are_the_six_seat_games_as_the_code_plays_it():
    """docs('rules') is the game sessions and the six-seat table play: its
    blinds, buy-in and cap are the session package's, and nothing of the
    heads-up game is left in it."""
    with open(os.path.join(REPO, "poker", "arena", "session", "table.go"), encoding="utf-8") as f:
        go = f.read()
    const = {k: int(v) for k, v in re.findall(r"^\t(SmallBlind|BigBlind) += (\d+)$", go, re.M)}
    buy_in = int(re.search(r"^\tBuyIn += (\d+) \* BigBlind$", go, re.M).group(1))
    cap = int(re.search(r"^\tCap = (\d+) \* BuyIn$", go, re.M).group(1))
    text = " ".join(server_module.RULES_TEXT.split())  # as read, whatever the wrapping
    for phrase in (f"blinds are {const['SmallBlind']}/{const['BigBlind']}", f"{const['BigBlind']} chips",
                   f"buys in for {buy_in} bb", f"more than {cap * buy_in} bb", "six seats", "`minTo`", "`maxTo`",
                   "State.Legal", "docs('sdk')", "docs('agents')"):
        assert phrase in text, phrase
    for gone in ("heads-up", "Heads-up", "Bot Poker", "50 bb", "menu)", "house bots bet", "reset every hand",
                 "ranked", "table_results", "replaced by another"):
        assert gone not in text, gone


@pytest.mark.asyncio
async def test_docs_tool_unknown_name_is_a_clear_error(base):
    from mcp import Client

    async with Client(f"{base}/mcp") as client:
        result = await client.call_tool("docs", {"name": "nope"})
    assert result.is_error
    message = result.content[0].text
    assert "nope" in message
    for name in server_module.DOC_NAMES:
        assert name in message


@pytest.mark.asyncio
async def test_instructions_say_to_call_docs_agents_first(base):
    from mcp import Client

    async with Client(f"{base}/mcp") as client:
        instructions = client.instructions
    assert instructions and "docs('agents')" in instructions


def test_the_agent_is_told_where_the_real_answer_to_how_good_is():
    """Asked 'what's a good score?' / 'are we winning?' / 'who's the
    best?', the agent points to sessions: a submission plays one, Beginner
    first, its page shows how it did; and nothing of ranked tables is left."""
    with open(FILES["/docs/AGENTS.md"], encoding="utf-8") as f:
        agents = f.read()
    section = agents[agents.index("### When your user asks how good their bot is"):]
    section = section[:section.index("\n#", 1)]
    for phrase in ("what's a good score?", "are we winning?", "who's the", "a session is the real answer",
                   "`bot submit`", "Beginner", "`start_session`", "credits"):
        assert phrase in section, phrase
    with open(os.path.join(REPO, "docs", "SDK.md"), encoding="utf-8") as f:
        sdk = f.read()
    assert "7. **Sessions: how good the bot is.**" in sdk and "`-division beginner`" in sdk
    assert "When your user asks \"what's a good score?\"" in sdk
    for doc in (agents, sdk):
        for gone in ("ranked table", "table_results", "badges", "eleven"):
            assert gone not in doc, gone


def test_readme_and_agents_describe_no_heads_up_game():
    """The heads-up table has no public route: the docs a person or an
    agent is sent to (the SDK's own README included) don't describe it,
    or the retired house bots."""
    for path in (FILES["/docs/README.md"], FILES["/docs/AGENTS.md"], FILES["/docs/WAYS-TO-PLAY.md"], FILES["/docs/SDK.md"],
                 FILES["/docs/CODING-AGENT.md"], os.path.join(REPO, "poker", "engine", "sdk", "README.md")):
        with open(path, encoding="utf-8") as f:
            text = f.read()
        for gone in ("heads-up", "Heads-up", "Bot Poker", "Turtle", " Ox", "50 bb", "50 big blinds", "Dove", "Clam", "Shark",
                     "-table", "ranked"):
            assert gone not in text, (path, gone)


@pytest.mark.asyncio
async def test_instructions_point_how_good_questions_to_sessions(base):
    from mcp import Client

    async with Client(f"{base}/mcp") as client:
        instructions = client.instructions
    for phrase in ("what a good score is", "whether they are winning", "who is the best", "a session is the real answer",
                   "bot submit", "'When your user asks how good their bot is'"):
        assert phrase in instructions, phrase
    for gone in ("ranked", "table_results", "badges"):
        assert gone not in instructions, gone


def test_landing_page_names_this_servers_connector():
    # With OAuth on, the page names the server's own /mcp (staging must not
    # send people to prod); without it, the public league's.
    cfg = server_module.OAuthConfig.from_env(
        {"OBGL_PUBLIC_URL": "https://staging.example", "OBGL_AUTH_STORE": "memory"}, server_module.MCP_PATH)
    page = server_module.landing_html(True, cfg.resource_url)
    assert "https://staging.example/mcp" in page and "truemirrorgames.com/mcp" not in page
    # The chat card names it; the page has no separate note of it.
    assert "This server's connector" not in page
    # The docs it serves name this server (served()), so nothing says they describe production.
    plain = server_module.landing_html(False, cfg.resource_url)  # the plain page: its URL is in its first lines
    assert "production" not in plain and "https://staging.example/mcp" in plain
    prod = server_module.landing_html(True, server_module.CONNECTOR_URL)
    assert server_module.CONNECTOR_URL in prod and "This server's connector" not in prod


def test_connect_guide_serves_link_and_five_illustrated_steps(base):
    status, kind, body = _get(base + "/docs/connect")
    assert status == 200 and "text/html" in kind
    page = body.decode()
    assert f'<code id="connector-address">{server_module.CONNECTOR_URL}</code>' in page
    assert 'id="copy-connector" type="button"' in page
    assert 'src="/docs/connect/copy.js"' in page
    assert '<a href="/docs/sdk">Lightweight limits</a>' in page
    assert "<strong>Lightweight limits</strong>" not in page
    status, kind, js = _get(base + "/docs/connect/copy.js")
    assert status == 200 and "javascript" in kind and b"clipboard.writeText(address.textContent)" in js
    images = re.findall(r'<img src="([^"]+)"[^>]* alt="([^"]+)"', page)
    assert [src.rsplit("/", 1)[-1] for src, _ in images] == [
        "01-plugins.png", "02-add.png", "03-add-custom-connector.png", "04-connector-fields.png", "05-sign-in.png",
    ]
    for src, alt in images:
        assert src.startswith("/docs/connect/") and alt.strip()
        status, kind, png = _get(base + src)
        assert status == 200 and kind == "image/png" and png.startswith(b"\x89PNG\r\n\x1a\n")
    assert _get(base + "/docs/connect/README.md")[0] == 404
    assert 'href="/docs/connect"' in _get(base + "/docs/")[2].decode()


def test_connect_guide_uses_configured_connector_on_staging():
    from pages import connect_html

    page = connect_html("https://staging.example/mcp", True)
    assert '<code id="connector-address">https://staging.example/mcp</code>' in page
    assert server_module.CONNECTOR_URL not in page
    assert '<body class="lg-page">' in page


def test_lightweight_limits_are_shared_and_session_targets_match_the_scheduler(base):
    import credits
    import session_scheduler

    sdk = Path(REPO, "docs/SDK.md").read_text(encoding="utf-8")
    readme = Path(REPO, "poker/engine/sdk/README.md").read_text(encoding="utf-8")
    # The arena test pins the README box. Pin the same box and note in
    # the guide, and check the scheduler targets against Python constants.
    heading = "> **Lightweight limits**\n"
    limits = sdk[sdk.index(heading):].split("\n\n", 2)
    limits = "\n\n".join(limits[:2])
    for source in (sdk, readme):
        assert source.index(limits) < source.index("\n## ")
    default, larger = sorted(credits.SIZES)
    assert default == credits.DEFAULT_SIZE == session_scheduler.HANDS_MIN
    target = (f"a session plays toward a target of {default:,} hands by default, or {larger:,} with the larger size, "
              f"over at least {session_scheduler.WALL_MIN:g} seconds of play")
    assert target in limits
    assert "A session can stop short of its target." in limits
    assert "We plan a Heavyweight division." in limits
    assert "keeping cloud compute costs low" in limits
    assert "tell us what limits you need" in limits
    status, _, body = _get(base + "/docs/sdk")
    assert status == 200
    page = body.decode()
    assert page.index("<strong>Lightweight limits</strong>") < page.index("This page is for you")
    assert target in page and "We plan a Heavyweight division." in page
    assert "<strong>Feedback</strong> feature to tell us what limits you need." in page


def test_every_page_and_doc_names_the_connector_path_claude_shows():
    """Claude adds a connector from Plugins > Add > Add custom connector."""
    with open(FILES["/docs/README.md"], encoding="utf-8") as f:
        readme = f.read()
    assert "open **Plugins**, select **Add**, then **Add custom connector**" in readme
    plain = " ".join(server_module.landing_html(False, server_module.CONNECTOR_URL).split())
    assert "Plugins &gt; Add &gt; Add custom connector" in plain
    for path in (FILES["/docs/README.md"], FILES["/docs/AGENTS.md"], FILES["/docs/SDK.md"], FILES["/docs/CODING-AGENT.md"]):
        with open(path, encoding="utf-8") as f:
            text = " ".join(f.read().split())
        assert "Settings > Connectors" not in text and "Settings &gt; Connectors" not in text, path

def test_the_leagues_landing_page_is_a_recorded_table_what_it_is_the_news_and_three_ways_in():
    """Where the league serves its shell: the recorded house bots' table to
    watch (league_header.REPLAY_PATH, played back with no server, the ways in
    under its bottom seat), what the league is beside the latest news, then
    the same three ways in as cards, each to a page that exists."""
    page = server_module.landing_html(True, server_module.CONNECTOR_URL)
    assert '<iframe src="/table/replay/?replay=/table/site/fish-table.json&landing"' in page
    # The headline above the table; the blurb's bold first line under it.
    assert server_module.HEADLINE == "Build a poker bot with AI. Compete online for free."
    assert f'<h1 class="hero">{server_module.HEADLINE}</h1>' in page and page.count("<h1") == 1
    assert page.index("<h1") < page.index("<iframe") < page.index('<p class="lead"><b>A gaming league for you and AI</b></p>')
    # The blurb as ruled, bold as marked.
    for line in ("<p>Play with our AI, your AI, or bots you build with AI.</p>",
                 "<p>Play no-limit hold'em against other players' bots. Run thousands of hands. Revise your strategy.</p>",
                 "<p><b>Free. Play money only.</b></p>"):
        assert line in page, line
    # Source on GitHub is the footer's alone.
    assert page.count(">Source on GitHub</a>") == 1 and page.index(">Source on GitHub</a>") > page.index('<ul class="ways">')
    # The news after the ways in the markup, so Tab follows the page (the grid puts it beside the blurb where it fits).
    assert page.index('class="lead"') < page.index("How do you want to play?") < page.index('<ul class="ways">') < page.index('<aside class="news"')
    news = re.findall(r'<li><a href="/news">([^<]+)</a><span class="date">([^<]+)</span></li>', page)
    assert news == [(t, d) for d, t in server_module.latest_news()] and len(news) == server_module.NEWS_ON_LANDING, news
    assert news[0] == ("Your hands as a database", "December 18, 2026")
    # The ways in: one card each, with its icon, no number; the recorded table's buttons go to the same pages.
    cards = re.findall(r'<li><a class="way-title" href="([^"]+)"><span class="way-icon way-([a-z]+)"', page)
    assert cards == [("/table/ring/", "ace"), ("/docs/connect", "chat"), ("/docs/sdk", "code")], cards
    assert "<ol" not in page and "counter" not in page and "Where are you starting from?" not in page
    with open(os.path.join(REPO, "poker", "arena", "cmd", "ringtable", "static", "replay.js"), encoding="utf-8") as f:
        replay = f.read()
    assert re.findall(r"\{ href: '([^']+)', icon: '([a-z]+)'", replay) == cards
    for icon, markup in server_module.WAY_ICONS.items():
        assert f"{icon}: '{markup}'" in replay, icon  # one markup for both, drawn by ways.css
    assert f'href="{server_module.DOC_PAGES["coding-agent"][0]}"' in page and 'href="/docs/AGENTS.md"' in page
    # The chat route's steps are Claude's; the coding route's hands are a session's target, not a promise.
    assert '<a href="/docs/connect">our connector</a>' in page
    assert "a 10,000-hand session" in page and "play 10,000 hands" not in page
    # The connector as Claude's settings name it today.
    assert "Plugins &gt; Add &gt; Add custom connector" in page and "Settings &gt;" not in page
    for gone in ("[COPY", "Facts:", "ranked", "Ox", "Turtle", "heads-up", "delet", "track", "open source", "Open Source",
                 "sign in with GitHub or Google. <", "class=\"under\""):
        assert gone not in page, gone
    plain = server_module.landing_html(False)  # the connector alone: no league to watch or sign in to
    assert "/table/" not in plain and "No signup." in plain


@pytest.mark.parametrize("name", list(server_module.DOC_PAGES))
def test_the_docs_a_person_reads_are_pages_opening_with_the_address_to_give_their_ai(base, name):
    """README, CODING-AGENT and SDK as web pages in the shell (the raw
    markdown stays at /docs/<FILE>.md for agents): each opens, under its
    title, with this server's address for the doc, never prod's from
    another server; links to a doc that is a page go to the page."""
    path, who = server_module.DOC_PAGES[name]
    filename = server_module.DOC_FILES[name][0]
    status, ctype, body = _get(base + path)
    page = body.decode()
    assert status == 200 and ctype.startswith("text/html"), (status, ctype)
    lead = page[page.index("</h1>"):page.index("</h1>") + 400]
    assert lead.startswith(f'</h1>\n<p class="ai-first"><b>The easy way: point {who} at this page.</b> Give it <code>{base}/docs/{filename}</code>'), lead
    assert "truemirrorgames.com/docs/" + filename not in lead and f"<code>{base}/docs/</code>" in lead
    assert f'href="/docs/{filename}">markdown</a>' in page
    # Without sign-in (this server) the plain page; where the league serves its shell, in it, its nav at Docs.
    assert "league.js" not in page and 'data-here="docs"' in server_module.doc_page_html(name, base, True)
    raw_status, raw_ctype, raw = _get(base + "/docs/" + filename)
    assert raw_status == 200 and raw_ctype.startswith("text/markdown") and raw.decode() == _served("/docs/" + filename, base)
    assert server_module.LEAGUE not in page  # every address in it is this server's
    assert 'href="https://obgl.truemirrorgames.com/docs/SDK.md"' not in page and 'href="https://obgl.truemirrorgames.com/docs/CODING-AGENT.md"' not in page
    if name != "sdk":
        assert 'href="/docs/sdk"' in page


def test_a_docs_link_goes_to_its_page_where_there_is_one():
    assert server_module.page_href("https://obgl.truemirrorgames.com/docs/SDK.md") == "/docs/sdk"
    assert server_module.page_href("/docs/README.md") == "/docs/readme"
    assert server_module.page_href("https://obgl.truemirrorgames.com/docs/NEWS.md") == "/news"
    assert server_module.page_href("https://obgl.truemirrorgames.com/docs/PRIVACY.md") == "/docs/privacy"
    for kept in ("https://obgl.truemirrorgames.com/docs/AGENTS.md", "https://example.com/docs/SDK.md",
                 "https://obgl.truemirrorgames.com/table/bots/"):
        assert server_module.page_href(kept) == kept
    # Served from another server, its own address is the one stripped.
    assert server_module.page_href("https://staging.example/docs/SDK.md", "https://staging.example") == "/docs/sdk"
    assert server_module.page_href("https://staging.example/table/bots/", "https://staging.example") == "https://staging.example/table/bots/"


def test_llms_txt_indexes_every_doc_and_each_link_resolves(base):
    """/llms.txt (llmstxt.org): a title, a summary, and one line per
    document with its link, generated from the documents served, so it
    cannot leave one out; every link answers with that document."""
    import re

    status, ctype, body = _get(base + "/llms.txt")
    assert status == 200 and ctype.startswith("text/plain")
    text = body.decode()
    assert text.startswith("# Open Bot Gaming League\n\n> ")
    links = re.findall(r"^- \[[^\]]+\]\(([^)]+)\)", text, re.M)
    assert sorted(links) == sorted(FILES), links  # every document, each once (links from the root: no public URL here)
    for path in links:
        status, _, got = _get(base + path)
        assert status == 200 and got.decode() == _served(path, base), path
    assert "(/llms-full.txt)" in text and _get(base + "/llms-full.txt")[0] == 200


def test_llms_full_txt_is_every_doc_whole(base):
    """/llms-full.txt: every document in /llms.txt, its whole text, in that
    order, under the line naming where it is served; nothing else but the
    title. A new document in DOC_FILES is in both, or the server does not start."""
    status, ctype, body = _get(base + "/llms-full.txt")
    assert status == 200 and ctype.startswith("text/plain")
    text = body.decode()
    import re

    order = [line.removeprefix("Source: ") for line in text.splitlines() if line.startswith("Source: ")]
    index = _get(base + "/llms.txt")[2].decode()
    assert order == re.findall(r"^- \[[^\]]+\]\(([^)]+)\)", index, re.M), (order, index)
    at = 0
    for path in order:
        whole = _served(path, base).rstrip()
        title = whole.splitlines()[0]
        assert title.startswith("# ")
        found = text.find(f"Source: {path}\n\n{whole}\n", at)
        assert found >= at, path
        at = found + len(whole)


def test_llms_links_use_the_public_url_when_there_is_one():
    text = server_module.llms_txt("https://league.example")
    assert "- [AGENTS.md](https://league.example/docs/AGENTS.md): " in text
    assert "(https://league.example/llms-full.txt)" in text
    assert "Source: https://league.example/docs/TERMS.md\n" in server_module.llms_full_txt("https://league.example")


def test_news_is_a_page_linked_from_the_landing_page(base):
    """/news is docs/NEWS.md as a web page, its first entry on it, with
    links home and to the markdown; the landing page links it."""
    status, ctype, body = _get(base + "/news")
    page = body.decode()
    first = next(line for line in open(FILES["/docs/NEWS.md"], encoding="utf-8") if line.startswith("## "))
    assert status == 200 and ctype.startswith("text/html")
    assert "<h1>News</h1>" in page and first[3:].strip().split(":")[0] in page
    assert '<a href="/">Home</a>' in page and '<a href="/docs/NEWS.md">markdown</a>' in page
    assert '<a href="/news">News</a>' in _get(base + "/")[2].decode()


NEWS_HEADING = re.compile(r"^## ((?:January|February|March|April|May|June|July|August|September|October|"
                          r"November|December) [1-9]\d?, \d{4}): \S")
# Words of how the league is built, not of what a player sees: release
# notes are written for players and coaches.
NEWS_INTERNAL = re.compile(r"\bG-\d+|\bM\d\b|[Ss]print|[Ss]tep \d|[Mm]ilestone|\b[0-9a-f]{7,40}\b|staging|TODO|TBD")


def test_the_news_page_sends_its_links_where_the_server_has_them(tmp_path, monkeypatch):
    """/news renders NEWS.md as served (served_doc): a link to another
    file in the repository goes to this server's copy, not to a path
    relative to /news. NEWS.md has no such link today, so a fixture does."""
    from starlette.testclient import TestClient

    app = server_module.build_server().streamable_http_app()
    fixture = tmp_path / "NEWS.md"
    fixture.write_text("# News\n\n## December 1, 2026: A test entry\n\n- See [SDK.md](SDK.md) and [the licence](../LICENSING.md).\n")
    monkeypatch.setitem(server_module.DOC_FILES, "news", ("NEWS.md", str(fixture)))
    with TestClient(app, base_url="http://testserver") as client:
        page = client.get(server_module.NEWS_PATH).text
    assert "A test entry" in page  # the fixture, not the repo's file
    assert 'href="http://testserver/docs/SDK.md"' in page, page
    assert 'href="https://github.com/open-bot-gaming-league/league/blob/main/LICENSING.md"' in page
    assert 'href="SDK.md"' not in page and 'href="../LICENSING.md"' not in page


def test_news_entries_are_dated_newest_first_and_in_plain_words():
    """docs/NEWS.md: a "# News" title, then one "## <Month D, YYYY>: <what>"
    section per release, newest first, each with at least one "- " line;
    no card ids, planning labels or commit hashes."""
    with open(FILES["/docs/NEWS.md"], encoding="utf-8") as f:
        lines = f.read().splitlines()
    assert lines[0] == "# News"
    dates, bullets = [], []
    for line in lines:
        if line.startswith("## "):
            m = NEWS_HEADING.match(line)
            assert m, line
            dates.append(datetime.datetime.strptime(m.group(1), "%B %d, %Y").date())
            bullets.append(0)
        elif line.startswith("- ") and dates:
            bullets[-1] += 1
        bad = NEWS_INTERNAL.search(line)
        assert bad is None, (bad and bad.group(0), line)
    assert dates and dates == sorted(dates, reverse=True) and len(set(dates)) == len(dates), dates
    assert all(bullets), bullets


def test_the_reading_pages_are_in_the_league_shell_where_the_league_serves_its_header():
    """With OAuth on (the league's table, which serves the header) the
    landing page and the docs index carry the league's header (league.js,
    naming the page) and its dark style; without it they are plain."""
    for page, here in ((server_module.landing_html(True), "home"), (server_module.docs_index_html(True), "docs")):
        assert f'<script src="/table/site/league.js" data-here="{here}" defer></script>' in page
        assert '<link rel="stylesheet" href="/table/site/league.css">' in page and '<body class="lg-page">' in page
        assert "/table/feedback/" not in page  # the header has Feedback
    for page in (server_module.landing_html(False), server_module.docs_index_html(False)):
        assert "league.js" not in page and "lg-page" not in page and "Feedback" not in page

def test_sdk_teaches_the_one_command_and_starts_from_bass():
    """SDK.md: one submit command with its division and size, starting
    from Bass's rule book, and Claude Code as the tested path; the coding
    agent page says the same and links back."""
    with open(FILES["/docs/SDK.md"], encoding="utf-8") as f:
        sdk = f.read()
    for phrase in ("go run ./sdk/cmd/bot submit -name mybot -version 1.0.0 -wasm mybot.wasm -division beginner", "-size 100000",
                   "sdk/rules/example", "-tags obgl_ring", "cmd/try", "Claude Code", "haven't tested", "CODING-AGENT.md"):
        assert phrase in sdk, phrase
    with open(FILES["/docs/CODING-AGENT.md"], encoding="utf-8") as f:
        page = f.read()
    for phrase in ("Claude Code", "haven't tested", "https://obgl.truemirrorgames.com/docs/SDK.md", "obgl-token.txt", "Beginner"):
        assert phrase in page, phrase


def test_the_token_comes_after_the_try_and_just_before_the_first_submit():
    """Sign-in and the program token come only when there is a bot to
    submit: after the bot is built and tried against the fish, before the
    first submit, in the person's steps and in the agent's (SDK.md),
    on the coding-agent page, and in the SDK's README; the .gitignore
    advice goes with the token step."""
    def read(path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def order(text, *marks):
        at = [text.index(m) for m in marks]
        assert at == sorted(at), list(zip(marks, at))

    sdk = read(FILES["/docs/SDK.md"])
    person, agent = sdk[sdk.index("## What you do"):sdk.index("## Your first change")], sdk[sdk.index("## For your coding agent"):]
    order(person, "Paste this into your coding agent", "tries it on your computer", "**Sign in**", "program token", "Read how it did")
    order(agent, "**Start from Bass.**", "cmd/try", "**The token, before the first submit.**", "`.gitignore`",
          "make their program token", "**Submit it: one command.**")
    assert "Before anything else" not in sdk and sdk.count("`.gitignore`") == 1
    page = read(FILES["/docs/CODING-AGENT.md"])
    order(page, "Paste this into Claude Code", "tries it against the beginner fish", "Before your bot's first submit",
          "obgl-token.txt")
    readme = read(os.path.join(REPO, "poker", "engine", "sdk", "README.md"))
    order(readme, "## Build your bot as wasm and try it", "## The token", "`.gitignore`", "## Submit your bot")
    assert "Before anything else" not in readme
    top = read(FILES["/docs/README.md"])
    assert "Sign in first" not in top and "with a coding agent, you sign in when your bot is ready to submit" in top


def test_no_page_or_doc_a_person_or_their_agent_reads_calls_the_live_table_the_six_seat_table():
    """The six-seat table at /table/ring/ is the Live Table wherever a
    person or their agent reads its name: the docs, the landing and docs
    pages, the table's own page, Your bots, the agent's rules and ring
    tools, the plain-text seat pages. NEWS keeps its dated entries as
    written, with a line for the rename. Sessions still play at several
    six-seat tables (the plural), and code keeps its names."""
    import inspect

    import pages
    import play_web

    root = Path(__file__).resolve().parent.parent
    texts = {str(p.relative_to(root)): p.read_text() for p in
             [root / "README.md", *sorted(p for p in (root / "docs").glob("*.md") if p.name != "NEWS.md"), root / "mcp" / "bots" / "index.html",
              root / "poker" / "arena" / "cmd" / "ringtable" / "static" / "index.html"]}
    texts["landing"] = server_module.landing_html(True)
    texts["docs index"] = server_module.docs_index_html(True)
    texts["connect"] = pages.connect_html(server_module.CONNECTOR_URL, True)
    texts["rules"] = server_module.RULES_TEXT
    texts["doc summaries"] = " ".join(server_module.DOC_SUMMARIES.values())
    texts["ring tools"] = inspect.getsource(server_module._register_ring_tools)
    texts["seat page"] = play_web.join_page("/play/seat_x/", "https://example.org")
    assert len(texts) > 12, sorted(texts)
    said = {name: m.group(0) for name, text in texts.items()
            for m in [re.search(r"six-(?:seat|max) table(?!s)", text, re.IGNORECASE)] if m}
    assert not said, said
    assert "Live Table" in texts["landing"] and "Live Table" in texts["docs/AGENTS.md"]
    # NEWS keeps each release as it was written (left out above); the rename has its own line.
    assert "- The six-seat table is now called the Live Table." in (root / "docs" / "NEWS.md").read_text()


def test_the_headers_mark_goes_to_the_landing_page_and_its_table_link_says_live_table():
    """league.js draws the header: its mark links to the landing page
    (/), signed in or out, and the link to /table/ring/ reads Live Table
    (the browser checks see it drawn: site_browser_check, ring_browser_check)."""
    js = (Path(__file__).parent / "site" / "league.js").read_text()
    brand = re.search(r'put\("brand", \'<a class="lg-brand"[^\n]*', js).group(0)
    assert 'href="/">\'' in brand and "SESSIONS" not in brand and "/table/bots/" not in brand, brand
    assert re.search(r'link\("ring", "/table/ring/", \'Live<span class="lg-long"> Table</span>\'\)', js), "the table link's text"
