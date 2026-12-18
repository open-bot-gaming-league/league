"""The site's account surface (account_web.py) over real HTTP, signed in
through the fake GitHub: Your bots, the program token's API, and the
URLs that take a program token, where coaches' programs and the SDK call
them."""

import anyio
import httpx2
import pytest

from bot_files import LocalFiles
from bot_check import LocalCheck
from bots import Bots, Limits
from conftest import USER_A, _site
from oauth.store import MemoryStore
from test_ring_web import FakeRing, ring_site  # noqa: F401  (the ring_site fixture, and the fake it serves)


@pytest.mark.asyncio
async def test_the_recorded_table_to_replay_is_public_and_framed_by_this_site_only(site):
    """/table/replay/ (league_header.REPLAY_PATH): the six-seat table's own
    page and files, the cards' too, and the landing page's recording, to
    anyone; framed by this site's pages only; nothing else under it."""
    async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
        page = await http.get("/table/replay/")
        assert page.status_code == 200 and 'src="ring.js"' in page.text
        assert page.headers["content-security-policy"] == "frame-ancestors 'self'"
        for name in ("ring.js", "replay.js", "cardmotion.js", "ring.css", "cards/AS.svg", "cards/TD.svg"):
            assert (await http.get(f"/table/replay/{name}")).status_code == 200, name
        for path in ("/table/replay/API.md", "/table/replay/../server.go", "/table/replay/cards/..%2F..%2Fmain.go",
                     "/table/replay/cards/", "/table/replay/nothing.js"):
            assert (await http.get(path)).status_code == 404, path
        rec = (await http.get("/table/site/fish-table.json")).json()
        assert rec["info"]["bigBlind"] and rec["states"][0]["hand"] == 0 and len(rec["states"]) > 20
        assert all(len(s["cards"]) == 2 for s in rec["states"][1]["seats"])  # watched: every seat's cards


@pytest.mark.asyncio
async def test_your_bots_needs_sign_in_but_its_files_do_not(site):
    async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
        for path in ("/table/bots", "/table/bots/", "/table/bots/new"):
            r = await http.get(path)
            assert r.status_code == 303 and r.headers["location"] == "/table/signin?next=" + path.replace("/", "%2F"), path
        for name in ("bots.js", "bots.css", "new.js"):
            assert (await http.get(f"/table/bots/static/{name}")).status_code == 200, name
        for path in ("/table/bots/static/index.html", "/table/bots/static/new.html", "/table/bots/static/..%2Faccount_web.py",
                     "/table/bots/static/nothing.js"):
            assert (await http.get(path)).status_code == 404, path
    async with site.browser(USER_A) as browser:
        page = await browser.get("/table/bots/")
        assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
        assert '<script src="/table/site/league.js" data-here="bots" defer></script>' in page.text  # the league's header
        # The versions' Division column has the help bubble saying what each division is.
        assert '<script src="/table/site/help.js" defer></script>' in page.text and "/table/site/help.css" in page.text
        bubble = page.text[page.text.index('<span class="help" id="division-help">'):]
        bubble = bubble[:bubble.index("</th>")]
        for said in ("Beginner:", "Practice Bot:", "League Bot:", "One bot per coach at any session table", "defends in other coaches' sessions",
                     "until enough other coaches have League bots", "A League entry can't be withdrawn"):
            assert said in bubble, said
        assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
        # New Bot Version: its own page; the key is minted by its script, never in the page itself.
        page = await browser.get("/table/bots/new")
        assert page.status_code == 200 and page.headers["cache-control"] == "no-store" and "obgl_sk_" not in page.text
        assert '<script src="/table/bots/static/new.js" defer></script>' in page.text and 'data-here="bots"' in page.text
        assert "When your agent submits, your bot plays its first session. Watch it on" in page.text


@pytest.mark.asyncio
async def test_table_is_where_sign_in_lands_and_the_heads_up_table_has_closed(site):
    """/table/ (where sign-in lands) and an old watch link go on to Your bots
    here (no session pages); an old ranked table's link says those ended;
    the heads-up table's API answers 410 to anyone; api/info stays, saying
    who a program token or the cookies sign in as."""
    async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
        for path in ("/table", "/table/", "/table/watch/anything"):
            r = await http.get(path)
            assert r.status_code == 303 and r.headers["location"] == "/table/bots/", path
        r = await http.get("/table/results/t1")
        assert r.status_code == 410 and "Ranked tables have ended" in r.text
        for method, path in (("GET", "state"), ("POST", "act"), ("POST", "next"), ("POST", "new")):
            r = await http.request(method, f"/table/api/{path}", json={} if method == "POST" else None)
            assert r.status_code == 410 and "heads-up table has closed" in r.json()["error"], path
        for name in ("table.js", "table.css"):  # the heads-up page's files are gone with it
            assert (await http.get(f"/table/{name}")).status_code == 404, name
        anon = (await http.get("/table/api/info")).json()
        assert anon["league"]["account"] is None and anon["league"]["signIn"].startswith("/table/signin")
        assert (await http.get("/table/api/info", headers={"Authorization": "Bearer obgl_pt_nope"})).status_code == 401
    async with site.browser(USER_A) as browser:
        assert (await browser.get("/table/api/info")).json()["league"]["account"] == {"name": "alice"}
        made = (await browser.post("/table/api/token/regenerate", json={"label": "check"})).json()
        async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
            auth = {"Authorization": f"Bearer {made['token']}"}
            assert (await http.get("/table/api/info", headers=auth)).json()["league"]["account"] == {"name": "alice"}
            assert (await http.get("/table/api/state", headers=auth)).status_code == 410
            await browser.post("/table/api/token/revoke", json={})
            assert (await http.get("/table/api/info", headers=auth)).status_code == 401


@pytest.mark.asyncio
async def test_the_program_token_is_made_by_the_signed_in_page_alone(site):
    """One token an account, made, regenerated and revoked by the signed-in
    browser at /table/api/token; a program token cannot touch it (403), and a
    token that is not one is told where tokens are made (401)."""
    async with site.browser(USER_A) as browser, httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
        assert (await browser.get("/table/api/token")).json() == {"token": None}
        first = (await browser.post("/table/api/token", json={"label": "bot"})).json()
        assert first["token"].startswith("obgl_pt_") and first["label"] == "bot"
        r = await browser.post("/table/api/token", json={"label": "another"})
        assert r.status_code == 409 and "regenerate" in r.json()["error"]
        shown = (await browser.get("/table/api/token")).json()["token"]
        assert shown["id"] == first["id"] and "token" not in shown
        prog = {"Authorization": f"Bearer {first['token']}"}
        for method, path in (("GET", "token"), ("POST", "token"), ("POST", "token/regenerate"), ("POST", "token/revoke")):
            r = await http.request(method, f"/table/api/{path}", headers=prog, json={} if method == "POST" else None)
            assert r.status_code == 403 and "not a program token" in r.json()["error"], (path, r.text)
        new = (await browser.post("/table/api/token/regenerate", json={})).json()
        assert new["token"] != first["token"] and new["label"] == "bot"
        r = await http.get("/table/api/token", headers=prog)  # the old one: no longer a token
        assert r.status_code == 401 and r.json()["error"].endswith(f"make one on Your bots, {site.base}/table/bots/")
        assert (await browser.post("/table/api/token/revoke", json={})).status_code == 200
        assert (await browser.post("/table/api/token/revoke", json={})).status_code == 404
        # The page's changes come only from the page: another origin is refused.
        r = await browser.post("/table/api/token", json={"label": "x"}, headers={"Origin": "https://evil.example"})
        assert r.status_code == 403
        assert (await browser.post("/table/api/token/regenerate", json={"label": "fresh"})).json()["label"] == "fresh"


def _no_check(_wasm):
    raise AssertionError("no submission is finalized here")


@pytest.mark.asyncio
async def test_a_program_token_still_submits_bots_at_the_same_urls(bot_site, tmp_path):
    """The SDK's bot submit calls /table/api/bots/...: those URLs answer a
    program token as they did (the bot routes, not a 404)."""
    def bots(base, store):
        return Bots(store, LocalFiles(str(tmp_path / "store"), base), LocalCheck(_no_check), Limits())

    with bot_site(bots) as site:
        async with site.browser(USER_A) as browser:
            token = (await browser.post("/table/api/token", json={"label": "agent"})).json()["token"]
        async with httpx2.AsyncClient(base_url=site.base, timeout=10) as http:
            prog = {"Authorization": f"Bearer {token}"}
            r = await http.get("/table/api/bots", headers=prog)
            assert r.status_code == 200 and r.json() == {"bots": [], "open": None, "latest": {}}, r.text
            r = await http.post("/table/api/bots/submissions", headers=prog, json={"name": "x"})
            assert r.status_code == 400 and r.json()["problems"], r.text  # refused by the submission rules
            assert (await http.get("/table/api/bots/submissions/nope", headers=prog)).status_code == 404
            assert (await http.get("/table/api/bots", headers={"Authorization": "Bearer obgl_pt_wrong"})).status_code == 401


@pytest.mark.asyncio
async def test_a_program_token_still_plays_the_six_seat_table_at_the_same_urls(ring_site):  # noqa: F811
    async with ring_site.browser(USER_A) as browser:
        token = (await browser.post("/table/api/token", json={"label": "agent"})).json()["token"]
    async with httpx2.AsyncClient(base_url=ring_site.base, timeout=10) as http:
        prog = {"Authorization": f"Bearer {token}"}
        assert (await http.get("/table/ring/api/info", headers=prog)).json() == {"seats": 6}
        r = await http.post("/table/ring/api/new", headers=prog, json={"play": True})
        assert r.status_code == 200 and r.json()["table"] in FakeRing.tables, r.text


class _LateReads(MemoryStore):
    """A store whose reads answer a moment late, as a remote store's do:
    another request may write in between."""

    async def get(self, kind, key):
        got = await super().get(kind, key)
        await anyio.sleep(0.01)
        return got


@pytest.mark.asyncio
async def test_two_tokens_asked_for_at_once_make_one(serve_asgi, free_port):
    """Asked for twice at once (two tabs), the account still has one token:
    one ask makes it, the others are refused as if they came second, and
    the store holds that one token alone, so revoking it leaves none. The
    store's reads answer late, so the asks would interleave without the
    server's lock."""
    store = _LateReads()
    with _site(serve_asgi, free_port, store) as site:
        async with site.browser(USER_A) as browser:
            got = []

            async def make(n):
                got.append((await browser.post("/table/api/token", json={"label": f"tab {n}"})).status_code)

            async with anyio.create_task_group() as tg:
                for n in range(6):
                    tg.start_soon(make, n)
            assert sorted(got) == [200] + [409] * 5, got
            account = f"github:{USER_A['id']}"
            assert len((await store.get("account-programs", account))["tokens"]) == 1
            assert sum(v["account"] == account for v in store._data["program-tokens"].values()) == 1
