# BOT-STORAGE.md -- submitted bots' files in Cloud Storage

A coach submits a bot as one WebAssembly module (at most 64 MB) and a
folder of data files (less than 1 GiB in all: a seat holds a bot's memory
and its data together, 1 GiB): `go run ./sdk/cmd/bot submit`
(poker/engine/sdk/cmd/bot), against the submission API on the table's API
(`mcp/bot_web.py`; the rules are `mcp/bots.py`'s, the storage interface
`mcp/bot_files.py`'s). This is what the service and the finalize job need
to store and check those files in production.

## How uploads work

Cloud Run caps an HTTP/1 request at 32 MiB
(https://cloud.google.com/run/quotas), and no file passes through the
service: for each file, the server starts a Cloud Storage resumable upload
session itself, with its own credentials and the file's declared size, and
hands the client the session's address. The client PUTs the bytes there in
8 MiB chunks (a multiple of 256 KiB, as resumable uploads require) and
resumes from the session's offset after a failure, in the same run or a
later one (the session is kept with the submission).

A session's address is a bearer secret for that one object, for a week
(https://cloud.google.com/storage/docs/resumable-uploads): it is given
only to the account's program, over HTTPS. Nothing a client uploads is
used until it is checked: finalize queues the submission, and the
finalize job (Checking submissions) reads every new object back, checks
its size and sha256 against what the submission declared, and checks the
module (`botcheck`). Only then is a file moved from `uploads/` to `bots/`.
Each upload is read and moved as the object generation its size was
checked at: one written again meanwhile is not kept, and the submission
is rejected.

## Bucket

One bucket for submitted bots, `BOTS_BUCKET`: `PROJECT-bots`, made by
`deploy/staging/setup.sh`, and set in `finalize-job.yaml` and
`check-job.yaml` (`OBGL_BOT_STORE=gcs:PROJECT-bots`); the service's
deploy uses the same.

- **Location**: the service's region (`REGION`), Standard class.
- **Access**: uniform bucket-level access; public access prevention enforced.
  Nothing in it is public; the service and the job use their own identities.
- **Versioning**: off.
- **Soft delete**: off (`--soft-delete-duration=0`): a deleted file is gone
  at once.
- **Lifecycle**: delete objects with prefix `uploads/` older than 8 days
  (an open submission lasts 7 days).

Layout (keys are object names; `mcp/bot_files.py`):

    uploads/<account>/<submission>/<sha256>   as uploaded, not yet checked
    bots/<account>/<sha256>                   checked: what bots run
    bots/<account>/<sha256>.native            a module's machine code, made by the league (never uploaded)

Files are kept by sha256 per account: a coach's next version with the
same data uploads only its module, and no account can name another's files.

## Names

Each job and its account are named in its file only: `finalize-job.yaml`
(`FINALIZE_JOB`, its `metadata.name`; `FINALIZE_ACCOUNT`, its
`serviceAccountName`) and `check-job.yaml` (`CHECK_JOB`, `obgl-check`;
`CHECK_ACCOUNT`, `obgl-check`). The code finds them by environment
variables: the service, the finalize job (`OBGL_FINALIZE_JOB`); the
finalize job, the check job and its bucket (`OBGL_CHECK_JOB`,
`OBGL_CHECK_BUCKET`: `CHECKS_BUCKET`, `PROJECT-checks`, made by
`deploy/staging/setup.sh`). `SERVICE_ACCOUNT` is the service's
(CLOUDRUN.md).

## IAM

The service's account (`SERVICE_ACCOUNT`) gets `roles/storage.objectUser`
**on the bucket only**: it starts upload sessions (object create), looks
at objects' sizes, and deletes a replaced submission's uploads. There are
no signed URLs (no `iam.serviceAccountTokenCreator`). It gets
`roles/run.invoker` on `FINALIZE_JOB` (to start it).

The finalize job's account, `FINALIZE_ACCOUNT`, gets:

- `roles/storage.objectUser` on the bucket: it reads uploads back, copies
  them to `bots/` (rewrite) and deletes them, and keeps each module's
  machine code beside it (`bots/<account>/<sha256>.native`), as the check
  job made it;
- `roles/storage.objectViewer` on `CHECKS_BUCKET` (the check job's
  answers), and, on `CHECK_JOB`, `run.jobs.runWithOverrides` and
  `run.executions.get` (one execution per check, read until it ends);
- `roles/datastore.user` on the project (the submissions, the queue, the
  account's versions: Firestore);
- what the service has for sessions, since it files each version's
  session with the version (SESSION-WORKER.md, "Open sessions,
  run in waves", item 3): `roles/storage.objectCreator` on the run bucket
  (the session's run request and secret), and, on each class's session
  job, `run.jobs.runWithOverrides` and `run.executions.get` (its first
  wave). The job sets `OBGL_SESSION_RUN_BUCKET` and `OBGL_SESSION_WAVES`
  as the service does (`finalize-job.yaml`), and refuses to start without
  them: with a bucket for the bots and no sessions, every version would be
  filed free.

    gcloud run jobs add-iam-policy-binding FINALIZE_JOB --project PROJECT --region REGION \
        --member serviceAccount:SERVICE_ACCOUNT --role roles/run.invoker

The check job's account, `CHECK_ACCOUNT`, runs coaches' code and gets
nothing else: `roles/storage.objectViewer` on the bots' bucket (it reads
a submission's uploads at the generations the finalize job names, and the
account's earlier files) and `roles/storage.objectCreator` on
`CHECKS_BUCKET` (it writes each answer once; it can't overwrite or
delete). No project role: it can't reach the store. Nothing else may be
granted to it, or to any account a job or service that runs coaches' code
runs as (the check job, the session jobs, the ring table service): that
is what keeps a module that breaks out of its sandbox away from the
accounts (CLOUDRUN.md, "No coach's code near the store").

## Turning it on

The image already has the module check (`/app/arena/bin/botcheck`,
`OBGL_BOTCHECK`). The service's deploy sets:

    OBGL_BOT_STORE=gcs:BOTS_BUCKET
    OBGL_FINALIZE_JOB=projects/PROJECT/locations/REGION/jobs/FINALIZE_JOB

Without `OBGL_BOT_STORE` the submission routes answer 503: that is the
switch that keeps submissions off. Without `OBGL_FINALIZE_JOB` the service
checks submissions itself, between requests: that is for local runs only
(the local stack, tests), and the service refuses to start that way
anywhere else, because a check runs the coach's module and the service
holds the accounts' store. Only a development setup checks in the
service: bots kept locally (`OBGL_BOT_STORE=local:`) with a memory or
file store, or a Firestore emulator on this machine
(`FIRESTORE_EMULATOR_HOST` on loopback), and never on Cloud Run
(`K_SERVICE` or `CLOUD_RUN_JOB` set: there the account's token is a
metadata-server call away, whatever store the env names). In production the
service does no checking, and runs no coach's module at all; the finalize
job does the checking.

## Checking submissions

Finalize answers at once: the submission is queued to be checked
(`oauth_finalize-queue`, state `checking`), and `bot submit` asks after it
(`GET /table/api/bots/submissions/<id>`) until it is `finalized` (the
version, and its session queued and paid for) or `rejected` (why), for at most 15
minutes; then it says to look later with `bot status <id>`. The check is
the finalize job's (`finalize-job.yaml`, `python ./mcp/finalize.py run`):
1 vCPU and 4 GiB, scaled to zero between submissions. It checks the
queue's head under a 2-minute lease it renews every 40 s, one submission
at a time, and exits when the queue is empty.

The finalize job holds the store, so it runs no coach's code. It reads
every file back and checks sizes and sha256 itself; the module is checked
in the check job (`check-job.yaml`, `python ./mcp/check_job.py`), one
execution per check, which the finalize job starts and waits for, holding
its lease. The execution gets the check's request, a place in
`CHECKS_BUCKET` to answer (`checks/<submission>/<start>-<random>/`) and a
secret made for that check (its env). It runs every botcheck step below
and writes the native artifact and a verdict signed with that secret
(HMAC-SHA256). The finalize job takes the verdict only if the execution
succeeded, the MAC is its secret's, and the verdict names that
submission, start and place, is of a verdict's shape, and names the
native artifact found beside it. It reads at most 1 MiB of a verdict and
the size the verdict names of the native artifact (at most 256 MiB), so a
huge object written there cannot run it out of memory. Anything else is a check the league
could not finish, as a botcheck failure is: the start counts, and after 3
the submission is rejected. A module that breaks out of its sandbox there
holds only its own check's secret, so it can lie only about itself, and
every table still bounds it. A check job adds a cold start (unmeasured)
to each submission.

Every six-seat bot that passes is first asked whether its module fits
beside its data (`botcheck -data-bytes`, every bot, measured or not: it
compiles the module and compares the memory it starts with against what
its data leaves, running none of it; no data is staged, no ABI preflight
repeated, no table played). One
whose module starts with more memory than its data leaves it
(`session.TooLittleMemory`), which could start at no table, gets no
version: the submission is rejected. Passing the bound does not prove
the bot starts in play. That refusal has its own exit (3), so only an
affirmative comparison rejects a bot: if botcheck itself fails or times
out on this, nothing is filed: the start counts (`finalize.py`), the next one asks
again (not before 60 s: the queue's head is held that long, and the
runner draining the queue waits it out rather than exiting), and after three the submission is rejected with "the league
could not check whether its module fits beside its data: submit it
again" (no version, no charge), so a module that always breaks the
checker cannot hold the queue.

A six-seat bot that fits is also measured (`OBGL_BOTCHECK_HOUSE`, set by
the image): botcheck plays it 200 hands against the four animals, with
all the memory a table gives it (a seat holds a bot's memory and its data
together, 1 GiB, so 1 GiB less its data: `session.MemoryFor`) and its
data staged in a temporary folder, and the most memory it used is filed
with the version as `memory_bytes`. Its sessions reserve their memory
from that (`session.ChallengerReserve`). A bot with more than 128 MiB of
data is not run; one that stops, or whose measurement fails or times
out, is filed with `memory_unmeasured` and why, and its sessions reserve
all the seat leaves it beside its data. Each outcome is logged (`bot
memory measured`, `bot memory unmeasured`), so a log filter counts the
bots that fell back to the default. A bot that cannot play gets no
version: the submission is rejected (logged `refused at the check`).
That is one whose constructor returns an error there (such as a rules
bot whose rule file does not parse), each line of the bot's error a
problem, or one that catches a failed allocation and returns it as an
error; and one that stops near its memory limit, given all a table gives
it, saying it ran out of memory (Go's runtime writes "fatal error: out
of memory" when it cannot grow; the bot's own words, not verified:
`session.OutOfMemory`). Any other fault is not a refusal, a stop near the memory
cap that says nothing included: the arena counts that as a memory
fault, but it is only inferred. Its sessions hold a bot to the same
limit. A heads-up bot never gets this
far: the check refuses it before measuring, since nothing in the league
could seat it.

The check's memory, measured on the box: botcheck with a bot that keeps
all of a seat (the limits bot, 1,015 MiB of wasm memory) and the four
animals peaked at 1.49 GB resident; with a small bot (an animal, 5.5
MiB) at 0.52 GB. An earlier stress case, a 63 MB module (the cap is 64
MB) of generated code keeping 458 MiB with 128 MiB of data, peaked at
1.42 GB, so compiling a module that size costs about 0.4 GB more than a
small one. The worst case the limits allow is about that module keeping
all of its seat: about 2.0 GB for botcheck, plus up to 0.13 GB of data
on the in-memory disk and about 0.1 GB of the runner's Python, about 2.2
GB, past a 2 GiB job's 2.15 GB. That 2.2 GB is an estimate added up from
the measurements above, not a measured peak; the check job has 4 GiB (the most
1 vCPU takes), headroom over it. The neural
house bot, a 5.7 MB module using 43 MiB, measures at 0.54 GB.

The service starts an execution when it queues a submission, and again
when a coach's program asks after a submission still waiting that no
runner holds, if none was started in the last 2 minutes: a start that
failed, or a runner that died, is made up by the next ask. The longest
check (1 GiB read back at the 100 MB/s or more a single stream from Cloud
Storage should give, the check job's execution, at most 10 minutes and 2 for its start,
the copy to `bots/`) is under 15 minutes; the task's timeout is an hour, and the runner takes no new
submission after 40 minutes (`OBGL_FINALIZE_STOP_AFTER=2400`). A runner
stopped part way loses nothing: the next one checks the submission again,
and after 3 starts it is rejected as interrupted.

Create the jobs (IMAGE the service's image, the same tag), the check job first:

    gcloud run jobs replace deploy/cloudrun/check-job.yaml --project PROJECT --region REGION
    gcloud run jobs replace deploy/cloudrun/finalize-job.yaml --project PROJECT --region REGION

By hand, for a submission that waits:

    gcloud run jobs execute FINALIZE_JOB --project PROJECT --region REGION

How often an account submits is not limited: each version is filed with
its session, and the session's price is taken from the account's credits
in the same write. An account has one submission being checked
at a time. The one-open-submission rule is enforced under a lock in the
server's memory: it holds with one instance (`--max-instances 1`,
CLOUDRUN.md).

## Deleting an account

`delete_account.py` deletes the account's bot records (`oauth_account-bots`,
`oauth_bot-submissions`) with the rest, and prints the command for its
files (`--bots-bucket BOTS_BUCKET`, or `OBGL_BOTS_BUCKET`):

    gcloud storage rm -r gs://BOTS_BUCKET/bots/ACCOUNT/ gs://BOTS_BUCKET/uploads/ACCOUNT/

The league no longer plays ranked tables. What they stored in Firestore
is kept (three collections), and `delete_account.py` also deletes the
account's ranked tables (`oauth_ranked-tables`), their list
(`oauth_account-ranked`) and its badges (`oauth_account-badges`). The
league no longer writes a bucket of ranked tables' records, and
`delete_account.py` no longer handles one: a project that still has such
a bucket has it removed by hand.
