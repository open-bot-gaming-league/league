"""Upstream identity providers (GitHub, Google): who the person signing in is.

Our server is the OAuth authorization server for the MCP connector, and
it mints its own tokens. An upstream IdP only answers one question, at
sign-in: which GitHub/Google account is this? We run our own, separate
authorization-code flow (with PKCE) against it, using our own OAuth app,
read the account's id and display name, and throw its token away. The
MCP client (claude.ai) never sees the upstream IdP, and the upstream IdP
never sees the MCP client.

`UpstreamIdP` is the interface the sign-in routes use; `OAuth2IdP` is
the implementation for real IdPs (authorization code + PKCE, then one userinfo
GET), and `github()` / `google()` configure it. `DevIdP` is the local
stack's sign-in by name, never in a deploy (dev_from_env). Endpoints are
constructor arguments so a test can point them at a fake IdP.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlencode, urlparse

import httpx2


@dataclass(frozen=True)
class UpstreamIdentity:
    provider_user_id: str
    display_name: str


class UpstreamError(Exception):
    """The upstream IdP refused or failed the exchange. The message is
    for logs; the user sees a generic failure."""


class UpstreamIdP(Protocol):
    name: str  # route segment and account-id prefix: "github"
    label: str  # button text: "GitHub"

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        """Where to send the browser to sign in upstream."""
        ...

    async def identify(self, *, code: str, code_verifier: str) -> UpstreamIdentity:
        """Redeem the upstream code and say whose account it was.
        Raises UpstreamError."""
        ...


@dataclass
class OAuth2IdP:
    name: str
    label: str
    client_id: str
    client_secret: str
    redirect_uri: str
    authorize_endpoint: str
    token_endpoint: str
    userinfo_endpoint: str
    scope: str
    identity_from: Callable[[Mapping[str, Any]], UpstreamIdentity]
    extra_authorize_params: Mapping[str, str] = field(default_factory=dict)
    timeout: float = 10.0

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            **self.extra_authorize_params,
        }
        if self.scope:
            params["scope"] = self.scope
        return f"{self.authorize_endpoint}?{urlencode(params)}"

    async def identify(self, *, code: str, code_verifier: str) -> UpstreamIdentity:
        async with httpx2.AsyncClient(timeout=self.timeout, headers={"User-Agent": "obgl-mcp"}) as http:
            try:
                r = await http.post(
                    self.token_endpoint,
                    data={
                        "grant_type": "authorization_code",
                        "code": code,
                        "redirect_uri": self.redirect_uri,
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "code_verifier": code_verifier,
                    },
                    headers={"Accept": "application/json"},
                )
                body = r.json()
            except (httpx2.HTTPError, ValueError) as e:
                raise UpstreamError(f"{self.name} token endpoint: {e!r}") from e
            # GitHub answers a bad code with 200 and an "error" field.
            access_token = body.get("access_token") if isinstance(body, dict) else None
            if r.status_code != 200 or not access_token:
                error = body.get("error") if isinstance(body, dict) else None
                raise UpstreamError(f"{self.name} token endpoint: HTTP {r.status_code}, error={error!r}")
            try:
                u = await http.get(
                    self.userinfo_endpoint,
                    headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                )
                u.raise_for_status()
                info = u.json()
            except (httpx2.HTTPError, ValueError) as e:
                raise UpstreamError(f"{self.name} userinfo: {e!r}") from e
        try:
            return self.identity_from(info)
        except (KeyError, TypeError, ValueError) as e:
            raise UpstreamError(f"{self.name} userinfo: unexpected shape ({e!r})") from e


def _github_identity(info: Mapping[str, Any]) -> UpstreamIdentity:
    # The numeric id is stable; the login can be renamed, so it is only
    # the display name (refreshed at every sign-in). `name` (often a real
    # name) is deliberately not used: the login is what GitHub shows
    # publicly anyway.
    return UpstreamIdentity(provider_user_id=str(int(info["id"])), display_name=str(info["login"]))


def _google_identity(info: Mapping[str, Any]) -> UpstreamIdentity:
    sub = str(info["sub"])
    if not sub:
        raise ValueError("empty sub")
    return UpstreamIdentity(provider_user_id=sub, display_name=str(info.get("name") or "Google user"))


def github(
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    *,
    authorize_endpoint: str = "https://github.com/login/oauth/authorize",
    token_endpoint: str = "https://github.com/login/oauth/access_token",
    userinfo_endpoint: str = "https://api.github.com/user",
) -> OAuth2IdP:
    """A GitHub OAuth app. No scope: an empty scope grants read access to
    public profile data, which is all /user needs."""
    return OAuth2IdP(
        name="github",
        label="GitHub",
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        authorize_endpoint=authorize_endpoint,
        token_endpoint=token_endpoint,
        userinfo_endpoint=userinfo_endpoint,
        scope="",
        identity_from=_github_identity,
    )


def google(
    client_id: str,
    client_secret: str,
    redirect_uri: str,
    *,
    authorize_endpoint: str = "https://accounts.google.com/o/oauth2/v2/auth",
    token_endpoint: str = "https://oauth2.googleapis.com/token",
    userinfo_endpoint: str = "https://openidconnect.googleapis.com/v1/userinfo",
) -> OAuth2IdP:
    """A Google OAuth client (web application type). Scope `openid
    profile`: the stable `sub` and a display name, no email."""
    return OAuth2IdP(
        name="google",
        label="Google",
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        authorize_endpoint=authorize_endpoint,
        token_endpoint=token_endpoint,
        userinfo_endpoint=userinfo_endpoint,
        scope="openid profile",
        identity_from=_google_identity,
    )


IDP_FACTORIES = {"github": github, "google": google}


def callback_path(name: str) -> str:
    """The path our server serves an IdP's redirect on (the redirect URI
    registered with that IdP must point here)."""
    return f"/login/{name}/callback"


def idps_from_env(env: Mapping[str, str], public_url: str) -> list[UpstreamIdP]:
    """GitHub and Google, each only if configured:

        OBGL_GITHUB_CLIENT_ID, OBGL_GITHUB_CLIENT_SECRET, OBGL_GITHUB_REDIRECT_URI
        OBGL_GOOGLE_CLIENT_ID, OBGL_GOOGLE_CLIENT_SECRET, OBGL_GOOGLE_REDIRECT_URI

    Neither id nor secret set: that IdP is off (its button is hidden).
    OBGL_DEV_SIGNIN adds the local stack's dev sign-in (dev_from_env).
    Only one of them set: a startup error, not a silently missing button.
    The redirect URI defaults to <public url>/login/<name>/callback; if
    set, its path must be exactly that (it is the route we serve)."""
    out: list[UpstreamIdP] = []
    for name, factory in IDP_FACTORIES.items():
        prefix = f"OBGL_{name.upper()}_"
        client_id = env.get(prefix + "CLIENT_ID") or ""
        secret = env.get(prefix + "CLIENT_SECRET") or ""
        if not client_id and not secret:
            continue
        if not (client_id and secret):
            raise ValueError(f"{prefix}CLIENT_ID and {prefix}CLIENT_SECRET must both be set, or neither")
        redirect_uri = env.get(prefix + "REDIRECT_URI") or public_url.rstrip("/") + callback_path(name)
        if urlparse(redirect_uri).path != callback_path(name):
            raise ValueError(f"{prefix}REDIRECT_URI must have the path {callback_path(name)}, got {redirect_uri!r}")
        out.append(factory(client_id, secret, redirect_uri))
    dev = dev_from_env(env, public_url)
    if dev is not None:
        out.append(dev)
    return out


# The local stack's sign-in (deploy/local), for a person at the dev box
# with no GitHub or Google app: they type a name and are that account,
# `dev:<name>`. It is an upstream IdP like the others, served by this
# server itself: its "authorize" page is /login/dev/name (web.py), which
# hands the browser back to the dev callback with a code bound to the
# PKCE challenge, so the provider's steps (pending request, state, PKCE,
# allowlist, account) are the same as for GitHub. It cannot be turned on
# in a deploy: idps_from_env refuses it where Cloud Run's K_SERVICE is
# set, and for any issuer that is not this machine.
DEV_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
DEV_CODE_SECONDS = 120


@dataclass
class DevIdP:
    public_url: str
    name: str = "dev"
    label: str = "a local name (dev sign-in)"
    clock: Callable[[], float] = time.time
    _codes: dict[str, tuple[str, str, float]] = field(default_factory=dict)  # code -> (name, challenge, expiry)

    def authorization_url(self, *, state: str, code_challenge: str) -> str:
        return f"{self.public_url.rstrip('/')}{DEV_NAME_PATH}?{urlencode({'state': state, 'code_challenge': code_challenge})}"

    def code_for(self, name: str, code_challenge: str) -> str:
        """The code the name page sends back to the callback: one use,
        two minutes, only redeemable with the challenge's verifier.
        ValueError for a name DEV_NAME refuses."""
        if not DEV_NAME.match(name) or not code_challenge:
            raise ValueError("a dev name is 1-32 of a-z, 0-9, _ and -, starting with a letter or digit")
        now = self.clock()
        for c in [c for c, v in self._codes.items() if v[2] < now]:
            del self._codes[c]
        code = secrets.token_urlsafe(32)
        self._codes[code] = (name, code_challenge, now + DEV_CODE_SECONDS)
        return code

    async def identify(self, *, code: str, code_verifier: str) -> UpstreamIdentity:
        got = self._codes.pop(code, None)
        if got is None or got[2] < self.clock():
            raise UpstreamError("dev: unknown or expired code")
        name, challenge, _ = got
        if base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).decode().rstrip("=") != challenge:
            raise UpstreamError("dev: code_verifier does not match the challenge")
        return UpstreamIdentity(provider_user_id=name, display_name=name)


DEV_NAME_PATH = "/login/dev/name"
DEV_ENV = "OBGL_DEV_SIGNIN"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def dev_from_env(env: Mapping[str, str], public_url: str) -> DevIdP | None:
    """OBGL_DEV_SIGNIN present (any value): the dev sign-in, which only
    deploy/local/run.sh sets. Refused, as a startup error, where K_SERVICE
    is in the environment (Cloud Run sets it in every service) and when
    the issuer is not this machine's loopback address."""
    if DEV_ENV not in env:
        return None
    if "K_SERVICE" in env:
        raise ValueError(f"{DEV_ENV} is set where K_SERVICE is: the dev sign-in never runs in a Cloud Run service")
    if urlparse(public_url).hostname not in _LOOPBACK:
        raise ValueError(f"{DEV_ENV} needs an issuer on this machine (127.0.0.1, localhost or ::1), got {public_url!r}")
    return DevIdP(public_url)
