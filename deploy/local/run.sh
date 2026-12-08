#!/bin/bash
# run.sh <sha>: run the league repo at <sha> as one process tree on this
# box, the way the Cloud Run container runs it: the Go table on a private
# loopback port, the MCP server in Streamable HTTP mode in front of it.
# Local only. Read README.md in this directory for every place it differs
# from the image. Stop it with SIGTERM/SIGINT (or `bg kill`); the whole
# process group goes down.
#
#   run.sh <sha-or-ref>
#
# Environment (all optional):
#   (required: OBGL_LOCAL_ROOT, and OBGL_BOT_SRC, OBGL_PILOT1_DATA,
#   OBGL_PIRANHA_DATA and OBGL_STURGEON_DATA for stage-data.sh: see common.sh)
#   OBGL_LOCAL_PORT        MCP server port (default 9792; $PORT inside the container)
#   OBGL_LOCAL_TABLE_PORT  the table's loopback port (default 9793; 9790 in the image)
#   OBGL_LOCAL_RING_PORT   the ring table's loopback port (default 9794; 9791 in the image)
#   OBGL_RING              the six-seat ring table: on (1, the default here) or off (0)
#   OBGL_LOCAL_ROOT        (required) where trees, venvs, data and state live
#   OBGL_LOCAL_AUTH_STORE  file (default) or firestore (the Firestore emulator at
#                          FIRESTORE_EMULATOR_HOST, project GOOGLE_CLOUD_PROJECT)
#   OBGL_REPO              the git repo to take <sha> from (default: the one this
#                          script is in); `git fetch origin` (anonymous read) if the
#                          sha is not there
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/common.sh"
need OBGL_LOCAL_ROOT
ROOT=$OBGL_LOCAL_ROOT
REPO=${OBGL_REPO:-$(git -C "$HERE" rev-parse --show-toplevel)}
PORT=${OBGL_LOCAL_PORT:-9792}
TABLE_PORT=${OBGL_LOCAL_TABLE_PORT:-9793}
RING_PORT=${OBGL_LOCAL_RING_PORT:-9794}

die() { echo "run.sh: $*" >&2; exit 1; }
[ $# -eq 1 ] || die "usage: run.sh <sha-or-ref>"

# --- the sha ---------------------------------------------------------------
resolve() { git -C "$REPO" rev-parse --verify --quiet "$1^{commit}"; }
SHA=$(resolve "$1" || true)
if [ -z "$SHA" ]; then
  echo "run.sh: $1 not in $REPO; git fetch origin (anonymous, read-only)" >&2
  git -C "$REPO" fetch -q origin
  SHA=$(resolve "$1" || true)
fi
[ -n "$SHA" ] || die "cannot resolve $1 in $REPO (a sha from another worktree: git fetch <that worktree> <branch> first)"

# --- ports: refuse to share, never take over -----------------------------------
for p in "$PORT" "$TABLE_PORT" "$RING_PORT"; do
  python3 -c "
import socket, sys
s = socket.socket(); s.settimeout(0.5)
sys.exit(0 if s.connect_ex(('127.0.0.1', $p)) != 0 else 1)" || die "port $p is already in use; set OBGL_LOCAL_PORT / OBGL_LOCAL_TABLE_PORT / OBGL_LOCAL_RING_PORT"
done

# --- bot data (verified against the manifest every run) --------------------
"$HERE/stage-data.sh"
DATA=${OBGL_LOCAL_DATA:-$ROOT/data}

# --- the image tree for this sha (built once; the sha fixes its content) ---
TREE=$ROOT/trees/$SHA
if [ ! -e "$TREE/.built" ]; then
  [ ! -e "$TREE" ] || die "$TREE is a half-made tree (no .built marker): remove it and rerun"
  mkdir -p "$TREE/context"
  git -C "$REPO" archive "$SHA" | tar -x -C "$TREE/context"
  CTX=$TREE/context
  # Stage the bot data where the Dockerfile's `COPY deploy/cloudrun/data/` looks
  # (data/README.md: gitignored, staged before build).
  cp -RP "$DATA"/* "$CTX/deploy/cloudrun/data/"
  # Go: the image builds with golang:1.27; this uses the go on PATH.
  command -v go >/dev/null || die "no go on PATH"
  python3 "$HERE/image.py" --context "$CTX" --out "$TREE/fs" --venvs "$ROOT/venvs" \
      --build-arg "OBGL_GIT_SHA=$SHA"
  # The one edit to entrypoint.sh: its table address is hard-coded to the
  # port the box's other table already holds. Must match exactly once.
  EP=$(ls "$TREE"/fs/*/app/entrypoint.sh)
  [ "$(grep -c '^TABLE_ADDR=127.0.0.1:9790$' "$EP")" = 1 ] || die "entrypoint.sh no longer has the TABLE_ADDR line run.sh patches"
  sed -i "s|^TABLE_ADDR=127.0.0.1:9790\$|TABLE_ADDR=127.0.0.1:$TABLE_PORT|" "$EP"
  # Likewise the ring table's address (a sha without the ring table has none).
  if grep -q '^  RING_ADDR=' "$EP"; then
    [ "$(grep -c '^  RING_ADDR=127.0.0.1:9791$' "$EP")" = 1 ] || die "entrypoint.sh no longer has the RING_ADDR line run.sh patches"
    sed -i "s|^  RING_ADDR=127.0.0.1:9791\$|  RING_ADDR=127.0.0.1:$RING_PORT|" "$EP"
  fi
  touch "$TREE/.built"
fi
# A bare `cmp` is enough: served.json is a copy of this sha's example when staged
# from the same sha; a different example is worth a loud line, not a failure.
cmp -s "$DATA/served.json" "$TREE/context/deploy/cloudrun/served.example.json" \
  || echo "run.sh: WARNING: $SHA's served.example.json differs from the staged served.json" >&2

# --- run: the image's ENV, then the entrypoint, with the local overrides ---------
# shellcheck disable=SC1091
. "$TREE/fs/image.env"
STATE=$ROOT/state/$SHA-$(date -u +%Y%m%dT%H%M%SZ)   # fresh per run, like a new instance
mkdir -p "$STATE"
export PORT HOST=127.0.0.1 OBGL_STATE_DIR=$STATE
# The ring table is on here unless OBGL_RING says otherwise, so a local run
# serves what a deploy with OBGL_RING=1 serves.
export OBGL_RING=${OBGL_RING:-1}
# OAuth's issuer is the URL clients reach us at: here, not the image's public
# origin (a sha without OAuth ignores it).
export OBGL_PUBLIC_URL=http://127.0.0.1:$PORT
# The OAuth store: the image's is Firestore; locally that is an emulator.
# Default here: the file store in $STATE, so tokens last one run,
# like a new instance's. OBGL_LOCAL_AUTH_STORE=firestore uses the image's
# choice instead, against the emulator FIRESTORE_EMULATOR_HOST names (and
# GOOGLE_CLOUD_PROJECT, any demo-* id), both taken from the environment.
case ${OBGL_LOCAL_AUTH_STORE:-file} in
  file) export OBGL_AUTH_STORE=file ;;
  firestore)
    [ -n "${FIRESTORE_EMULATOR_HOST:-}" ] || die "OBGL_LOCAL_AUTH_STORE=firestore needs FIRESTORE_EMULATOR_HOST (the local emulator; never a real project)"
    need GOOGLE_CLOUD_PROJECT
    export OBGL_AUTH_STORE=firestore ;;
  *) die "OBGL_LOCAL_AUTH_STORE must be file or firestore" ;;
esac
# Bot submissions (mcp/bots.py): the image leaves them off until a deploy names
# a bucket; here they are on, files in $STATE like the rest, checked by the
# image's botcheck at its path on this box. (A sha from before them ignores both.)
export OBGL_BOT_STORE=local:$STATE/bots OBGL_BOTCHECK=$IMAGE_WORKDIR/arena/bin/botcheck
# Ranked tables (mcp/ranked.py): each finalized bot version queues one, and here
# the MCP server plays them itself, one at a time, 8 pairs at once (an 8-vCPU job's
# share; OBGL_RANKED_PARALLEL overrides it, and OBGL_RANKED_HANDS etc. the table),
# the records in $STATE/records where the table serves them. In the cloud a job
# plays them instead (deploy/cloudrun/RANKED-TABLES.md).
export OBGL_RECORDS=$STATE/records OBGL_RANKED_RUNNER=in-process OBGL_RANKED_PARALLEL=${OBGL_RANKED_PARALLEL:-8}
# The image's paths for what plays them (/app/...), at their place on this box.
export OBGL_RANKEDTABLE=$IMAGE_WORKDIR/arena/bin/rankedtable OBGL_RANKED_GUESTS=$IMAGE_WORKDIR/arena/guests \
  OBGL_HOUSE_CACHE=$IMAGE_WORKDIR/table/data
# The image only has OBGL_GIT_SHA if its Dockerfile has the ARG (the /version commit).
echo "run.sh: $SHA on 127.0.0.1:$PORT (table 127.0.0.1:$TABLE_PORT, ring 127.0.0.1:$RING_PORT if OBGL_RING=1: $OBGL_RING, state $STATE)"
cd "$IMAGE_WORKDIR"
set -m   # the entrypoint execs python and leaves its table child behind: own group, killed as one
"${IMAGE_ENTRYPOINT[@]}" &
CHILD=$!
trap 'kill -TERM -- -$CHILD 2>/dev/null || true' TERM INT
rc=0
wait "$CHILD" || rc=$?
# the MCP server is gone; take the table with it
kill -TERM -- -$CHILD 2>/dev/null || true
exit $rc
