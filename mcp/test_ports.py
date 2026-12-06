"""The tests' local ports (conftest.Port): held from the moment they are
picked, so no other process can take one before its server starts on it
(a number picked, released and bound again later could be taken in the
gap: "address already in use" when the server starts)."""

import errno
import socket

import httpx2
import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from conftest import Port


def _take(port: int) -> OSError | None:
    """What another process gets trying to listen on port: None if it can."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.listen(1)
        return None
    except OSError as e:
        return e
    finally:
        s.close()


def _app(text):
    return Starlette(routes=[Route("/", lambda request: PlainTextResponse(text))])


def test_a_port_is_held_from_the_moment_it_is_picked():
    port = Port()
    try:
        taken = _take(port)
        assert taken is not None and taken.errno == errno.EADDRINUSE, taken
    finally:
        port.close()
    assert _take(port) is None  # released only at close


def test_a_server_serves_on_the_port_and_it_stays_held_between_servers(serve_asgi, free_port):
    for text in ("first", "second"):  # a restart on the same port
        with serve_asgi(_app(text), free_port) as base:
            assert base == f"http://127.0.0.1:{free_port}"
            assert httpx2.get(base + "/").text == text
        assert _take(free_port) is not None  # between the two, still the test's


def test_a_bare_port_number_is_refused(serve_asgi):
    with pytest.raises(TypeError, match="not the number"):
        with serve_asgi(_app("x"), 8080):
            pass


def test_a_port_where_nothing_listens_refuses_and_cannot_be_taken():
    port = Port(listen=False)
    try:
        with socket.socket() as s:
            assert s.connect_ex(("127.0.0.1", port)) == errno.ECONNREFUSED
        assert _take(port) is not None
    finally:
        port.close()
