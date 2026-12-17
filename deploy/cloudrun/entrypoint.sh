#!/bin/sh
# entrypoint.sh: execs the MCP server in the foreground (Streamable HTTP
# mode, bound to $PORT -- Cloud Run sets this; defaults to 8080 for a
# local container run). It serves the six-seat ring table at /table/ring/
# when OBGL_RING_URL names the ring table service. With OBGL_SERVICE=ring
# the container is that service: it execs the ring table on $PORT, and no
# MCP server.
set -eu

# The ring table service's pool: OBGL_RING_BOTS, a list of
# Name=module.wasm@datadir, by default the six fish of the session pool
# (Piranha's and Sturgeon's data staged with the bot data).
RING_BOTS="${OBGL_RING_BOTS:-Bass=./arena/ring/bass.wasm Perch=./arena/ring/perch.wasm Piranha=./arena/ring/piranha.wasm@./table/data/piranha Sturgeon=./arena/ring/sturgeon.wasm@./table/data/sturgeon Archerfish=./arena/ring/archerfish.wasm Stickleback=./arena/ring/stickleback.wasm}"

# OBGL_SERVICE=ring: the ring table service (its own Cloud Run service,
# with no credentials). Its only caller is the web, which keeps each
# table's snapshot (-snapshots) and gives back where a coach's version's
# files are. OBGL_RING_TABLES caps the tables it holds, OBGL_RING_MEMORY
# the bytes their seats may hold in all (unset: no limit), and
# OBGL_RING_PEAKS gives the pool bots' peaks for it (Name=bytes, spaced);
# past either cap it answers busy. OBGL_RING_READY is how many versions'
# compiled modules it keeps once no seat holds them (unset: its default). -native: the house modules the image
# compiled when it was built (Dockerfile).
if [ "${OBGL_SERVICE:-}" = ring ]; then
  set -- -snapshots -tables "${OBGL_RING_TABLES:-2}" -native ./arena/ring/native
  for b in $RING_BOTS; do
    set -- "$@" -bot "$b"
  done
  if [ -n "${OBGL_RING_READY:-}" ]; then
    set -- "$@" -ready "$OBGL_RING_READY"
  fi
  if [ -n "${OBGL_RING_MEMORY:-}" ]; then
    set -- "$@" -memory "$OBGL_RING_MEMORY"
    for p in ${OBGL_RING_PEAKS:-}; do
      set -- "$@" -peak "$p"
    done
  fi
  exec ./arena/bin/ringtable -addr ":${PORT:-8080}" "$@"
fi

export OBGL_TRANSPORT=http
exec python ./mcp/server.py
