#!/usr/bin/env python3
"""smoke.py: prove a running Open Bot Gaming League stack answers, over HTTP only.

  smoke.py --url http://127.0.0.1:9792 --repo DIR [--sha SHA] [--require oauth,version,docs,account,ring] [--allowlist on|off] [--sign-in IDP] [--stay-on-base]

Needs the `mcp` package (run it with the venv python run.sh built, or any
venv with mcp==2.3.0). Checks, printing one line each:
  oauth    if the server advertises OAuth (GET /.well-known/oauth-protected-resource/mcp):
           /mcp without a token is 401; dynamic registration and /authorize with PKCE
           lead to the sign-in page, which offers no guest sign-in (POST /login/guest
           is 404), keeps its CSP, links the Terms and Privacy pages, and whose Cancel
           sends access_denied back to the client. With --sign-in: then a token
           through the real flow (the sign-in page's IDP button, /token;
           DIR/mcp/oauth_testing.py), used by every mcp step below
  mcp      (with OAuth: only with --sign-in) raw JSON-RPC `initialize` POST to /mcp (shows the protocol version
           and the Mcp-Session-Id header), then, with the MCP client: the tools
           (none of the retired heads-up tools), docs('rules'), and ring_table()
           where the six-seat table is on
  version  GET /version has "sha": SHA          (only if --sha)
  allowlist GET /version has "signin_allowlist": true / false  (only if --allowlist on|off)
  docs     GET /docs/AGENTS.md == DIR/docs/AGENTS.md naming --docs-origin (default --url) as
           doc_address.served does, byte for byte; and GET /docs/privacy
           and /docs/terms are 200 text/html (the pages the sign-in screens link to)
  account  GET /table/api/info is 200 and names no one (public: no sign-in). Then (with
           OAuth: only with --sign-in) a browser (a cookie jar) signs in at /table/ through
           /table/signin and the sign-in page and lands on its sessions or Your bots;
           api/info names it; the heads-up table's API answers 410; it makes a program
           token, api/info names the account with it, revokes it (then 401)
  ring     GET /table/ring/api/info without sign-in or cookie is 200, a visitor's view:
           visitor, a sign-in link, no account, table or versions, and no cookie set
           (asking opens no table); POST api/chair to a version is 403. The route is
           mounted where the site has a ring table service (OBGL_RING_URL);
           absent (404) where it has none
--sign-in IDP: click that IdP's button ("github") on the sign-in page. Only a server
wired to a test IdP (mcp/oauth_testing.FakeIdP, as in mcp/test_smoke.py) or the local
stack (run.sh: --sign-in dev, the dev sign-in, as dev:tester and dev:smoke) lets a script
through it; a real deployment has no such IdP, so without --sign-in the
signed-in steps (mcp, account) are skipped, and printed as skipped. The account step
calls api/token/regenerate, which revokes that account's existing program token:
use --sign-in against a test IdP's account only, never a real person's.
A check whose route is missing (404) prints "absent" and passes unless it is
named in --require; a name --require does not know is an error. Exit 1 on any failure.

--stay-on-base: the account check's browser follows redirects to the OAuth issuer
(the server's OBGL_PUBLIC_URL) on --url's origin instead. Use it when --url is not
the issuer, e.g. a Cloud Run revision tagged with --no-traffic, so every request
goes to the revision under test.
"""

import argparse
import asyncio
import http.cookiejar
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import parse_qs, urlencode, urlparse


# What --require may name: every check that prints "absent" when its route is missing.
CHECKS = {"oauth", "version", "docs", "account", "ring"}


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def ring_visitor(base):
    """None when the ring table is off (404); else (ok, what was seen) for a
    visitor, signed out and with no cookie: api/info is 200 and names no one
    (visitor, a sign-in link, no table of its own, no picker of versions), it
    sets no cookie (asking opens no table and takes nothing from the address's
    table rate), and a chair for a version is refused (403)."""
    status, hdrs, body = get(base + "/table/ring/api/info")
    if status == 404:
        return None
    try:
        info = json.loads(body) if status == 200 else {}
    except ValueError:
        info = {}
    shape = (status == 200 and info.get("visitor") is True and bool(info.get("signIn"))
             and not any(k in info for k in ("account", "mine", "yours")) and not hdrs.get_all("Set-Cookie"))
    req = urllib.request.Request(base + "/table/ring/api/chair", method="POST",
                                 data=json.dumps({"seat": 0, "to": "version:smoke"}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            chair = r.status
    except urllib.error.HTTPError as e:
        chair = e.code
    return (shape and chair == 403,
            f"GET /table/ring/api/info -> {status} visitor={info.get('visitor')!r} "
            f"keys {sorted(info)}, Set-Cookie {bool(hdrs.get_all('Set-Cookie'))}; "
            f"POST api/chair to a version -> {chair} (want 200, a visitor's view, no cookie; 403)")


def raw_initialize(base, token=None):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        base + "/mcp",
        data=json.dumps({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "obgl-local-smoke", "version": "0"}},
        }).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        body = r.read().decode()
        sid = r.headers.get("mcp-session-id")
    # The reply is JSON or one SSE `data:` line, depending on the server.
    data = next((l[5:].strip() for l in body.splitlines() if l.startswith("data:")), body)
    result = json.loads(data)["result"]
    return result["protocolVersion"], result["serverInfo"]["name"], sid


def protected_resource(base):
    """The server's protected-resource metadata, or None without OAuth."""
    status, _, body = get(base + "/.well-known/oauth-protected-resource/mcp")
    return None if status == 404 else json.loads(body)


def sign_in_page_check(base, repo, prm):
    """The unauthenticated half of OAuth, through the real routes: /mcp without a
    token is 401; register a client, /authorize, read the sign-in page, then
    Cancel. Returns (client, resource) for a sign-in that follows."""
    try:
        raw_initialize(base)
        raise AssertionError("OAuth is advertised but /mcp answered without a token")
    except urllib.error.HTTPError as e:
        assert e.code == 401, e.code
        print(f"oauth    /mcp without a token: 401, WWW-Authenticate {e.headers.get('www-authenticate')}")
    sys.path.insert(0, os.path.join(repo, "mcp"))
    import httpx2
    import oauth_testing

    async def go():
        async with httpx2.AsyncClient(timeout=10) as http:
            client = await oauth_testing.register(http, base)
            _, challenge = oauth_testing.pkce_pair()
            request_id = await oauth_testing.start_authorize(
                http, base, client, challenge=challenge, state="smoke", resource=prm["resource"])
            page = await http.get(f"{base}/login", params={"request": request_id})
            assert page.status_code == 200, page.status_code
            text = page.text
            assert "guest" not in text.lower(), "the sign-in page still mentions guests"
            csp = page.headers["content-security-policy"]
            assert "default-src 'none'" in csp and "script-src" not in csp and "<script" not in text, csp
            for link in ("/docs/terms", "/docs/privacy"):
                assert f'href="{link}"' in text, f"the sign-in page lacks the {link} link"
            guest = await http.post(f"{base}/login/guest", data={"request": request_id})
            assert guest.status_code == 404, f"POST /login/guest -> {guest.status_code}"
            cancel = await http.post(f"{base}/login/cancel", data={"request": request_id})
            assert cancel.status_code == 303 and "error=access_denied" in cancel.headers["location"], cancel.headers
            buttons = re.findall(r"Continue with (\w+)", text)
            print(f"oauth    sign-in page: buttons {', '.join(buttons) or 'none'}, no guest, CSP kept, terms and privacy linked; "
                  f"POST /login/guest 404; Cancel -> access_denied")

    asyncio.run(go())


def sign_in_token(base, repo, prm, idp):
    """An access token through the server's real OAuth flow, signing in with
    the `idp` button, for the resource the server names (the issuer's /mcp)."""
    import oauth_testing

    client, tok = asyncio.run(oauth_testing.sign_in_tokens(base, idp, resource=prm["resource"]))
    print(f"oauth    {idp} sign-in: resource {prm['resource']}, client {client['client_id']} registered, "
          f"code -> token {tok['access_token'][:12]}... (expires_in {tok['expires_in']}, refresh token "
          f"{'yes' if tok.get('refresh_token') else 'no'})")
    return tok["access_token"]


def _client(base, token):
    if token is None:
        from mcp import Client

        return Client(base + "/mcp")
    import oauth_testing

    return oauth_testing.mcp_client(base + "/mcp", token)


async def play(base, token):
    """The agent's tools: none of the retired heads-up tools is offered,
    docs('rules') gives the six-seat game's rules, and where the six-seat table is on (the ring tools are
    offered) ring_table() opens the account's table there."""
    def payload(res):
        assert not res.is_error, res.content
        return res.structured_content if res.structured_content is not None else json.loads(res.content[0].text)

    async with _client(base, token) as c:
        tools = {t.name for t in (await c.list_tools()).tools}
        retired = tools & {"table", "state", "act", "next_hand", "score", "rules"}
        assert not retired, f"heads-up tools still offered: {sorted(retired)}"
        rules = await c.call_tool("docs", {"name": "rules"})
        assert not rules.is_error and "six seats" in rules.content[0].text, rules.content
        print(f"mcp      tools {sorted(tools)}; docs('rules'): the six-seat game")
        if "ring_table" not in tools:
            print("mcp      ring tools absent (the six-seat table is off)")
            return
        st = payload(await c.call_tool("ring_table", {}))
        assert "error" not in st and st.get("table"), st
        print(f"mcp      ring_table(): table {st['table']} hand {st.get('hand')}, table_url {st.get('table_url')}")


class StayOnBase(urllib.request.HTTPRedirectHandler):
    """Follows a redirect to `issuer`'s origin on `base`'s origin instead."""

    def __init__(self, issuer, base):
        self.issuer, self.base = urlparse(issuer), urlparse(base)

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urlparse(urllib.parse.urljoin(req.full_url, newurl))
        if (u.scheme, u.netloc) == (self.issuer.scheme, self.issuer.netloc):
            newurl = u._replace(scheme=self.base.scheme, netloc=self.base.netloc).geturl()
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def account_info(base):
    """/table/api/info with no sign-in: (ok, detail), or None if it is absent."""
    status, _, body = get(base + "/table/api/info")
    if status == 404:
        return None
    who = json.loads(body).get("league", {}).get("account", "missing") if status == 200 else "missing"
    return status == 200 and who is None, f"GET /table/api/info -> {status}, account {who!r} (no sign-in)"


def account(base, idp, issuer=None):
    """The account's pages and program token, as a browser signed in with
    `idp`: (ok, detail). With `issuer`, redirects to the issuer's origin
    stay on `base` (--stay-on-base)."""
    jar = http.cookiejar.CookieJar()
    handlers = [urllib.request.HTTPCookieProcessor(jar)] + ([StayOnBase(issuer, base)] if issuer else [])
    browser = urllib.request.build_opener(*handlers)

    def call(method, path, body=None, token=None):
        headers = {"Content-Type": "application/json"} if body is not None else {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers=headers)
        try:
            with (urllib.request.urlopen if token else browser.open)(req, timeout=10) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    # /table/ -> /table/signin -> /authorize -> the sign-in page; click the `idp` button;
    # -> /table/signin/callback (sets the cookies) -> /table/ -> the account's sessions or Your bots.
    with browser.open(base + "/table/", timeout=10) as r:
        request_id = parse_qs(urlparse(r.url).query)["request"][0]
    form = urlencode({"request": request_id}).encode()
    with browser.open(urllib.request.Request(f"{base}/login/{idp}", data=form, method="POST"), timeout=10) as r:
        landed = urlparse(r.url).path
        if idp == "dev":  # the dev sign-in's own page: type a name (a test account, dev:smoke)
            assert landed == "/login/dev/name", r.url
            q = parse_qs(urlparse(r.url).query)
            name = urlencode({"state": q["state"][0], "code_challenge": q["code_challenge"][0], "name": "smoke"}).encode()
            with browser.open(urllib.request.Request(base + landed, data=name, method="POST"), timeout=10) as r2:
                landed = urlparse(r2.url).path
        assert landed in ("/table/sessions/", "/table/bots/"), landed
    print(f"account  {idp} sign-in at /table/: cookies {sorted(c.name for c in jar)}, landed on {landed}")
    status, info = call("GET", "/table/api/info")
    assert status == 200 and info["league"]["account"]["name"], (status, info)
    gone_status, gone = call("GET", "/table/api/state")
    assert gone_status == 410 and "heads-up" in gone["error"], (gone_status, gone)
    # A program token: made by the signed-in page, it names the same account, then is revoked.
    status, made = call("POST", "/table/api/token/regenerate", {"label": "smoke"})
    assert status == 200 and made["token"].startswith("obgl_pt_"), (status, made)
    status, mine = call("GET", "/table/api/info", token=made["token"])
    assert status == 200 and mine["league"]["account"] == info["league"]["account"], (status, mine)
    status, _ = call("POST", "/table/api/token/revoke", {})
    assert status == 200, status
    status, _ = call("GET", "/table/api/info", token=made["token"])
    assert status == 401, f"a revoked program token still answers {status}"
    return True, f"api/info names {info['league']['account']['name']!r}; heads-up api/state {gone_status}; program token {made['id']} named the same account, then revoked: 401"

def doc_as_served(repo, want, origin, source):
    """The bytes a server whose public docs origin is `origin` serves for
    the repo document `want`, at `source` in the repository: the league's
    address in it named as that origin, and its links to other files in
    the repository sent where the server sends them (mcp/doc_address.py
    served(), the server's own rule). One expected form, nothing else
    accepted."""
    sys.path.insert(0, os.path.join(repo, "mcp"))
    from doc_address import served
    return served(want.decode("utf-8"), origin.rstrip("/"), source).encode("utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--repo", required=True, help="checkout the server was built from")
    ap.add_argument("--sha")
    ap.add_argument("--docs-origin", metavar="URL",
                    help="the server's public URL, the address its docs name (default: --url); "
                         "a tagged revision of the league gives the league's own")
    ap.add_argument("--require", default="")
    ap.add_argument("--sign-in", metavar="IDP", help="sign in with this IdP's button (only a server wired to a test IdP allows it)")
    ap.add_argument("--allowlist", choices=("on", "off"),
                    help="GET /version must report the sign-in allowlist on (staging) or off (prod)")
    ap.add_argument("--stay-on-base", action="store_true",
                    help="the account check follows redirects to the OAuth issuer on --url's origin")
    a = ap.parse_args()
    base, required, failed = a.url.rstrip("/"), set(filter(None, a.require.split(","))), False
    if required - CHECKS:
        ap.error(f"--require: no such check {', '.join(sorted(required - CHECKS))} (the checks: {', '.join(sorted(CHECKS))})")

    def check(name, ok, detail):
        nonlocal failed
        print(f"{name:8} {'ok' if ok else 'FAIL'}: {detail}" if ok is not None else f"{name:8} absent (404): {detail}")
        if ok is False or (ok is None and name in required):
            failed = True

    prm = protected_resource(base)
    token = None
    if prm is None:
        check("oauth", None, "GET /.well-known/oauth-protected-resource/mcp")
    else:
        sign_in_page_check(base, a.repo, prm)
        if a.sign_in:
            token = sign_in_token(base, a.repo, prm, a.sign_in)
    if prm is None or token is not None:
        proto, server, sid = raw_initialize(base, token)
        print(f"mcp      initialize: protocol {proto}, server {server!r}, Mcp-Session-Id {sid}"
              f"{', with the bearer token' if token else ''}")
        asyncio.run(play(base, token))
    else:
        print("mcp      skipped: needs a signed-in account (--sign-in against a server wired to a test IdP)")

    if a.allowlist:
        status, _, body = get(base + "/version")
        got = json.loads(body).get("signin_allowlist") if status == 200 else None
        check("allowlist", got is (a.allowlist == "on"),
              f"GET /version signin_allowlist -> {got!r} (want {a.allowlist})")

    if a.sha:
        status, _, body = get(base + "/version")
        if status == 404:
            check("version", None, "GET /version")
        else:
            got = json.loads(body).get("sha") if status == 200 else None
            check("version", got == a.sha, f"GET /version -> {status} {body.decode().strip()}")

    # The account's pages sign in through the same OAuth server: none without it.
    issuer = (prm.get("authorization_servers") or [prm["resource"]])[0] if a.stay_on_base and prm else None
    info = account_info(base)
    if info is None:
        check("account", None, "GET /table/api/info")
    else:
        check("account", *info)
        if token is not None:
            check("account", *account(base, a.sign_in, issuer))
        elif prm is not None:
            print("account  skipped: the signed-in steps need a signed-in account (--sign-in against a server wired to a test IdP)")

    ring = ring_visitor(base)
    if ring is None:
        check("ring", None, "GET /table/ring/api/info")
    else:
        check("ring", *ring)

    status, hdrs, body = get(base + "/docs/AGENTS.md")
    if status == 404:
        check("docs", None, "GET /docs/AGENTS.md")
    else:
        want = open(os.path.join(a.repo, "docs", "AGENTS.md"), "rb").read()
        same = body == doc_as_served(a.repo, want, a.docs_origin or base, "docs/AGENTS.md")
        check("docs", status == 200 and same,
              f"GET /docs/AGENTS.md -> {status} {hdrs.get('content-type')}, {len(body)} bytes, "
              f"{'identical to' if same else 'DIFFERENT from'} {a.repo}/docs/AGENTS.md ({len(want)} bytes) as served")
    for page in ("/docs/privacy", "/docs/terms"):
        status, hdrs, body = get(base + page)
        if status == 404:
            check("docs", None, f"GET {page}")
        else:
            ctype = hdrs.get("content-type") or ""
            check("docs", status == 200 and ctype.startswith("text/html"),
                  f"GET {page} -> {status} {ctype}, {len(body)} bytes")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
