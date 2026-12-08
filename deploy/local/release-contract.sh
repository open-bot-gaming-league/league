#!/bin/bash
# release-contract.sh: does a bot built the documented way at SHA still load
# and play in the host of RELEASE, the commit the live league runs? Coaches
# build against main's SDK (docs/SDK.md, poker/engine/sdk/README.md) and submit
# to the live league, so a change on main to the bot/host contract must not
# break that path.
#
#   release-contract.sh <sha> <release-sha>
#
# Both are commits already in this repository: the script reads nothing from
# any remote. From a git archive of <sha> it builds, as six-seat (ring)
# modules (GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared -tags obgl_ring):
#   example   poker/engine/sdk/example, the bot the docs tell coaches to start from
#   seats     poker/arena/testdata/guests/seats, which errors on any decision whose
#             State has the button and seats disagreeing with the rest of it
# and, in a git archive of <release-sha>, runs on each:
#   botcheck  the release's own: the check the league's server runs on every
#             submission: must exit 0 and say "abi 2", a six-seat bot
#   try       <sha>'s cmd/try, built inside the release's archive, so against the
#             release's session package, wasm sandbox and beginner fish: it plays
#             the bot as the release's sessions do, at a six-seat table of up to
#             300 hands with a ring seat's limits (try -seats 6), and must exit 0,
#             so no fault and no decision played for it. This tests the release's
#             session code, not the try command it shipped, which may predate the
#             six-seat check. A release whose session code lacks what try calls
#             does not build it, and fails here. It prints the chairs and the
#             hands played. A fish that does not start at the release's table
#             fails the contract; one left out for want of its data does not.
#
# OBGL_PIRANHA_DATA and OBGL_STURGEON_DATA (stage-data.sh's: the folders
# holding piranha.bin and cfr6.bp) give try those fish's data, optionally.
# With both, the table is the beginner field, each of the five fish once;
# without one, that fish is left out and its chairs are drawn from the
# others, with repeats (try says so, and the script prints it).
# Control: botcheck must refuse a file that is not a wasm module, so a run that
# passes has shown the check can fail.
#
# RELEASE_CONTRACT_TAGS (default obgl_ring) sets the two bots' build tags, to
# check the check: RELEASE_CONTRACT_TAGS= (empty) builds heads-up modules, which
# a six-seat table refuses, so the script must fail.
#
# Exit 0: the contract holds. Exit 1: it does not (the failing step says why).
# Exit 2: bad arguments, a commit this repository does not have, or GOFLAGS
# set in the go env file.
set -u -o pipefail

die() { echo "release-contract: $*" >&2; exit 2; }
# The builds are the documented ones and nothing else: a caller's GOFLAGS
# (say -tags) must not reach them. One set with `go env -w` survives an
# empty variable, so it is refused, not ignored.
export GOFLAGS=
[ -z "$(go env GOFLAGS)" ] || die "go env GOFLAGS is '$(go env GOFLAGS)' (set by go env -w): clear it with 'go env -u GOFLAGS', or run with GOENV=off"
[ $# -eq 2 ] || die "usage: release-contract.sh <sha> <release-sha>"
REPO=$(git -C "$(dirname "$0")" rev-parse --show-toplevel) || die "not in a git checkout"
SHA=$(git -C "$REPO" rev-parse --verify -q "$1^{commit}") || die "no commit $1 here"
REL=$(git -C "$REPO" rev-parse --verify -q "$2^{commit}") || die "no commit $2 here (the release branch's commit must be in this repository)"
TAGS=${RELEASE_CONTRACT_TAGS-obgl_ring}
HANDS=300

WORK=$(mktemp -d "${TMPDIR:-/tmp}/release-contract.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/at" "$WORK/release" "$WORK/bots"
# The beginner fish's data, where the caller has it: linked by absolute path
# here, before the script changes directory, so a path relative to the
# caller's directory means what the caller meant.
mkdir -p "$WORK/fish"
for spec in piranha:OBGL_PIRANHA_DATA:piranha.bin sturgeon:OBGL_STURGEON_DATA:cfr6.bp; do
  IFS=: read -r fish var file <<< "$spec"
  dir=${!var:-}
  [ -n "$dir" ] || continue
  [ -f "$dir/$file" ] || die "$var is '$dir', which has no $file"
  ln -s "$(cd "$dir" && pwd)" "$WORK/fish/$fish" || die "cannot link $fish's data"
done

git -C "$REPO" archive "$SHA" poker | tar -x -C "$WORK/at" || die "git archive $SHA failed"
git -C "$REPO" archive "$REL" poker | tar -x -C "$WORK/release" || die "git archive $REL failed"
echo "release-contract: bots at $SHA, host at $REL, tags '${TAGS}'"

fail=0
build() {  # build <name> <module dir> <package>
  (cd "$WORK/at/$2" && GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared ${TAGS:+-tags "$TAGS"} -o "$WORK/bots/$1.wasm" "$3") \
    || { echo "FAIL $1: does not build at $SHA"; fail=1; return 1; }
}
build example poker/engine ./sdk/example
build seats poker/arena ./testdata/guests/seats

cd "$WORK/release/poker/arena" || die "no poker/arena at $REL"
go build -o "$WORK/botcheck" ./cmd/botcheck || { echo "FAIL: the release's botcheck does not build"; exit 1; }
# The candidate's try, over the release's session code (see above).
rm -rf ./cmd/try && cp -R "$WORK/at/poker/arena/cmd/try" ./cmd/try || die "no cmd/try at $SHA"
go build -o "$WORK/try" ./cmd/try || { echo "FAIL: try at $SHA does not build against the release's session code"; exit 1; }

printf 'not a wasm module\n' > "$WORK/bots/control.txt"
if "$WORK/botcheck" "$WORK/bots/control.txt" 2>/dev/null; then
  echo "FAIL control: the release's botcheck accepted a file that is not a wasm module"; exit 1
fi

for n in example seats; do
  [ -f "$WORK/bots/$n.wasm" ] || continue
  if ! abi=$("$WORK/botcheck" "$WORK/bots/$n.wasm" 2>&1); then
    echo "FAIL $n: the release's botcheck refuses it: $abi"; fail=1; continue
  fi
  if [ "$(printf '%s\n' "$abi" | head -n 1)" != "abi 2" ]; then
    echo "FAIL $n: the release's botcheck says '$(printf '%s\n' "$abi" | head -n 1)', not abi 2 (a six-seat bot)"; fail=1; continue
  fi
  # try runs from poker/arena: it builds the beginner fish from their source there.
  if ! out=$("$WORK/try" "$WORK/bots/$n.wasm" -seats 6 -hands "$HANDS" -fish-data "$WORK/fish" 2>&1); then
    echo "FAIL $n: the six-seat try refuses it at the release's table, or cannot run:"; printf '%s\n' "$out" | sed 's/^/    /'; fail=1; continue
  fi
  played=$(printf '%s\n' "$out" | sed -n 's/^\([0-9]*\) hands (stopped: \([a-z_]*\)).*/\1 hands, stopped: \2/p')
  chairs=$(printf '%s\n' "$out" | sed -n 's/^chairs: //p')
  echo "ok $n: botcheck says abi 2; at a six-seat table ($chairs) it played $played, no fault, no forfeit"
  printf '%s\n' "$out" | grep -e ' is left out: ' -e '^not the beginner field' | sed 's/^/    /'
  if printf '%s\n' "$out" | grep -q ' is left out: it does not start here'; then
    echo "FAIL $n: a beginner fish does not start at the release's table"; fail=1
  fi
  [ -n "$played" ] || { echo "FAIL $n: try did not say how many hands it played"; fail=1; }
done
[ $fail -eq 0 ] && echo "release-contract: holds" || echo "release-contract: BROKEN"
exit $fail
