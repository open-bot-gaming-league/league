# The session worker

A private Cloud Run service of its own, run from the same image as the web
server, with a different command. It takes the session runner's records from Pub/Sub
and files them: `mcp/session_worker.py`. The web server stays the web server;
the worker scales separately and costs nothing idle
(min instances 0).

What it does: the validating subscriber (POST /validate), which files each
session's tables and, once it closes, its result and after-action boards;
and the sweep (POST /sweep, mcp/session_sweep.py), called by hand, which
steps each open session and gives up one that never closes. POST /dead
stays only until its subscription is deleted (below): it takes a
delivery and logs it, and does nothing else.

## The cloud resources it needs

1. **Service** `obgl-session-worker` (staging first):
   - image: the server's image at the same sha;
   - command `python`, args `./mcp/session_worker.py`;
   - **no unauthenticated access** (`--no-allow-unauthenticated`); ingress `internal` if a Pub/Sub push in the project reaches an internal service (to confirm at setup), else `all`;
   - min instances 0, max instances small (e.g. 3); concurrency 8; 1 vCPU, 512 MiB to start;
   - env:
     - `OBGL_AUTH_STORE=firestore`, `GOOGLE_CLOUD_PROJECT`;
     - `OBGL_SESSION_HANDS_BUCKET=<the hand-log bucket>`, the bucket with the 14-day lifecycle rule and a 7-day soft-delete retention (docs/PRIVACY.md: deleted about 14 days after the session, recoverable by us for 7 days after deletion; the lifecycle rule's deletion runs some time after the age is reached, so there is no fixed maximum from creation);
     - `OBGL_SESSION_RUN_BUCKET` and `OBGL_SESSION_WAVES`, as on the web server (below, "Sessions, run in waves").

   The worker refuses to start with a durable store and no bucket, or without waves, or with `OBGL_SESSION_JOB` set (no session job is started any more).
2. **Service account** `session-worker`:
   - Firestore read/write (`roles/datastore.user`);
   - `roles/storage.objectCreator` + `roles/storage.objectViewer` on the hand-log bucket only.

   - the run bucket and wave jobs' roles listed under "Sessions, run in waves".

   Nothing else: no Pub/Sub publish.
3. **Push subscription** `session-records-validate` on topic `session-records`:
   - push endpoint `https://<worker url>/validate`, with an OIDC token for a push service account that holds `roles/run.invoker` on this service only;
   - ack deadline 60 s; retry policy with exponential backoff (10 s to 600 s);
   - a dead-letter topic with max delivery attempts ~20.

4. **The sweep** is run by hand only, not on a schedule. Call `POST https://<worker url>/sweep` with no body and an OIDC token for an account holding `roles/run.invoker` on this service. It answers 200 with `{"given_up": n, "closed": n, "finished": n, "ticked": n}`; a 500 may leave partial progress (sessions handled before the failure stay handled), and the next call sweeps the current state.

   Look first: `POST https://<worker url>/sweep?dry_run=1` does nothing and answers what a sweep would do now, `{"dry_run": true, "sessions": [{"session", "action", "quiet_s"}, ...]}`, action `close` (done, failed or gone: a session that finishes drops itself from the sweep's list, so these are the ones whose drop failed, ones finished before sessions dropped themselves, or ones gone), `tick` (an open session's step) or `give_up` (an open session long past every wave's deadline, or one queued before waves, quiet for 10 minutes: no job plays it now). For example:

       curl -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token)" "https://<worker url>/sweep?dry_run=1"

   Only accounts holding `roles/run.invoker` on this service can call it: the service is private (step 1), and the worker has no check of its own (see "Why no OIDC check in the code"). The post-deploy smoke checks this on **every deploy of the worker**: a call with no token must be refused before it reaches the container,

       curl -s -o /dev/null -w '%{http_code}' -X POST "https://<worker url>/sweep?dry_run=1"    # must print 401 or 403

   A 2xx means the service is open to the public: roll back.
5. **The web server** reads the sessions back (mcp/session_store.py):
   - env `OBGL_SESSION_HANDS_BUCKET=<the hand-log bucket>` on the server, which turns the session pages on, read from the store and that bucket (do not also set `OBGL_SESSIONS_DIR`: the server refuses both);
   - its service account gains `roles/storage.objectViewer` on the hand-log bucket only: the pages build a playing session's boards from its chunks, and the owner downloads its hand logs through the server.

## Sessions, run in waves

The worker files what the wave jobs play. With `OBGL_SESSION_RUN_BUCKET`
and `OBGL_SESSION_WAVES` set (on the web server, the finalize job and the
worker), sessions are queued: the scheduler (`mcp/session_scheduler.py`)
decides how many tables each plays, and the tables run in waves, each one
execution of one size class's job (`mcp/session_run.py`). Unset, no
session is queued. The settings of the path before waves are refused:
the queue (on the web server and the finalize job) will not start with
`OBGL_SESSION_PLANS_TOPIC` or `OBGL_SESSION_JOB` set, and the worker will
not start with `OBGL_SESSION_JOB` set (it never read the plans topic).
Each class's job is the same but for its vCPU and memory; write
them all with

    python mcp/session_jobs.py --image IMAGE --project PROJECT [--bucket BUCKET] --out DIR

and `gcloud run jobs replace DIR/obgl-session-<class>.yaml` for each.
They need:

1. **The run bucket** (`OBGL_SESSION_RUN_BUCKET`, default name
   `<project>-session-run`): uniform access, soft delete off, a lifecycle
   rule deleting each object a day after it is made; nothing in the code
   deletes from it. Per session: `sessions/<id>/request.json` and
   `sessions/<id>/secret` (written by the web server) and
   `sessions/<id>/stop` (written by the worker).
2. **The jobs' account** `obgl-session`: `roles/storage.objectViewer` on the
   run bucket and on the bots' bucket (BOT-STORAGE.md, to fetch each
   seat's module and data), and `roles/pubsub.publisher` on
   `session-records` only. No `parallelism` on the jobs (an execution can't
   override it), so a wave's tasks all run at once; no retries (a task
   that dies has its tables replaced under new numbers).
3. **The web server** (it files each session and starts its first wave),
   **the finalize job** (the same, for the session each six-seat
   submission plays: BOT-STORAGE.md) and **the worker** (it steps each session on its tables' records, and
   starts waves and writes a session's stop marker): `OBGL_SESSION_RUN_BUCKET`,
   `OBGL_SESSION_WAVES=projects/<p>/locations/<r>`; each account
   `roles/storage.objectCreator` on the run bucket, and, on each class's
   job, `run.jobs.runWithOverrides` and `run.executions.get`.
4. **The sweep** (`POST /sweep`, as above) takes a step for each open
   session when called by hand. A session
   whose tables never send anything is stopped by it, and one whose last
   wave ended with tables not complete is closed by it once their last
   messages could have arrived (`session_open.DELIVERY_GRACE`).
5. **The web server** also needs the bots in their bucket
   (`OBGL_BOT_STORE=gcs:<bucket>`, BOT-STORAGE.md) and the session pages
   (`OBGL_SESSION_HANDS_BUCKET`, above): it refuses to start a queue
   without them.
6. **The house pool**, the defenders a session draws from: the image's
   `/app/session-pool.json` (`OBGL_SESSION_POOL`, set by the image), with
   each bot's measured memory peak. Its files go in the bots' bucket under
   `house/<sha256>`, where the wave jobs fetch them. Run this from the image
   (or a tree of it) to list them:

       OBGL_BOT_STORE=gcs:<bucket> python mcp/session_start.py pool

   It prints one `<file> gs://<bucket>/house/<sha256>` line per file.
   Copy each file there for each new image. The names are content
   shas, so a file already there is the same file.

   A Beginner version's sessions draw only from the house pool. A
   Practice or League version's sessions (the Lightweight pool) also
   draw coaches' League versions of the last week
   (`mcp/division_pool.py`), seated before the house bots, which fill
   the chairs left. **No two bots of one coach sit at a session's
   table**, in every division: a table seats at most one version of each
   coach, and none of the challenger's coach (`session.DrawLeague`;
   `sessionplan` refuses a plan that would). The live ring table is not a
   session table and may seat several bots of one coach.

A wave's execution sets `OBGL_SESSION_ID`, `OBGL_SESSION_FIRST`,
`OBGL_SESSION_TABLES`, `OBGL_SESSION_PER_TASK`, `OBGL_SESSION_DEADLINE` and
`OBGL_SESSION_MEMORY` (reservations raised since the plan, for a bot that
outgrew its seat) on its tasks, with its task count and timeout (sessionjob's `main.go`
says what each is).

Every six-seat bot a coach submits plays a session, filed and paid for
in the transaction that files the version (mcp/bots.py). Coaches start
more for a version the league has with `POST /table/sessions/api/new` from the
signed-in browser, `POST /table/api/bots/sessions` from their program
(`go run ./sdk/cmd/bot submit` with no `-wasm`), or the `start_session`
tool from their agent (mcp/session_start.py). A bot must be built for six seats. A start
that gives a request key can be sent again safely: the same key from the
same account answers the session it started and charges nothing more,
and a start that failed keeps its key, so trying again takes a new one.
A start may give a size: 10,000 hands (the default, 100 credits) or
100,000 (900 credits). The bigger one runs more tables at once, within
the same time limits, and spends up to its price's budget.

## Answers it gives Pub/Sub

| Status | Meaning |
|---|---|
| 204 | Taken. It was filed, or it was a redelivery, or it was refused (logged as a warning `session message refused: ...`; delivering it again would not change it). A message for a session queued before waves is refused. |
| 500 | The store or bucket failed; redelivered. |
| 400 | Not a Pub/Sub push. |

## Why no OIDC check in the code

Cloud Run checks the push token before a request reaches the container, because the service is private and only the push account may invoke it. What the worker files is checked by each message's HMAC with its session's secret (session_wire.py), so who delivered a message never decides what is filed.

## Resources from before waves, to delete

Before waves, the server published each plan to a topic and started one
job to play it. Nothing uses these now; they are deleted once a release
without that path has served and no rollback past it is planned:

- the push subscription `sessions-plan-dead` (to the worker's `/dead`),
  and the plans' dead-letter topic it is on (`session-plans-dead`);
- the pull subscription `session-plans-job` and the topic `session-plans`;
- the job `obgl-session` (the one-plan job, not the size classes'
  `obgl-session-<class>` jobs);
- the grants on them: the server's publisher on `session-plans` and
  invoker on that job, the worker's invoker on that job, the jobs'
  account's subscriber on `session-plans-job`, and Pub/Sub's service
  agent's on the dead-letter topic and subscription.

Keep the account `obgl-session`, the `session-records` topic, its push
subscription `session-records-validate`, its dead-letter topic
`session-records-dead` and that topic's hold subscription
`session-records-dead-hold`: the wave jobs and the worker use them. Once `sessions-plan-dead` is gone, `/dead` goes from the worker.
