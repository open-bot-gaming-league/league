"""The sign-in allowlist (oauth/allowlist.py): with OBGL_SIGNIN_ALLOWLIST
set, only listed accounts finish signing in; a list that can't be read
refuses everyone; without the setting, nothing changes. Driven through the
real routes (/authorize, the sign-in page, a fake GitHub, /token), once on
the memory store and again on Firestore when FIRESTORE_EMULATOR_HOST names
an emulator; plus the startup checks and deploy/cloudrun/allowlist.py.

    python -m pytest mcp/test_allowlist.py -q
"""

import json
import os
import re
import subprocess
import sys
import uuid
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest
import pytest_asyncio

import oauth_testing as ot
import server as server_module
from oauth import OAuthConfig, allowlist
from oauth.idp import github
from oauth.store import FileStore, FirestoreStore, MemoryStore

BASE = "http://127.0.0.1:8123"
RESOURCE = BASE + "/mcp"
OCTO = "github:4242"  # the fake GitHub's user
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADMIN = os.path.join(REPO, "deploy", "cloudrun", "allowlist.py")


class BrokenListStore(MemoryStore):
    """A store whose read of the list fails (Firestore down, permissions)."""

    async def get(self, kind, key):
        if kind == allowlist.KIND:
            raise RuntimeError("store unreachable")
        return await super().get(kind, key)


@pytest.fixture(params=["memory", "firestore"])
def store(request):
    if request.param == "memory":
        return MemoryStore()
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    return FirestoreStore(f"demo-obgl-{uuid.uuid4().hex[:12]}")


@pytest.fixture
def idp_base(serve_asgi):
    with serve_asgi(ot.FakeIdP({"id": 4242, "login": "octo"}).app) as idp_base:
        yield idp_base


def _config(store, idp_base, on):
    idp = github(ot.UPSTREAM_ID, ot.UPSTREAM_SECRET, f"{BASE}/login/github/callback",
                 authorize_endpoint=f"{idp_base}/authorize", token_endpoint=f"{idp_base}/token",
                 userinfo_endpoint=f"{idp_base}/userinfo")
    return OAuthConfig(public_url=BASE, mcp_path="/mcp", store=store, idps=[idp], allowlist_on=on)


@pytest_asyncio.fixture
async def site(idp_base):
    """site(store, on) -> an http client on our app with that store and setting."""
    clients = []

    async def make(store, on):
        app = server_module.build_server("http://127.0.0.1:1/", _config(store, idp_base, on)).streamable_http_app()
        c = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE,
                               mounts={idp_base: httpx2.AsyncHTTPTransport()})
        clients.append(c)
        return c

    yield make
    for c in clients:
        await c.aclose()


async def _callback(http):
    """Register, /authorize, click GitHub, follow the fake IdP back: our
    callback's response (303 on to the client, or a refusal page)."""
    client = await ot.register(http, BASE)
    verifier, challenge = ot.pkce_pair()
    request_id = await ot.start_authorize(http, BASE, client, challenge=challenge, state="s", resource=RESOURCE)
    r = await http.post("/login/github", data={"request": request_id})
    assert r.status_code == 303, r.text
    r = await http.get(r.headers["location"])
    back = urlparse(r.headers["location"])
    return client, verifier, await http.get(f"{back.path}?{back.query}")


async def _list(store, accounts):
    await store.put(allowlist.KIND, allowlist.KEY, {"accounts": accounts})


# ---- off: exactly as before --------------------------------------------------

@pytest.mark.asyncio
async def test_off_anyone_signs_in_and_the_list_is_never_read(site):
    http = await site(BrokenListStore(), on=False)  # a read of the list would raise
    _, _, r = await _callback(http)
    assert r.status_code == 303 and "code=" in r.headers["location"]
    assert "Invite only" not in (await http.get("/version")).text
    assert (await http.get("/version")).json()["signin_allowlist"] is False


# ---- on ------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_on_a_listed_github_id_signs_in_and_gets_tokens(site, store):
    await _list(store, {OCTO: "octo"})
    http = await site(store, on=True)
    client, verifier, r = await _callback(http)
    assert r.status_code == 303, r.text
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    tok = await ot.exchange_code(http, BASE, client, code, verifier, resource=RESOURCE)
    assert tok.status_code == 200, tok.text
    assert (await http.get("/version")).json()["signin_allowlist"] is True


@pytest.mark.asyncio
async def test_on_matching_is_by_numeric_id_not_by_name(site, store):
    await _list(store, {"github:9999": "octo"})  # the right login, the wrong id
    http = await site(store, on=True)
    _, _, r = await _callback(http)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_on_not_listed_gets_the_invite_only_page_and_leaves_no_account(site, store):
    await _list(store, {"github:1": "someone"})
    http = await site(store, on=True)
    _, _, r = await _callback(http)
    assert r.status_code == 403
    assert "invite only" in r.text and OCTO in r.text and "octo" in r.text
    assert "code=" not in r.headers.get("location", "")
    assert await store.get("accounts", OCTO) is None


@pytest.mark.asyncio
async def test_on_an_empty_list_lets_nobody_in(site, store):
    await _list(store, {})
    http = await site(store, on=True)
    _, _, r = await _callback(http)
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_on_a_missing_list_refuses_sign_in(site, store):
    http = await site(store, on=True)
    _, _, r = await _callback(http)
    assert r.status_code == 503 and "unavailable" in r.text
    assert await store.get("accounts", OCTO) is None


@pytest.mark.asyncio
async def test_on_an_unreadable_list_refuses_sign_in(site):
    http = await site(BrokenListStore(), on=True)
    _, _, r = await _callback(http)
    assert r.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("record", [
    {}, {"accounts": []}, {"accounts": {OCTO: 1}}, {"accounts": {OCTO: "octo"}, "extra": 1}, {"Accounts": {OCTO: "octo"}},
])
async def test_on_a_malformed_list_refuses_sign_in(site, record):
    store = MemoryStore()
    await store.put(allowlist.KIND, allowlist.KEY, record)
    http = await site(store, on=True)
    _, _, r = await _callback(http)
    assert r.status_code == 503


@pytest.mark.asyncio
async def test_on_the_sign_in_page_says_invite_only(site, store):
    await _list(store, {})
    http = await site(store, on=True)
    client = await ot.register(http, BASE)
    _, challenge = ot.pkce_pair()
    request_id = await ot.start_authorize(http, BASE, client, challenge=challenge, state="s", resource=RESOURCE)
    page = await http.get("/login", params={"request": request_id})
    assert "Invite only" in page.text


@pytest.mark.asyncio
async def test_on_removal_ends_the_refresh(site, store):
    await _list(store, {OCTO: "octo"})
    http = await site(store, on=True)
    client, verifier, r = await _callback(http)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    tokens = (await ot.exchange_code(http, BASE, client, code, verifier, resource=RESOURCE)).json()
    await _list(store, {})
    r = await ot.refresh(http, BASE, client, tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"
    r = await http.post("/mcp", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert r.status_code == 401  # the pair went with it


@pytest.mark.asyncio
async def test_on_an_unreadable_list_refuses_the_refresh(site, store):
    await _list(store, {OCTO: "octo"})
    http = await site(store, on=True)
    client, verifier, r = await _callback(http)
    code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
    tokens = (await ot.exchange_code(http, BASE, client, code, verifier, resource=RESOURCE)).json()
    await store.delete(allowlist.KIND, allowlist.KEY)
    r = await ot.refresh(http, BASE, client, tokens["refresh_token"])
    assert r.status_code == 400 and r.json()["error"] == "invalid_grant"


# ---- the setting ---------------------------------------------------------------

ON_ENV = {"OBGL_PUBLIC_URL": BASE, "OBGL_AUTH_STORE": "memory"}


@pytest.mark.parametrize("value", ["1", "", " ", "\t", "0", "false", "off", "no"])
def test_any_value_at_all_turns_it_on(value):
    config = OAuthConfig.from_env({**ON_ENV, allowlist.SETTING: value}, "/mcp")
    assert config.allowlist_on is True


def test_absent_is_off():
    assert OAuthConfig.from_env(ON_ENV, "/mcp").allowlist_on is False


@pytest.mark.parametrize("value", ["1", ""])
def test_on_without_oauth_refuses_to_start(value):
    with pytest.raises(ValueError, match="OAuth is off"):
        OAuthConfig.from_env({allowlist.SETTING: value}, "/mcp")


@pytest.mark.parametrize("name", [
    "obgl_signin_allowlist", "OBGL_SIGNIN_ALOWLIST", "OBGL_SIGNIN_ALLOW_LIST", "OBGL_SIGN_IN_ALLOWLIST",
    "OBGL_SIGNIN_ALLOWLIST ", " OBGL_SIGNIN_ALLOWLIST", "SIGNIN_ALLOWLIST", "OBGL_LOGIN_ALLOWLIST", "OBGL_SIGNIN_WHITELIST",
])
def test_a_misspelled_setting_refuses_to_start(name):
    for env in ({**ON_ENV, name: "1"}, {name: "1"}):
        with pytest.raises(ValueError, match="misspelling"):
            OAuthConfig.from_env(env, "/mcp")


def test_no_setting_the_repo_uses_looks_like_a_misspelling():
    names = set()
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "__pycache__")]
        for f in files:
            if f == "test_allowlist.py":  # this file spells the misspellings on purpose
                continue
            if f.endswith((".py", ".sh", ".md", ".yaml", ".go")) or f == "Dockerfile":
                with open(os.path.join(root, f), encoding="utf-8", errors="replace") as fh:
                    names |= set(re.findall(r"\bOBGL_[A-Z0-9_]+", fh.read()))
    names.discard(allowlist.SETTING)
    assert len(names) > 30
    assert allowlist.misspellings({n: "x" for n in names} | dict(os.environ)) == []


# ---- deploy/cloudrun/allowlist.py ------------------------------------------------

def _admin(path, *args):
    return subprocess.run([sys.executable, ADMIN, "--file", str(path), *args], capture_output=True, text=True)


def _stored(path):
    return asyncio_run(FileStore(str(path)).get(allowlist.KIND, allowlist.KEY))


def asyncio_run(coro):
    import asyncio
    return asyncio.run(coro)


def test_admin_dry_runs_write_nothing(tmp_path):
    path = tmp_path / "oauth.json"
    r = _admin(path, "init")
    assert r.returncode == 0 and "dry run" in r.stdout
    assert _stored(path) is None


def test_admin_init_add_remove(tmp_path):
    path = tmp_path / "oauth.json"
    assert _admin(path, "init", "--write").returncode == 0
    assert _stored(path) == {"accounts": {}}
    assert _admin(path, "init", "--write").returncode != 0  # never over an existing list
    assert _admin(path, "add", OCTO, "octo", "--write").returncode == 0
    assert _stored(path) == {"accounts": {OCTO: "octo"}}
    assert "1 listed" in _admin(path, "show").stdout
    assert _admin(path, "remove", OCTO, "--write").returncode == 0
    assert _stored(path) == {"accounts": {}}


def test_admin_refuses_a_non_numeric_github_id_and_a_missing_list(tmp_path):
    path = tmp_path / "oauth.json"
    assert _admin(path, "add", "github:octo", "octo", "--write").returncode != 0
    assert _admin(path, "add", OCTO, "octo", "--write").returncode != 0  # no init yet
    assert _stored(path) is None


def test_admin_add_github_looks_up_the_numeric_id(tmp_path, serve_asgi):
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    async def user(request):
        return JSONResponse({"id": 4242, "login": "Octo"})

    path = tmp_path / "oauth.json"
    assert _admin(path, "init", "--write").returncode == 0
    with serve_asgi(Starlette(routes=[Route("/users/{login}", user)])) as api:
        r = _admin(path, "--github-api", api, "add", "github", "octo", "--write")
    assert r.returncode == 0, r.stderr
    assert _stored(path) == {"accounts": {OCTO: "Octo"}}
