"""The sign-in page and the routes behind it (plain web routes next to
/mcp, outside the bearer-token check; mcp/server.py registers them).

    GET  /login?request=<id>        the page: who is asking, and the choices
    POST /login/cancel              Cancel (back to the client with access_denied)
    POST /login/<idp>               go sign in at GitHub / Google
    GET  /login/<idp>/callback      the IdP's redirect back to us

Every choice is a POST from the page, so a link preview or prefetch
cannot complete a sign-in. There is no cookie and no "remember me": every
/authorize shows the page and needs a click, which is the consent step
the MCP security guidance asks of a server with open client registration
(the page names the client and where it will be sent back to).
"""

from __future__ import annotations

import html
import logging
import os
from urllib.parse import urlencode

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from pages import feedback_link, legal_link

from .allowlist import AllowlistUnavailable
from .idp import DEV_NAME_PATH, DevIdP, callback_path
from .provider import LeagueOAuthProvider, NotInvited, SignInError

logger = logging.getLogger(__name__)

# A line about what an account stores, rendered under the sign-in buttons
# when non-empty.
PRIVACY_NOTE = ""

# The legal links open in a new tab: the sign-in page stays where it is.
NEW_TAB = " target=_blank rel=noopener"

_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'",
    # The page URL carries the request id; do not hand it to GitHub/Google.
    "Referrer-Policy": "no-referrer",
}

# The page is a self-contained document in the league's look, Carbon Black
# (the ring table's page: poker/arena/cmd/ringtable/static/ring.css): a
# dark plate on a near-black ground, the league's O13 mark in warm gold. It
# runs under the CSP above: inline style and inline SVG only, no script, no
# external fonts, images or requests, so the marks (marks/, README there)
# are inlined. Not pages.render(): that shell is the docs' plain reading
# column.
_DOC = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>{style}</style>
</head><body>
<main class="card">
{brand}
{body}
</main>
</body></html>
"""

_STYLE = (
    "*{box-sizing:border-box}"
    'body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:1rem;'
    'font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#e9ecec;'
    "background:radial-gradient(ellipse at 50% 30%,#15191c,#090b0f 70%)}"
    "form{margin:.6rem 0}"
    ".card{width:100%;max-width:25rem;background:#171b1f;border:1px solid #4d5356;border-top-color:#9d74504d;"
    "border-radius:8px;padding:0 1.6rem 1.3rem;box-shadow:0 20px 60px #000c}"
    ".brand{display:flex;flex-direction:column;align-items:center;gap:.35rem;text-align:center;margin:0 -1.6rem 1.1rem;"
    "padding:1.4rem 1rem 1.1rem;border-bottom:1px solid #a8885b30;background:linear-gradient(90deg,#101317,#080a0c);"
    "border-radius:8px 8px 0 0;color:#f3ce88}"
    ".brand .cut{fill:#0c0f12}"
    ".wm{font-weight:700;letter-spacing:.04em;font-size:1rem;color:#e9ecec}"
    "h1{font-size:1.3rem;margin:.4rem 0 .5rem;text-align:center;font-weight:650}"
    ".who{color:#acb4b6;text-align:center;font-size:.95rem}.who strong{color:#e9ecec}"
    "button{cursor:pointer;width:100%;display:flex;align-items:center;justify-content:center}"
    # Both sign-in buttons alike (Google's dark theme: fill, stroke, text and
    # 14/20 type; the same size and weight for GitHub, as Google asks of the
    # buttons beside its own).
    '.idp{gap:10px;height:40px;padding:0 12px;border-radius:4px;background:#131314;color:#e3e3e3;border:1px solid #8e918f;'
    'font:500 14px/20px "Google Sans",Roboto,Arial,sans-serif;letter-spacing:.25px}'
    ".idp:hover{background:#202124}"
    ".mk{display:inline-flex;width:20px;height:20px;flex:none}.mk svg{width:20px;height:20px}"
    ".cancel{font:inherit;padding:.6rem 1rem;border-radius:4px;background:none;color:#acb4b6;border:1px solid #4d5356}"
    ".cancel:hover{border-color:#e6ac70}"
    ".small{font-size:.84rem;color:#acb4b6;text-align:center}.small strong{color:#e9ecec}"
    "a{color:#e6ac70}"
    "button:focus-visible,a:focus-visible{outline:3px solid #e6ac70;outline-offset:2px}"
)

_MARKS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "marks")


def _asset(name: str) -> str:
    with open(os.path.join(_MARKS_DIR, name), encoding="utf-8") as f:
        return f.read().strip()


def _inline(svg: str, open_tag: str, *swaps: tuple[str, str, int]) -> str:
    """An asset's SVG, inline in HTML (no namespace attributes needed), with
    its root tag replaced by open_tag and each
    (old, new, count) swap made exactly count times: a changed asset fails
    at import rather than drawing something else."""
    root = svg[: svg.index(">") + 1]
    out = open_tag + svg[len(root):]
    for old, new, count in swaps:
        assert out.count(old) == count, (old, out.count(old))
        out = out.replace(old, new)
    return out


# The league's mark, O13, in the page's gold, its centre cut out of it.
_O13 = _inline(
    _asset("o13.svg"),
    '<svg viewBox="0 0 64 64" width="52" height="52" aria-hidden="true">',
    ('stroke="black"', 'stroke="currentColor"', 1), ('fill="black"', 'fill="currentColor"', 1), ('fill="white"', 'class="cut"', 1),
)

_BRAND = f'<div class="brand">{_O13}<span class="wm">Open Bot Gaming League</span></div>'

# Google's "G" from its pre-approved dark button, without the button's
# outline (the HTML button draws it); the G's own drawing is unchanged.
# GitHub's button is text only: GitHub's site allows no use of its logo
# without written permission, so it carries no mark.
_GOOGLE_BUTTON_OUTLINE = (
    '<path d="M4 0.5H36C37.933 0.5 39.5 2.067 39.5 4V36C39.5 37.933 37.933 39.5 36 39.5H4C2.067 39.5 0.5 37.933 0.5 36V4'
    'C0.500001 2.067 2.067 0.5 4 0.5Z" fill="#131314"/>\n'
    '<path d="M4 0.5H36C37.933 0.5 39.5 2.067 39.5 4V36C39.5 37.933 37.933 39.5 36 39.5H4C2.067 39.5 0.5 37.933 0.5 36V4'
    'C0.500001 2.067 2.067 0.5 4 0.5Z" stroke="#8E918F"/>\n'
)
_MARKS = {
    "google": _inline(_asset("google-signin-dark-square.svg"),
                      '<svg viewBox="10 10 20 20" fill="none" aria-hidden="true">',
                      (_GOOGLE_BUTTON_OUTLINE, "", 1),
                      # Inline in HTML the foreignObject's div is HTML already: no namespace URL on the page.
                      (' xmlns="http://www.w3.org/1999/xhtml"', "", 1)),
}


def _mark(idp_name: str) -> str:
    """The provider's own mark for its button, or none for a provider
    without one here."""
    svg = _MARKS.get(idp_name)
    return f'<span class="mk">{svg}</span>' if svg else ""



# The site's own pages sign in as this client (account_web.AccountWeb, which
# registers it): the sign-in page asks no third party's question for them.
SITE_CLIENT_ID = "obgl-table"
SITE_SIGN_IN = "Sign in to take advantage of the full range of features."


def league_page(title: str, body: str, status: int = 200) -> HTMLResponse:
    """A page of the sign-in flow in the league's look (body: trusted HTML)."""
    doc = _DOC.format(title=html.escape(title) + " &middot; Open Bot Gaming League", style=_STYLE, brand=_BRAND, body=body)
    return HTMLResponse(doc, status_code=status, headers=_HEADERS)


def _expired(e: SignInError) -> HTMLResponse:
    logger.info("sign-in refused: %s", e)
    return league_page(
        "Sign-in link expired",
        "<h1>This sign-in link has expired or was already used</h1>"
        '<p class="who">Go back to Claude and connect again.</p>',
        status=400,
    )


def _not_invited(e: NotInvited) -> HTMLResponse:
    logger.info("sign-in refused: %s is not on the allowlist", e.account_id)  # the id only: no name in the logs
    return league_page(
        "Invite only",
        "<h1>This server is invite only</h1>"
        f'<p class="who">You signed in as <strong>{html.escape(e.display_name)}</strong>, '
        "which is not on its list.</p>"
        f'<p class="small">If you were invited, send us this id: <strong>{html.escape(e.account_id)}</strong></p>',
        status=403,
    )


def _unavailable(e: AllowlistUnavailable) -> HTMLResponse:
    logger.error("sign-in refused, allowlist unavailable: %s", e)
    return league_page(
        "Sign-in unavailable",
        "<h1>Sign-in is unavailable</h1>"
        '<p class="who">Nobody can sign in here right now. Try again later.</p>',
        status=503,
    )


def _redirect(url: str) -> RedirectResponse:
    # 303: the browser follows a POST's answer with a GET.
    return RedirectResponse(url, status_code=303, headers={"Cache-Control": "no-store"})


def _button(action: str, request_id: str, label: str, cls: str, mark: str = "") -> str:
    return (
        f'<form method="post" action="{action}">'
        f'<input type="hidden" name="request" value="{html.escape(request_id)}">'
        f'<button class="{cls}">{mark}{html.escape(label)}</button></form>'
    )


def sign_in_page(provider: LeagueOAuthProvider, request_id: str, client_name: str | None, redirect_host: str,
                 client_id: str | None = None) -> str:
    """The sign-in page for a pending request. For the site's own pages
    (SITE_CLIENT_ID) it is the site's own sign-in; for any other client it
    names who is asking and where the browser goes back to."""
    buttons = [
        _button(f"/login/{idp.name}", request_id, f"Continue with {idp.label}", "idp", _mark(idp.name))
        for idp in provider.idps.values()
    ]
    if not buttons:
        buttons.append('<p class="small">Sign-in is not set up on this server.</p>')
    buttons.append(_button("/login/cancel", request_id, "Cancel", "cancel"))
    privacy = f'<p class="small">{html.escape(PRIVACY_NOTE)}</p>' if PRIVACY_NOTE else ""
    invite = '<p class="small">Invite only: only listed accounts can sign in here.</p>' if provider.allowlist.on else ""
    if client_id == SITE_CLIENT_ID:
        head = f'<h1>Sign in</h1>{invite}<p class="who">{html.escape(SITE_SIGN_IN)}</p>'
    else:
        who = html.escape(client_name) if client_name else "An app"
        head = (f'<h1>Sign in to play</h1>{invite}<p class="who"><strong>{who}</strong> wants to play at Open Bot Gaming League for you. '
                f"After you choose, you go back to <strong>{html.escape(redirect_host)}</strong>.</p>")
    return (
        head
        + "".join(buttons)
        + privacy
        + f'<p class="small">By continuing you agree to the {legal_link("terms", NEW_TAB)} and {legal_link("privacy", NEW_TAB)}.</p>'
        + f'<p class="small">{feedback_link("/login")}</p>'
    )


async def _form_request_id(request: Request) -> str:
    form = await request.form()
    value = form.get("request")
    return value if isinstance(value, str) else ""


def register_login_routes(server: MCPServer, provider: LeagueOAuthProvider) -> None:
    @server.custom_route("/login", methods=["GET"])
    async def login(request: Request) -> Response:
        request_id = request.query_params.get("request", "")
        try:
            req = await provider.sign_in_request(request_id)
        except SignInError as e:
            return _expired(e)
        return league_page("Sign in", sign_in_page(provider, req.request_id, req.client_name, req.redirect_host,
                                                         req.client_id))

    @server.custom_route("/login/cancel", methods=["POST"])
    async def login_cancel(request: Request) -> Response:
        try:
            return _redirect(await provider.cancel(await _form_request_id(request)))
        except SignInError as e:
            return _expired(e)

    def _idp_routes(name: str) -> None:
        @server.custom_route(f"/login/{name}", methods=["POST"])
        async def start(request: Request) -> Response:
            try:
                return _redirect(await provider.start_upstream(await _form_request_id(request), name))
            except SignInError as e:
                return _expired(e)

        @server.custom_route(callback_path(name), methods=["GET"])
        async def callback(request: Request) -> Response:
            q = request.query_params
            try:
                url = await provider.finish_upstream(
                    name, state=q.get("state", ""), code=q.get("code"), error=q.get("error")
                )
            except SignInError as e:
                return _expired(e)
            except NotInvited as e:
                return _not_invited(e)
            except AllowlistUnavailable as e:
                return _unavailable(e)
            return _redirect(url)

    for name in provider.idps:
        _idp_routes(name)
    dev = provider.idps.get("dev")
    if isinstance(dev, DevIdP):
        _dev_routes(server, dev)


def _dev_name_form(state: str, challenge: str, note: str = "") -> str:
    return (
        "<h1>Dev sign-in</h1>"
        '<p class="who">This server is a local stack: you sign in as any name you type, '
        "as the account <strong>dev:&lt;name&gt;</strong>. The same name is the same account.</p>"
        + (f'<p class="small">{html.escape(note)}</p>' if note else "")
        + f'<form method="post" action="{DEV_NAME_PATH}">'
        f'<input type="hidden" name="state" value="{html.escape(state)}">'
        f'<input type="hidden" name="code_challenge" value="{html.escape(challenge)}">'
        '<p><label>Name <input name="name" autocomplete="username" required maxlength="32"></label></p>'
        '<button class="idp">Sign in</button></form>'
    )


def _dev_routes(server: MCPServer, dev: DevIdP) -> None:
    """The dev sign-in's own "authorize" page: a name, then back to its
    callback with a code (idp.DevIdP)."""
    @server.custom_route(DEV_NAME_PATH, methods=["GET"])
    async def dev_name(request: Request) -> Response:
        q = request.query_params
        return league_page("Dev sign-in", _dev_name_form(q.get("state", ""), q.get("code_challenge", "")))

    @server.custom_route(DEV_NAME_PATH, methods=["POST"])
    async def dev_name_post(request: Request) -> Response:
        form = await request.form()
        state, challenge, name = (str(form.get(k) or "") for k in ("state", "code_challenge", "name"))
        try:
            code = dev.code_for(name.strip().lower(), challenge)
        except ValueError as e:
            return league_page("Dev sign-in", _dev_name_form(state, challenge, str(e)), status=400)
        return _redirect(f"{callback_path(dev.name)}?{urlencode({'state': state, 'code': code})}")
