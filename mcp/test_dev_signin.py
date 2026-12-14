"""The local stack's dev sign-in (oauth/idp.py, DevIdP; deploy/local/run.sh
sets OBGL_DEV_SIGNIN): off unless asked for, refused where Cloud Run's
K_SERVICE is set and for an issuer that is not this machine, and through
the server's real flow a typed name is the account dev:<name>.

    python -m pytest mcp/test_dev_signin.py -q
"""

import asyncio
import base64
import hashlib
import ipaddress
import os
import socket
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2
import pytest

import oauth_testing as ot
import server as server_module
from oauth import OAuthConfig
from oauth.idp import DevIdP, UpstreamError, idps_from_env

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
LOCAL = "http://127.0.0.1:9792"
ON = {"OBGL_PUBLIC_URL": LOCAL, "OBGL_AUTH_STORE": "memory", "OBGL_DEV_SIGNIN": "1"}


def _challenge(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


def test_off_unless_asked_for():
    assert idps_from_env({}, LOCAL) == []
    assert [i.name for i in idps_from_env({"OBGL_GITHUB_CLIENT_ID": "i", "OBGL_GITHUB_CLIENT_SECRET": "s"}, LOCAL)] == ["github"]
    on = idps_from_env({"OBGL_DEV_SIGNIN": "1"}, LOCAL)
    assert [i.name for i in on] == ["dev"] and isinstance(on[0], DevIdP)


@pytest.mark.parametrize("k_service", ["obgl", ""])  # set at all, even empty
def test_refused_where_k_service_is_set(k_service):
    with pytest.raises(ValueError, match="K_SERVICE"):
        idps_from_env({"OBGL_DEV_SIGNIN": "1", "K_SERVICE": k_service}, LOCAL)
    with pytest.raises(ValueError, match="K_SERVICE"):  # as server.main reads it
        OAuthConfig.from_env({**ON, "K_SERVICE": k_service}, "/mcp")


@pytest.mark.parametrize("flag", ["1", "", "0"])  # present is on, whatever the value: so present is refused too
def test_refused_for_an_issuer_off_this_machine(flag):
    for url in ("https://obgl.truemirrorgames.com", "http://192.168.1.5:9792", "http://127.0.0.1.example.com"):
        with pytest.raises(ValueError, match="on this machine"):
            idps_from_env({"OBGL_DEV_SIGNIN": flag}, url)
    for url in ("http://127.0.0.1:9792", "http://localhost:8080", "http://[::1]:9792"):
        assert [i.name for i in idps_from_env({"OBGL_DEV_SIGNIN": flag}, url)] == ["dev"]


def test_no_deploy_file_sets_it():
    """Only deploy/local's run.sh turns it on: no image, deploy script or
    Cloud Run setting names it."""
    named = []
    for top in ("deploy/cloudrun", "deploy/staging"):
        for d, _, files in os.walk(os.path.join(REPO, top)):
            for f in files:
                p = os.path.join(d, f)
                try:
                    if "OBGL_DEV_SIGNIN" in open(p, encoding="utf-8").read():
                        named.append(os.path.relpath(p, REPO))
                except UnicodeDecodeError:
                    pass
    assert named == []
    assert "export OBGL_DEV_SIGNIN=1" in open(os.path.join(REPO, "deploy/local/run.sh")).read()


def test_a_code_is_one_use_bound_to_its_challenge_and_short_lived():
    now = [1000.0]
    dev = DevIdP(LOCAL, clock=lambda: now[0])
    v = "v" * 50
    with pytest.raises(ValueError):
        dev.code_for("", _challenge(v))
    for bad in ("Alice", "-a", "a b", "a" * 33, "ä"):
        with pytest.raises(ValueError):
            dev.code_for(bad, _challenge(v))
    code = dev.code_for("alice", _challenge(v))
    with pytest.raises(UpstreamError, match="verifier"):
        asyncio.run(dev.identify(code=code, code_verifier="w" * 50))
    with pytest.raises(UpstreamError, match="unknown"):  # spent by the failed try
        asyncio.run(dev.identify(code=code, code_verifier=v))
    code = dev.code_for("alice", _challenge(v))
    got = asyncio.run(dev.identify(code=code, code_verifier=v))
    assert (got.provider_user_id, got.display_name) == ("alice", "alice")
    with pytest.raises(UpstreamError, match="unknown"):
        asyncio.run(dev.identify(code=code, code_verifier=v))
    code = dev.code_for("alice", _challenge(v))
    now[0] += 121
    with pytest.raises(UpstreamError, match="expired"):
        asyncio.run(dev.identify(code=code, code_verifier=v))


@pytest.fixture
def dev_server(serve_asgi, free_port):
    base = f"http://127.0.0.1:{free_port}"
    config = OAuthConfig.from_env({**ON, "OBGL_PUBLIC_URL": base}, "/mcp")
    with serve_asgi(server_module.build_server(config).streamable_http_app(), free_port):
        yield base, config


@pytest.mark.asyncio
async def test_a_name_signs_in_through_the_real_flow(dev_server):
    base, config = dev_server
    _, tok = await ot.sign_in_tokens(base, "dev")
    async with httpx2.AsyncClient(timeout=10) as http:
        r = await http.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            headers={"Authorization": f"Bearer {tok['access_token']}", "Accept": "application/json, text/event-stream"})
        assert r.status_code == 200, r.text
    assert await config.store.get("accounts", "dev:tester") == {"provider": "dev", "provider_user_id": "tester", "display_name": "tester"}


@pytest.mark.asyncio
async def test_the_site_signs_in_by_name(dev_server):
    base, _ = dev_server
    async with httpx2.AsyncClient(timeout=10) as http:
        landed = await ot.table_sign_in(http, base, "dev")
        r = await http.get(f"{base}/table/api/info")
    assert r.status_code == 200 and r.json()["league"]["account"]["name"] == "tester", (landed, r.text)


@pytest.mark.asyncio
async def test_the_name_page_refuses_a_bad_name_and_escapes(dev_server):
    base, _ = dev_server
    async with httpx2.AsyncClient(timeout=10) as http:
        r = await http.post(f"{base}/login/dev/name", data={"state": '"><x>', "code_challenge": "c", "name": "No Spaces"})
        assert r.status_code == 400 and "1-32 of a-z" in r.text and '"><x>' not in r.text, r.text
        r = await http.get(f"{base}/login/dev/name", params={"state": '"><x>', "code_challenge": "c"})
        assert r.status_code == 200 and '"><x>' not in r.text
        # A made-up state: the name page gives a code, the callback refuses it (no such sign-in).
        r = await http.post(f"{base}/login/dev/name", data={"state": "nope", "code_challenge": "c", "name": "eve"})
        assert r.status_code == 303
        r = await http.get(f"{base}{r.headers['location']}")
        assert r.status_code == 400, r.text


@pytest.mark.asyncio
async def test_off_the_dev_routes_are_not_there(serve_asgi, free_port):
    base = f"http://127.0.0.1:{free_port}"
    config = OAuthConfig.from_env({k: v for k, v in ON.items() if k != "OBGL_DEV_SIGNIN"} | {"OBGL_PUBLIC_URL": base}, "/mcp")
    with serve_asgi(server_module.build_server(config).streamable_http_app(), free_port):
        async with httpx2.AsyncClient(timeout=10) as http:
            for m, p in (("GET", "/login/dev/name"), ("POST", "/login/dev/name"), ("POST", "/login/dev"), ("GET", "/login/dev/callback")):
                r = await http.request(m, base + p)
                assert r.status_code in (404, 405), (m, p, r.status_code)


def test_it_listens_on_this_machine_only():
    """The issuer only says where the browser goes: with the dev sign-in on,
    what the server listens on must be loopback too, HOST or an inherited
    socket (OBGL_LISTEN_FD)."""
    on = OAuthConfig.from_env(ON, "/mcp")
    off = OAuthConfig.from_env({k: v for k, v in ON.items() if k != "OBGL_DEV_SIGNIN"}, "/mcp")
    refuse = server_module.refuse_dev_sign_in_beyond_loopback
    for host in ("127.0.0.1", "::1", "localhost"):
        refuse(on, host, None)
    for host in ("0.0.0.0", "::", "", "192.168.1.5", "example.com"):
        with pytest.raises(ValueError, match="this machine only"):
            refuse(on, host, None)
        refuse(off, host, None)  # without it, nothing changes
        refuse(None, host, None)
    for family, addr, ok in ((socket.AF_INET, "127.0.0.1", True), (socket.AF_INET, "0.0.0.0", False),
                             (socket.AF_INET6, "::1", True), (socket.AF_INET6, "::", False)):
        with socket.socket(family) as s:
            s.bind((addr, 0))
            if ok:
                refuse(on, "0.0.0.0", [s])  # the socket is what is served on, not HOST
            else:
                with pytest.raises(ValueError, match="this machine only"):
                    refuse(on, "127.0.0.1", [s])
    with socket.socket(socket.AF_UNIX) as s:
        with pytest.raises(ValueError, match="this machine only"):
            refuse(on, "127.0.0.1", [s])
    # Bound AF_UNIX sockets whose addresses read as loopback: paths named 127.0.0.1 and localhost, and an
    # abstract name of 16 bytes that ipaddress takes as the packed address ::1.
    here = os.getcwd()
    with tempfile.TemporaryDirectory() as d:
        os.chdir(d)
        try:
            for name in ("127.0.0.1", "localhost"):
                with socket.socket(socket.AF_UNIX) as s:
                    s.bind(name)
                    assert s.getsockname() == name
                    with pytest.raises(ValueError, match="not an IP one"):
                        refuse(on, "127.0.0.1", [s])
        finally:
            os.chdir(here)
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(b"\x00" * 15 + b"\x01")
        assert ipaddress.ip_address(s.getsockname()).is_loopback  # what the address alone would pass as
        with pytest.raises(ValueError, match="not an IP one"):
            refuse(on, "127.0.0.1", [s])


def test_server_py_refuses_a_wildcard_listener_before_serving(free_port):
    env = {**os.environ, **ON, "OBGL_TRANSPORT": "http", "HOST": "0.0.0.0", "PORT": str(free_port),
           "OBGL_PUBLIC_URL": f"http://127.0.0.1:{free_port}"}
    env.pop("OBGL_LISTEN_FD", None)
    env.pop("K_SERVICE", None)
    r = subprocess.run([sys.executable, os.path.join(HERE, "server.py")], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode != 0 and "this machine only" in r.stderr, (r.returncode, r.stderr[-2000:])
    assert "Uvicorn running" not in r.stderr


def test_server_py_serves_it_on_loopback(run_server, free_port):
    with run_server(free_port, OBGL_PUBLIC_URL=f"http://127.0.0.1:{free_port}", OBGL_AUTH_STORE="memory",
                    OBGL_DEV_SIGNIN="1") as base:
        _, tok = asyncio.run(ot.sign_in_tokens(base, "dev"))
        assert tok["access_token"]
