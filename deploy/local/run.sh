#!/bin/bash
# run.sh <sha>: run the league repo at <sha> as one process tree on this
# box, the way the Cloud Run container runs it: the MCP server in
# Streamable HTTP mode, and the ring table on a private loopback port.
# Shas from before the heads-up table left the image need their own run.sh.
# Local only. Read README.md in this directory for every place it differs
# from the image. Stop it with SIGTERM/SIGINT (or `bg kill`); the whole
# process group goes down.
#
#   run.sh <sha-or-ref>
#
# Environment (all optional):
#   (required: OBGL_LOCAL_ROOT, and OBGL_PIRANHA_DATA and
#   OBGL_STURGEON_DATA for stage-data.sh: see common.sh)
#   OBGL_LOCAL_PORT        MCP server port (default 9792; $PORT inside the container)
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
# This run.sh runs images without the heads-up table; an older sha's image starts it.
if git -C "$REPO" show "$SHA:deploy/cloudrun/entrypoint.sh" | grep -q '^TABLE_ADDR='; then
  die "$SHA's image still starts the heads-up table: run that sha's own run.sh"
fi

# --- ports: refuse to share, never take over -----------------------------------
for p in "$PORT" "$RING_PORT"; do
  python3 -c "
import socket, sys
s = socket.socket(); s.settimeout(0.5)
sys.exit(0 if s.connect_ex(('127.0.0.1', $p)) != 0 else 1)" || die "port $p is already in use; set OBGL_LOCAL_PORT / OBGL_LOCAL_RING_PORT"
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
  # The one edit to entrypoint.sh: the ring table's address, hard-coded to
  # the image's port, moves to RING_PORT. Must match exactly once.
  EP=$(ls "$TREE"/fs/*/app/entrypoint.sh)
  if grep -q '^  RING_ADDR=' "$EP"; then
    [ "$(grep -c '^  RING_ADDR=127.0.0.1:9791$' "$EP")" = 1 ] || die "entrypoint.sh no longer has the RING_ADDR line run.sh patches"
    sed -i "s|^  RING_ADDR=127.0.0.1:9791\$|  RING_ADDR=127.0.0.1:$RING_PORT|" "$EP"
  fi
  # And the ring table seats coaches' versions, as the ring table service
  # does, their files from this server (its bots are files in a directory,
  # read by signed URLs on this machine): -snapshots -local-files, which no
  # image passes. Must match exactly once, where a sha has the service.
  if grep -q 'OBGL_SERVICE' "$EP"; then
    RING_LINE='^  ./arena/bin/ringtable -addr "$RING_ADDR" .* -native ./arena/ring/native "$@" &$'
    [ "$(grep -c "$RING_LINE" "$EP")" = 1 ] || die "entrypoint.sh no longer has the ring table line run.sh patches"
    sed -i "s|^\(  ./arena/bin/ringtable -addr \"\$RING_ADDR\" .* -native ./arena/ring/native\) \"\$@\" &\$|\1 -snapshots -local-files \"\$@\" \&|" "$EP"
    [ "$(grep -c -- '-snapshots -local-files "\$@" &$' "$EP")" = 1 ] || die "run.sh's ring table patch didn't take"
  fi
  touch "$TREE/.built"
fi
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
# The image only has OBGL_GIT_SHA if its Dockerfile has the ARG (the /version commit).
echo "run.sh: $SHA on 127.0.0.1:$PORT (ring 127.0.0.1:$RING_PORT if OBGL_RING=1: $OBGL_RING, state $STATE)"
cd "$IMAGE_WORKDIR"
set -m   # the entrypoint execs python and leaves its ring table child behind: own group, killed as one
"${IMAGE_ENTRYPOINT[@]}" &
CHILD=$!
trap 'kill -TERM -- -$CHILD 2>/dev/null || true' TERM INT
rc=0
wait "$CHILD" || rc=$?
# the MCP server is gone; take the ring table with it
kill -TERM -- -$CHILD 2>/dev/null || true
exit $rc
