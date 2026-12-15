"""deploy/local/smoke.py against a server whose OAuth issuer is not the URL
smoke is given (a Cloud Run revision tagged --no-traffic: the image's issuer
is the public domain): with --stay-on-base every request stays on that URL.
Here the issuer is a local port where nothing listens. The server signs in
through a fake GitHub (smoke's --sign-in github); without --sign-in smoke only
checks the sign-in page and skips the signed-in steps (the second test).
"""

import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pytest

from conftest import USER_A, Port, league_app
import oauth_testing as ot
from oauth.store import MemoryStore

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SMOKE = os.path.join(REPO, "deploy", "local", "smoke.py")


@pytest.fixture
def league(serve_asgi, free_port):
    """(base, issuer): our server on `base` signing in through a fake GitHub,
    its OAuth issuer a port where nothing listens."""
    nothing = Port(listen=False)  # held, so nothing else listens there either
    issuer = f"http://127.0.0.1:{nothing}"
    try:
        with serve_asgi(ot.FakeIdP(USER_A).app) as idp_base:
            with serve_asgi(league_app(issuer, idp_base, MemoryStore()), free_port) as base:
                yield base, issuer
    finally:
        nothing.close()


def _smoke(base, issuer, *extra):
    """smoke.py at base; the server's public URL (its docs' address) is its issuer."""
    return subprocess.run(
        [sys.executable, SMOKE, "--url", base, "--docs-origin", issuer, "--repo", REPO, "--require", "oauth,account", *extra],
        capture_output=True, text=True, timeout=120,
    )


def test_stay_on_base_keeps_the_account_check_off_the_issuer(league):
    base, issuer = league
    stayed = _smoke(base, issuer, "--sign-in", "github", "--stay-on-base")
    assert stayed.returncode == 0, stayed.stdout + stayed.stderr
    assert "account  ok: GET /table/api/info -> 200, account None" in stayed.stdout, stayed.stdout
    assert "landed on /table/bots/" in stayed.stdout and "heads-up api/state 410" in stayed.stdout, stayed.stdout
    assert re.search(r"account  ok: api/info names '[^']+'; .*program token \w+ named the same account, then revoked: 401",
                     stayed.stdout), stayed.stdout
    assert f"resource {issuer}/mcp" in stayed.stdout, stayed.stdout
    assert "docs('rules'): the six-seat game" in stayed.stdout, stayed.stdout  # the agent's tools, the heads-up ones gone
    # Without it the browser follows the sign-in to the issuer, where nothing answers.
    followed = _smoke(base, issuer, "--sign-in", "github")
    assert followed.returncode != 0 and "program token" not in followed.stdout


def test_without_sign_in_smoke_checks_the_sign_in_page_and_skips_the_rest(league):
    """What the local stack and a real deployment get: no way to sign in from a script."""
    base, issuer = league
    r = _smoke(base, issuer)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "sign-in page: buttons GitHub, no guest" in r.stdout and "POST /login/guest 404" in r.stdout, r.stdout
    # The public api/info is checked without a sign-in; the signed-in steps are skipped.
    assert "account  ok: GET /table/api/info -> 200, account None (no sign-in)" in r.stdout, r.stdout
    assert "mcp      skipped" in r.stdout and "account  skipped" in r.stdout, r.stdout


def test_a_check_require_does_not_know_is_an_error():
    """--require names checks; one smoke has no check for (a retired one,
    or a typo) would otherwise be required and never run."""
    r = subprocess.run([sys.executable, SMOKE, "--url", "http://127.0.0.1:1", "--repo", REPO, "--require", "oauth,table"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 2 and "no such check table" in r.stderr, r.stdout + r.stderr


def test_the_docs_check_expects_exactly_the_doc_as_served_at_its_origin():
    """smoke.py's docs check expects one form: the repo's AGENTS.md naming
    the server's public docs origin (doc_address.served). At a staging or
    local origin the unrewritten, league-linked file fails; at the
    league's own origin its addresses are left as they are."""
    import importlib.util
    from doc_address import LEAGUE, served
    spec = importlib.util.spec_from_file_location("smoke", SMOKE)
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    S = "docs/AGENTS.md"  # where it is in the repository: its relative links start there
    want = open(os.path.join(REPO, S), "rb").read()
    assert LEAGUE.encode() in want  # else this test checks nothing
    here = "http://127.0.0.1:9792"
    assert smoke.doc_as_served(REPO, want, here, S) == served(want.decode(), here, S).encode()
    assert smoke.doc_as_served(REPO, want, here + "/", S) == served(want.decode(), here, S).encode()
    assert smoke.doc_as_served(REPO, want, here, S) != want  # a server that forgot to rewrite fails
    assert smoke.doc_as_served(REPO, want, LEAGUE, S) == served(want.decode(), LEAGUE, S).encode()
    assert LEAGUE.encode() in smoke.doc_as_served(REPO, want, LEAGUE, S)  # the league's own origin: not renamed
    # A tagged revision (--url its tag URL, --docs-origin the public URL):
    # the doc naming the public URL is expected; the raw league doc and one
    # naming the tag's host are not.
    tag, public = "https://cand---obgl-staging.a.run.app", "https://obgl-staging.example"
    expected = smoke.doc_as_served(REPO, want, public, S)
    assert expected == served(want.decode(), public, S).encode()
    assert expected not in (want, served(want.decode(), tag, S).encode())
