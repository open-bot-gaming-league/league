#!/usr/bin/env bash
# Checks setup.sh against a stand-in gcloud; calls nothing real.
#   deploy/staging/test_setup.sh
# Runs with --image (the ring table service's lines included), and once
# without (none of them).
# Pins: a dry run calls nothing; a real run on an empty project runs
# exactly the dry run's lines, in order; on a complete project it runs
# no create; a registry, bucket or database that exists with other
# settings, or a ring table service with any grant but the site's
# invoker (its policy read as JSON: one with no bindings has none), stops
# it before anything is granted; it stops at the first
# failure of any kind of line; it refuses a project whose id does not
# end in -staging.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
mkdir "$T/bin"
cat > "$T/bin/gcloud" <<'STUB'
#!/usr/bin/env bash
# Stand-in: records its arguments. "projects describe" prints project
# number 123456. Any other "describe" fails unless STUB_EXISTS=1, and
# then prints what a correctly made thing prints, or the STUB_BOTS,
# STUB_DATABASE or STUB_REGISTRY given instead. "get-iam-policy" prints
# the policy STUB_RING_POLICY (JSON; by default one with no bindings, as
# gcloud prints it) as gcloud does in the format asked: as JSON, or
# flattened into "ROLE;MEMBER" lines, where a policy with no bindings
# prints ";". A command matching STUB_FAIL_ON exits 7.
{ printf 'gcloud'; printf ' %q' "$@"; printf '\n'; } >> "$STUB_CALLS"
all=" $* "
empty='{"etag": "ACAB"}'  # a policy with no bindings, as gcloud prints it
if [ -n "${STUB_FAIL_ON:-}" ] && [[ "$all" == *"$STUB_FAIL_ON"* ]]; then exit 7; fi
case "$all" in
  *" projects describe "*) echo 123456 ;;
  *" get-iam-policy "*" --format=json "*) printf '%s\n' "${STUB_RING_POLICY-$empty}" ;;
  *" get-iam-policy "*" --flatten="*)
    printf '%s' "${STUB_RING_POLICY-$empty}" | python3 -c '
import json, sys
grants = [(b["role"], m) for b in json.load(sys.stdin).get("bindings") or [] for m in b.get("members") or []]
print("\n".join(r + ";" + m for r, m in grants) if grants else ";")' ;;
  *" get-iam-policy "*) exit 9 ;;
  *" describe "*)
    [ "${STUB_EXISTS:-0}" = 1 ] || exit 1
    case "$all" in
      *" buckets describe "*-bots" "*) echo "${STUB_BOTS-123456,US-WEST1,STANDARD,True,enforced,0,1,Delete,8,uploads/}" ;;
      *" buckets describe "*-checks" "*) echo "${STUB_CHECKS-123456,US-WEST1,STANDARD,True,enforced,0,1,Delete,1}" ;;
      *" databases describe "*) echo "${STUB_DATABASE-FIRESTORE_NATIVE,us-west1,DELETE_PROTECTION_ENABLED}" ;;
      *" repositories describe "*) echo "${STUB_REGISTRY-DOCKER}" ;;
      *" run services describe "*) echo "${STUB_RING-obgl-ring@example-staging.iam.gserviceaccount.com,90}" ;;
      *) echo exists ;;
    esac
    ;;
esac
exit 0
STUB
chmod +x "$T/bin/gcloud"
export PATH="$T/bin:$PATH" STUB_CALLS="$T/calls"
ARGS=(--project=example-staging --region=us-west1 --image=us-west1-docker.pkg.dev/example-staging/obgl/obgl:test)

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

# 4. Stops at the first failure of each kind of line (the first command,
# a run, a create), with that command's exit code.
for at in " projects describe " " services enable " " buckets create " " projects add-iam-policy-binding " \
  " buckets add-iam-policy-binding " " secrets add-iam-policy-binding " " service-accounts add-iam-policy-binding " \
  " run deploy " " get-iam-policy " " run services add-iam-policy-binding " " ttls update "; do
  : > "$STUB_CALLS"
  rc=0
  STUB_FAIL_ON="$at" "$HERE/setup.sh" "${ARGS[@]}" > "$T/stop" 2> "$T/stop.err" || rc=$?
  [ "$rc" = 7 ] || fail "expected exit 7 at '$at', got $rc"
  [ "$(grep -c -- "$at" "$STUB_CALLS")" = 1 ] || fail "the failing command '$at' ran more than once"
  tail -n 1 "$STUB_CALLS" | grep -q -- "$at" || fail "commands ran after the failure at '$at'"
  grep -q -E 'S[0-9]+ failed with exit 7' "$T/stop.err" || fail "the failure message at '$at' does not name the line"
done

# 5. A thing that exists with other settings stops the run at its check
# with exit 4: no create, and nothing granted on anything.
wrong() {  # wrong WHAT CHECK VARIABLE=VALUE
  : > "$STUB_CALLS"
  rc=0
  env STUB_EXISTS=1 "$3" "$HERE/setup.sh" "${ARGS[@]}" > "$T/wrong" 2> "$T/wrong.err" || rc=$?
  [ "$rc" = 4 ] || fail "$1: expected exit 4, got $rc"
  tail -n 1 "$STUB_CALLS" | grep -q -- "$2" || fail "$1: commands ran after its check"
  ! grep -q -E ' create | add-iam-policy-binding | ttls update ' "$STUB_CALLS" || fail "$1: a create or a grant ran"
  grep -q -E 'S[0-9]+ exists with other settings' "$T/wrong.err" || fail "$1: the message does not name the line"
}
wrong "bots bucket without public access prevention" "-bots " STUB_BOTS=123456,US-WEST1,STANDARD,True,inherited,0,1,Delete,8,uploads/
wrong "bots bucket without uniform access" "-bots " STUB_BOTS=123456,US-WEST1,STANDARD,False,enforced,0,1,Delete,8,uploads/
wrong "bots bucket with soft delete" "-bots " STUB_BOTS=123456,US-WEST1,STANDARD,True,enforced,604800,1,Delete,8,uploads/
wrong "bots bucket without the lifecycle rule" "-bots " STUB_BOTS=123456,US-WEST1,STANDARD,True,enforced,0,0,,,
wrong "bots bucket of another project" "-bots " STUB_BOTS=654321,US-WEST1,STANDARD,True,enforced,0,1,Delete,8,uploads/
wrong "bots bucket in another region" "-bots " STUB_BOTS=123456,US-EAST1,STANDARD,True,enforced,0,1,Delete,8,uploads/
wrong "checks bucket with soft delete" "-checks " STUB_CHECKS=123456,US-WEST1,STANDARD,True,enforced,604800,1,Delete,1
wrong "checks bucket whose answers outlive a day" "-checks " STUB_CHECKS=123456,US-WEST1,STANDARD,True,enforced,0,1,Delete,30
wrong "checks bucket without public access prevention" "-checks " STUB_CHECKS=123456,US-WEST1,STANDARD,True,inherited,0,1,Delete,1
wrong "registry of another format" " repositories describe " STUB_REGISTRY=MAVEN
wrong "database without delete protection" " databases describe " STUB_DATABASE=FIRESTORE_NATIVE,us-west1,DELETE_PROTECTION_DISABLED
wrong "database in Datastore mode" " databases describe " STUB_DATABASE=DATASTORE_MODE,us-west1,DELETE_PROTECTION_ENABLED
wrong "ring table service as another account" " run services describe " STUB_RING=obgl-run@example-staging.iam.gserviceaccount.com,90
wrong "ring table service with another timeout" " run services describe " STUB_RING=obgl-ring@example-staging.iam.gserviceaccount.com,300
SITE="serviceAccount:obgl-run@example-staging.iam.gserviceaccount.com"
policy() {  # policy ROLE MEMBER... [-- ROLE MEMBER...]...: an IAM policy as JSON, one binding per group
  python3 -c '
import json, sys
groups, now = [], []
for a in sys.argv[1:] + ["--"]:
    if a == "--":
        groups.append(now); now = []
    else:
        now.append(a)
print(json.dumps({"bindings": [{"role": g[0], "members": g[1:]} for g in groups if g], "etag": "BwX1"}))' "$@"
}
wrong "ring table service open to anyone" " get-iam-policy " "STUB_RING_POLICY=$(policy roles/run.invoker allUsers)"
wrong "ring table service open to any Google account" " get-iam-policy " "STUB_RING_POLICY=$(policy roles/run.invoker allAuthenticatedUsers)"
wrong "ring table service with another invoker beside the site" " get-iam-policy " "STUB_RING_POLICY=$(policy roles/run.invoker "$SITE" user:someone@example.com)"
wrong "ring table service with another role for the site" " get-iam-policy " "STUB_RING_POLICY=$(policy roles/run.developer "$SITE")"
wrong "ring table service with the site's invoker and another binding" " get-iam-policy " \
  "STUB_RING_POLICY=$(policy roles/run.invoker "$SITE" -- roles/run.developer user:someone@example.com)"
wrong "ring table service whose site invoker grant has a condition" " get-iam-policy " \
  "STUB_RING_POLICY={\"bindings\": [{\"role\": \"roles/run.invoker\", \"members\": [\"$SITE\"], \"condition\": {\"title\": \"t\", \"expression\": \"true\"}}], \"etag\": \"BwX1\"}"
# Output that is not a policy stops the run at its check with exit 4,
# granting nothing: what the flattened format printed for a policy with
# no bindings (";"), and JSON of any other shape.
refused() {  # refused WHAT MESSAGE POLICY
  : > "$STUB_CALLS"
  rc=0
  STUB_EXISTS=1 STUB_RING_POLICY="$3" "$HERE/setup.sh" "${ARGS[@]}" > /dev/null 2> "$T/wrong.err" || rc=$?
  [ "$rc" = 4 ] || fail "$1: expected exit 4, got $rc"
  tail -n 1 "$STUB_CALLS" | grep -q -- " get-iam-policy " || fail "$1: commands ran after its check"
  ! grep -q -E ' create | add-iam-policy-binding | ttls update ' "$STUB_CALLS" || fail "$1: a create or a grant ran"
  grep -q -E "S[0-9]+ $2" "$T/wrong.err" || fail "$1: the message is not: $2"
}
refused "a policy that is not JSON" "printed no IAM policy" ";"
INV='"role": "roles/run.invoker"'
M="\"members\": [\"$SITE\"]"
for bad in \
  '[]' \
  '"ACAB"' \
  '{}' \
  '{"bindings": []}' \
  '{"error": {"code": 503}}' \
  '{"etag": "ACAB", "error": {"code": 503}}' \
  '{"etag": 7}' \
  '{"etag": "ACAB", "version": "1"}' \
  '{"etag": "ACAB", "version": true}' \
  '{"etag": "ACAB", "auditConfigs": {}}' \
  '{"etag": "ACAB", "etag": "ACAB"}' \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, $M}], \"bindings\": []}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, $M, \"members\": []}]}" \
  '{"etag": "ACAB", "bindings": {}}' \
  '{"etag": "ACAB", "bindings": null}' \
  '{"etag": "ACAB", "bindings": [null]}' \
  '{"etag": "ACAB", "bindings": ["roles/run.invoker"]}' \
  "{\"etag\": \"ACAB\", \"bindings\": [{$M}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{\"role\": 1, $M}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{\"role\": \"\", $M}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, \"members\": null}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, \"members\": []}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, \"members\": \"$SITE\"}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, \"members\": [\"$SITE\", 7]}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, \"members\": [\"$SITE;x\"]}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, \"members\": [\"$SITE\\n\"]}]}" \
  "{\"etag\": \"ACAB\", \"bindings\": [{$INV, $M, \"members2\": []}]}"; do
  refused "the policy $bad" "policy has an unexpected shape" "$bad"
done
# A condition key on the site's own grant, whatever its value, is not the
# site's grant.
for cond in '{}' 'null' '""'; do
  refused "the site's grant with condition $cond" "exists with other settings: roles/run.invoker;$SITE;condition" \
    "{\"etag\": \"ACAB\", \"bindings\": [{$INV, $M, \"condition\": $cond}]}"
done

# 5a. A ring table service with no grant (its policy has no bindings, or
# an empty list), or whose one grant is the site's run.invoker (from an
# earlier run), passes its check, and the site's grant follows.
for ok in '{"etag": "ACAB"}' '{"bindings": [], "etag": "ACAB", "version": 1}' '{"etag": "ACAB", "version": 3, "auditConfigs": []}' "$(policy roles/run.invoker "$SITE")"; do
  : > "$STUB_CALLS"
  STUB_EXISTS=1 STUB_RING_POLICY="$ok" "$HERE/setup.sh" "${ARGS[@]}" > /dev/null || fail "the ring table service's policy $ok stopped the run"
  grep -q -E ' run services add-iam-policy-binding obgl-ring ' "$STUB_CALLS" || fail "no invoker grant after the policy $ok"
done

# 5b. Without --image: none of the ring table service's lines, and it says so.
"$HERE/setup.sh" --dry-run --project=example-staging --region=us-west1 > "$T/noimage"
! grep -q -E ' run (deploy|services) ' "$T/noimage" || fail "a run without --image has a line for the ring table service"
grep -q 'no --image: obgl-ring not made or checked' "$T/noimage" || fail "a run without --image does not say obgl-ring was left"

# 5c. The ring table service is made with one malloc arena, beside its
# mode (the dry run's line is the call, as 2 checks; printf %q writes the
# comma as \,).
grep -E ' run deploy obgl-ring ' "$T/dry" | grep -q -F -- '--set-env-vars=OBGL_SERVICE=ring\,MALLOC_ARENA_MAX=1' ||
  fail "the ring table service is not made with OBGL_SERVICE=ring and MALLOC_ARENA_MAX=1"

# 5d. A real run with --image needs python3 (it reads obgl-ring's
# policy): without it, the run stops before calling anything; a dry run
# and a run without --image do not need it.
mkdir "$T/nopy"
for c in bash env sed tr dirname cat; do ln -s "$(command -v "$c")" "$T/nopy/$c"; done
ln -s "$T/bin/gcloud" "$T/nopy/gcloud"
: > "$STUB_CALLS"
rc=0
PATH="$T/nopy" "$T/nopy/bash" "$HERE/setup.sh" "${ARGS[@]}" > /dev/null 2> "$T/nopy.err" || rc=$?
[ "$rc" = 2 ] || fail "a run without python3: expected exit 2, got $rc"
grep -q 'python3 is needed' "$T/nopy.err" || fail "a run without python3 does not say why"
[ ! -s "$STUB_CALLS" ] || fail "a run without python3 called gcloud"
PATH="$T/nopy" "$T/nopy/bash" "$HERE/setup.sh" --dry-run "${ARGS[@]}" > /dev/null || fail "a dry run without python3 stopped"
STUB_EXISTS=1 PATH="$T/nopy" "$T/nopy/bash" "$HERE/setup.sh" --project=example-staging --region=us-west1 > /dev/null ||
  fail "a run without --image or python3 stopped"
# A python3 that fails while reading the policy (here, one that cannot
# run at all) stops the run at the check with its own message.
printf '#!/bin/sh\nexit 1\n' > "$T/nopy/python3"
chmod +x "$T/nopy/python3"
rc=0
STUB_EXISTS=1 PATH="$T/nopy" "$T/nopy/bash" "$HERE/setup.sh" "${ARGS[@]}" > /dev/null 2> "$T/nopy.err" || rc=$?
[ "$rc" = 4 ] || fail "a python3 that fails: expected exit 4, got $rc"
grep -q -E 'S[0-9]+ python3 could not read the policy \(exit 1\)' "$T/nopy.err" || fail "a python3 that fails: the message does not say so"

# 6. The check job's account, where coaches' code runs, gets no project
# role (so no store) and exactly its two bucket grants.
grants=$(grep -F 'serviceAccount:obgl-check@' "$T/dry" | sed -E 's/^S[0-9]+ [a-z]+ +//')
! grep -q 'projects add-iam-policy-binding' <<< "$grants" || fail "the check job's account got a project role"
[ "$(grep -c 'add-iam-policy-binding' <<< "$grants")" = 2 ] || fail "the check job's account has grants beyond its two buckets"
grep -q 'gs://example-staging-bots .*roles/storage.objectViewer' <<< "$grants" || fail "the check job can't read the bots"
grep -q 'gs://example-staging-checks .*roles/storage.objectCreator' <<< "$grants" || fail "the check job can't write its answers"

# 7. Refuses other projects and missing arguments, calling nothing.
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
