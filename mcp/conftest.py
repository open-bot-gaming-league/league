"""Shared pytest fixtures for the HTTP-transport tests: run_server (server.py
as a subprocess), serve_asgi (an app in-process on a socket), and site (our
server in-process with a fake GitHub, for the browser table's tests; once
on the memory store, and once on Firestore when an emulator is up)."""

import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import uuid
import urllib.request
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import httpx2  # noqa: E402

import oauth_testing as ot  # noqa: E402
import server as server_module  # noqa: E402
from oauth import OAuthConfig  # noqa: E402
from oauth.idp import github  # noqa: E402
from oauth.store import FirestoreStore, MemoryStore  # noqa: E402
from finalize import Finalizer  # noqa: E402
from jobs import with_runner  # noqa: E402

USER_A = {"id": 1001, "login": "alice"}  # GitHub users for the fake IdP (the `site` fixture)
USER_B = {"id": 2002, "login": "bob"}

SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "server.py")


class Port(int):
    """A local port the test holds from the moment it is picked: bound (and,
    unless listen is False, listening) until close(), so no other process
    can take it between the pick and a server's start, as a number picked,
    released and bound again could be. A server is handed a copy of its
    socket (sock()), so the port stays the test's between one server and
    the next on it (a restart). Without listen, connecting is refused: a
    port where nothing listens, which nothing else can take either. It is
    its number, for URLs: f"http://127.0.0.1:{port}"."""

    sock: socket.socket

    def __new__(cls, listen: bool = True) -> "Port":
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        if listen:
            s.listen(128)
        port = super().__new__(cls, s.getsockname()[1])
        port.sock = s
        return port

    def socket(self) -> socket.socket:
        """A copy of the port's listening socket, for one server to serve on and close."""
        return self.sock.dup()

    def close(self) -> None:
        self.sock.close()


def served_url(log_path, proc: subprocess.Popen, timeout: float) -> str:
    """The URL a Go server started with -addr 127.0.0.1:0 serves on: it
    binds before it says where ("serving on" / "listening on" the address
    bound), so the port it read off its log is already its own."""
    deadline = time.monotonic() + timeout
    while True:
        with open(log_path) as f:
            m = re.search(r"(?:serving|listening) on (127\.0\.0\.1:\d+)", f.read())
        if m:
            return f"http://{m.group(1)}/"
        if proc.poll() is not None or time.monotonic() > deadline:
            with open(log_path) as f:
                raise RuntimeError(f"the server did not say where it serves (exit {proc.poll()}):\n{f.read()[-2000:]}")
        time.sleep(0.1)


def _port(port: "Port | None") -> Port:
    if port is not None and not isinstance(port, Port):
        raise TypeError(f"a Port (the free_port fixture), not the number {port!r}: a number would be bound only "
                        "when the server starts, and another process can take it first")
    return port if port is not None else Port()


@contextmanager
def _running_server(port: Port | None = None, **env_extra: str):
    """Starts server.py (OBGL_TRANSPORT=http) serving on `port`'s socket,
    handed down to it (OBGL_LISTEN_FD; default: a new Port) and yields its base URL (no path), e.g.
    http://127.0.0.1:41234. Extra keyword arguments are added to the
    server's environment (OBGL_TABLE_URL is left at its default, the live
    table at localhost:9777/poker/, unless given). Pass the port to start
    a second server where a first one was (a restart), or to know the URL
    before start (OBGL_PUBLIC_URL). Waits for /mcp to answer before
    yielding; stops the process on exit."""
    owned = port is None
    port = _port(port)
    sock = port.socket()
    env = dict(os.environ)
    env["OBGL_TRANSPORT"] = "http"
    env["OBGL_LISTEN_FD"] = str(sock.fileno())
    env["HOST"] = "127.0.0.1"
    env.update(env_extra)
    proc = subprocess.Popen([sys.executable, SERVER_PATH], env=env, pass_fds=[sock.fileno()])
    sock.close()  # the server's copy is its own now
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                req = urllib.request.Request(
                    f"{base}/mcp",
                    data=b"{}",
                    headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=1)
                break
            except urllib.error.HTTPError:
                break  # server answered (even an error response means it's up)
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError("server.py did not come up on /mcp within 10s")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        if owned:
            port.close()


@contextmanager
def _serving_asgi(app, port: Port | None = None):
    """Serves an ASGI app in-process (uvicorn on a thread) on `port`'s
    socket (default: a new Port); yields its base URL. For tests that need a
    real socket but an app built in the test (the fake upstream IdP, a
    server wired to it)."""
    import threading

    import uvicorn

    owned = port is None
    port = _port(port)
    # Keep-alive well past every interval the pages poll at (sessions.js POLL_MS 1 s, IDLE_MS 5 s, LATE_MS 15 s;
    # league.js REFRESH_MS 60 s): at an interval equal to it, a poll can go out as the server closes the idle
    # connection, and the browser checks' route.fetch (which reuses it) fails with ECONNRESET. At uvicorn's
    # default 5 s that was IDLE_MS.
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on", timeout_keep_alive=120))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [port.socket()]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise RuntimeError("in-process server did not start")
            time.sleep(0.05)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        if owned:
            port.close()


@pytest.fixture
def free_port():
    """A Port, held until the test ends."""
    port = Port()
    yield port
    port.close()


@pytest.fixture
def serve_asgi():
    """The context manager above, as a fixture: `with serve_asgi(app) as base: ...`."""
    return _serving_asgi


@pytest.fixture
def run_server():
    """The context manager above, as a fixture:
    `with run_server(OBGL_TABLE_URL="...") as base: ...`."""
    return _running_server


class Site:
    """Our server with a fake GitHub; `browser(user)` and `agent(user)`
    sign in as that GitHub user. wiring: what the test's bots maker gave
    the server (a Wiring), if any; store: the server's record store."""

    def __init__(self, base, fake, wiring=None, store=None):
        self.base, self.fake, self.wiring, self.store = base, fake, wiring, store

    @asynccontextmanager
    async def browser(self, user):
        async with httpx2.AsyncClient(base_url=self.base, timeout=30) as http:
            self.fake.userinfo = user
            landed = await ot.table_sign_in(http, self.base, "github")
            assert landed == "/table/", landed
            yield http

    async def agent_token(self, user):
        self.fake.userinfo = user
        return (await ot.agent_tokens(self.base, "github"))["access_token"]


@dataclass
class Wiring:
    """What a test's `bots(base, store)` maker may give the server: its
    bot submissions, and where it starts sessions
    (session_start.SessionStarter) if anywhere."""

    bots: object
    session_starter: object = None


def league_app(base, idp_base, store, bots=None, table_url=None):
    """Our server's ASGI app at `base` with OAuth on and a GitHub sign-in
    wired to the fake IdP served at `idp_base`; `bots(base, store)`, if
    given, makes its bot submissions (bots.Bots, or a Wiring). table_url:
    the Go table (default: OBGL_TABLE_URL's)."""
    idp = github(
        ot.UPSTREAM_ID,
        ot.UPSTREAM_SECRET,
        f"{base}/login/github/callback",
        authorize_endpoint=f"{idp_base}/authorize",
        token_endpoint=f"{idp_base}/token",
        userinfo_endpoint=f"{idp_base}/userinfo",
    )
    config = OAuthConfig(public_url=base, mcp_path="/mcp", store=store, idps=[idp])
    made = bots(base, store) if bots else None
    wiring = made if isinstance(made, Wiring) else Wiring(made)
    app = server_module.build_server(table_url, config, wiring.bots,
                                     session_starter=wiring.session_starter).streamable_http_app()
    if wiring.bots is not None and wiring.bots.queue.starter is None:
        with_runner(app, Finalizer(wiring.bots))  # as server.main: submissions checked in the server
    return app


def _site_store(kind):
    """The `site` fixture's store: memory, or Firestore (a fresh, empty
    emulator project) when an emulator is up."""
    if kind == "memory":
        return MemoryStore()
    if not os.environ.get("FIRESTORE_EMULATOR_HOST"):
        pytest.skip("FIRESTORE_EMULATOR_HOST not set (no Firestore emulator)")
    return FirestoreStore(f"demo-obgl-{uuid.uuid4().hex[:12]}")


@contextmanager
def _site(serve_asgi, port, store, bots=None, table_url=None):
    fake = ot.FakeIdP(USER_A)
    made = []

    def kept(base, store):
        made.append(bots(base, store))
        return made[-1]
    with serve_asgi(fake.app) as idp_base:
        base = f"http://127.0.0.1:{port}"
        with serve_asgi(league_app(base, idp_base, store, kept if bots else None, table_url), port):
            wiring = made[0] if made and isinstance(made[0], Wiring) else Wiring(made[0]) if made else None
            yield Site(base, fake, wiring, store)


@pytest.fixture(params=["memory", "firestore"])
def site(request, serve_asgi, free_port):
    with _site(serve_asgi, free_port, _site_store(request.param)) as s:
        yield s


@pytest.fixture(params=["memory", "firestore"])
def site_on(request, serve_asgi, free_port):
    """`site` in front of a given Go table, for a test that needs no live
    one: `with site_on(table_url) as site`."""
    return lambda table_url: _site(serve_asgi, free_port, _site_store(request.param), table_url=table_url)


@pytest.fixture(params=["memory", "firestore"])
def bot_site(request, serve_asgi, free_port):
    """`site` with bot submissions on: call it with the Bots maker, as a
    context manager: `with bot_site(lambda base, store: Bots(...)) as site`
    (table_url=: the Go table it talks to)."""
    return lambda bots, table_url=None: _site(serve_asgi, free_port, _site_store(request.param), bots, table_url)
