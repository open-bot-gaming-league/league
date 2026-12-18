#!/usr/bin/env bash
# One-time setup of a staging project for the league's Cloud Run deploy:
# everything the service, its finalize job and its check job need that can exist before
# the first image. What each piece is for: ../cloudrun/CLOUDRUN.md and
# BOT-STORAGE.md. A real run with --image also needs python3.
#
#   deploy/staging/setup.sh [--dry-run] --project=PROJECT --region=REGION [--image=IMAGE]
#
# With --image (the league's image, built and pushed), it also makes the
# ring table service, obgl-ring, from that image when it is missing.
#
# --dry-run prints every gcloud command the script can run, numbered and
# in order, and calls nothing. A real run prints the same numbered lines
# as it goes. A "check" line always runs; the "create" line after it
# runs only when the check fails (the thing is missing). The script
# stops at the first other command that fails.
#
# It creates what is missing and never deletes or replaces anything.
# A registry, bucket or database that already exists must look like the
# one the create line would have made (the "expect" line under its
# check: for a bucket, this project's number first); when it does not,
# the script names it and stops with exit 4 before anything is granted
# on it. It is never changed to fit. Service accounts and secrets are
# checked for existence only. obgl-ring's IAM policy must hold no grant
# but the site's run.invoker (or none, before that grant is first added):
# grants are only ever added here, so a broader one already there would
# stay; the script stops with exit 4 before granting anything. Grants
# made on the project, which reach every service, are not checked here.
# The "run" lines repeat on every run and change nothing when already in
# place: enabling APIs, adding IAM bindings, enabling TTL policies. The
# TTL policies come last because each one can take several minutes.
#
# PROJECT must already exist with billing linked, and its id must end in
# "-staging": the script refuses any other project.
#
# Not done here: the jobs (finalize, check), the site's service,
# roles/run.invoker on the finalize job and the finalize account's run
# grants on the check job (all deployed with each image: BOT-STORAGE.md), the site's env that
# names obgl-ring (OBGL_RING_URL and OBGL_RING_AUDIENCE, its URL), the
# OAuth apps, and the secret values (the four secrets are created empty
# when missing). obgl-ring is made once and not deployed again here: a
# new image goes to it with the site's, obgl-ring first.
set -euo pipefail

usage() {
  sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

DRY=0
PROJECT=
REGION=
IMAGE=
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --project=*) PROJECT=${arg#--project=} ;;
    --region=*) REGION=${arg#--region=} ;;
    --image=*) IMAGE=${arg#--image=} ;;
    *) echo "setup.sh: unknown argument: $arg" >&2; usage ;;
  esac
done
[ -n "$PROJECT" ] && [ -n "$REGION" ] || usage
case "$PROJECT" in
  *-staging) ;;
  *) echo "setup.sh: refusing project '$PROJECT': its id does not end in -staging" >&2; exit 3 ;;
esac

# A real run with --image reads obgl-ring's IAM policy with python3:
# without it, stop before anything is called.
if [ "$DRY" = 0 ] && [ -n "$IMAGE" ] && ! command -v python3 > /dev/null; then
  echo "setup.sh: python3 is needed to check obgl-ring's IAM policy and is not on PATH; nothing called" >&2
  exit 2
fi

HERE=$(cd "$(dirname "$0")" && pwd)

APIS=(
  run.googleapis.com
  artifactregistry.googleapis.com
  cloudbuild.googleapis.com
  compute.googleapis.com
  firestore.googleapis.com
  secretmanager.googleapis.com
  storage.googleapis.com
  iam.googleapis.com
  iamcredentials.googleapis.com
  logging.googleapis.com
)
REPOSITORY=obgl
SERVICE_ACCOUNT=obgl-run
FINALIZE_ACCOUNT=obgl-finalize
CHECK_ACCOUNT=obgl-check
RING_ACCOUNT=obgl-ring
RING_SERVICE=obgl-ring
# The ring table service's request timeout: the site waits as long for a
# ring call (a cold instance, then a restore there), and no longer.
RING_TIMEOUT=90
BOTS_BUCKET=$PROJECT-bots
CHECKS_BUCKET=$PROJECT-checks
SECRETS=(obgl-github-client-id obgl-github-client-secret obgl-google-client-id obgl-google-client-secret)
TTL_COLLECTIONS=(oauth_pending oauth_codes oauth_access oauth_refresh oauth_feedback-rate oauth_ring-visitor-rate oauth_ring-input oauth_submit-keys)

sa() { echo "$1@$PROJECT.iam.gserviceaccount.com"; }
LOCATION=$(printf %s "$REGION" | tr '[:lower:]' '[:upper:]')  # as a bucket reports it
PROJECT_NUMBER=PROJECT_NUMBER  # read by the first command of a real run

N=0
line() {  # line KIND WORD...: print one numbered command line
  local kind=$1
  shift
  N=$((N + 1))
  printf 'S%02d %-6s' "$N" "$kind"
  printf ' %q' "$@"
  printf '\n'
}

stop() {  # stop RC: the command of the line just printed failed
  echo "setup.sh: S$(printf %02d "$N") failed with exit $1; stopped" >&2
  exit "$1"
}

run() {  # a command that runs on every run
  line run "$@"
  [ "$DRY" = 1 ] && return 0
  "$@" || stop $?
}

# missing EXPECT CHECK... && create CREATE...
# True when the check fails (the thing is missing). When the check fails
# for another reason, the create fails too and the script stops there.
# With a non-empty EXPECT, the check's output for a thing that exists
# must equal it, or the script stops with exit 4.
missing() {
  local expect=$1 got
  shift
  line check "$@"
  [ -z "$expect" ] || printf '    expect %s\n' "$expect"
  [ "$DRY" = 1 ] && return 0
  if got=$("$@" 2> /dev/null); then
    if [ -n "$expect" ] && [ "$got" != "$expect" ]; then
      echo "setup.sh: S$(printf %02d "$N") exists with other settings: $got; nothing changed; stopped" >&2
      exit 4
    fi
    N=$((N + 1))
    printf 'S%02d %-6s (exists)\n' "$N" skip
    return 1
  fi
  return 0
}

# private ALLOWED CHECK...: the check prints an IAM policy as JSON; its
# grants (python3 reads them: one "ROLE;MEMBER" each) are none or exactly
# ALLOWED, or the script stops with exit 4. Read as JSON: a policy with
# no bindings is {"etag": ...}, which a flattened value format prints as
# ";", not as nothing. Anything but a policy's shape stops it too: an
# object with a string etag, no keys but a policy's and none twice (an
# integer version and a list of auditConfigs when there), bindings absent
# or a list, each binding a role and a non-empty list of members, all
# strings.
# A binding with a condition key, whatever its value, is marked
# ";condition", so it is never the allowed grant.
private() {
  local allowed=$1 policy got rc
  shift
  line check "$@"
  printf '    expect nothing, or %s\n' "$allowed"
  [ "$DRY" = 1 ] && return 0
  policy=$("$@") || stop $?
  rc=0
  got=$(printf '%s' "$policy" | python3 -c '
import json, sys
def pairs(kv):
    keys = [k for k, _ in kv]
    if len(set(keys)) != len(keys):
        sys.exit(5)
    return dict(kv)
try:
    policy = json.load(sys.stdin, object_pairs_hook=pairs)
except ValueError:
    sys.exit(3)
def text(x):
    return type(x) is str and x != "" and "\n" not in x and ";" not in x
if type(policy) is not dict or "etag" not in policy or not set(policy) <= {"etag", "version", "bindings", "auditConfigs"}:
    sys.exit(5)
if type(policy["etag"]) is not str or type(policy.get("version", 1)) is not int or type(policy.get("auditConfigs", [])) is not list:
    sys.exit(5)
bindings = policy.get("bindings", [])
if type(bindings) is not list:
    sys.exit(5)
for b in bindings:
    if type(b) is not dict or not set(b) <= {"role", "members", "condition"} or not text(b.get("role")):
        sys.exit(5)
    members = b.get("members")
    if type(members) is not list or not members or not all(text(m) for m in members):
        sys.exit(5)
    for m in members:
        print(b["role"] + ";" + m + (";condition" if "condition" in b else ""))
' 2> /dev/null) || rc=$?
  case "$rc" in
    0) ;;
    3) echo "setup.sh: S$(printf %02d "$N") printed no IAM policy; stopped" >&2; exit 4 ;;
    5) echo "setup.sh: S$(printf %02d "$N") policy has an unexpected shape; nothing changed; stopped" >&2; exit 4 ;;
    *) echo "setup.sh: S$(printf %02d "$N") python3 could not read the policy (exit $rc); nothing changed; stopped" >&2; exit 4 ;;
  esac
  if [ -n "$got" ] && [ "$got" != "$allowed" ]; then
    echo "setup.sh: S$(printf %02d "$N") exists with other settings: $(printf %s "$got" | tr '\n' ' '); nothing changed; stopped" >&2
    exit 4
  fi
}

create() {
  line create "$@"
  [ "$DRY" = 1 ] && return 0
  "$@" || stop $?
}

G=(gcloud --quiet)

# The project exists and this login can see it; its number tells this
# project's buckets from another project's of the same name.
FIRST=("${G[@]}" projects describe "$PROJECT" --format='value(projectNumber)')
line run "${FIRST[@]}"
if [ "$DRY" = 0 ]; then
  PROJECT_NUMBER=$("${FIRST[@]}") || stop $?
  echo "$PROJECT_NUMBER"
  case "$PROJECT_NUMBER" in
    '' | *[!0-9]*) echo "setup.sh: S01 did not print a project number; stopped" >&2; exit 4 ;;
  esac
fi

run "${G[@]}" services enable "${APIS[@]}" --project="$PROJECT"

missing DOCKER "${G[@]}" artifacts repositories describe "$REPOSITORY" --project="$PROJECT" --location="$REGION" --format='value(format)' &&
  create "${G[@]}" artifacts repositories create "$REPOSITORY" --project="$PROJECT" --location="$REGION" --repository-format=docker

account() {  # account NAME DISPLAY-NAME
  missing "" "${G[@]}" iam service-accounts describe "$(sa "$1")" --project="$PROJECT" &&
    create "${G[@]}" iam service-accounts create "$1" --project="$PROJECT" --display-name="$2"
  return 0
}
account "$SERVICE_ACCOUNT" "OBGL Cloud Run runtime"
account "$FINALIZE_ACCOUNT" "OBGL finalize job"
account "$RING_ACCOUNT" "OBGL ring table service"  # it is granted nothing: coaches' code runs there
# The check job's: coaches' code runs there too. It reads the bots and
# writes its answers (two bucket grants below), and holds nothing else:
# no project role, so no store.
account "$CHECK_ACCOUNT" "OBGL check job"

# A bucket's settings as the storage API names them (--raw), in the
# order the create line sets them.
BUCKET_FIELDS=projectNumber,location,storageClass,iamConfiguration.uniformBucketLevelAccess.enabled,iamConfiguration.publicAccessPrevention
BUCKET_EXPECT=$PROJECT_NUMBER,$LOCATION,STANDARD,True,enforced
# The one rule of bots-lifecycle.json.
LIFECYCLE_FIELDS='lifecycle.rule.len(),lifecycle.rule[0].action.type,lifecycle.rule[0].condition.age,lifecycle.rule[0].condition.matchesPrefix.list()'
LIFECYCLE_EXPECT=1,Delete,8,uploads/
# The one rule of checks-lifecycle.json: every object a day old.
CHECKS_LIFECYCLE_FIELDS='lifecycle.rule.len(),lifecycle.rule[0].action.type,lifecycle.rule[0].condition.age'
CHECKS_LIFECYCLE_EXPECT=1,Delete,1

# Bots: nothing public, a deleted file is gone at once, abandoned uploads expire.
missing "$BUCKET_EXPECT,0,$LIFECYCLE_EXPECT" "${G[@]}" storage buckets describe "gs://$BOTS_BUCKET" --raw \
  --format="value[separator=\",\"]($BUCKET_FIELDS,softDeletePolicy.retentionDurationSeconds,$LIFECYCLE_FIELDS)" &&
  create "${G[@]}" storage buckets create "gs://$BOTS_BUCKET" --project="$PROJECT" --location="$REGION" \
    --default-storage-class=STANDARD --uniform-bucket-level-access --public-access-prevention \
    --soft-delete-duration=0 --lifecycle-file="$HERE/bots-lifecycle.json"

# The check job's answers (verdicts and native artifacts, check_job.py):
# nothing public, no soft delete, gone after a day. The finalize job reads
# each once, at once.
missing "$BUCKET_EXPECT,0,$CHECKS_LIFECYCLE_EXPECT" "${G[@]}" storage buckets describe "gs://$CHECKS_BUCKET" --raw \
  --format="value[separator=\",\"]($BUCKET_FIELDS,softDeletePolicy.retentionDurationSeconds,$CHECKS_LIFECYCLE_FIELDS)" &&
  create "${G[@]}" storage buckets create "gs://$CHECKS_BUCKET" --project="$PROJECT" --location="$REGION" \
    --default-storage-class=STANDARD --uniform-bucket-level-access --public-access-prevention \
    --soft-delete-duration=0 --lifecycle-file="$HERE/checks-lifecycle.json"

for s in "${SECRETS[@]}"; do
  missing "" "${G[@]}" secrets describe "$s" --project="$PROJECT" &&
    create "${G[@]}" secrets create "$s" --project="$PROJECT" --replication-policy=automatic
done

missing "FIRESTORE_NATIVE,$REGION,DELETE_PROTECTION_ENABLED" "${G[@]}" firestore databases describe --database='(default)' --project="$PROJECT" \
  --format='value[separator=","](type,locationId,deleteProtectionState)' &&
  create "${G[@]}" firestore databases create --project="$PROJECT" --location="$REGION" --type=firestore-native --delete-protection

# The ring table service: no credentials of its own, no caller but the
# site (an ID token for it; anything else gets 403), scale to zero, and
# a table kept on its instance while there (session affinity).
# OBGL_RING_MEMORY and OBGL_RING_PEAKS are not set: they wait on the
# service's measured peaks (CLOUDRUN.md). MALLOC_ARENA_MAX=1: with glibc's
# usual arenas, memory freed after a compile stays held and the process
# grows with each version compiled; with one, it stayed flat (CLOUDRUN.md).
# Checked with the other things made here, before anything is granted;
# the site's invoker grant is below.
if [ -n "$IMAGE" ]; then
  missing "$(sa "$RING_ACCOUNT"),$RING_TIMEOUT" "${G[@]}" run services describe "$RING_SERVICE" --project="$PROJECT" --region="$REGION" \
    --format='value[separator=","](spec.template.spec.serviceAccountName,spec.template.spec.timeoutSeconds)' &&
    create "${G[@]}" run deploy "$RING_SERVICE" --project="$PROJECT" --region="$REGION" --image="$IMAGE" \
      --service-account="$(sa "$RING_ACCOUNT")" --no-allow-unauthenticated --ingress=all --timeout="$RING_TIMEOUT" \
      --min-instances=0 --max-instances=2 --memory=4Gi --cpu=2 --session-affinity --set-env-vars=OBGL_SERVICE=ring,MALLOC_ARENA_MAX=1
  private "roles/run.invoker;serviceAccount:$(sa "$SERVICE_ACCOUNT")" \
    "${G[@]}" run services get-iam-policy "$RING_SERVICE" --project="$PROJECT" --region="$REGION" --format=json
fi

project_role() {  # project_role ACCOUNT ROLE
  run "${G[@]}" projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$(sa "$1")" --role="$2" --condition=None
}
bucket_role() {  # bucket_role BUCKET ACCOUNT ROLE
  run "${G[@]}" storage buckets add-iam-policy-binding "gs://$1" --member="serviceAccount:$(sa "$2")" --role="$3"
}

project_role "$SERVICE_ACCOUNT" roles/datastore.user
project_role "$FINALIZE_ACCOUNT" roles/datastore.user

bucket_role "$BOTS_BUCKET" "$SERVICE_ACCOUNT" roles/storage.objectUser
bucket_role "$BOTS_BUCKET" "$FINALIZE_ACCOUNT" roles/storage.objectUser
# The check job reads the bots (a submission's uploads, and its earlier
# files) and creates its answers, which it can't overwrite or delete; the
# finalize job reads them.
bucket_role "$BOTS_BUCKET" "$CHECK_ACCOUNT" roles/storage.objectViewer
bucket_role "$CHECKS_BUCKET" "$CHECK_ACCOUNT" roles/storage.objectCreator
bucket_role "$CHECKS_BUCKET" "$FINALIZE_ACCOUNT" roles/storage.objectViewer

for s in "${SECRETS[@]}"; do
  run "${G[@]}" secrets add-iam-policy-binding "$s" --project="$PROJECT" \
    --member="serviceAccount:$(sa "$SERVICE_ACCOUNT")" --role=roles/secretmanager.secretAccessor
done

# The site signs URLs to a coach's files for the ring table service as
# itself, through the IAM API (Cloud Run has no key file): signBlob on its
# own account.
run "${G[@]}" iam service-accounts add-iam-policy-binding "$(sa "$SERVICE_ACCOUNT")" --project="$PROJECT" \
  --member="serviceAccount:$(sa "$SERVICE_ACCOUNT")" --role=roles/iam.serviceAccountTokenCreator

if [ -n "$IMAGE" ]; then
  run "${G[@]}" run services add-iam-policy-binding "$RING_SERVICE" --project="$PROJECT" --region="$REGION" \
    --member="serviceAccount:$(sa "$SERVICE_ACCOUNT")" --role=roles/run.invoker
fi

for c in "${TTL_COLLECTIONS[@]}"; do
  run "${G[@]}" firestore fields ttls update expires_at --project="$PROJECT" --collection-group="$c" --enable-ttl
done

[ -n "$IMAGE" ] || echo "setup.sh: no --image: obgl-ring not made or checked"
if [ "$DRY" = 1 ]; then
  echo "setup.sh: dry run, $N lines, nothing called"
else
  echo "setup.sh: done, $N lines"
fi
