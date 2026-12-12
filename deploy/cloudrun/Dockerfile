# deploy/cloudrun/Dockerfile: one container for Cloud Run -- the Go
# table server and the MCP server (Streamable HTTP mode), the MCP
# tools calling the table on 127.0.0.1. CLOUDRUN.md says how to build,
# deploy and check it.
#
# Build from the REPO ROOT (not from this directory), so poker/engine,
# docs/ and mcp/ are all reachable as COPY sources:
#
#   docker build -f deploy/cloudrun/Dockerfile -t obgl-cloudrun .
#
# Precondition on the build context (data/README.md spells this out):
# deploy/cloudrun/data/ (gitignored) must hold served.json and the bot
# files it names before this build runs -- see data/README.md for
# what to stage and served.example.json for its shape.

# ---- stage 1: build the Go table server ----------------------------------
FROM golang:1.27.4-trixie AS tablebuilder
WORKDIR /src
COPY poker/engine/go.mod ./
COPY poker/engine/*.go ./
# The engine embeds the served config (engine.TableConfig).
COPY poker/engine/configs/table_50bb.json ./configs/table_50bb.json
COPY poker/engine/cmd/table ./cmd/table
# The results pages (cmd/table/results.go) use package league, which uses
# the sdk and its house bots.
COPY poker/engine/sdk ./sdk
COPY poker/engine/league ./league
# The engine's one external dependency (go.yaml.in/yaml/v3) is used only by
# sdk/rules, which the table server does not import, so this build needs
# neither go.sum nor network access. Every Go program the
# image builds has the source revision stamped in (league.RunnerVersion,
# which records and plans carry): the build has no .git to stamp it from.
ARG OBGL_GIT_SHA
RUN go build -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=${OBGL_GIT_SHA}" -o /out/table ./cmd/table

# ---- stage 1b: build botcheck, the check of a submitted bot's module ------
# (mcp/bots.py runs it on every submission: arena.Compile, the arena's own
# check against the guest ABI.) The arena module needs the engine's (a
# replace directive: ../engine), and downloads wasmtime-go, checked against
# go.sum; wasmtime-go links its bundled wasmtime library with cgo (the
# golang image has gcc). This stage, which links wasmtime-go, stays on Go
# 1.27.3 until Go accepts the LLVM bitcode sections in its library
# (golang/go#83126: 1.27.4 refuses them).
FROM golang:1.27.3-trixie AS arenabuilder
WORKDIR /src
COPY poker/engine/ ./engine/
COPY poker/arena/ ./arena/
WORKDIR /src/arena
ARG OBGL_GIT_SHA
RUN go build -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=${OBGL_GIT_SHA}" -o /out/botcheck ./cmd/botcheck
# rankedtable plays a ranked table (mcp/ranked.py's runner runs it).
RUN go build -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=${OBGL_GIT_SHA}" -o /out/rankedtable ./cmd/rankedtable
RUN go build -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=${OBGL_GIT_SHA}" -o /out/ringtable ./cmd/ringtable
# sessionplan draws a session's plan for the server (mcp/session_queue.py).
RUN go build -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=${OBGL_GIT_SHA}" -o /out/sessionplan ./session/cmd/sessionplan
# sessionjob plays a queued session: the session job (session-job.yaml).
RUN go build -ldflags "-X github.com/open-bot-gaming-league/league/poker/engine/league.stampedRevision=${OBGL_GIT_SHA}" -o /out/sessionjob ./session/cmd/sessionjob

# ---- stage 1c: the house bots as wasm guests, for ranked tables ----------
# (poker/arena/guests: the starters, and the house guest Turtle and Ox
# share), built once here so a table compiles them but builds nothing.
FROM golang:1.27.4-trixie AS guestbuilder
WORKDIR /src
COPY poker/engine/ ./engine/
COPY poker/arena/ ./arena/
WORKDIR /src/arena
ENV GOOS=wasip1 GOARCH=wasm
RUN go build -buildmode=c-shared -o /out/guests/dove.wasm ./guests/dove
RUN go build -buildmode=c-shared -o /out/guests/clam.wasm ./guests/clam
RUN go build -buildmode=c-shared -o /out/guests/shark.wasm ./guests/shark
RUN go build -buildmode=c-shared -o /out/guests/house.wasm ./guests/house
# Ring modules (cmd/ringtable precompiles them below). The rules engine
# with its four characters' configs (copied in below): botcheck's house
# opponents (OBGL_BOTCHECK_HOUSE).
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/tgen.wasm ./guests/tgen
# Beginner Suite 1, the six fish (session-pool.json): Archerfish is an
# arena guest; the other five are the SDK's own bots, built in the engine
# module, whose go.sum has the rules engine's YAML reader. Piranha's and
# Sturgeon's data files are staged with the bot data (data/README.md).
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/archerfish.wasm ./guests/archerfish
WORKDIR /src/engine
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/bass.wasm ./sdk/rules/example
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/perch.wasm ./sdk/bots/perch
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/piranha.wasm ./sdk/bots/piranha
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/sturgeon.wasm ./sdk/cfr6/bot
RUN go build -buildmode=c-shared -tags obgl_ring -o /out/ring/stickleback.wasm ./sdk/bots/stickleback/cmd/stickleback

# ---- stage 2: the runtime image -------------------------------------------
FROM python:3.12.16-slim-trixie AS runtime
WORKDIR /app

# Python side: the MCP server, run in Streamable HTTP mode
# (OBGL_TRANSPORT=http, set below) -- same code mcp/ ships for stdio.
# requirements.txt is a lock (mcp/requirements.in says how it is made):
# every package pinned with its sha256, so pip runs in hash-checking mode
# and installs exactly those files or fails.
COPY mcp/requirements.txt ./mcp/requirements.txt
RUN pip install --no-cache-dir -r ./mcp/requirements.txt
COPY mcp/server.py mcp/table_client.py mcp/pages.py mcp/markdown_lite.py mcp/tables.py mcp/programs.py mcp/table_web.py mcp/ring_view.py mcp/play_web.py ./mcp/
# The site's sign-in, header and Your bots (mcp/account_web.py), and the six-seat table's proxy (mcp/ring_web.py).
COPY mcp/account_web.py mcp/ring_web.py ./mcp/
COPY mcp/bots/ ./mcp/bots/
# The league's header on every page (mcp/league_header.py): its script and style.
COPY mcp/league_header.py ./mcp/
# The Feedback box's send (account_web.py): what is typed, filed with its rates.
COPY mcp/feedback.py ./mcp/
COPY mcp/site/ ./mcp/site/
# The landing page's recorded table (league_header.WATCH_PATH): the six-seat table's own page, at the
# path it has in the repo, played back with no server.
COPY poker/arena/cmd/ringtable/static/ ./poker/arena/cmd/ringtable/static/
# Submitted bots (mcp/bots.py; BOT-STORAGE.md): off until OBGL_BOT_STORE is set.
COPY mcp/bots.py mcp/bot_web.py mcp/bot_files.py mcp/bot_files_gcs.py ./mcp/
# The session pages (mcp/session_web.py): off unless OBGL_SESSIONS_DIR or
# OBGL_SESSION_HANDS_BUCKET is set; the server imports them either way.
COPY mcp/session_dir.py mcp/session_web.py mcp/session_store.py mcp/session_open.py ./mcp/
# Queuing sessions for the session job (mcp/session_queue.py): off unless
# OBGL_SESSION_PLANS_TOPIC is set; the server imports it either way. It
# imports session_sweep.py for the open-sessions record the sweep reads,
# credits.py for the balance a session is paid from, and division_pool.py
# for the divisions and pools (bots.py files versions into a pool too).
COPY mcp/session_queue.py mcp/session_sweep.py mcp/credits.py mcp/division_pool.py ./mcp/
# Open sessions run in waves (OBGL_SESSION_RUN_BUCKET): the scheduler and
# its steps (session_run.py), and the wave jobs' names (session_jobs.py).
COPY mcp/session_run.py mcp/session_scheduler.py mcp/session_jobs.py ./mcp/
# Starting a session (mcp/session_start.py), and the house pool it draws
# the defenders from: paths in it are relative to /app.
COPY mcp/session_start.py ./mcp/
COPY deploy/cloudrun/session-pool.json ./session-pool.json
# The session worker, a service of its own run from this image with
# `python ./mcp/session_worker.py` (SESSION-WORKER.md): the validating
# subscriber of the session runner's records.
COPY mcp/session_worker.py mcp/session_wire.py mcp/session_blobs.py ./mcp/
COPY mcp/sessions/ ./mcp/sessions/
COPY --from=arenabuilder /out/botcheck ./arena/bin/botcheck
COPY --from=arenabuilder /out/sessionplan ./arena/bin/sessionplan
COPY --from=arenabuilder /out/sessionjob ./arena/bin/sessionjob
# Checking submissions (mcp/finalize.py): the same image, run as the Cloud
# Run job `python ./mcp/finalize.py run`, which the service starts
# (mcp/jobs.py). Ranked tables (mcp/ranked.py; RANKED-TABLES.md): queued
# when a version is filed; the same image, run as the Cloud Run job
# `python ./mcp/ranked.py run`, plays them with rankedtable, the guests,
# and the house bots' data below.
COPY mcp/finalize.py mcp/jobs.py mcp/ranked.py mcp/badges.py ./mcp/
COPY --from=arenabuilder /out/rankedtable ./arena/bin/rankedtable
COPY --from=guestbuilder /out/guests/ ./arena/guests/
# The six-seat ring table to watch and its bots (entrypoint.sh, OBGL_RING).
COPY --from=arenabuilder /out/ringtable ./arena/bin/ringtable
COPY --from=guestbuilder /out/ring/ ./arena/ring/
COPY poker/arena/guests/tgen/animals/ ./arena/ring/animals/
# OAuth on the connector (mcp/oauth/__init__.py; CLOUDRUN.md's OAuth section).
COPY mcp/oauth/ ./mcp/oauth/
# server.py reads the docs from ../docs and ../README.md relative to its
# own file (./docs and ./README.md here, since server.py lives in ./mcp)
# and serves them three ways: the obgl://docs/ resources, the docs() tool,
# and GET /docs/*.md on the web (https://obgl.truemirrorgames.com/docs/).
COPY README.md ./README.md
COPY docs/ ./docs/

# Go side: the table binary, its betting-tree config, and the bot data
# (bucket files + blueprints + served.json) staged into the build
# context per the precondition above.
COPY --from=tablebuilder /out/table ./table/bin/table
COPY poker/engine/configs/table_50bb.json ./table/configs/table_50bb.json
COPY deploy/cloudrun/data/ ./table/data/
# Piranha's and Sturgeon's data must be the files their bots were built for: fail the build here rather than at
# the first table that seats them.
COPY deploy/local/ring-data.sha256 ./table/ring-data.sha256
WORKDIR /app/table/data
RUN sha256sum -c ../ring-data.sha256
WORKDIR /app

COPY deploy/cloudrun/entrypoint.sh ./entrypoint.sh
RUN chmod +x ./entrypoint.sh ./table/bin/table ./arena/bin/botcheck ./arena/bin/rankedtable ./arena/bin/ringtable
# Run the arena's two programs once, here, so a bad cgo link of wasmtime
# against this image's libraries (or a guest that does not load) fails the
# build instead of the first submission: botcheck on the house guest, and a
# tiny all-wasm table of the starters (a few seconds).
RUN ./arena/bin/botcheck ./arena/guests/house.wasm
RUN ./arena/bin/rankedtable play -challenger dove -wasm-pool -guests ./arena/guests -pool clam,shark -seats 2 -hands 200 -out /dev/null
# Compile the house ring modules to machine code now, into a directory of
# the image's own (ringtable precompile): a new instance's ring table
# (entrypoint.sh, -native: the six fish) and botcheck (tgen) then load
# them in milliseconds instead of compiling them at start. An artifact
# that does not fit the running binary is compiled at start instead, and
# the log says why.
RUN ./arena/bin/ringtable precompile ./arena/ring/native ./arena/ring/tgen.wasm ./arena/ring/bass.wasm ./arena/ring/perch.wasm ./arena/ring/piranha.wasm ./arena/ring/sturgeon.wasm ./arena/ring/archerfish.wasm ./arena/ring/stickleback.wasm

# Cloud Run sets $PORT and expects the container to listen on it;
# entrypoint.sh reads it for the MCP server and sets OBGL_TRANSPORT=http
# for it. The table server only ever listens on 127.0.0.1:9790, inside
# the container -- nothing external reaches it directly: the browser table
# at /table is the MCP server's (mcp/table_web.py), which proxies the page
# and the API calls it allows, as the signed-in owner.
ENV OBGL_TABLE_URL=http://127.0.0.1:9790/
ENV OBGL_TRANSPORT=http
# Session state (hands.jsonl) lives under its own path, separate from
# the baked-in bot data under ./table/data/ -- see entrypoint.sh and
# CLOUDRUN.md's "Session state" section for why.
ENV OBGL_STATE_DIR=/state
# OAuth: the public origin (OBGL_PUBLIC_URL) is the token issuer and
# turns OAuth on (/mcp then needs a bearer token; the sign-in page offers GitHub and
# Google). Tokens, clients, accounts and table-session owners go in
# Firestore (mcp/oauth/store.py): the project's (default) database, found
# through the Cloud Run service account (ADC; set GOOGLE_CLOUD_PROJECT to
# point elsewhere). Firestore is also the default whenever
# OBGL_PUBLIC_URL is set. The origin is NOT baked in, so one image
# serves any environment: the deploy sets it, and OBGL_REQUIRE_AUTH=1
# makes the server refuse to start without it. The GitHub/Google app
# credentials are NOT baked in either: the deploy sets OBGL_GITHUB_CLIENT_ID/_SECRET and
# OBGL_GOOGLE_CLIENT_ID/_SECRET from Secret Manager (CLOUDRUN.md).
ENV OBGL_REQUIRE_AUTH=1
ENV OBGL_AUTH_STORE=firestore
# Bot submissions: the module check is in the image; where the files go
# (OBGL_BOT_STORE=gcs:<bucket>) is the deploy's to set, and until it does
# the submission API answers 503.
ENV OBGL_BOTCHECK=/app/arena/bin/botcheck
# The check also measures a six-seat bot's memory at a short table against
# the four animals (from the artifacts compiled above), and files it with
# the version: its sessions reserve their memory from it. The paths are
# the server's folder's (/app), as the ring table's pool is (entrypoint.sh).
ENV OBGL_BOTCHECK_HOUSE="Badger=./arena/ring/tgen.wasm@./arena/ring/animals/badger Anglerfish=./arena/ring/tgen.wasm@./arena/ring/animals/anglerfish Jaguar=./arena/ring/tgen.wasm@./arena/ring/animals/jaguar Cheetah=./arena/ring/tgen.wasm@./arena/ring/animals/cheetah"
ENV OBGL_BOTCHECK_NATIVE=./arena/ring/native
# Sessions: how the server draws a plan, and the house pool. Where plans
# go (OBGL_SESSION_PLANS_TOPIC) and the job it starts (OBGL_SESSION_JOB)
# are the deploy's to set; until they are, no session is queued.
ENV OBGL_SESSIONPLAN=/app/arena/bin/sessionplan
ENV OBGL_SESSION_POOL=/app/session-pool.json
# The session job (the same image) loads the pool's modules from the
# artifacts compiled above, rather than compiling them at every table.
ENV OBGL_SESSION_NATIVE=/app/arena/ring/native
# Ranked tables: what the runner plays them with. Where the records go
# (OBGL_RECORDS, also the table's -records) and where the bots' files are
# (OBGL_BOT_FILES_DIR) are the deploy's: RANKED-TABLES.md. The house bots'
# data is the table's own (./table/data, named as sdk.Houses names them).
ENV OBGL_RANKEDTABLE=/app/arena/bin/rankedtable
ENV OBGL_RANKED_GUESTS=/app/arena/guests
ENV OBGL_HOUSE_CACHE=/app/table/data
# The git sha this image was built from, served at GET /version on the
# MCP server (mcp/server.py). Pass it at build time:
#   docker build --build-arg OBGL_GIT_SHA=$(git rev-parse HEAD) ...
# "unknown" if not passed.
ARG OBGL_GIT_SHA=unknown
ENV OBGL_GIT_SHA=$OBGL_GIT_SHA
ENTRYPOINT ["./entrypoint.sh"]
