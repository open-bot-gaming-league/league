# deploy/local: the Cloud Run container, run on the dev box

Local only. Nothing here touches gcloud, credentials, or any remote
(`run.sh` may `git fetch origin` anonymously if a sha is missing).

Setup, once. Three paths are machine-specific and have no default: put them in
the environment or in `deploy/local/local.env` (gitignored, `VAR=value` lines):

```sh
OBGL_LOCAL_ROOT=<dir for trees, venvs, data, state>   # created if missing
OBGL_PIRANHA_DATA=<dir holding piranha.bin>           # Piranha's weights
OBGL_STURGEON_DATA=<dir holding cfr6.bp>              # Sturgeon's blueprint
```

You also need `go`, `python3` (with `venv`) and `git` on PATH.

```sh
deploy/local/run.sh <sha>     # build + run that sha; Ctrl-C / SIGTERM stops all of it
python deploy/local/smoke.py --url http://127.0.0.1:9792 --repo $OBGL_LOCAL_ROOT/trees/<sha>/context --sha <sha>
```

`run.sh` (1) resolves the sha in the repo, (2) refuses if its two ports are
taken, (3) stages and verifies the bot data (`stage-data.sh`), (4) builds the
image tree once per sha under `$OBGL_LOCAL_ROOT/trees/<sha>/` by running
**this repo's own Dockerfile** through `image.py`, then (5) runs the image's ENTRYPOINT
(`entrypoint.sh`, unmodified except one line, below) with the Dockerfile's ENV, twice:
first as the ring table service (`OBGL_SERVICE=ring`), then, once it answers `/health`, as
the site, which reaches it at `OBGL_RING_URL`, as a deploy's site reaches `obgl-ring`.
A sha whose image starts a table inside the site (the heads-up table, or the ring table
before it was its own service) is refused: run that sha's own `run.sh`.
`image.py` knows only the instructions the Dockerfile uses today and fails on
anything else, so an image change cannot silently go missing locally.

Files: `run.sh`, `common.sh` (env handling), `image.py` (Dockerfile emulator), `stage-data.sh` (bot data),
`ring-data.sha256` (the manifest), `smoke.py` (HTTP proof; with OAuth it checks the sign-in page and,
only against a server wired to a test IdP, signs in and makes a program token), `release-contract.sh` (a bot built the documented
way at a sha still passes the release's submission check and plays at a six-seat table run by the release's session code,
with the sha's `try` built against it: `release-contract.sh <sha> <release-sha>`, both commits already in the repository;
it needs Go and no running stack; with `OBGL_PIRANHA_DATA` and `OBGL_STURGEON_DATA` set, the table is the whole beginner
field).

## Bot data and the manifest

`stage-data.sh` makes `$OBGL_LOCAL_ROOT/data/` with the session-pool bots'
data files, `piranha/piranha.bin` from `$OBGL_PIRANHA_DATA` and
`sturgeon/cfr6.bp` from `$OBGL_STURGEON_DATA`, as symlinks, and checks them
against `ring-data.sha256`; `run.sh` runs it on every start. Every image
build needs them, ring table on or off: the Dockerfile checks the same
manifest. Check any staged data dir with
`cd <data dir> && sha256sum -c deploy/local/ring-data.sha256`.

## Where local differs from the image

**Ports and binding**
- MCP port is **9792**, not Cloud Run's `$PORT` (8080 by default): a dev box often
  has other services on the common ports. Override: `OBGL_LOCAL_PORT`.
- The ring table service listens on **9794** (`OBGL_LOCAL_RING_PORT`), on this machine
  only (`-addr 127.0.0.1`, which run.sh checks once it answers), with no ID token: the site's `OBGL_RING_URL` is `http://127.0.0.1:9794/`, where a
  deploy's is obgl-ring's URL, called with an ID token for `OBGL_RING_AUDIENCE`.
- The ring table service also runs with `-local-files` (run.sh `sed`s its one line in the
  per-sha copy; it must match exactly once, or run.sh stops): the site signs URLs to a
  version's files on itself (`/bots/files/`), and `-local-files` lets the ring table take
  http from this machine. No image passes it; the ring table refuses it where `K_SERVICE` is set.
- `OBGL_PUBLIC_URL=http://127.0.0.1:<port>` (the image bakes no issuer; a deploy sets prod's):
  it is the OAuth issuer and token audience, so it must be the URL clients actually use.
  No GitHub/Google credentials are set: the sign-in page offers the dev sign-in instead (below, "Signing in").
- The OAuth store is the file store `<state dir>/oauth.json`, fresh per run (tokens do not
  outlive a run), not the image's Firestore. `OBGL_LOCAL_AUTH_STORE=firestore` keeps the
  image's Firestore store against a local emulator: it needs `FIRESTORE_EMULATOR_HOST` and
  `GOOGLE_CLOUD_PROJECT` (any `demo-*` id) in the environment, and refuses to start without
  the emulator host (`mcp/test_oauth_store.py` says how to start one).
- Bot submissions are on, in the local file store `<state dir>/bots/` (fresh per run),
  checked by the image's `botcheck`: `OBGL_BOT_STORE=local:...`. The image leaves them off
  (no `OBGL_BOT_STORE`: the API answers 503) until a deploy names a Cloud Storage bucket
  (`deploy/cloudrun/BOT-STORAGE.md`). Uploads go to the server itself here, at `/bots/upload/`;
  in the image they go straight to Cloud Storage.
- `HOST=127.0.0.1` (server.py defaults to 0.0.0.0, which is what Cloud Run gets). No
  TLS, no Cloud Run front end: no HTTPS termination or `X-Forwarded-*`, request timeout,
  concurrency limit, scale-to-zero/cold start, or instance limit.

**Not a container**
- Plain processes as the calling user, no filesystem isolation, no memory/CPU limit (the
  image is sized for 2 GiB), page cache shared with everything else on the box.
- Inherits the caller's environment (Cloud Run's contains only the image ENV plus
  `PORT`, `K_SERVICE`, `K_REVISION`, `K_CONFIGURATION`; the `K_*` are not set here).
- Paths: `/app`, `/src`, `/out`, `/state` are directories under
  `trees/<sha>/fs/<stage>/`; the entrypoint runs with that `app/` as cwd.
- `OBGL_STATE_DIR` is a fresh `state/<sha>-<utc time>/` per run (a new instance);
  old ones are left, not deleted.
- Stopping: SIGTERM stops both process groups. When the MCP server exits, `run.sh` stops
  the ring table service too (on Cloud Run they are two services, each with its own life).

**Build**
- Go is whatever `go` is on PATH (`go version`), with `GOTOOLCHAIN=local` as
  the golang image sets; the image uses `golang:1.27` (latest 1.27.x, Debian, its gcc/libc).
  Python is the box's system 3.12 in a venv, not `python:3.12-slim`.
  `requirements.txt` pins only `mcp==2.3.0`; transitive packages float, so the local
  venv's versions can differ from the image's: compare `<venv>/bin/pip freeze` with
  the image's `pip freeze` (venvs are keyed by requirements.txt hash under `venvs/`).
- The build context is `git archive <sha>` (tracked files only) plus the staged
  `deploy/cloudrun/data/`. Cloud Build uploads a working tree filtered by `.gcloudignore`,
  so an untracked file there could ship to prod and not here. No `.dockerignore` handling.
- Staged data is **symlinks** into the training dirs, not a copy (about 180 MB per sha): the
  manifest check at start is what guards it. Image data is a copy.
- `OBGL_GIT_SHA` is passed as the Dockerfile's `--build-arg`, the way a real build
  passes it. A sha whose Dockerfile has no such `ARG` (before the /version commit) has no
  `/version` route either, and image.py says so.

## Signing in

`run.sh` sets `OBGL_DEV_SIGNIN=1`: the sign-in page offers "Continue with a local name (dev
sign-in)", which asks for a name and signs you in as the account `dev:<name>` (1-32 of a-z, 0-9,
`_` and `-`; the same name is the same account, for this run's store). No image sets it, and the
server refuses to start with it where Cloud Run's `K_SERVICE` is set, when `OBGL_PUBLIC_URL`
is not on this machine (127.0.0.1, localhost, ::1), or when it would listen anywhere else (`HOST`,
or an `OBGL_LISTEN_FD` socket).

Open the site at **`http://127.0.0.1:<port>/`** (9792 by default), the issuer run.sh sets: sign-in
sends the browser to the issuer, so a page opened under another origin ends its sign-in at
127.0.0.1. A proxy that routes only some paths to the stack cannot carry the site, which needs
its whole origin (`/login`, `/authorize`, `/table/...`). `smoke.py --sign-in dev` signs in as
`dev:tester` (a connector token) and `dev:smoke` (the account pages).

## Emulators (sessions through Pub/Sub)

`emulators.sh start|env|smoke|stop` runs the local stand-ins for the cloud services a session goes
through: the Pub/Sub and Firestore emulators (the firebase CLI's; they need Java) and fake-gcs-server for
Cloud Storage, all on 127.0.0.1, for a `demo-` project only (no Google account, no gcloud). `start`
prints the env to use (`PUBSUB_EMULATOR_HOST`, `FIRESTORE_EMULATOR_HOST`, `STORAGE_EMULATOR_HOST`,
`GOOGLE_CLOUD_PROJECT`); `smoke` publishes, pulls and acks a message, puts and gets an object, and writes and reads a
Firestore document. The ports (`OBGL_EMU_PUBSUB`, `OBGL_EMU_FIRESTORE`, `OBGL_EMU_FIRESTORE_WS`,
`OBGL_EMU_GCS`) default to 8086, 8087, 9152 and 4443; `start` refuses any port something already listens
on. The first start downloads the Pub/Sub emulator into the firebase CLI's cache.
