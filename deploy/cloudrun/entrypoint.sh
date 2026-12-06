#!/bin/sh
# entrypoint.sh: starts the Go table server on 127.0.0.1:9790 (never
# exposed outside the container), waits for its /health, then execs
# the MCP server in the foreground (Streamable HTTP mode, bound to
# $PORT -- Cloud Run sets this; defaults to 8080 for a local container
# run).
#
# Session state: the table server restores sessions from
# $OBGL_STATE_DIR/hands.jsonl (default /state) when it starts and appends
# to it as hands finish. The bot data (bucket files, blueprints,
# served.json) is baked into the image under ./table/data/, a separate
# path, so a volume mounted at $OBGL_STATE_DIR never hides it. Without a
# mounted volume the hands file lasts as long as the container
# (CLOUDRUN.md, "Session state").
set -eu

TABLE_ADDR=127.0.0.1:9790
STATE_DIR="${OBGL_STATE_DIR:-/state}"
mkdir -p "$STATE_DIR"

# Ranked tables' records (mcp/ranked.py writes them; RANKED-TABLES.md): the
# table serves their results when the deploy says where they are.
set --
if [ -n "${OBGL_RECORDS:-}" ]; then
  mkdir -p "$OBGL_RECORDS"
  set -- -records "$OBGL_RECORDS"
fi

./table/bin/table \
  -config ./table/configs/table_50bb.json \
  -bots ./table/data/served.json \
  -hands "$STATE_DIR/hands.jsonl" \
  -addr "$TABLE_ADDR" "$@" &
TABLE_PID=$!

RING_PID=
cleanup() {
  kill "$TABLE_PID" 2>/dev/null || true
  if [ -n "$RING_PID" ]; then kill "$RING_PID" 2>/dev/null || true; fi
}
trap cleanup TERM INT

# A server has no readiness signal but its own /health; poll it rather than
# guessing a fixed sleep -- the table's startup time depends on how fast the
# ~850 MB of bucket files mmap fault in. python, not curl/wget: the
# python:3.12-slim base has no HTTP client binary installed, and this
# avoids an extra apt layer for one health check.
health_check() {
  python -c "
import sys, urllib.request
try:
    urllib.request.urlopen('http://$1/health', timeout=1)
except Exception:
    sys.exit(1)
"
}

# wait_healthy ADDR PID NAME: until the server at ADDR answers /health; the
# container stops if it exits first or has not answered after 150 tries.
# A try is one health_check (a python start, slow on a busy single vCPU)
# then 0.2 s, so the bound is 30 s of sleeps plus 150 checks: about 49 s
# when the ring table loaded its bots on Cloud Run's 1 vCPU, not 30 s.
wait_healthy() {
  i=0
  while ! health_check "$1"; do
    i=$((i + 1))
    if [ "$i" -ge 150 ]; then
      echo "entrypoint: $3 server did not answer /health in 150 tries (30 s of waits plus the checks)" >&2
      cleanup
      exit 1
    fi
    if ! kill -0 "$2" 2>/dev/null; then
      echo "entrypoint: $3 server exited during startup" >&2
      cleanup
      exit 1
    fi
    sleep 0.2
  done
}

wait_healthy "$TABLE_ADDR" "$TABLE_PID" table

# The six-seat ring table to watch (poker/arena/cmd/ringtable), when the
# deploy turns it on with OBGL_RING=1; the MCP server serves it at
# /table/ring/ behind the table's sign-in. Its pool is OBGL_RING_BOTS, a
# list of Name=module.wasm@datadir, by default the neural player (its
# weights staged with the bot data) and the rules engine's four characters.
# Each open table holds six instances; OBGL_RING_TABLES caps how many.
if [ "${OBGL_RING:-}" = 1 ]; then
  RING_ADDR=127.0.0.1:9791
  RING_BOTS="${OBGL_RING_BOTS:-Orca=./arena/ring/pilot1.wasm@./table/data/pilot1 Badger=./arena/ring/tgen.wasm@./arena/ring/animals/badger Anglerfish=./arena/ring/tgen.wasm@./arena/ring/animals/anglerfish Jaguar=./arena/ring/tgen.wasm@./arena/ring/animals/jaguar Cheetah=./arena/ring/tgen.wasm@./arena/ring/animals/cheetah}"
  set --
  for b in $RING_BOTS; do
    set -- "$@" -bot "$b"
  done
  # -native: the house modules the image compiled when it was built (Dockerfile).
  ./arena/bin/ringtable -addr "$RING_ADDR" -tables "${OBGL_RING_TABLES:-2}" -native ./arena/ring/native "$@" &
  RING_PID=$!
  wait_healthy "$RING_ADDR" "$RING_PID" "ring table"
  export OBGL_RING_URL="http://$RING_ADDR/"
fi

export OBGL_TABLE_URL="http://$TABLE_ADDR/"
export OBGL_TRANSPORT=http
exec python ./mcp/server.py
