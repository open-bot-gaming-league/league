#!/usr/bin/env bash
# One-time setup of a staging project for the league's Cloud Run deploy:
# everything the service and its two jobs need that can exist before the
# first image. What each piece is for: ../cloudrun/CLOUDRUN.md,
# BOT-STORAGE.md and RANKED-TABLES.md.
#
#   deploy/staging/setup.sh [--dry-run] --project=PROJECT --region=REGION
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
# checked for existence only.
# The "run" lines repeat on every run and change nothing when already in
# place: enabling APIs, adding IAM bindings, enabling TTL policies. The
# TTL policies come last because each one can take several minutes.
#
# PROJECT must already exist with billing linked, and its id must end in
# "-staging": the script refuses any other project.
#
# Not done here: the two jobs, the service, roles/run.invoker on the
# jobs (all three need an image first), the OAuth apps, and the secret
# values (the four secrets are created empty when missing).
set -euo pipefail

usage() {
  sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//' >&2
  exit 2
}

DRY=0
PROJECT=
REGION=
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --project=*) PROJECT=${arg#--project=} ;;
    --region=*) REGION=${arg#--region=} ;;
    *) echo "setup.sh: unknown argument: $arg" >&2; usage ;;
  esac
done
[ -n "$PROJECT" ] && [ -n "$REGION" ] || usage
case "$PROJECT" in
  *-staging) ;;
  *) echo "setup.sh: refusing project '$PROJECT': its id does not end in -staging" >&2; exit 3 ;;
esac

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
  logging.googleapis.com
)
REPOSITORY=obgl
SERVICE_ACCOUNT=obgl-run
FINALIZE_ACCOUNT=obgl-finalize
RANKED_ACCOUNT=obgl-ranked
BOTS_BUCKET=$PROJECT-bots
RECORDS_BUCKET=$PROJECT-records
SECRETS=(obgl-github-client-id obgl-github-client-secret obgl-google-client-id obgl-google-client-secret)
TTL_COLLECTIONS=(oauth_pending oauth_codes oauth_access oauth_refresh)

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
account "$RANKED_ACCOUNT" "OBGL ranked tables job"

# A bucket's settings as the storage API names them (--raw), in the
# order the create line sets them.
BUCKET_FIELDS=projectNumber,location,storageClass,iamConfiguration.uniformBucketLevelAccess.enabled,iamConfiguration.publicAccessPrevention
BUCKET_EXPECT=$PROJECT_NUMBER,$LOCATION,STANDARD,True,enforced
# The one rule of bots-lifecycle.json.
LIFECYCLE_FIELDS='lifecycle.rule.len(),lifecycle.rule[0].action.type,lifecycle.rule[0].condition.age,lifecycle.rule[0].condition.matchesPrefix.list()'
LIFECYCLE_EXPECT=1,Delete,8,uploads/

# Bots: nothing public, a deleted file is gone at once, abandoned uploads expire.
missing "$BUCKET_EXPECT,0,$LIFECYCLE_EXPECT" "${G[@]}" storage buckets describe "gs://$BOTS_BUCKET" --raw \
  --format="value[separator=\",\"]($BUCKET_FIELDS,softDeletePolicy.retentionDurationSeconds,$LIFECYCLE_FIELDS)" &&
  create "${G[@]}" storage buckets create "gs://$BOTS_BUCKET" --project="$PROJECT" --location="$REGION" \
    --default-storage-class=STANDARD --uniform-bucket-level-access --public-access-prevention \
    --soft-delete-duration=0 --lifecycle-file="$HERE/bots-lifecycle.json"
# Records: nothing public, soft delete left at its default.
missing "$BUCKET_EXPECT" "${G[@]}" storage buckets describe "gs://$RECORDS_BUCKET" --raw \
  --format="value[separator=\",\"]($BUCKET_FIELDS)" &&
  create "${G[@]}" storage buckets create "gs://$RECORDS_BUCKET" --project="$PROJECT" --location="$REGION" \
    --default-storage-class=STANDARD --uniform-bucket-level-access --public-access-prevention

for s in "${SECRETS[@]}"; do
  missing "" "${G[@]}" secrets describe "$s" --project="$PROJECT" &&
    create "${G[@]}" secrets create "$s" --project="$PROJECT" --replication-policy=automatic
done

missing "FIRESTORE_NATIVE,$REGION,DELETE_PROTECTION_ENABLED" "${G[@]}" firestore databases describe --database='(default)' --project="$PROJECT" \
  --format='value[separator=","](type,locationId,deleteProtectionState)' &&
  create "${G[@]}" firestore databases create --project="$PROJECT" --location="$REGION" --type=firestore-native --delete-protection

project_role() {  # project_role ACCOUNT ROLE
  run "${G[@]}" projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$(sa "$1")" --role="$2" --condition=None
}
bucket_role() {  # bucket_role BUCKET ACCOUNT ROLE
  run "${G[@]}" storage buckets add-iam-policy-binding "gs://$1" --member="serviceAccount:$(sa "$2")" --role="$3"
}

project_role "$SERVICE_ACCOUNT" roles/datastore.user
project_role "$FINALIZE_ACCOUNT" roles/datastore.user
project_role "$RANKED_ACCOUNT" roles/datastore.user

bucket_role "$BOTS_BUCKET" "$SERVICE_ACCOUNT" roles/storage.objectUser
bucket_role "$BOTS_BUCKET" "$FINALIZE_ACCOUNT" roles/storage.objectUser
bucket_role "$BOTS_BUCKET" "$RANKED_ACCOUNT" roles/storage.objectViewer
bucket_role "$RECORDS_BUCKET" "$SERVICE_ACCOUNT" roles/storage.objectViewer
bucket_role "$RECORDS_BUCKET" "$RANKED_ACCOUNT" roles/storage.objectUser

for s in "${SECRETS[@]}"; do
  run "${G[@]}" secrets add-iam-policy-binding "$s" --project="$PROJECT" \
    --member="serviceAccount:$(sa "$SERVICE_ACCOUNT")" --role=roles/secretmanager.secretAccessor
done

for c in "${TTL_COLLECTIONS[@]}"; do
  run "${G[@]}" firestore fields ttls update expires_at --project="$PROJECT" --collection-group="$c" --enable-ttl
done

if [ "$DRY" = 1 ]; then
  echo "setup.sh: dry run, $N lines, nothing called"
else
  echo "setup.sh: done, $N lines"
fi
