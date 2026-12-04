#!/usr/bin/env bash
# Checks setup.sh against a stand-in gcloud; calls nothing real.
#   deploy/staging/test_setup.sh
# Pins: a dry run calls nothing; a real run on an empty project runs
# exactly the dry run's lines, in order; on a complete project it runs
# no create; it stops at the first failure; it refuses a project whose
# id does not end in -staging.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir "$T/bin"
cat > "$T/bin/gcloud" <<'STUB'
#!/usr/bin/env bash
# Stand-in: records its arguments; "describe" (but not "projects
# describe") fails unless STUB_EXISTS=1; a command matching
# STUB_FAIL_ON exits 7.
{ printf 'gcloud'; printf ' %q' "$@"; printf '\n'; } >> "$STUB_CALLS"
all=" $* "
if [ -n "${STUB_FAIL_ON:-}" ] && [[ "$all" == *"$STUB_FAIL_ON"* ]]; then exit 7; fi
if [[ "$all" == *" describe "* ]] && [[ "$all" != *" projects describe "* ]]; then
  [ "${STUB_EXISTS:-0}" = 1 ] || exit 1
fi
exit 0
STUB
chmod +x "$T/bin/gcloud"
export PATH="$T/bin:$PATH" STUB_CALLS="$T/calls"
ARGS=(--project=example-staging --region=us-west1)

fail() { echo "test_setup.sh: FAILED: $1" >&2; exit 1; }
commands() { grep -E '^S[0-9]+ (run|check|create) ' "$1" | sed -E 's/^S[0-9]+ [a-z]+ +//'; }
numbered() { grep -E '^S[0-9]+ ' "$1"; }

# 1. Dry run: nothing called.
: > "$STUB_CALLS"
"$HERE/setup.sh" --dry-run "${ARGS[@]}" > "$T/dry"
[ ! -s "$STUB_CALLS" ] || fail "the dry run called gcloud"
total=$(numbered "$T/dry" | wc -l)
[ "$total" -gt 0 ] || fail "the dry run printed no lines"

# 2. Empty project: every line runs, in the dry run's order.
: > "$STUB_CALLS"
"$HERE/setup.sh" "${ARGS[@]}" > "$T/empty"
diff <(numbered "$T/dry") <(numbered "$T/empty") > /dev/null || fail "an empty project's run differs from the dry run"
diff <(commands "$T/dry") "$STUB_CALLS" > /dev/null || fail "the commands called differ from the dry run's"

# 3. Complete project: no create; every other line as in the dry run.
: > "$STUB_CALLS"
STUB_EXISTS=1 "$HERE/setup.sh" "${ARGS[@]}" > "$T/full"
! grep -q -E ' create( |$)' "$STUB_CALLS" || fail "a create ran on a complete project"
diff <(grep -E '^S[0-9]+ (run|check) ' "$T/dry") <(grep -E '^S[0-9]+ (run|check) ' "$T/full") > /dev/null ||
  fail "a complete project's run and check lines differ from the dry run's"
diff <(grep -E '^S[0-9]+ create ' "$T/dry" | cut -c1-3) <(grep -E '^S[0-9]+ skip ' "$T/full" | cut -c1-3) > /dev/null ||
  fail "the skipped numbers are not the dry run's create numbers"

# 4. Stops at the first failure, with that command's exit code.
: > "$STUB_CALLS"
rc=0
STUB_FAIL_ON=" buckets create " "$HERE/setup.sh" "${ARGS[@]}" > "$T/stop" 2> "$T/stop.err" || rc=$?
[ "$rc" = 7 ] || fail "expected exit 7 at the failing command, got $rc"
[ "$(grep -c ' buckets create ' "$STUB_CALLS")" = 1 ] || fail "the failing command ran more than once"
tail -n 1 "$STUB_CALLS" | grep -q ' buckets create ' || fail "commands ran after the failure"
grep -q -E 'S[0-9]+ failed with exit 7' "$T/stop.err" || fail "the failure message does not name the line"

# 5. Refuses other projects and missing arguments, calling nothing.
: > "$STUB_CALLS"
for bad in example example-staging-2 staging; do
  rc=0
  "$HERE/setup.sh" --project="$bad" --region=us-west1 > /dev/null 2>&1 || rc=$?
  [ "$rc" = 3 ] || fail "project '$bad' was not refused (exit $rc)"
  rc=0
  "$HERE/setup.sh" --dry-run --project="$bad" --region=us-west1 > /dev/null 2>&1 || rc=$?
  [ "$rc" = 3 ] || fail "project '$bad' was not refused in a dry run (exit $rc)"
done
rc=0
"$HERE/setup.sh" --project=example-staging > /dev/null 2>&1 || rc=$?
[ "$rc" = 2 ] || fail "a missing --region was not refused (exit $rc)"
[ ! -s "$STUB_CALLS" ] || fail "a refused run called gcloud"

echo "test_setup.sh: ok ($total lines)"
