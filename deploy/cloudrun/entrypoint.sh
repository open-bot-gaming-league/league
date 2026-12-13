#!/bin/sh
# entrypoint.sh: with OBGL_RING=1, starts the six-seat ring table on
# 127.0.0.1:9791 (never exposed outside the container) and waits for its
# /health; then execs the MCP server in the foreground (Streamable HTTP
# mode, bound to $PORT -- Cloud Run sets this; defaults to 8080 for a
# local container run).
set -eu

RING_PID=
cleanup() {
  if [ -n "$RING_PID" ]; then kill "$RING_PID" 2>/dev/null || true; fi
}
trap cleanup TERM INT

# A server has no readiness signal but its own /health; poll it rather than
# guessing a fixed sleep -- the ring table's startup time depends on how
# fast it loads its bots. python, not curl/wget: the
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

# The six-seat ring table to watch (poker/arena/cmd/ringtable), when the
# deploy turns it on with OBGL_RING=1; the MCP server serves it at
# /table/ring/ behind the site's sign-in. Its pool is OBGL_RING_BOTS, a
# list of Name=module.wasm@datadir, by default the six fish of the session
# pool (Piranha's and Sturgeon's data staged with the bot data).
# Each open table holds six instances; OBGL_RING_TABLES caps how many.
if [ "${OBGL_RING:-}" = 1 ]; then
  RING_ADDR=127.0.0.1:9791
  RING_BOTS="${OBGL_RING_BOTS:-Bass=./arena/ring/bass.wasm Perch=./arena/ring/perch.wasm Piranha=./arena/ring/piranha.wasm@./table/data/piranha Sturgeon=./arena/ring/sturgeon.wasm@./table/data/sturgeon Archerfish=./arena/ring/archerfish.wasm Stickleback=./arena/ring/stickleback.wasm}"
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

export OBGL_TRANSPORT=http
exec python ./mcp/server.py
