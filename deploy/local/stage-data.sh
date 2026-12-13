#!/bin/bash
# stage-data.sh: the local bot-data dir (what is staged into
# deploy/cloudrun/data/ before an image build): the six-seat bots' data
# (piranha/, sturgeon/), verified against ring-data.sha256 (in this
# directory).
#
#   stage-data.sh                   make/refresh the dir, then verify
#
# The files are symlinks into where they were trained ($OBGL_PIRANHA_DATA,
# $OBGL_STURGEON_DATA), not copies, so verifying matters: the manifest is
# what says the bytes are still the ones that were reviewed.
#
# Required: OBGL_LOCAL_ROOT, OBGL_PIRANHA_DATA, OBGL_STURGEON_DATA
# (see common.sh).
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/common.sh"
need OBGL_LOCAL_ROOT
need OBGL_PIRANHA_DATA
need OBGL_STURGEON_DATA
DATA=${OBGL_LOCAL_DATA:-$OBGL_LOCAL_ROOT/data}

mkdir -p "$DATA"

# Piranha's weights and Sturgeon's blueprint (session-pool.json; data/README.md),
# which every image build checks against ring-data.sha256.
while read -r dir var file; do
  src=${!var}
  mkdir -p "$DATA/$dir"
  [ -e "$src/$file" ] || { echo "stage-data: missing $src/$file" >&2; exit 1; }
  ln -sfn "$src/$file" "$DATA/$dir/$file"
done <<EOF
piranha OBGL_PIRANHA_DATA piranha.bin
sturgeon OBGL_STURGEON_DATA cfr6.bp
EOF
cd "$DATA"
# Each check exits on its own failure (a check on the left of && would not).
sha256sum --quiet -c "$HERE/ring-data.sha256" || { echo "stage-data: $DATA does not match ring-data.sha256" >&2; exit 1; }
echo "stage-data: $DATA matches ring-data.sha256"
