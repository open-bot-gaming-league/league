# CLOUDRUN.md -- running the Open Bot Gaming League's MCP connector on Cloud Run

How to build, deploy and check the container in this directory. To run
the same image tree on a machine without Docker, see
`../local/README.md`.

## What's here

- `Dockerfile`, `entrypoint.sh` -- one image, two services: the site,
  the MCP server (`mcp/server.py`, Streamable HTTP, `OBGL_TRANSPORT=http`)
  on `$PORT` (Cloud Run sets it; 8080 by default); and, with
  `OBGL_SERVICE=ring`, the six-seat ring table service, `obgl-ring`
  ("Ring table service", below), which the site calls at `OBGL_RING_URL`.
- `data/README.md` -- the six-seat bots' data and how to stage it before
  a build.
- `../../.gcloudignore` -- what a `gcloud` source upload includes. It
  mirrors the repo's `.gitignore` files except that it keeps
  `deploy/cloudrun/data/`, which git ignores and the build needs.
- `delete_account.py` -- the operator's tool for deleting one account's
  Firestore records ("Deleting an account", under OAuth). Not in the image.
- `BOT-STORAGE.md`, `finalize-job.yaml` -- submitted bots' files: how they
  are uploaded to Cloud Storage, the bucket, IAM and settings to turn
  submissions on, and the Cloud Run job that checks each submission.

The service answers on `/mcp` (the connector), `/` and `/docs/` (see
"Docs" below), `/version`, the OAuth routes (see "OAuth" below) and
`/table/`, where sign-in lands and the account's pages are (see "Account pages" below).

## How the MCP server handles connections

- `mcp/server.py` is one codebase for stdio and HTTP. The tools keep no
  state per connection: the ring tools name the table, hand and step in
  each call, and the table itself keeps the game.
- The server answers `server/discover` with no sessionless protocol
  version, so a client uses the handshake that carries a session id, as
  it always has (server.py says why it stays).

## Bot data

Not in git. Stage it in `deploy/cloudrun/data/` (`data/README.md`): the
data of two session-pool bots (`session-pool.json`), Piranha's weights,
`piranha/piranha.bin` (~18.8 MB), and Sturgeon's blueprint,
`sturgeon/cfr6.bp` (~163 MB). Every image needs both, the site's as well
as the ring table service's: without the files in
`ring-data.sha256` the image does not build. The image copies only
`piranha/` and `sturgeon/`; anything else staged there is left out of
the image, though a Cloud Build upload still carries it (`data/README.md`).
Stage real files, not symlinks: a `docker build` copies a link as a
link, and a link to outside the context then fails the build's check.
Check the staged files against the manifest:

```sh
cd deploy/cloudrun/data && sha256sum -c ../../local/ring-data.sha256
```

Before a Cloud Build upload, confirm the data is in it. From the repo
root:

```sh
gcloud meta list-files-for-upload . | grep '^deploy/cloudrun/data/'
```

If that prints nothing, the image would be built without the data, and
the build fails at its `ring-data.sha256` check.

## Memory and instance state

The service runs with a 2 GiB limit: the MCP server (the ring table, its
tables and seat codes are obgl-ring's, "Ring table service" below). Keep
`--max-instances 1`: each program token's rate bucket and lookup are in
the instance's memory, and a cold start begins with none of them. Nothing is kept on the container's
disk (`OBGL_STATE_DIR`, `/state`, is only where a file OAuth store would
keep `oauth.json`; the image's store is Firestore).

## Build and deploy

Fill in `PROJECT`, `REGION`, `SERVICE_ACCOUNT` (a dedicated service
account) and
`PUBLIC_URL` (the service's public origin, e.g. `https://obgl.truemirrorgames.com`;
the image refuses to start without it).

```sh
# From the repo root, with the bot data staged (above).
SHA=$(git rev-parse HEAD)
TAG=$(git rev-parse --short=7 HEAD)
IMAGE=REGION-docker.pkg.dev/PROJECT/obgl/cloudrun:$TAG

docker build -f deploy/cloudrun/Dockerfile --build-arg OBGL_GIT_SHA=$SHA -t $IMAGE .
docker push $IMAGE

gcloud run deploy obgl-bot-poker \
  --project PROJECT --region REGION \
  --image $IMAGE \
  --service-account SERVICE_ACCOUNT \
  --port 8080 \
  --memory 2Gi --cpu 1 --cpu-boost \
  --min-instances 0 --max-instances 1 --concurrency 80 \
  --allow-unauthenticated \
  --update-env-vars OBGL_PUBLIC_URL=PUBLIC_URL \
  --set-secrets OBGL_GITHUB_CLIENT_ID=obgl-github-client-id:latest,OBGL_GITHUB_CLIENT_SECRET=obgl-github-client-secret:latest,OBGL_GOOGLE_CLIENT_ID=obgl-google-client-id:latest,OBGL_GOOGLE_CLIENT_SECRET=obgl-google-client-secret:latest
```

Without Docker, Cloud Build can run the same `docker build` step on an
upload of the repo root (`gcloud builds submit`).

- `--build-arg OBGL_GIT_SHA`: the sha `GET /version` reports, also
  stamped into every Go program the image builds, so the session
  records they write name it. Without it the service reports
  `unknown` and the records say `devel`.
- `--cpu-boost`: extra CPU while an instance starts, when the ring
  table loads its bots.
- `--memory 2Gi`: a session's database download (the session page's
  `hands.sqlite`) is built on the instance's disk, which on Cloud Run is
  its memory, and deleted once sent: some 75 MB for 100,000 hands, at
  most two at once.
- `--concurrency 80`: the Cloud Run default. Connections to the one
  instance are kept apart by `Mcp-Session-Id`.
- `--allow-unauthenticated`: no Cloud Run IAM check; the service signs
  users in itself ("Access", "OAuth").
- `--set-secrets`: the GitHub and Google OAuth apps' credentials
  ("OAuth" below). Without them the sign-in page offers no way to sign in.

To check a revision before it takes traffic, add `--no-traffic --tag
cand` to the deploy, run the post-deploy check against the tagged URL
the command prints, then move traffic:

```sh
gcloud run services update-traffic obgl-bot-poker --project PROJECT --region REGION --to-latest
```

To go back to an earlier revision:

```sh
gcloud run services update-traffic obgl-bot-poker --project PROJECT --region REGION --to-revisions REVISION=100
```

Submit keys and the finalize job: a submit key files one version
because the finalize job marks it spent in the transaction that files
the version. A finalize job from an image without submit keys files a
keyed submission without marking the key, so while one can run, a key
could file more than one version. The two deploy separately, so keep
this order:

- Releasing: replace the finalize job with the new image
  (`finalize-job.yaml`, the same tag) and wait until no execution of the
  older job is running (`gcloud run jobs executions list`) before any
  service revision that mints keys takes a request, a `--no-traffic`
  candidate's tagged URL included.
- Going back: move the service's traffic back as usual and keep the
  finalize job that knows submit keys. It files an older service's
  submissions as before (it spends a key only when a submission carries
  one). A keyed submission still open can be finalized later, even by
  an older service, which doesn't know a key started it, so no point is
  known to be safe for an older job: don't put one back.

The check job and the finalize job: the finalize job no longer runs a
coach's module; it starts the check job for each one (BOT-STORAGE.md),
and refuses to start unless `OBGL_CHECK_JOB` and `OBGL_CHECK_BUCKET` name
it (a development setup aside: bots kept locally, a memory or file store
or a Firestore emulator on this machine). A check it cannot start or read counts as a
start, and three reject the submission, so keep this order:

- Releasing: first the checks bucket, the check job's account and its two
  bucket grants (`deploy/staging/setup.sh`, or by hand as it does); then
  the check job (`check-job.yaml`, the same tag); then the finalize
  account's `run.jobs.runWithOverrides` and `run.executions.get` on the
  check job and its objectViewer on the checks bucket; then the finalize
  job (`finalize-job.yaml`); then wait until no execution of the older
  finalize job is running (below); and then the service. Run the checks
  in "No coach's code near the store" before the service takes traffic.
- No older finalize execution: replacing the job changes its template,
  not an execution already running, and an older execution runs coaches'
  modules under the finalize account, which holds the store. List them:

      gcloud run jobs executions list --job obgl-finalize --project PROJECT --region REGION

  Each one still running that was started before the replacement: wait
  for it to end, or stop it (`gcloud run jobs executions cancel NAME`; its
  lease lapses and the new job takes the submission up). Until none is
  left, the store is not isolated from coaches' code, whatever the
  checks below say.
- Going back: never put back a finalize job older than this one. Moving
  the service back (any outage rollback included) keeps this finalize job
  and the check job, as submit keys keep the key-aware finalize job
  (above): it files an older service's submissions as before. If this
  finalize job itself fails, stop it and let submissions wait in the
  queue; an older one would run coaches' modules under an account that
  holds the store.
- A version filed before versions recorded their ABI can no longer start a
  session or sit at the Live Table: the service no longer checks its
  module to find out. Its coach submits it again. Count such versions
  before the release (`account-bots` versions with no `abi`).

## Access

`--allow-unauthenticated` turns off Cloud Run's IAM check: claude.ai and
browsers reach the service without a Google identity. With
`OBGL_PUBLIC_URL` set (the deploy must set it), `/mcp` answers 401 without a
bearer token from the service's own OAuth server ("OAuth" below). Sign-in
is GitHub or Google, and client registration (`/register`) is open, as
claude.ai needs it. What bounds use: the game is play money;
`--max-instances 1` caps compute at one instance; the ring table caps its
open tables (`OBGL_RING_TABLES`); a session costs credits. What does not:
the number of registered clients has no cap.

## OAuth

The MCP server is the OAuth authorization server for the connector
(code: `mcp/oauth/`, start at `__init__.py`). Routes:
`/.well-known/oauth-authorization-server`,
`/.well-known/oauth-protected-resource/mcp`, `/register`, `/authorize`,
`/token`, `/revoke`, and the sign-in page `/login` with **Continue with
GitHub**, **Continue with Google** (each shown when configured)
and **Cancel**. (Guest sign-in was dropped; tokens it issued no longer work.) GitHub and Google only identify
the person; the service issues its own tokens (access 1 h, refresh 30
days, rotated on refresh). An account is provider + provider user id +
display name (GitHub login; Google `name`). No email is requested
(GitHub: no scope; Google: `openid profile`). claude.ai registers itself
through `/register`.

Privacy: what we keep is stated in
[docs/PRIVACY.md](../../docs/PRIVACY.md) (served at `/docs/privacy`). To
delete an account, see "Deleting an account" below.

### Create

1. **GitHub OAuth App** under the `open-bot-gaming-league` org (Settings >
   Developer settings > OAuth Apps > New; an OAuth App, not a GitHub App):
   - Homepage URL: `https://obgl.truemirrorgames.com`
   - Authorization callback URL: `https://obgl.truemirrorgames.com/login/github/callback`
   - Generate a client secret. No scopes to configure.
2. **Google OAuth client** in `PROJECT`:
   - OAuth consent screen: External; app name, support email, the
     `https://obgl.truemirrorgames.com` domain; scopes `openid` and
     `profile` only. Publish it ("In production"); otherwise only listed
     test users can sign in.
   - Credentials > Create OAuth client ID > Web application; Authorized
     redirect URI: `https://obgl.truemirrorgames.com/login/google/callback`.
3. **Secret Manager** (same project as the service), one secret each:
   `obgl-github-client-id`, `obgl-github-client-secret`,
   `obgl-google-client-id`, `obgl-google-client-secret`. Grant the
   service account `roles/secretmanager.secretAccessor` on them.
4. **Deploy** with `--set-secrets` as in "Build and deploy".

### Environment

| name | set by | meaning |
|---|---|---|
| `OBGL_PUBLIC_URL` | unset: the deploy sets it (prod `https://obgl.truemirrorgames.com`) | the issuer and token audience (`<it>/mcp`); set = OAuth on. Not baked into the image, so one image serves every environment |
| `OBGL_REQUIRE_AUTH` | Dockerfile: `1` (any non-empty value means on) | the server refuses to start over HTTP without `OBGL_PUBLIC_URL`, so sign-in can't be switched off by leaving the issuer out; set it to empty to run without OAuth on purpose |
| `OBGL_AUTH_STORE` | Dockerfile: `firestore` | `firestore`, `file` or `memory`; `firestore` is also the default when `OBGL_PUBLIC_URL` is set |
| `GOOGLE_CLOUD_PROJECT` | unset | Firestore's project; default: the one Application Default Credentials report |
| `FIRESTORE_EMULATOR_HOST` | unset | tests and `deploy/local` only: a local Firestore emulator. Never set on the service |
| `OBGL_AUTH_FILE` | unset | file store only: its path; default `$OBGL_STATE_DIR/oauth.json` |
| `OBGL_GITHUB_CLIENT_ID`, `OBGL_GITHUB_CLIENT_SECRET` | Secret Manager | both or neither; neither = no GitHub button |
| `OBGL_GOOGLE_CLIENT_ID`, `OBGL_GOOGLE_CLIENT_SECRET` | Secret Manager | same, for Google |
| `OBGL_GITHUB_REDIRECT_URI`, `OBGL_GOOGLE_REDIRECT_URI` | unset | default `<OBGL_PUBLIC_URL>/login/<github\|google>/callback`; the path must be exactly that |
| `OBGL_SIGNIN_ALLOWLIST` | unset; a deploy that limits sign-in sets it (`1`) | present, with ANY value (empty, whitespace and `0` included) = only accounts on the list can sign in ("Sign-in allowlist" below); absent = anyone can. Refused at startup without `OBGL_PUBLIC_URL`, and when the environment holds a name that looks like a misspelling of it |

### Storage: Firestore

The OAuth records -- registered clients, pending sign-ins, codes, tokens
(by sha256), accounts, and program tokens (by sha256) with when each
was last used (`mcp/programs.py`) -- live in Firestore
(`FirestoreStore`, `mcp/oauth/store.py`). Layout: one
collection per record kind, `oauth_<kind>`; document id = the record's
key; fields `record` (the record as a JSON string) and `expires_at` (a
Timestamp, on the kinds that expire). Records past `expires_at` read as
absent. The server reads and writes documents by id only.
`oauth_clients`, `oauth_accounts`, `oauth_table-sessions`,
`oauth_watch-tokens` (no longer written: old watch links), `oauth_account-tables`,
`oauth_program-tokens`, `oauth_account-programs` and `oauth_program-usage`
never expire (no `expires_at`, no TTL policy): a program token lasts until
its owner revokes it. `/register` has no cap, so `oauth_clients`
grows by one document per registration.

Create, in `PROJECT`:

1. Enable the Firestore API (`firestore.googleapis.com`).
2. The database: Native mode, standard edition, id `(default)`, in or
   near the service's region (a database's location cannot be changed
   later):
   `gcloud firestore databases create --project PROJECT --location REGION`.
3. TTL policies on `expires_at` for the collections whose records
   expire:

   ```sh
   for c in oauth_pending oauth_codes oauth_access oauth_refresh oauth_feedback-rate oauth_ring-visitor-rate oauth_ring-input oauth_submit-keys; do
     gcloud firestore fields ttls update expires_at --project PROJECT \
       --collection-group=$c --enable-ttl
   done
   ```

4. Index exemptions: for every `oauth_*` collection group, exempt
   `record` and `expires_at` from indexing
   (`gcloud firestore indexes fields update <field> --collection-group=<c>
   --disable-indexes`).
5. IAM: the service account gets `roles/datastore.user` on the project.
   The server finds the project and credentials through Application
   Default Credentials; no key file or env var.

Check: after a sign-in, `oauth_accounts` and `oauth_clients` hold
documents (the Firestore console's data view). Deploy the same image
again; the connector still works without signing in again.

### Sign-in allowlist

A deployment that is not for everyone (a test service) sets
`OBGL_SIGNIN_ALLOWLIST`. Then only listed accounts can finish signing in;
anyone else, after signing in at GitHub or Google, gets an "invite only"
page that shows their account id, and no account record is made for
them. The check runs at every sign-in (the connector's and the browser
table's: both go through `/login`) and at every refresh-token exchange,
so removing an account ends its connector session within the access
token's hour. Program tokens it already made and its table session are
not ended: delete the account ("Deleting an account") for that.

The list is the Firestore document `oauth_signin-allowlist/list` with one
field, `record`, of type **string**, holding JSON:
`{"accounts":{}}` (empty: nobody), or
`{"accounts":{"github:<numeric user id>":"<login>"}}` with one entry per
account. That is the whole document; it can be typed in the Firestore
console as is. A GitHub account is matched by its numeric id; the name is
only shown. It is read at every check, so a change takes effect at the
next sign-in or refresh, with no deploy or restart. It fails closed: with the setting on,
a missing, unreadable or malformed list refuses every sign-in ("Sign-in
is unavailable", 503), and an empty list lets nobody in.
`/version` reports `"signin_allowlist": true` when the setting is on, and
the sign-in page says "Invite only": `deploy/local/smoke.py --allowlist on`
checks the first after a deploy (`--allowlist off` on a deploy that must
stay open).

Edit the list with `deploy/cloudrun/allowlist.py` (a dry run unless
`--write`), with the project's credentials:

```
python3 deploy/cloudrun/allowlist.py --project PROJECT init --write            # seed an empty list (before the first deploy that sets the setting)
python3 deploy/cloudrun/allowlist.py --project PROJECT add github LOGIN --write # looks the login up for its numeric id
python3 deploy/cloudrun/allowlist.py --project PROJECT add google:SUB NAME --write  # the id the invite-only page showed
python3 deploy/cloudrun/allowlist.py --project PROJECT remove github:ID --write
python3 deploy/cloudrun/allowlist.py --project PROJECT show
```

### Deleting an account

A person asks by email (the address in docs/PRIVACY.md); the operator, with
the project's credentials, deletes. The account id is `<provider>:<id>`:
`github:<numeric user id>`, `google:<sub>`, or, from before guest sign-in was dropped, `guest:<random>`. We hold
no email, so find it in the Firestore console's data view: open
`oauth_accounts`; each document's id is the account id and its `record`
field holds the provider and display name. A leftover guest account cannot be
matched to a person (its display name is "Guest"): delete one only by id,
if the person can supply it.

An account's data, and where it lives (every collection is `oauth_<kind>`,
document fields `record` and, on some, `expires_at`):

| collection | document id | how to find the account's documents |
|---|---|---|
| `oauth_accounts` | the account id | by id |
| `oauth_account-tables` | the account id | by id. Its `sessions` list holds only the newest 20 session ids; do not use it to find them all |
| `oauth_table-sessions` | the table session id | every document whose `record.owner` is the account id: scan the collection (`record` is one unindexed JSON string) |
| `oauth_watch-tokens` | sha256 of the session's `record.watch` | computed from each session found above that has a `watch` (sessions from before one table per login) |
| `oauth_account-programs` | the account id | by id |
| `oauth_program-tokens` | sha256 of the token (not reversible) | scan for `record.account` equal to the account id |
| `oauth_program-usage` | the token's id | scan for `record.account` equal to the account id |
| `oauth_account-bots` | the account id | by id |
| `oauth_bot-submissions` | the submission id | scan for `record.account` equal to the account id |
| `oauth_access`, `oauth_refresh`, `oauth_codes` | sha256 of the token (not reversible) | scan each for `record.subject` equal to the account id |
| `oauth_account-sessions` | the account id | by id |
| `oauth_credits-reward` | the account id | by id: the day its daily reward was last given |
| `oauth_credits` | the account id | by id: its compute credits' balance. Delete it last, after the sessions |
| `oauth_sessions`, `oauth_session-secrets` | the session id | scan each for `record.owner` equal to the account id |
| `oauth_live-tables` | the account id | by id: its table at the six-seat ring table, as last kept (the snapshot holds the table's seat codes, raw) |
| `oauth_live-seats` | sha256 of a seat code (not reversible) | scan for `record.account` equal to the account id |

`oauth_clients`, `oauth_pending` and `oauth_finalize-queue` hold no account id and are left alone.

`deploy/cloudrun/delete_account.py` does the scans and the deletes (it
needs `google-cloud-firestore`, as in `mcp/requirements.txt`, and
Application Default Credentials for the project). It is a dry run unless
given `--delete`:

```sh
python deploy/cloudrun/delete_account.py github:12345 --project PROJECT            # lists
python deploy/cloudrun/delete_account.py github:12345 --project PROJECT --delete   # deletes
```

It prints one `collection/document` line per document and exits 1 if
there is no account record. Delete, then check that the dry run now
exits 1 with "no account record". The person's still-valid tokens stop
working at once (their records are gone), except a program token, which
the running server remembers for up to a minute (`mcp/programs.py`,
`CACHE_TTL`). A running server also keeps the account's table session id
until it restarts, so restart it after a deletion; signing in again with GitHub or Google makes a new, empty
account under the same id.

The account's submitted bots' files are in Cloud Storage, not Firestore:
the script prints the `gcloud storage rm` that removes them
(`BOT-STORAGE.md`, "Deleting an account"); run it too.

Its sessions' hand logs are in the hand-log bucket, under
`sessions/<session id>/`: the script prints the `gcloud storage rm -r` that
removes them, one prefix per session it found (`--hands-bucket`, or
`OBGL_SESSION_HANDS_BUCKET`); run it too. The bucket's lifecycle rule
would delete them after 14 days anyway; a deletion asked for should not
wait for it.

Cloud Run's request logs are Google's, kept for its default retention.

### Feedback

The Feedback button in the league's header, and the Feedback link at the
foot of the pages without the header (the landing page, the docs, the
news), send what someone types, with the page's address and the
signed-in account (or none), to `POST /table/site/api/feedback`
(`mcp/feedback.py`). It lands in `oauth_feedback`, one document each;
nothing is emailed or posted anywhere. Rates per hour live in
`oauth_feedback-rate` and expire with their hour (the TTL policy above):
an account 10, an address without an account 3 (kept only as its
sha256), everyone without an account together 30. So about ten
addresses sending 3 each stop anonymous feedback for the rest of that
hour; signed-in feedback goes on. A rate record stops counting at its
hour's end and Firestore's TTL deletes it later (usually within a day),
once the policy above is on: an existing deployment must add it. The
sender's address is the last `X-Forwarded-For` entry, the one Cloud
Run's front end adds; behind another proxy every anonymous sender would
share that proxy's address. Every JSON request body is refused past
64 KiB (413) before it is parsed (`BODY_MAX`, `mcp/account_web.py`).

To see what came in, with ADC for `PROJECT`:

    python3 deploy/cloudrun/feedback.py --project PROJECT            # how many in the last day, per day: no text
    python3 deploy/cloudrun/feedback.py --project PROJECT --days 7 --text   # and what each says

`delete_account.py` lists and deletes an account's feedback with the rest
of its records; anonymous feedback names no one and stays.

### Check

```sh
B=https://obgl.truemirrorgames.com
curl -fsS $B/.well-known/oauth-authorization-server   # issuer $B, endpoints under $B
curl -fsS $B/.well-known/oauth-protected-resource/mcp # resource $B/mcp
curl -s -o /dev/null -w '%{http_code}\n' -X POST $B/mcp  # 401
# The sign-in page through the OAuth flow (no guest option, CSP, consent links,
# Cancel; registers one client with a loopback redirect URI). The signed-in
# steps (initialize and the tools, the account's pages and program token)
# need a person's account, so smoke skips them against a real deployment:
python deploy/local/smoke.py --url $B --repo . --sha <deployed sha> --require oauth,version,docs,account
```

Against a revision deployed with `--no-traffic --tag cand`, set `B` to
the tagged URL and add `--stay-on-base --docs-origin <the service's public URL>`
to the smoke command: its docs name the service's public URL, not the tagged one
(`https://obgl.truemirrorgames.com` for the league, staging's own URL for staging). The
revision's issuer is still `https://obgl.truemirrorgames.com` (the
metadata lines show it); the flag keeps the account check's sign-in
redirects on `$B`, so every request reaches the revision under test.

Then a person, in claude.ai with a fresh account: add the connector, take
the OAuth option, sign in with GitHub, then with Google; each plays a hand. Deploy the same image again; the connector
still works without signing in again.

## Account pages

With "OAuth" on, the server serves the site's sign-in, header and Your
bots (`mcp/account_web.py`) under `/table/`, where the SDK and coaches'
programs call them: the account's one program token
(`Authorization: Bearer obgl_pt_...`, made, regenerated and revoked on
Your bots; 20 requests a second) and the bot submissions. `/table/`
itself is where sign-in lands, and sends a browser on to its sessions (or
Your bots). The heads-up table has closed: an old `/table/watch/<token>`
link goes to `/table/`, and its API (`/table/api/state`, `act`, `next`,
`new`) answers 410; `/table/api/info` stays, and says who a program
token signs in as. The site signs in through the same OAuth server, as
its own client (redirect `<OBGL_PUBLIC_URL>/table/signin/callback`,
registered by the server at start). Its sign-in cookies are the whole
site's (`Path=/`), so every page can know who is signed in, and `Secure`
when `OBGL_PUBLIC_URL` is https. Nothing to create or set beyond "OAuth".
Each program token's rate bucket and lookup are in the instance's memory.

Check: the `account` check of `deploy/local/smoke.py` signs in at
`/table/`, reads `/table/api/info`, and makes (by regenerating), uses and
revokes the account's program token. It needs a server wired to a test
IdP (`--sign-in github`, as in `mcp/test_smoke.py`), so against a real
deployment a person does it: sign in, make (or regenerate) the token on
Your bots, read `/table/api/info` with it (the answer names the account),
then revoke it.

## Ring table service (obgl-ring)

The six-seat ring table (`poker/arena/cmd/ringtable`) is a Cloud Run
service of its own, `obgl-ring`, from the site's image: with
`OBGL_SERVICE=ring` the entrypoint execs the ring table on `$PORT`, and no
MCP server. The site serves the table at `/table/ring/`, each account's
own (and a visitor's, signed out), calling the service at `OBGL_RING_URL`;
without `OBGL_RING_URL`, `/table/ring/` is not served. The site starts no
ring table of its own.

Its pool is `OBGL_RING_BOTS`, space-separated `Name=module.wasm@datadir`
entries; by default six bots, Bass, Perch, Piranha, Sturgeon, Archerfish
and Stickleback, all built into the image as ring modules under
`./arena/ring/`. The session pool (`session-pool.json`) is five of them,
all but Perch: one for each defender's chair, so every session table seats
all five. A watch table seats each of the six once, in an order its seed
shuffles; a table someone plays at seats five of them. A bot that goes bust
or stops is replaced by a draw from the pool's bots not at that table, so no
table seats a bot twice while another is free, unless the owner names one
already there. A table's memory is then about the sum of its six bots'
(Sturgeon's blueprint is by far the largest), not a bound: while one bot's
sandbox closes and its replacement starts, both are held. Piranha's
weights and Sturgeon's blueprint are not published; they are staged with
the other bot data (Bot data, above), and the build checks them against
`ring-data.sha256` and fails on anything else. A bot whose data directory is missing stops the ring table server at
start, and with it the service's container. A data
file missing from the directory fails that bot's load at each table
instead: it stands up before its first hand, and a bot drawn from the
others in the pool takes the chair.
The image build checks the data's sha256 and runs `botcheck` on one ring
module (Archerfish), but plays no ring table: the ring modules are first
played when the service's container starts.
The build does compile the ring modules to machine code (`ringtable
precompile`, into `./arena/ring/native/`, one file per module sha), and the
entrypoint starts the ring table with `-native ./arena/ring/native`, so it
loads its pool in milliseconds; compiling the two modules at start took
about 15 s of a cold start on one vCPU. The session job loads the same
files (`OBGL_SESSION_NATIVE`, set in the image): a module it fetches whose
sha has a file there (a house bot of the session pool) loads from it.
A coach's bot never loads the image's files, even one byte for byte a
house module. It loads from the machine code the league made of its own
module when it checked it: the finalize step runs `botcheck -precompile`
on every six-seat module it files, and keeps the result beside the module
in the bots' bucket, as `bots/<account>/<sha256>.native`. No upload can
write there. A session started for that version names the file in its plan
message (`native`), and the job loads the coach's bot from it. A version
whose module has no such file (filed before this, or the compile failed,
which the finalize log says) is compiled from its wasm. After a wasmtime
upgrade, a file made by the older wasmtime is not used (the bot compiles)
until the module is submitted again, which makes it anew. Session jobs
must be deployed before the service and the session worker: the messages
those send carry a `native` field older jobs refuse. The ring table's log says, for
each bot, `precompiled` or `compiled`; the session job's `bot` line says
`precompiled` and `artifact` (`image`, `league` or `none`: which file it
was given), with when the bot's fetch started, when its files were
down and when it was loaded. `compiled` for a module that has a file there
comes with a line saying why the file was not used, with the file's
header and this binary's wasmtime and target (made by another wasmtime or
for another target, or changed): the start is then that much slower, and nothing else
differs.
Every hand is played inside the request that
asks for it (`api/next`), so the table needs no CPU between requests. A seat gains 100 million fuel a decision, banked, with the
arena's ceiling for any one decision; pilot1, the neural player the table
seated before the fish, used about 90 million.

Each open table holds up to six wasm instances: measured outside a container,
the ring table server's peak resident memory was about 0.9 GB with four
tables open from the pool of then (the animals and pilot1, before the
fish) and 1.3 GB with four tables of six pilot1s (about 50 MB an
instance); not yet measured with the fish. A table closes after 30
minutes unasked; the site keeps it (below), and opens it again when it is
next asked for.

### The service

The entrypoint runs the ring table with `-snapshots` and the image's pool
and precompiled modules. The service holds no credentials: its account,
`obgl-ring@`, is granted nothing. Its one caller is the site, which keeps
each table's snapshot (and takes it off every answer), and which gives,
for a coach's version, short-lived signed URLs to its files: the service
brings them down over https, checks the module and data against their shas
before compiling anything, and compiles a table's distinct modules at once
(`poker/arena/cmd/ringtable/API.md`, "Coaches' versions"). The files go to
the container's own disk, which is memory on Cloud Run.

`OBGL_RING_TABLES` caps the tables it holds (2 by default); a full service
answers 503 `{"busy": true}` rather than close a table in use.
`OBGL_RING_MEMORY` (bytes, unset: no limit) caps what the seats of all its
tables hold: each bot holds its whole limit from its start to its close
(a pool bot's, half again the peak `OBGL_RING_PEAKS` gives it, `Name=bytes`,
space-separated, or a seat's whole limit without one; a coach's version's,
twice its measured peak, at least 256 MiB), waiting for a chair or sitting
in one, and each table holds one spare, the largest pool bot's limit, for
the bot that replaces one that stopped when the service has no room for
it. The spare holds one bot at a time: a second replacement at that table
while the first holds it and the service is still full ends the table with
an error. A person or an agent holds none. The
count leaves out the files and the compiled modules, so the cap is set
below the instance's memory. A version's files are kept on disk while a
seat holds it: the last seat to let go of it (it stood up, or its table
ended) deletes them, and a version seated again comes down again. A
compiled module (compiled here, or from the league's artifact: two of one
version can be held) that no seat holds is kept, ready to seat again,
among the last `OBGL_RING_READY` let go (32 by default); past those, the
least recently let go is dropped, and compiled again if seated again. A compiled module
holds about 17 MiB for a 7 MB Go module, so 32 kept ready hold about
0.55 GiB beside what the seated ones hold. Neither cap above is set until
the service's peaks are measured on staging.

The service runs with `MALLOC_ARENA_MAX=1`. Compiling a module frees
most of what the compile used, but with glibc's usual several malloc
arenas the process keeps those pages: in a loop of 30 compiles of one
module, with nothing else running, RSS went from about 360 MB to
1,200 MB whether each module was closed or left to the garbage
collector, and stayed near 325 MB with one arena. That is measured on
the compile loop only: after the cut-over, measure the service's RSS
over a day of seat changes and its time per hand with one arena, which
can slow allocation when bots on several tables play at once. setup.sh
sets it when it makes the service; an `obgl-ring` made before needs it
added once (`gcloud run services update obgl-ring --update-env-vars
MALLOC_ARENA_MAX=1`), and it then stays with each new image. The service must have no caller but the site: it runs
the league's precompiled artifact of a version as the site gives it.

Setup (`deploy/staging/setup.sh --image=IMAGE` makes it once, on staging):
- the account `obgl-ring@`, with no roles;
- the service from the image, as that account, `OBGL_SERVICE=ring` and
  `MALLOC_ARENA_MAX=1` (above),
  `--no-allow-unauthenticated` with ingress all (the site calls it over
  the internet with an ID token; anything else gets 403), min 0 and max 2
  instances, 4 GiB and 2 vCPU, session affinity, and a request timeout of
  90 s, the time the site waits for a ring call (a cold instance, then a
  restore there); the site's own request timeout must be no shorter;
- `roles/run.invoker` on it for the site's account, `obgl-run@`, alone;
  setup.sh stops (exit 4) when obgl-ring's own policy holds any other
  grant, as it only adds grants. Grants made on the project reach every
  service and are not checked there: look before pointing the site at it;
- `roles/iam.serviceAccountTokenCreator` for `obgl-run@` on itself, and
  the IAM Service Account Credentials API, for the signed URLs (below);
- TTL policies on `expires_at` for `oauth_ring-visitor-rate` (visitors'
  new tables, per address) and `oauth_ring-input` (each owner's last
  input, for idle).

Then the site's service gets `OBGL_RING_URL` and `OBGL_RING_AUDIENCE`, both
the service's URL. A release deploys the image to `obgl-ring` first, then
to the site. Rolling the site back to an image from before the ring table
service brings back the ring table inside its own container, which keeps
no tables (`oauth_live-tables` is left as it is); `obgl-ring` can stay up
unused. That older image starts its ring table only with `OBGL_RING=1`, so
keep `OBGL_RING=1` in the site's env: this image ignores it, and a
rollback needs it.

### The site keeps each table

The site, not the ring table service, keeps each account's table
(`mcp/live_tables.py`). Each answer that changed a table carries its
snapshot, which the site takes off before anything goes on to a page or an
agent and keeps in `oauth_live-tables/<account>`; each seat code at the
table gets a record in `oauth_live-seats`, keyed by the code's sha256, that
names the account. When the service answers that it has no such table (a
new instance, another one, one that let it go), the site restores the kept
snapshot there (`api/restore`) and asks again. Of two copies of one table
on two instances, a change to the one not kept is not kept: the site drops
that copy (`api/drop`, naming the copy) and makes the change again on the
kept table. A snapshot the site refuses is not kept either, and that change
is never answered as done: the site drops the copy and the caller is told
to try again. The
site keeps the service's session affinity cookie with each table and sends
it on that table's calls, so a table stays on its instance while the
instance is there.

What the site needs for it, beyond the service (`OBGL_RING_URL` naming it):

- `OBGL_RING_AUDIENCE`, the service's URL, when the service takes only
  callers with an ID token (`--no-allow-unauthenticated`, run.invoker held
  by the site's service account alone): the site sends a Google ID token
  for that audience from the metadata server on each call. Unset, it sends
  none (the local stack's ring table service, on this machine, needs none).
- For a coach's version, signed URLs to its files (V4, 10 minutes), signed
  through the IAM API as the site's service account, since Cloud Run has no
  key file: the IAM Service Account Credentials API
  (`iamcredentials.googleapis.com`) enabled in the project, and the site's
  service account granted `roles/iam.serviceAccountTokenCreator` on
  itself (for `iam.serviceAccounts.signBlob`). A URL reads only what that
  account may read: it already reads the bots' bucket. With bots kept in a
  directory (`OBGL_BOT_STORE=local:`, the local stack) the site signs URLs
  on itself instead (`/bots/files/`, HMAC'd with a key made at start,
  only while its public URL is this machine), for a ring table run with
  `-local-files`, which takes http from this machine; no image passes it,
  and the ring table refuses it where `K_SERVICE` is set.

## Docs: what the service serves

`mcp/server.py` (HTTP mode) serves the docs from the files copied into
the image (`README.md` and `docs/`, see the Dockerfile) three ways, so
a client that cannot reach GitHub still learns to play:

- `GET /` a one-paragraph landing page with links; `GET /docs/` an index.
- `GET /docs/README.md`, `/docs/AGENTS.md`, `/docs/WAYS-TO-PLAY.md`,
  `/docs/PRIVACY.md`, `/docs/TERMS.md`, `Content-Type: text/markdown`, the
  repo files' text with the league's address
  (`https://obgl.truemirrorgames.com`) replaced by this server's public
  URL, so staging's docs send their readers to staging.
- `GET /docs/privacy` and `/docs/terms`: the Privacy Policy and Terms of
  Service as HTML pages (`text/html`), rendered from `docs/PRIVACY.md` and
  `docs/TERMS.md` by `mcp/markdown_lite.py`. These are the URLs for the
  sign-in providers' consent screens.
- `GET /docs/readme`, `/docs/coding-agent` and `/docs/sdk`: the docs a
  person reads, as HTML pages rendered the same way, each opening with
  this server's address for the document, to give to their AI.
- `GET /docs/connect`: the Claude connector setup guide, with this server's
  connector URL, five screenshots and the copy script served under `/docs/connect/`.
- MCP tool `docs(name)` with name `readme`, `agents`, `ways-to-play`,
  `privacy`, `terms` or `rules`; the server instructions tell the agent to call `docs('agents')`
  first.

None of it touches the ring table, so it also works while that is down.

## No coach's code near the store

A coach's module runs in three places, each as an account that must
reach no store: the check job (`obgl-check`), the session jobs
(`obgl-session`) and the ring table service (`obgl-ring`). Neither the
service, the session worker nor the finalize job runs one: the tests
check that on every change (`mcp/test_no_coach_code.py`,
`mcp/test_check_job.py`). On a deployed project, after every release that
changes a job or service's account, IAM or command, and before the
service takes traffic, check the project itself:

0. **No older finalize execution is running** ("The check job and the
   finalize job" in "Build and deploy"). Until none is, stop here: nothing below can show
   isolation.
1. **Who can reach the store, from IAM.** List every identity that can
   get, list, create, update or delete documents (the five asks the live
   probe makes), inherited and conditional grants and groups included:

       gcloud asset analyze-iam-policy --project PROJECT \
           --full-resource-name=//firestore.googleapis.com/projects/PROJECT/databases/(default) \
           --permissions=datastore.entities.get,datastore.entities.list,datastore.entities.create,datastore.entities.update,datastore.entities.delete \
           --expand-groups --expand-roles

   None of `obgl-check@`, `obgl-session@` and `obgl-ring@` may appear.
   Then list every service and job with its account and command
   (`gcloud run services list`, `gcloud run jobs list`, and `describe` on
   each). Anything that runs a coach's module (any command but the
   service's, the worker's and `finalize.py run`) must run as one of the
   three. A service or job you can't place stops the release.
2. **The store refuses each of them, live.** For each of the three
   accounts, create a job from the release's image that runs as it and
   runs `mcp/store_probe.py`, execute it once and read its log, then
   delete the job:

       gcloud run jobs create obgl-store-probe --project PROJECT --region REGION \
           --image IMAGE --service-account ACCOUNT@PROJECT.iam.gserviceaccount.com \
           --command python --args ./mcp/store_probe.py --max-retries 0 \
           --set-env-vars GOOGLE_CLOUD_PROJECT=PROJECT,OBGL_AUTH_STORE=
       gcloud run jobs execute obgl-store-probe --project PROJECT --region REGION --wait
       gcloud run jobs delete obgl-store-probe --project PROJECT --region REGION

   The probe asks Firestore, with the job's own token from the metadata
   server (as any code in the job could), to get, list, create, update
   and delete documents, each in its own collection `oauth_store-probe`,
   which holds no league record. It succeeds only if every ask answers
   403 with PERMISSION_DENIED; a 403 for a project with Firestore off
   (SERVICE_DISABLED) fails it. Its log prints the project it probed
   (check it is PROJECT) and each ask's status and reason, never a body. Any other
   answer stops the release; a create or update that went through leaves
   `oauth_store-probe/canary`: delete it.

Keep each output with the release's record.

## Post-deploy check

Run from a checkout at the deployed sha. (`python -m pytest
mcp/test_docs.py mcp/test_version.py` covers 1 and 2 against a local
server.)

1. The service runs the sha you deployed:

   ```sh
   B=https://obgl.truemirrorgames.com
   curl -fsS "$B/version"    # {"sha":"<the deployed sha>"}
   ```

2. The docs match that sha, byte for byte:

   ```sh
   for f in README.md docs/AGENTS.md docs/WAYS-TO-PLAY.md docs/PRIVACY.md docs/TERMS.md; do
     curl -fsS "$B/docs/$(basename $f)" | cmp - "$f" && echo "ok $f"
   done
   curl -fsSI "$B/docs/AGENTS.md" | grep -i '^content-type: text/markdown'
   curl -fsS "$B/" | grep -c 'href="/docs/"'
   curl -fsSI "$B/docs/privacy" | grep -i '^content-type: text/html'
   curl -fsSI "$B/docs/terms" | grep -i '^content-type: text/html'
   ```

3. The connector answers: run `deploy/local/smoke.py` as in "OAuth",
   "Check" for the sign-in page; then a person, signed in at claude.ai, has
   Claude call `docs` with each of the names its description lists, then with `nope` (expect an
   error result that lists the valid names).

4. A person, in claude.ai: in a brand-new chat with web search and
   fetch turned off and only the Open Bot Gaming League connector enabled, paste no URL
   and ask: "How do you play poker with this connector? Then play
   one hand." Pass when the chat (a) answers from the connector (it
   calls `docs('agents')`), with no github.com fetch in its tool log,
   (b) states the rules correctly (six seats, blinds 50/100, a 200 bb
   buy-in, stacks that carry from hand to hand up to 400 bb, any bet
   size from the minimum raise to all-in), and (c) completes a hand at
   the six-seat table. Repeat once with web access on and the prompt "Read
   https://obgl.truemirrorgames.com/docs/AGENTS.md and play".

## Tests

- `poker/engine`: `go build ./...` and `go test ./...`
  (`poker/engine/README.md`).
- `mcp/`: `python -m pytest mcp/ -q` (`mcp/README.md`; the Firestore
  cases skip without `FIRESTORE_EMULATOR_HOST`; `mcp/test_oauth_store.py` says how to start
  the emulator).
- The whole image tree at a sha, without Docker: `deploy/local/README.md`.
