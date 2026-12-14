"""LocalFiles's signed URLs: the local stack's stand-in for Cloud
Storage's, so a ring table on this machine (ringtable -local-files) can
bring a coach's version down from the web as the ring table service does
from storage."""

import time
from urllib.parse import parse_qs, urlsplit

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

import bot_files
from bot_files import FILES_PATH, LocalFiles, NoSignedURLs, bot_key

KEY = bot_key("github:1", "a" * 64)


class Server:
    """What register_local_routes needs of the MCP server."""

    def __init__(self):
        self.app = Starlette()

    def custom_route(self, path, methods):
        return lambda f: self.app.add_route(path, f, methods=methods)


def store(tmp_path, url="http://127.0.0.1:9802"):
    files = LocalFiles(str(tmp_path / "bots"), url)
    files.create(KEY, b"the module")
    return files


def parts(url):
    u = urlsplit(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    return u, q


@pytest.mark.parametrize("url", ["http://127.0.0.1:9802", "http://localhost:8080/", "http://[::1]:9802"])
def test_a_signed_url_on_this_machine_reads_its_file_and_nothing_else(tmp_path, url):
    files = store(tmp_path, url)
    files.create(bot_key("github:1", "b" * 64), b"another")
    signed = files.signed_url(KEY, 600)
    u, q = parts(signed)
    assert signed.startswith(url.rstrip("/") + FILES_PATH) and set(q) == {"exp", "sig"}
    server = Server()
    bot_files.register_local_routes(server, files)
    with TestClient(server.app) as c:
        r = c.get(u.path + "?" + u.query)
        assert r.status_code == 200 and r.content == b"the module"
        other = u.path.replace("a" * 64, "b" * 64)  # the same signature, another file
        assert c.get(other + "?" + u.query).status_code == 403
        assert c.get(u.path).status_code == 403  # no signature
        assert c.get(u.path + f"?exp={q['exp']}&sig={'0' * 64}").status_code == 403
        assert c.get(u.path + f"?exp={int(q['exp']) + 1}&sig={q['sig']}").status_code == 403  # a longer time
        assert c.get(u.path.replace(FILES_PATH, FILES_PATH + "../") + "?" + u.query).status_code in (403, 404)


def test_a_signature_holds_for_its_time_and_its_store_only(tmp_path, monkeypatch):
    files = store(tmp_path)
    _, q = parts(files.signed_url(KEY, 60))
    assert files.signed_path(KEY, q["exp"], q["sig"]) == files._path(KEY)
    later = time.time() + 61
    monkeypatch.setattr(bot_files.time, "time", lambda: later)
    assert files.signed_path(KEY, q["exp"], q["sig"]) is None  # past its time
    monkeypatch.undo()
    again = LocalFiles(files.root, files.public_url)  # the same files, a server started again
    assert again.signed_path(KEY, q["exp"], q["sig"]) is None
    for exp in ("", "-1", "1e9", "\u0661" * 10):  # not a time it could have made (arabic-indic digits are digits)
        assert files.signed_path(KEY, exp, q["sig"]) is None
    files.delete(KEY)
    assert files.signed_path(KEY, q["exp"], q["sig"]) is None  # no file


@pytest.mark.parametrize("url", ["https://league.example", "http://league.test", "http://10.0.0.5:8080"])
def test_a_server_elsewhere_signs_for_nothing(tmp_path, url):
    with pytest.raises(NoSignedURLs, match="only on this machine"):
        store(tmp_path, url).signed_url(KEY, 600)
