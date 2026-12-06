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
# any remote. From a git archive of <sha> it builds,
# with no build tags (GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared):
#   example   poker/engine/sdk/example, the bot the docs tell coaches to start from
#   seats     poker/arena/testdata/guests/seats, which errors on any decision whose
#             State has the button and seats disagreeing with the heads-up fields
# and, from a git archive of <release-sha>, runs the release's own tools on each:
#   botcheck  the check the league's server runs on every submission: must exit 0
#   try       plays it with the ranked table's limits against dove, clam and shark:
#             no "STOPPED" (a fault) and no "decisions played for it" (illegal or
#             error replies), and a result against every opponent
# Control: botcheck must refuse a file that is not a wasm module, so a run that
# passes has shown the check can fail.
#
# RELEASE_CONTRACT_TAGS (default empty) adds build tags to the two bots, to
# check the check: RELEASE_CONTRACT_TAGS=obgl_ring builds ring modules, which a
# heads-up-only release refuses, so the script must fail.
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
TAGS=${RELEASE_CONTRACT_TAGS:-}
HANDS=500

WORK=$(mktemp -d "${TMPDIR:-/tmp}/release-contract.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/at" "$WORK/release" "$WORK/bots"
git -C "$REPO" archive "$SHA" poker | tar -x -C "$WORK/at" || die "git archive $SHA failed"
git -C "$REPO" archive "$REL" poker | tar -x -C "$WORK/release" || die "git archive $REL failed"
echo "release-contract: bots at $SHA, host at $REL${TAGS:+, tags $TAGS}"

fail=0
build() {  # build <name> <module dir> <package>
  (cd "$WORK/at/$2" && GOOS=wasip1 GOARCH=wasm go build -buildmode=c-shared ${TAGS:+-tags "$TAGS"} -o "$WORK/bots/$1.wasm" "$3") \
    || { echo "FAIL $1: does not build at $SHA"; fail=1; return 1; }
}
build example poker/engine ./sdk/example
build seats poker/arena ./testdata/guests/seats

cd "$WORK/release/poker/arena" || die "no poker/arena at $REL"
go build -o "$WORK/botcheck" ./cmd/botcheck || { echo "FAIL: the release's botcheck does not build"; exit 1; }
go build -o "$WORK/try" ./cmd/try || { echo "FAIL: the release's try does not build"; exit 1; }

printf 'not a wasm module\n' > "$WORK/bots/control.txt"
if "$WORK/botcheck" "$WORK/bots/control.txt" 2>/dev/null; then
  echo "FAIL control: the release's botcheck accepted a file that is not a wasm module"; exit 1
fi

for n in example seats; do
  [ -f "$WORK/bots/$n.wasm" ] || continue
  if ! why=$("$WORK/botcheck" "$WORK/bots/$n.wasm" 2>&1); then
    echo "FAIL $n: the release's botcheck refuses it: $why"; fail=1; continue
  fi
  out=$("$WORK/try" "$WORK/bots/$n.wasm" -vs dove,clam,shark -hands "$HANDS" 2>&1); rc=$?
  played=$(printf '%s\n' "$out" | grep -c '^vs ')
  if [ $rc -ne 0 ] || [ "$played" -ne 3 ] || printf '%s\n' "$out" | grep -q -e 'STOPPED:' -e 'decisions played for it'; then
    echo "FAIL $n: the release's try (exit $rc, $played of 3 opponents):"; printf '%s\n' "$out" | sed 's/^/    /'; fail=1; continue
  fi
  echo "ok $n: botcheck passes; plays dove, clam and shark, $HANDS hands each, no fault, no forfeit"
done
[ $fail -eq 0 ] && echo "release-contract: holds" || echo "release-contract: BROKEN"
exit $fail
