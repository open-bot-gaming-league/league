"""The browser table at /table (table_web.py), each account's one table
(tables.py) and program tokens (programs.py), over real HTTP: our server
in-process on a local socket, signed in through a fake GitHub
(oauth_testing.FakeIdP) so a browser and an agent can be the same account,
and the live table behind it (the `site` fixture, conftest.py).

The table-touching tests skip themselves if the live table at
localhost:9777/poker/ is not reachable.

    python -m pytest mcp/test_table_web.py -q
"""

import asyncio
import base64
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import oauth_testing as ot
from conftest import USER_A, USER_B
import account_web
import credits
import league_header
import table_web
from table_client import TableClient



def _table_up() -> bool:
    try:
        TableClient().info()
        return True
    except Exception:
        return False


needs_table = pytest.mark.skipif(not _table_up(), reason="live table not reachable at localhost:9777")


async def _to_a_decision(get_state, act, deal):
    """From a state, check/call (act) and deal until a decision is pending."""
    s = get_state
    for _ in range(40):
        if not s["over"] and s.get("legal"):
            return s
        s = await deal(s) if s["over"] else await act(s)
    raise AssertionError("no live decision")


def _move(s):
    """Check or call, as the {kind} form."""
    return {"kind": "check" if s["legal"]["check"] else "call"}


class Page:
    """The table's API as the page (or a program) calls it."""

    def __init__(self, http, headers=None):
        self.http, self.headers = http, headers or {}

    async def get(self, path, **params):
        return await self.http.get("/table/api/" + path, params=params, headers=self.headers)

    async def post(self, path, body):
        return await self.http.post("/table/api/" + path, json=body, headers=self.headers)

    async def state(self, **params):
        r = await self.get("state", **params)
        assert r.status_code == 200, r.text
        return r.json()

    async def decision(self):
        async def act(s):
            r = await self.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
            assert r.status_code == 200, r.text
            return r.json()

        async def deal(s):
            r = await self.post("next", {"hand": s["hand"]})
            assert r.status_code == 200, r.text
            return r.json()

        return await _to_a_decision(await self.state(), act, deal)


async def _program(browser, http, label="my bot"):
    """A program at the account's table: a token made on the page, sent by
    the program itself."""
    r = await Page(browser).post("token", {"label": label})
    assert r.status_code == 200, r.text
    return Page(http, {"Authorization": f"Bearer {r.json()['token']}"})


@pytest.mark.asyncio
async def test_an_old_ranked_results_link_says_ranked_tables_have_ended(site):
    """The league plays no ranked tables: an old results link, signed in or
    not, is a page saying so (410), in the league's shell, pointing at sessions."""
    async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
        r = await http.get("/table/results/abc123")
    assert r.status_code == 410 and "Ranked tables have ended" in r.text and "/table/sessions/" in r.text, r.text
    assert "league.js" in r.text and r.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
@needs_table
async def test_one_table_for_the_browser_and_no_heads_up_tools_for_the_agent(site):
    async with site.browser(USER_A) as browser:
        page = await browser.get("/table/")
        assert page.status_code == 200 and '<base href="/table/">' in page.text
        assert page.headers["referrer-policy"] == "no-referrer"
        assert '<script src="/table/site/league.js" data-here="hu" defer></script>' in page.text  # the league's header
        assert (await browser.get("/table/table.js")).status_code == 200
        info = (await browser.get("/table/api/info")).json()
        assert info["league"]["account"] == {"name": "alice"}
        assert "ranked" not in info["league"]  # the league plays no ranked tables
        p = Page(browser)
        first = await p.state()  # the table is made on first sight
        assert first["session"] and "presence" in first and "control" not in first
        assert (await p.state())["session"] == first["session"]  # ... and kept
        assert (await p.state(session=first["session"]))["session"] == first["session"]
        # The agent plays the six-seat table: none of the heads-up play tools are offered.
        async with ot.mcp_client(f"{site.base}/mcp", await site.agent_token(USER_A)) as mcp:
            tools = {t.name for t in (await mcp.list_tools()).tools}
            assert not tools & {"table", "state", "act", "next_hand", "score", "new_session"}, tools
        # A request from another origin is refused, signed in or not.
        r = await browser.post("/table/api/act", json={}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        # The page plays a whole hand on it.
        s = await p.decision()
        while not s["over"]:
            r = await p.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
            assert r.status_code == 200, r.text
            s = r.json()
        r = await p.post("next", {"hand": s["hand"]})
        assert r.status_code == 200 and r.json()["hand"] == s["hand"] + 1
        assert r.json()["presence"]["last"]["name"] == "you"


@pytest.mark.asyncio
@needs_table
async def test_whoever_moves_first_makes_the_decision(site):
    async with site.browser(USER_A) as browser, httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
        p, prog = Page(browser), await _program(browser, http)
        s = await prog.decision()
        # The browser makes the program's pending decision first ...
        r = await p.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
        assert r.status_code == 200, r.text
        assert r.json()["presence"]["last"]["name"] == "you"
        # ... so the program's move for it is the table's 409, and it reads the state again.
        r = await prog.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
        assert r.status_code == 409, r.text
        # Second to move, the browser gets the 409 the same way.
        s = await prog.decision()
        r = await prog.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
        assert r.status_code == 200, r.text
        r = await p.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
        assert r.status_code == 409
        assert (await p.state())["presence"]["last"]["name"] == "your program \u201cmy bot\u201d"


@pytest.mark.asyncio
@needs_table
async def test_reset_is_the_pages(site):
    async with site.browser(USER_A) as browser:
        p = Page(browser)
        s = await p.state()
        # The page resets: a new table, the score from zero.
        r = await p.post("new", {"seat": "bb", "opponent": s["opponent"]})
        assert r.status_code == 200, r.text
        fresh = r.json()
        assert fresh["session"] != s["session"] and fresh["seatMode"] == "bb" and fresh["hand"] == 1
        assert (await p.state())["session"] == fresh["session"]
        assert (await p.get("state", session=s["session"])).status_code == 404  # the old one is nobody's table now


@pytest.mark.asyncio
@needs_table
async def test_a_table_is_its_owners_only(site):
    async with site.browser(USER_A) as alice:
        s = await Page(alice).state()
    async with site.browser(USER_B) as bob:
        p = Page(bob)
        mine = await p.state()
        assert mine["session"] != s["session"]
        assert (await p.get("state", session=s["session"])).status_code == 404
        for path, body in (("act", {"session": s["session"], "hand": s["hand"], "step": s["step"], "kind": "call"}),
                           ("next", {"session": s["session"], "hand": s["hand"]})):
            r = await p.post(path, body)
            assert r.status_code == 404 and r.json() == {"error": "no such session"}, (path, r.text)


@pytest.mark.asyncio
@needs_table
async def test_a_program_token_plays_its_owners_table_and_nothing_else(site):
    async with site.browser(USER_A) as browser:
        page = Page(browser)
        table = await page.state()
        assert (await page.get("token")).json() == {"token": None}
        r = await page.post("token", {"label": "my bot"})
        assert r.status_code == 200, r.text
        made = r.json()
        token = made["token"]
        assert token.startswith("obgl_pt_") and made["label"] == "my bot"
        shown = (await page.get("token")).json()["token"]
        assert shown["id"] == made["id"] and shown["label"] == "my bot" and token not in repr(shown)

        async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
            prog = Page(http, {"Authorization": f"Bearer {token}"})
            s = await prog.decision()
            assert s["session"] == table["session"]
            r = await prog.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
            assert r.status_code == 200, r.text
            assert r.json()["presence"]["last"]["name"] == "your program \u201cmy bot\u201d"
            seen = (await page.state())["presence"]
            assert any(o["kind"] == "program" for o in seen["others"])
            # What the page alone may do.
            for path, body in (("new", {}), ("token", {"label": "x"}), ("token/regenerate", {}), ("token/revoke", {})):
                r = await prog.post(path, body)
                assert r.status_code == 403, (path, r.status_code)
            assert (await prog.get("token")).status_code == 403
            s = await prog.state()
            while not s["over"]:
                s = (await prog.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})).json()
            r = await prog.post("next", {"hand": s["hand"], "opponent": "ox"})
            assert r.status_code == 403 and "settings are changed on the table page" in r.json()["error"]
            assert (await prog.post("next", {"hand": s["hand"]})).status_code == 200
            # Not an MCP token, and not a key to anything else.
            r = await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"})
            assert r.status_code == 401
            # A bad token is a 401 even with the owner's cookies: the header decides.
            r = await browser.get("/table/api/state", headers={"Authorization": "Bearer obgl_pt_nope"})
            assert r.status_code == 401 and "program token" in r.json()["error"]
            # An agent's access token is not a program token either.
            agent = await site.agent_token(USER_A)
            assert (await http.get("/table/api/state", headers={"Authorization": f"Bearer {agent}"})).status_code == 401
            # Revoked: refused at once.
            assert (await page.post("token/revoke", {})).json() == {"revoked": True}
            assert (await prog.get("state")).status_code == 401
            assert (await page.get("token")).json() == {"token": None}


@pytest.mark.asyncio
@needs_table
async def test_a_program_token_is_rate_limited(site):
    async with site.browser(USER_A) as browser:
        token = (await Page(browser).post("token", {"label": "fast"})).json()["token"]
    async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
        prog = Page(http, {"Authorization": f"Bearer {token}"})
        # All at once, so a slow store (Firestore) cannot refill the bucket between them.
        answers = await asyncio.gather(*(prog.get("info") for _ in range(100)))
        codes = [r.status_code for r in answers]
        assert codes.count(200) >= 40 and 429 in codes and set(codes) <= {200, 429}, codes
        over = next(r for r in answers if r.status_code == 429)
        assert int(over.headers["retry-after"]) >= 1 and "requests a second" in over.json()["error"]


@pytest.mark.asyncio
@needs_table
async def test_one_program_token_an_account_regenerated_or_revoked(site):
    async with site.browser(USER_A) as browser, httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
        p = Page(browser)
        first = (await p.post("token", {"label": "bot"})).json()
        # A second while one exists: refused, and the first is still the one.
        r = await p.post("token", {"label": "another"})
        assert r.status_code == 409 and "regenerate" in r.json()["error"]
        assert (await p.get("token")).json()["token"]["id"] == first["id"]
        # Regenerate: the old token is refused at once, the new one works, still one, same name.
        new = (await p.post("token/regenerate", {})).json()
        assert new["token"] != first["token"] and new["label"] == "bot"
        old_prog = Page(http, {"Authorization": f"Bearer {first['token']}"})
        new_prog = Page(http, {"Authorization": f"Bearer {new['token']}"})
        assert (await old_prog.get("state")).status_code == 401
        assert (await new_prog.get("state")).status_code == 200
        assert (await p.get("token")).json()["token"]["id"] == new["id"]
        # Revoke, then make: works.
        assert (await p.post("token/revoke", {})).status_code == 200
        assert (await new_prog.get("state")).status_code == 401
        assert (await p.post("token/revoke", {})).status_code == 404
        again = await p.post("token", {"label": "bot 2"})
        assert again.status_code == 200
        assert (await Page(http, {"Authorization": f"Bearer {again.json()['token']}"}).get("state")).status_code == 200
        # Regenerate with none: makes one.
        assert (await p.post("token/revoke", {})).status_code == 200
        assert (await p.post("token/regenerate", {"label": "fresh"})).json()["label"] == "fresh"


@pytest.mark.asyncio
@needs_table
async def test_a_page_behind_a_finished_hand_is_shown_its_end(site):
    async with site.browser(USER_A) as browser, httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
        p, prog = Page(browser), await _program(browser, http)
        s = await prog.decision()
        hand = s["hand"]
        while not s["over"]:
            r = await prog.post("act", {"hand": s["hand"], "step": s["step"], **_move(s)})
            assert r.status_code == 200, r.text
            s = r.json()
        final = s
        final_events = (await p.state())["finished"]["events"]
        r = await prog.post("next", {"hand": hand})
        assert r.status_code == 200, r.text
        s = r.json()
        # The page last saw `hand` unfinished: it gets that hand's end first ...
        w = await p.state(brief="1", hand=hand, over="0")
        assert w["catchUp"] and w["hand"] == hand and w["over"] and w["net"] == final["net"]
        # ... then, having shown it, the hand in play, with the history to fill in.
        w = await p.state(brief="1", hand=hand, over="1")
        assert "catchUp" not in w and w["hand"] == s["hand"] and hand in [h["number"] for h in w["history"]]
        assert w["presence"]["hands"][str(hand)] == ["your program \u201cmy bot\u201d"]
        # Nothing new: no history resent.
        assert "history" not in await p.state(brief="1", hand=s["hand"])
        # A page replaying: the hands after the one it has, each with its moves.
        r = await p.state(since=str(hand - 1))
        assert r["history"][0]["number"] == hand and r["history"][0]["events"] == final_events
        assert (await p.get("state", since="x")).status_code == 400


@pytest.mark.asyncio
async def test_the_table_needs_sign_in_but_its_files_do_not(site):
    async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
        for path in ("/table", "/table/"):
            r = await http.get(path)
            assert r.status_code == 303, (path, r.status_code)
            assert r.headers["location"].startswith("/table/signin?next="), r.headers["location"]
        # An old watch link (from before one table per login) goes to the table, whatever it says.
        r = await http.get("/table/watch/sometoken")
        assert r.status_code == 303 and r.headers["location"] == "/table/"
        r = await http.get("/table/api/state", params={"session": "x"})
        assert r.status_code == 401 and r.json()["signIn"].startswith("/table/signin")
        for method, path in (("POST", "/table/api/new"), ("POST", "/table/api/act"), ("POST", "/table/api/next"),
                             ("GET", "/table/api/token"), ("POST", "/table/api/token"), ("POST", "/table/api/token/regenerate"),
                             ("POST", "/table/api/token/revoke")):
            r = await http.request(method, path, json={} if method == "POST" else None)
            assert r.status_code == 401, (path, r.status_code)
        # The sign-in refuses to send anyone off-site afterwards.
        r = await http.get("/table/signin", params={"next": "https://evil.example/"})
        assert r.status_code == 303
        assert "evil" not in r.cookies.get("obgl_table_signin", "")


@pytest.mark.asyncio
async def test_a_table_link_comes_back_whole_after_sign_in(site):
    """Any link to the table, its query included, is where sign-in returns
    the browser: not the bare table, and never off the table."""
    link = "/table/?session=abc&speed=2"
    async with httpx2.AsyncClient(base_url=site.base, timeout=30) as http:
        r = await http.get(link)
        assert r.status_code == 303
        loc = urlparse(r.headers["location"])
        assert loc.path == "/table/signin" and parse_qs(loc.query)["next"] == [link], r.headers["location"]
        site.fake.userinfo = USER_A
        assert await ot.table_sign_in(http, site.base, "github", next_path=link) == link
        # The page's own sign-in may carry the fragment too (the browser keeps it there).
        http.cookies.clear()
        assert await ot.table_sign_in(http, site.base, "github", next_path=link + "#speed=4") == link + "#speed=4"
    # What is not a path on the table, or is too long to carry, is the table.
    for bad in ("https://evil.example/table/", "//evil.example/", "/tablex/", "/table/\\evil", "/table/\r\nX: y",
                "/table/?" + "a" * 3000, None, "", "/table/..//evil", "/table/%2e%2e/x", "/table/./", "/table/a/%2E%2E/b"):
        assert account_web._safe_next(bad) == "/table/", bad
    assert account_web._safe_next("/table/ring/?table=0123abcd") == "/table/ring/?table=0123abcd"


@pytest.mark.asyncio
async def test_a_hand_made_signin_cookie_is_refused_or_sent_to_the_table(site):
    """The sign-in cookie comes back from the browser: a malformed one is a
    clean 400, and one without `next` finishes the sign-in at /table/."""
    def cookie(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode()

    async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
        for bad in ("", "not base64!", cookie(["a list"]), cookie({"state": "s"}), cookie({"verifier": "v", "next": "/table/"}),
                    cookie({"state": 1, "verifier": "v"})):
            r = await http.get("/table/signin/callback", params={"state": "s", "code": "c"},
                               headers={"Cookie": f"obgl_table_signin={bad}"})
            assert r.status_code == 400, (bad, r.status_code)
        # A real sign-in whose cookie lost its `next`: back to the table, signed in.
        r = await http.get("/table/signin", params={"next": "/table/"})
        pending = json.loads(base64.urlsafe_b64decode(r.cookies["obgl_table_signin"]))
        r = await http.get(r.headers["location"])  # /authorize
        login = urlparse(r.headers["location"])
        back = await ot.click_sign_in(http, site.base, parse_qs(login.query)["request"][0])
        http.cookies.clear()
        del pending["next"]
        r = await http.get(back, headers={"Cookie": f"obgl_table_signin={cookie(pending)}"})
        assert r.status_code == 303 and r.headers["location"] == "/table/", (r.status_code, r.text)
        assert "obgl_table_at" in r.cookies


class _InfoTable(BaseHTTPRequestHandler):
    """A Go table that answers api/info only: what the league's api/info
    asks of it before adding who is signed in."""

    def do_GET(self):  # noqa: N802
        body = json.dumps({"smallBlind": 50, "bigBlind": 100}).encode() if self.path == "/api/info" else b"{}"
        self.send_response(200 if self.path == "/api/info" else 404)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def info_table():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _InfoTable)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/"
    httpd.shutdown()
    thread.join(timeout=5)
    httpd.server_close()


@pytest.mark.asyncio
async def test_the_browser_stays_signed_in_through_a_refresh_and_signs_out(site_on, info_table):
    # Its own table for api/info, so it runs with or without a live one.
    with site_on(info_table) as site:
        async with site.browser(USER_A) as browser:
            assert (await browser.get("/table/api/info")).json()["league"]["account"]["name"] == "alice"
            old_refresh = browser.cookies.get("obgl_table_rt")
            # The access token runs out (here: is gone): the refresh token signs the
            # browser in again, as the same account, and both cookies rotate.
            browser.cookies.set("obgl_table_at", "obgl_at_expired", domain="127.0.0.1", path="/")
            r = await browser.get("/table/api/info")
            assert r.json()["league"]["account"]["name"] == "alice"
            assert "obgl_table_at=" in r.headers.get("set-cookie", "")
            assert browser.cookies.get("obgl_table_rt") != old_refresh
            # Sign out: the tokens are revoked and the cookies cleared.
            tokens = (browser.cookies.get("obgl_table_at"), browser.cookies.get("obgl_table_rt"))
            assert (await browser.post("/table/signout", json={})).status_code == 200
            assert (await browser.get("/table/api/info")).json()["league"]["account"] is None
            browser.cookies.set("obgl_table_at", tokens[0], domain="127.0.0.1", path="/")
            browser.cookies.set("obgl_table_rt", tokens[1], domain="127.0.0.1", path="/")
            assert (await browser.get("/table/api/info")).json()["league"]["account"] is None



def _token_cookies(http) -> dict[str, list[str]]:
    """The sign-in cookies the client holds: name -> the paths it holds them at."""
    out: dict[str, list[str]] = {}
    for c in http.cookies.jar:
        if c.name in ("obgl_table_at", "obgl_table_rt"):
            out.setdefault(c.name, []).append(c.path)
    return out


@pytest.mark.asyncio
async def test_the_sign_in_cookies_are_the_whole_sites(site_on, info_table):
    """Signed in, the browser holds its tokens for the whole site (Path=/),
    so a page anywhere on it is sent them, not only pages under /table."""
    with site_on(info_table) as site:
        async with site.browser(USER_A) as browser:
            assert _token_cookies(browser) == {"obgl_table_at": ["/"], "obgl_table_rt": ["/"]}
            sent = browser.build_request("GET", "/docs/").headers.get("cookie", "")
            assert "obgl_table_at=" in sent and "obgl_table_rt=" in sent


@pytest.mark.asyncio
async def test_a_browser_signed_in_before_keeps_its_sign_in_and_moves_to_the_site(site_on, info_table):
    """A browser signed in when the cookies were /table's holds them at
    Path=/table. It stays signed in; the next time its tokens are set (here
    a refresh) they move to Path=/ and the /table ones are cleared, so it
    never holds both. Signing out clears both paths."""
    with site_on(info_table) as site:
        async with site.browser(USER_A) as browser:
            at, rt = browser.cookies.get("obgl_table_at"), browser.cookies.get("obgl_table_rt")
            browser.cookies.clear()
            browser.cookies.set("obgl_table_at", at, domain="127.0.0.1", path="/table")
            browser.cookies.set("obgl_table_rt", rt, domain="127.0.0.1", path="/table")
            assert (await browser.get("/table/api/info")).json()["league"]["account"]["name"] == "alice"
            browser.cookies.set("obgl_table_at", "obgl_at_expired", domain="127.0.0.1", path="/table")
            r = await browser.get("/table/api/info")
            assert r.json()["league"]["account"]["name"] == "alice"
            assert _token_cookies(browser) == {"obgl_table_at": ["/"], "obgl_table_rt": ["/"]}, r.headers.get_list("set-cookie")
            assert (await browser.get("/table/api/info")).json()["league"]["account"]["name"] == "alice"
            browser.cookies.set("obgl_table_rt", "obgl_rt_old", domain="127.0.0.1", path="/table")  # a stray old one
            assert (await browser.post("/table/signout", json={})).status_code == 200
            assert _token_cookies(browser) == {}



@pytest.mark.asyncio
async def test_an_agent_can_check_its_program_token_names_its_user(site_on, info_table):
    """Your bots tells the user to ask their agent whether it can
    reach the league with the token: api/info with the token names the
    account it plays as, and with a bad one says so (401)."""
    with site_on(info_table) as site:
        async with site.browser(USER_A) as browser:
            token = (await browser.post("/table/api/token", json={"label": "mine"})).json()["token"]
        async with httpx2.AsyncClient(base_url=site.base) as http:
            r = await http.get("/table/api/info", headers={"Authorization": f"Bearer {token}"})
            assert r.status_code == 200 and r.json()["league"]["account"]["name"] == "alice", r.text
            r = await http.get("/table/api/info", headers={"Authorization": "Bearer obgl_pt_wrong"})
            assert r.status_code == 401


def test_every_file_the_page_imports_is_served():
    """table.js's imports are fetched through the league at /table/<file>:
    one missing from ASSETS is a 404 and a page that never starts."""
    import re as _re
    static = os.path.join(os.path.dirname(__file__), "..", "poker", "engine", "cmd", "table", "static")
    with open(os.path.join(static, "table.js"), encoding="utf-8") as f:
        imported = set(_re.findall(r"""^import .* from '\./([^']+)';""", f.read(), _re.M))
    assert imported and imported <= set(table_web.ASSETS), imported - set(table_web.ASSETS)


@pytest.mark.asyncio
async def test_the_league_header_is_served_to_every_page_and_says_who_is_signed_in(site_on, info_table):
    """One header for the whole site (mcp/site/league.js): its files, and
    what it shows of the signed-in browser and the site's pages."""
    with site_on(info_table) as site:
        async with httpx2.AsyncClient(base_url=site.base) as http:
            r = await http.get("/table/site/api/header")
            assert r.status_code == 401 and r.json()["signIn"].startswith("/table/signin")
            assert r.json()["nav"] == {"sessions": False, "ring": False}  # signed out, the header still has its nav
            for name in league_header.SITE_FILES:
                r = await http.get(f"/table/site/{name}")
                assert r.status_code == 200 and r.content == league_header.SITE_FILES[name].read_bytes(), name
            for path in ("/table/site/table_web.py", "/table/site/%2E%2E%2Ftable_web.py", "/table/site/league.html"):
                assert (await http.get(path)).status_code == 404, path
        async with site.browser(USER_A) as browser:
            header = (await browser.get("/table/site/api/header")).json()
            assert header == {"account": {"name": "alice"}, "signOut": "/table/signout",
                              "nav": {"sessions": False, "ring": False}}  # neither page is registered here


@pytest.mark.asyncio
async def test_feedback_is_sent_from_any_page_signed_in_or_not(site_on, info_table):
    """POST /table/site/api/feedback (feedback.py): from a page of this site
    only, as JSON; it names the signed-in account, or none; the feedback
    page is the box with the header, under the table pages' policy."""
    import secrets

    import feedback as fb
    tag = secrets.token_hex(4)  # this run's feedback and address, in a store an earlier run may have written to
    addr = "10.%d.%d.%d" % tuple(secrets.token_bytes(3))

    async def sent():
        return {fid: r for fid, r in [(k, await site.store.get(fb.KIND, k)) for k in await _feedback_ids(site.store)]}

    with site_on(info_table) as site:
        async with httpx2.AsyncClient(base_url=site.base) as http:
            r = await http.post("/table/site/api/feedback", json={"text": "hi " + tag, "page": site.base + "/docs/"},
                                headers={"x-forwarded-for": "6.6.6.6, " + addr})
            assert r.status_code == 204, r.text
            assert (await http.post("/table/site/api/feedback", json={"text": "x"},
                                    headers={"Origin": "https://elsewhere.example"})).status_code == 403
            assert (await http.post("/table/site/api/feedback", content=b'{"text": "x"}',
                                    headers={"Content-Type": "text/plain"})).status_code == 415
            assert (await http.post("/table/site/api/feedback", json={"text": " "})).json()["error"] == "write something first"
            # A body is measured before it is parsed: past BODY_MAX it is refused, with a length or chunked.
            # (A short text and a long other field: past the cap, the body is not parsed at all.)
            big = json.dumps({"text": "big " + tag, "pad": "y" * account_web.BODY_MAX}).encode()
            assert (await http.post("/table/site/api/feedback", content=big,
                                    headers={"Content-Type": "application/json"})).status_code == 413

            async def chunks():
                for i in range(0, len(big), 4096):
                    yield big[i:i + 4096]
            assert (await http.post("/table/site/api/feedback", content=chunks(),
                                    headers={"Content-Type": "application/json"})).status_code == 413
            for _ in range(fb.ADDRESS_RATE - 1):
                assert (await http.post("/table/site/api/feedback", json={"text": "x " + tag},
                                        headers={"x-forwarded-for": addr})).status_code == 204
            r = await http.post("/table/site/api/feedback", json={"text": "x"}, headers={"x-forwarded-for": addr})
            assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
            page = await http.get("/table/feedback/?from=/docs/")
            assert page.status_code == 200 and 'data-here="feedback"' in page.text
            assert "script-src" not in page.headers["content-security-policy"] and "default-src 'self'" in page.headers["content-security-policy"]
            assert (await http.get("/table/feedback")).status_code == 200
            for path, here in (("/", "home"), ("/docs/", "docs"), ("/docs/privacy", "legal"), ("/docs/terms", "legal"),
                               ("/news", "news")):  # the reading pages: the league's header, with its Feedback
                text = (await http.get(path)).text
                assert f'data-here="{here}"' in text and "/table/feedback/" not in text, path
        async with site.browser(USER_A) as browser:
            assert (await browser.post("/table/site/api/feedback", json={"text": "the dock " + tag, "page": "p"})).status_code == 204
        got = sorted((r["text"], r["account"], r["page"]) for r in (await sent()).values() if r["text"].endswith(tag))
        assert got[0] == ("hi " + tag, None, site.base + "/docs/") and ("the dock " + tag, "github:1001", "p") in got
        assert len(got) == 1 + (fb.ADDRESS_RATE - 1) + 1


async def _feedback_ids(store):
    """The ids of the feedback filed in a test's store (memory, or Firestore's emulator)."""
    if hasattr(store, "_data"):
        return list(store._data["feedback"])
    return [d.id async for d in store._db().collection("oauth_feedback").stream()]


@pytest.mark.asyncio
async def test_where_sessions_are_queued_the_header_has_the_accounts_credits(bot_site, info_table, monkeypatch):
    """Sessions cost credits (credits.py): where they are queued here, the
    header shows the signed-in account's balance. Asking for it is a
    signed-in visit, the daily log-in reward's: given once a Pacific day,
    and a second ask that day writes nothing."""
    import session_blobs
    from conftest import Wiring
    from session_queue import SessionQueue
    from session_start import SessionStarter

    # Sessions are started only where they are watched: the cloud's session pages.
    monkeypatch.setenv("OBGL_SESSION_HANDS_BUCKET", "hands")
    monkeypatch.delenv("OBGL_SESSIONS_DIR", raising=False)
    monkeypatch.setattr(session_blobs, "GcsBlobs", lambda bucket: session_blobs.MemoryBlobs())

    def nothing(*_):
        raise AssertionError("no session is queued here")

    stores = []

    def wiring(base, store):
        stores.append(store)
        return Wiring(None, session_starter=SessionStarter(SessionQueue(store, nothing, nothing), None, "b", []))

    with bot_site(wiring, info_table) as site:
        async with site.browser(USER_A) as browser:
            header = (await browser.get("/table/site/api/header")).json()
            assert header["credits"] == 1000 and header["account"] == {"name": "alice"}  # a new account's first reward
            me, today = f"github:{USER_A['id']}", credits.day(time.time())
            assert await stores[0].get("credits", me) == {"balance": 1000, "day": today}
            await stores[0].put("credits", me, {"balance": 300, "day": today})
            assert (await browser.get("/table/site/api/header")).json()["credits"] == 300  # the day's reward was given
            await stores[0].put("credits", me, {"balance": 300, "day": "2026-01-01"})
            await stores[0].put("credits-reward", me, {"rewarded": "2026-01-01"})
            assert (await browser.get("/table/site/api/header")).json()["credits"] == 1300  # a new day: given, banked
            assert await stores[0].get("credits", me) == {"balance": 1300, "day": today}
            assert await stores[0].get("credits-reward", me) == {"rewarded": today}


def test_a_table_page_gets_the_league_header_once_in_its_head():
    page = b"<!doctype html>\n<html><head>\n<title>t</title></head><body></body></html>"
    got = league_header.with_league_header(page, "ring").decode()
    assert got.count("/table/site/league.js") == got.count("/table/site/league.css") == 1
    head = got[got.index("<head>"):got.index("</head>")]
    assert 'data-here="ring"' in head and "/table/site/league.css" in head
    with pytest.raises(AssertionError):
        league_header.with_league_header(b"<html><body></body></html>", "hu")
