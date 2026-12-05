#!/bin/sh
# emulators.sh: the local stand-ins for the cloud services a session runs
# through: Pub/Sub and Firestore (the firebase CLI's emulators) and
# Cloud Storage (fake-gcs-server). No Google account and no gcloud: every
# one of them runs on this machine, on 127.0.0.1 only.
#
#   emulators.sh start   start all three in the background; print the env to use
#   emulators.sh env     print that env again (sh syntax: eval "$(emulators.sh env)")
#   emulators.sh smoke   publish, pull and ack a message; put and get an object;
#                        write and read a document
#   emulators.sh stop    stop all three
#
# Needs: java (the firebase emulators are Java), the firebase CLI
# (firebase-tools) and fake-gcs-server, on PATH or named by OBGL_FIREBASE
# and OBGL_FAKE_GCS. The first start downloads the Pub/Sub emulator into
# the firebase CLI's cache (the CLI checks its checksum).
#
#   OBGL_EMU_DIR       where the config, logs and pids go (default: $TMPDIR/obgl-emulators)
#   OBGL_EMU_PROJECT   the project id the emulators answer for (default: demo-obgl;
#                      a demo- project can never reach a real one)
#   OBGL_EMU_PUBSUB, OBGL_EMU_FIRESTORE, OBGL_EMU_FIRESTORE_WS, OBGL_EMU_GCS
#                      ports (8086, 8087, 9152, 4443): set all four to run two
#                      stacks at once
set -u

DIR=${OBGL_EMU_DIR:-${TMPDIR:-/tmp}/obgl-emulators}
PROJECT=${OBGL_EMU_PROJECT:-demo-obgl}
PUBSUB=${OBGL_EMU_PUBSUB:-8086}
FIRESTORE=${OBGL_EMU_FIRESTORE:-8087}
FIRESTORE_WS=${OBGL_EMU_FIRESTORE_WS:-9152}
GCS=${OBGL_EMU_GCS:-4443}
FIREBASE=${OBGL_FIREBASE:-firebase}
FAKE_GCS=${OBGL_FAKE_GCS:-fake-gcs-server}

die() { echo "emulators.sh: $*" >&2; exit 1; }

# The project is a demo- id in the characters a project id may have, and
# the ports are numbers, so the env printed below is safe to eval.
case "$PROJECT" in
  *[!a-z0-9-]*) die "OBGL_EMU_PROJECT may hold only a-z, 0-9 and -: $PROJECT" ;;
  demo-?*) ;;
  *) die "OBGL_EMU_PROJECT must start with demo- (an emulator-only project), not $PROJECT" ;;
esac
for p in "$PUBSUB" "$FIRESTORE" "$FIRESTORE_WS" "$GCS"; do
  case "$p" in '' | *[!0-9]*) die "a port must be a number: $p" ;; esac
done

# env_lines: the env, each value single-quoted.
env_lines() {
  echo "export PUBSUB_EMULATOR_HOST='127.0.0.1:$PUBSUB'"
  echo "export FIRESTORE_EMULATOR_HOST='127.0.0.1:$FIRESTORE'"
  echo "export STORAGE_EMULATOR_HOST='http://127.0.0.1:$GCS'"
  echo "export GOOGLE_CLOUD_PROJECT='$PROJECT'"
}

# up URL: whether something answers at URL.
up() { curl -s -o /dev/null --max-time 1 "$1"; }

# taken PORT: whether anything listens on 127.0.0.1:PORT, HTTP or not.
taken() {
  python3 -c 'import socket, sys
s = socket.socket()
s.settimeout(1)
sys.exit(0 if s.connect_ex(("127.0.0.1", int(sys.argv[1]))) == 0 else 1)' "$1"
}

# wait_up NAME URL PIDFILE: until URL answers, or the process has exited, or 120 s.
wait_up() {
  i=0
  while ! up "$2"; do
    kill -0 "$(cat "$3")" 2>/dev/null || die "$1 exited; see $DIR/$1.log"
    i=$((i + 1))
    [ "$i" -lt 600 ] || die "$1 did not answer at $2 within 120 s; see $DIR/$1.log"
    sleep 0.2
  done
}

start() {
  command -v java >/dev/null || die "no java on PATH (the firebase emulators need it)"
  command -v "$FIREBASE" >/dev/null || die "no firebase CLI ($FIREBASE): npm install firebase-tools, or set OBGL_FIREBASE"
  command -v "$FAKE_GCS" >/dev/null || die "no fake-gcs-server ($FAKE_GCS), or set OBGL_FAKE_GCS"
  command -v python3 >/dev/null || die "no python3 on PATH (start checks its ports with it)"
  for p in "$PUBSUB" "$FIRESTORE" "$FIRESTORE_WS" "$GCS"; do
    if taken "$p"; then die "port $p is already in use (stop the emulators, or pick other ports)"; fi
  done
  mkdir -p "$DIR/gcs" || die "cannot make $DIR"
  cat > "$DIR/firebase.json" <<EOF
{"emulators": {"pubsub": {"host": "127.0.0.1", "port": $PUBSUB},
               "firestore": {"host": "127.0.0.1", "port": $FIRESTORE, "websocketPort": $FIRESTORE_WS},
               "ui": {"enabled": false}, "hub": {"host": "127.0.0.1", "port": 0},
               "logging": {"host": "127.0.0.1", "port": 0}}}
EOF
  (cd "$DIR" && exec "$FIREBASE" emulators:start --only pubsub,firestore --project "$PROJECT") > "$DIR/firebase.log" 2>&1 &
  echo $! > "$DIR/firebase.pid"
  "$FAKE_GCS" -scheme http -host 127.0.0.1 -port "$GCS" -backend filesystem -filesystem-root "$DIR/gcs" > "$DIR/gcs.log" 2>&1 &
  echo $! > "$DIR/gcs.pid"
  wait_up firebase "http://127.0.0.1:$PUBSUB/" "$DIR/firebase.pid"
  wait_up firebase "http://127.0.0.1:$FIRESTORE/" "$DIR/firebase.pid"
  wait_up gcs "http://127.0.0.1:$GCS/storage/v1/b" "$DIR/gcs.pid"
  env_lines
}

stop() {
  for n in firebase gcs; do
    f="$DIR/$n.pid"
    [ -f "$f" ] || continue
    pid=$(cat "$f")
    kill "$pid" 2>/dev/null
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 100 ]; do sleep 0.1; i=$((i + 1)); done
    rm -f "$f"
  done
}

# smoke: each step must answer as the API says, or it fails with the answer.
smoke() {
  ps="http://127.0.0.1:$PUBSUB/v1/projects/$PROJECT"
  check() {  # check WHAT EXPECTED-SUBSTRING ANSWER
    case "$3" in *"$2"*) ;; *) die "smoke: $1: expected $2 in: $3" ;; esac
  }
  t="smoke-$$"
  check "topic" "\"name\"" "$(curl -s -X PUT "$ps/topics/$t")"
  check "subscription" "\"topic\"" "$(curl -s -X PUT -H 'Content-Type: application/json' -d "{\"topic\": \"projects/$PROJECT/topics/$t\"}" "$ps/subscriptions/$t")"
  data=$(printf 'hello' | base64)
  check "publish" "messageIds" "$(curl -s -X POST -H 'Content-Type: application/json' -d "{\"messages\": [{\"data\": \"$data\", \"attributes\": {\"kind\": \"smoke\"}}]}" "$ps/topics/$t:publish")"
  got=$(curl -s -X POST -H 'Content-Type: application/json' -d '{"maxMessages": 1}' "$ps/subscriptions/$t:pull")
  check "pull" "\"data\": \"$data\"" "$(echo "$got" | sed 's/":"/": "/g')"
  ack=$(echo "$got" | sed -n 's/.*"ackId": *"\([^"]*\)".*/\1/p')
  [ -n "$ack" ] || die "smoke: pull: no ackId in: $got"
  check "ack" "{}" "$(curl -s -X POST -H 'Content-Type: application/json' -d "{\"ackIds\": [\"$ack\"]}" "$ps/subscriptions/$t:acknowledge" | tr -d ' \n')"
  check "pull after ack" "{}" "$(curl -s -X POST -H 'Content-Type: application/json' -d '{"maxMessages": 1, "returnImmediately": true}' "$ps/subscriptions/$t:pull" | tr -d ' \n')"
  gcs="http://127.0.0.1:$GCS"
  check "bucket" "\"name\"" "$(curl -s -X POST -H 'Content-Type: application/json' -d "{\"name\": \"$t\"}" "$gcs/storage/v1/b?project=$PROJECT")"
  check "put" "\"name\"" "$(curl -s -X POST --data-binary 'object body' "$gcs/upload/storage/v1/b/$t/o?uploadType=media&name=a/b.txt")"
  check "get" "object body" "$(curl -s "$gcs/storage/v1/b/$t/o/a%2Fb.txt?alt=media")"
  fs="http://127.0.0.1:$FIRESTORE/v1/projects/$PROJECT/databases/(default)/documents/smoke/$t"
  check "firestore write" "\"name\"" "$(curl -s -X PATCH -H 'Authorization: Bearer owner' -H 'Content-Type: application/json' -d '{"fields": {"v": {"stringValue": "smoke value"}}}' "$fs")"
  check "firestore read" "smoke value" "$(curl -s -H 'Authorization: Bearer owner' "$fs")"
  echo "emulators.sh: smoke ok (Pub/Sub publish, pull, ack; GCS put, get; Firestore write, read)"
}

case "${1:-}" in
  start) start ;;
  stop) stop ;;
  env) env_lines ;;
  smoke) smoke ;;
  *) die "usage: emulators.sh start|stop|env|smoke" ;;
esac
