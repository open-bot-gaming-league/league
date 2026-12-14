#!/bin/bash
# run.sh <sha>: run the league repo at <sha> as one process tree on this
# box, the way the Cloud Run services run it: the MCP server in Streamable
# HTTP mode, and the ring table service (the same image, OBGL_SERVICE=ring)
# on a port of its own on this machine.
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
#   OBGL_LOCAL_RING_PORT   the ring table service's port (default 9794)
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
# This run.sh runs the site and the ring table service as two processes; an
# older sha's image starts the heads-up table, or a ring table inside the site.
if git -C "$REPO" show "$SHA:deploy/cloudrun/entrypoint.sh" | grep -q '^TABLE_ADDR=\|^  RING_ADDR='; then
  die "$SHA's image starts a table inside the site: run that sha's own run.sh"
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
  # The one edit to entrypoint.sh: the ring table service listens on this
  # machine only (the image's -addr is every interface: Cloud Run puts IAM
  # in front of it, and here nothing is) and seats coaches' versions with
  # their files from this machine (signed URLs to this server:
  # -local-files, which no image passes). Must match exactly once.
  EP=$(ls "$TREE"/fs/*/app/entrypoint.sh)
  RING_LINE='^  exec ./arena/bin/ringtable -addr ":${PORT:-8080}" "$@"$'
  [ "$(grep -c "$RING_LINE" "$EP")" = 1 ] || die "entrypoint.sh no longer has the ring table line run.sh patches"
  sed -i 's|^  exec ./arena/bin/ringtable -addr ":${PORT:-8080}" "$@"$|  exec ./arena/bin/ringtable -addr "127.0.0.1:${PORT:-8080}" -local-files "$@"|' "$EP"
  [ "$(grep -c -- '-addr "127.0.0.1:${PORT:-8080}" -local-files "\$@"$' "$EP")" = 1 ] || die "run.sh's ring table patch didn't take"
  touch "$TREE/.built"
fi
# --- run: the image's ENV, then the entrypoint, with the local overrides ---------
# shellcheck disable=SC1091
. "$TREE/fs/image.env"
STATE=$ROOT/state/$SHA-$(date -u +%Y%m%dT%H%M%SZ)   # fresh per run, like a new instance
mkdir -p "$STATE"
export HOST=127.0.0.1 OBGL_STATE_DIR=$STATE
# The site reaches the ring table service as a deploy's reaches obgl-ring.
export OBGL_RING_URL=http://127.0.0.1:$RING_PORT/
# OAuth's issuer is the URL clients reach us at: here, not the image's public
# origin (a sha without OAuth ignores it). Sign-in sends the browser to it, so
# open the site at exactly this URL (README, "Signing in").
export OBGL_PUBLIC_URL=http://127.0.0.1:$PORT
# The dev sign-in (mcp/oauth/idp.py, DevIdP): any typed name is an account,
# dev:<name>. Local only: the server refuses it where K_SERVICE is set and
# for an issuer that is not this machine. (A sha without it ignores it.)
export OBGL_DEV_SIGNIN=1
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
echo "run.sh: $SHA on 127.0.0.1:$PORT (ring table service 127.0.0.1:$RING_PORT, state $STATE)"
cd "$IMAGE_WORKDIR"
set -m   # each process its own group, killed as one
# The ring table service first, as a deploy rolls obgl-ring out before the
# site: the image's entrypoint with OBGL_SERVICE=ring on its own port.
OBGL_SERVICE=ring PORT=$RING_PORT "${IMAGE_ENTRYPOINT[@]}" &
RING=$!
SITE=
stop() {
  kill -TERM -- -$RING 2>/dev/null || true
  if [ -n "$SITE" ]; then kill -TERM -- -$SITE 2>/dev/null || true; fi
}
trap 'stop' TERM INT
for i in $(seq 1 300); do
  python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$RING_PORT/health', timeout=1)" 2>/dev/null && break
  kill -0 "$RING" 2>/dev/null || die "the ring table service exited as it started"
  [ "$i" -lt 300 ] || { stop; die "the ring table service did not answer /health in 300 tries"; }
  sleep 0.2
done
# The ring table service takes calls with no ID token here, so it must be
# reachable from this machine alone: every socket listening on its port is
# 127.0.0.1's (the kernel's table; 0100007F is 127.0.0.1 as it writes it).
python3 - "$RING_PORT" <<'PY' || { stop; die "the ring table service listens beyond 127.0.0.1"; }
import sys
port = ":%04X" % int(sys.argv[1])
seen = []
for table in ("/proc/net/tcp", "/proc/net/tcp6"):
    try:
        rows = open(table).read().splitlines()[1:]
    except OSError:
        continue
    for row in rows:
        f = row.split()
        if f[3] == "0A" and f[1].endswith(port):  # 0A: listening
            seen.append(f[1].rsplit(":", 1)[0])
sys.exit(0 if seen and all(a == "0100007F" for a in seen) else 1)
PY
PORT=$PORT "${IMAGE_ENTRYPOINT[@]}" &
SITE=$!
rc=0
wait "$SITE" || rc=$?
# the MCP server is gone; take the ring table service with it
stop
exit $rc
