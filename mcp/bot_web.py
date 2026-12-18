"""The bot submission routes, on the league's API (account_web.py): the
same auth as the rest of it (a program token, or the signed-in page),
the same rate limit and error shape. A submit key (submit_keys.py) may
start, finalize and read a submission, and read only those it started;
the list and the sessions route refuse it. bots.py has the rules; bot_files.py
the storage and, for a local store, the upload routes.

    POST /table/api/bots/submissions               {name, semver ("1.0.3"), wasm: {size, sha256},
                                                   data: [{path, size, sha256}], division?,
                                                   size? (its session's hands: 10000, the default, or 100000)}
                                                   -> a submission: {id, state, uploads: [{sha256, size, done, session?}], ...}
    GET  /table/api/bots/submissions/<id>          the same, now
    POST /table/api/bots/submissions/<id>/finalize -> the submission, state checking: queued to be checked
                                                   (finalize.py); 402 for a balance short of its
                                                   session's price
    GET  /table/api/bots/submissions/<id>          while checking: state checking; then finalized, with
                                                   bot: {name, semver, version, ...}, session_id and session_url:
                                                   the session filed and paid for with it; or rejected,
                                                   with problems
    POST /table/api/bots/sessions                  {bot, version? (its semver, or a number: one filed before
                                                   semvers), division? (of the version: needed when its
                                                   semver names one in each), request?, size?}
                                                   -> {session, state, tables, url}:
                                                   a stored version's session (session_start.py), charged as
                                                   any: what submit does without an upload; 400 for one
                                                   refused, 402 for a balance short of its price
    GET  /table/api/bots                           -> {bots: [the account's versions], open,
                                                   latest: {name: its highest semver}}

Configuration (environment):

    OBGL_BOT_STORE            local:<dir> | gcs:<bucket>; unset: no bot submissions (the routes answer 503)
    OBGL_BOTCHECK             the botcheck binary (poker/arena/cmd/botcheck); required with a store
    OBGL_BOTCHECK_HOUSE       house bots, Name=path.wasm@datadir separated by spaces: a version is then measured
                              at a table against them (botcheck -house), its peak memory filed with it, which
                              its sessions reserve; unset: versions are not measured
    OBGL_BOTCHECK_NATIVE      the house bots' precompiled artifacts (botcheck -native: the image's)
    OBGL_FINALIZE_JOB         the Cloud Run job that checks submissions (jobs.py); unset: this process checks
                              them (local runs only: in production the job does)
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping

from mcp.server.mcpserver import MCPServer
from starlette.requests import Request

from bot_files import LocalFiles, register_local_routes
from bot_check import Checker, checker_from_env
from bots import Bots, FinalizeQueue, Limits, Refused
from check_job import job_check_from_env
from jobs import starter_from_env
from oauth.store import AuthStore, store_kind
from session_queue import QueueError
from session_start import SessionStarter
from account_web import SESSIONS_PATH, SUBMIT, TABLE_PATH, AccountWeb, ApiError


def bots_from_env(env: Mapping[str, str], store: AuthStore, public_url: str, checks: bool) -> Bots | None:
    """The bot submissions the environment sets up, or None. checks: this
    process checks submissions (the finalize job, or a server with no
    finalize job): in the check job OBGL_CHECK_JOB names (check_job.py), or,
    for bots kept locally, in this process with the check OBGL_BOTCHECK
    names. Without checks it has no checker and runs no coach's module."""
    spec = env.get("OBGL_BOT_STORE")
    if not spec:
        return None
    kind, _, where = spec.partition(":")
    if kind not in ("local", "gcs") or not where:
        raise ValueError(f"OBGL_BOT_STORE must be local:<dir> or gcs:<bucket>, got {spec!r}")
    if checks and not env.get("OBGL_CHECK_JOB") and not local_check_allowed(env):
        # This process holds the store: outside development, bots are checked in the check job, which doesn't.
        raise ValueError("submitted bots are checked in the check job, never in a process that holds the store "
                         "(only a development setup checks them here): set OBGL_CHECK_JOB and OBGL_CHECK_BUCKET")
    checker: Checker | None = None
    if checks:
        checker = job_check_from_env(env) if env.get("OBGL_CHECK_JOB") else checker_from_env(env)
    if kind == "local":
        files = LocalFiles(where, public_url)
    else:
        from bot_files_gcs import GcsFiles

        files = GcsFiles(where)
    queue = FinalizeQueue(store, starter=starter_from_env(env, "OBGL_FINALIZE_JOB"))
    return Bots(store, files, checker, Limits(), queue=queue)


def local_check_allowed(env: Mapping[str, str]) -> bool:
    """Whether a process with this env may check submitted bots itself,
    running coaches' modules: only a development one, whose bots are kept
    locally (OBGL_BOT_STORE=local:) and whose store is no real league's
    (memory, a file, or a Firestore emulator on this machine), and that is
    not on Cloud Run (K_SERVICE or CLOUD_RUN_JOB set). Anywhere else the
    store, or the account's token, can be a deployed league's: there the
    check runs in the check job, which holds none."""
    if not env.get("OBGL_BOT_STORE", "").startswith("local:"):
        return False
    if env.get("K_SERVICE") or env.get("CLOUD_RUN_JOB"):
        return False  # on Cloud Run: its account's token is a metadata-server call away, whatever store it names
    kind = store_kind(env)
    if kind in ("memory", "file"):
        return True
    return kind == "firestore" and _loopback_host(env.get("FIRESTORE_EMULATOR_HOST", ""))


def _loopback_host(address: str) -> bool:
    """Whether host:port (or [v6]:port) names this machine."""
    host = address.rpartition(":")[0] if address.count(":") == 1 or address.startswith("[") else address
    host = host.strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def register_bot_routes(server: MCPServer, web: AccountWeb, bots: Bots | None,
                        sessions: SessionStarter | None = None) -> None:
    """sessions: where a stored version's session is started (session_start.py); None: the sessions route answers 503."""
    def run(step, *, submit: bool = False):
        """A route; submit: a submit key may call it too, and the step gets
        the key (its sha256; None for any other caller)."""
        async def handler(request: Request, account: str, party) -> dict:
            if bots is None:
                raise ApiError(503, "bot submissions are not set up on this server")
            try:
                if submit:
                    return await step(request, account, party.key if party.kind == SUBMIT else None)
                return await step(request, account)
            except Refused as e:
                raise ApiError(e.status, "; ".join(e.problems), problems=e.problems) from None
        return web.api(handler, submit=submit)

    async def create(request: Request, account: str, key: str | None) -> dict:
        return shown(await bots.create(account, await web.json_body(request), key=key))

    def shown(sub: dict) -> dict:
        """A submission as the API shows it: a finalized one with its session's page."""
        if "session_id" in sub:
            sub = {**sub, "session_url": f"{SESSIONS_PATH}/{sub['session_id']}"}
        return sub

    async def status(request: Request, account: str, key: str | None) -> dict:
        return shown(await bots.status(account, request.path_params["id"], key=key))

    async def finalize(request: Request, account: str, key: str | None) -> dict:
        web.check_origin(request)
        return shown(await bots.finalize(account, request.path_params["id"], key=key))

    async def again(request: Request, account: str) -> dict:
        """A stored version's session: the submit command run again with no upload."""
        if sessions is None:
            raise ApiError(503, "sessions are not set up on this server")
        body = await web.json_body(request)
        try:
            started = await sessions.start(account, body.get("bot"), body.get("version"), body.get("request"), body.get("size"),
                                           body.get("division"))
        except QueueError as e:
            raise ApiError(getattr(e, "status", 400), str(e)) from None
        return {**started, "url": f"{SESSIONS_PATH}/{started['session']}"}

    async def listing(request: Request, account: str) -> dict:  # noqa: ARG001
        return await bots.list(account)

    api = f"{TABLE_PATH}/api/bots"
    # A submit key (submit_keys.py) submits through these three, and nothing else.
    server.custom_route(f"{api}/submissions", methods=["POST"])(run(create, submit=True))
    server.custom_route(api + "/submissions/{id}", methods=["GET"])(run(status, submit=True))
    server.custom_route(api + "/submissions/{id}/finalize", methods=["POST"])(run(finalize, submit=True))
    server.custom_route(api, methods=["GET"])(run(listing))
    server.custom_route(f"{api}/sessions", methods=["POST"])(run(again))
    if bots is not None and isinstance(bots.files, LocalFiles):
        register_local_routes(server, bots.files)
