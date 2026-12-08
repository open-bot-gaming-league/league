# The session worker

A private Cloud Run service of its own, run from the same image as the web
server, with a different command. It takes the session runner's records from Pub/Sub
and files them: `mcp/session_worker.py`. The web server stays the web server;
the worker scales separately and costs nothing idle
(min instances 0).

What it does: the validating subscriber (POST /validate), which also files
each session's after-action boards; the plans' dead letter (POST /dead); and
the sweep (POST /sweep, mcp/session_sweep.py), called by hand, which
restarts a session left with nothing filed and gives it up after three
restarts.

## The cloud resources it needs

1. **Service** `obgl-session-worker` (staging first):
   - image: the server's image at the same sha;
   - command `python`, args `./mcp/session_worker.py`;
   - **no unauthenticated access** (`--no-allow-unauthenticated`); ingress `internal` if a Pub/Sub push in the project reaches an internal service (to confirm at setup), else `all`;
   - min instances 0, max instances small (e.g. 3); concurrency 8; 1 vCPU, 512 MiB to start;
   - env:
     - `OBGL_AUTH_STORE=firestore`, `GOOGLE_CLOUD_PROJECT`;
     - `OBGL_SESSION_HANDS_BUCKET=<the hand-log bucket>`, the bucket with the 14-day lifecycle rule and a 7-day soft-delete retention (docs/PRIVACY.md: deleted about 14 days after the session, recoverable by us for 7 days after deletion; the lifecycle rule's deletion runs some time after the age is reached, so there is no fixed maximum from creation);
     - `OBGL_SESSION_JOB=projects/<p>/locations/<r>/jobs/<session job>`, the job the sweep restarts.

   The worker refuses to start with a durable store and no bucket, or no session job.
2. **Service account** `session-worker`:
   - Firestore read/write (`roles/datastore.user`);
   - `roles/storage.objectCreator` + `roles/storage.objectViewer` on the hand-log bucket only.

   - `roles/run.invoker` on the session job only (to start it, as the server starts the ranked job), for the sweep's restarts.

   Nothing else: no Pub/Sub publish.
3. **Push subscription** `session-records-validate` on topic `session-records`:
   - push endpoint `https://<worker url>/validate`, with an OIDC token for a push service account that holds `roles/run.invoker` on this service only;
   - ack deadline 60 s; retry policy with exponential backoff (10 s to 600 s);
   - a dead-letter topic with max delivery attempts ~20. A result held for its tables' logs is answered 503 and redelivered until they are complete.
   - **A second push subscription** `sessions-plan-dead` on the plans' dead-letter topic (the session runner's plan subscription dead-letters a plan it gave up on): push endpoint `https://<worker url>/dead`, same push account. The worker marks that session failed and files what it played as partial boards.

4. **The sweep** is called by hand, not on a schedule: `POST https://<worker url>/sweep`, no body, with an OIDC token for an account holding `roles/run.invoker` on this service. It answers 200 with `{"restarted": n, "given_up": n, "closed": n, "finished": n}`; a 500 may leave partial progress (sessions handled before the failure stay handled), and the next call sweeps the current state.

   Look first: `POST https://<worker url>/sweep?dry_run=1` does nothing and answers what a sweep would do now, `{"dry_run": true, "sessions": [{"session", "action", "quiet_s", "restarts"}, ...]}`, action `close` (done, failed or gone), `restart` (nothing filed for 10 minutes) or `give_up` (still nothing after 3 restarts). For example:

       curl -X POST -H "Authorization: Bearer $(gcloud auth print-identity-token)" "https://<worker url>/sweep?dry_run=1"

   Only accounts holding `roles/run.invoker` on this service can call it: the service is private (step 1), and the worker has no check of its own (see "Why no OIDC check in the code"). The post-deploy smoke checks this on **every deploy of the worker**: a call with no token must be refused before it reaches the container,

       curl -s -o /dev/null -w '%{http_code}' -X POST "https://<worker url>/sweep?dry_run=1"    # must print 401 or 403

   A 2xx means the service is open to the public: roll back.
5. **The web server** reads the sessions back (mcp/session_store.py):
   - env `OBGL_SESSION_HANDS_BUCKET=<the hand-log bucket>` on the server, which turns the session pages on, read from the store and that bucket (do not also set `OBGL_SESSIONS_DIR`: the server refuses both);
   - its service account gains `roles/storage.objectViewer` on the hand-log bucket only: the pages build a playing session's boards from its chunks, and the owner downloads its hand logs through the server.

## The session job

The worker files what the session job plays. The job is `session-job.yaml`:
the server's image, command `/app/arena/bin/sessionjob`, one task per
execution, 8 GiB and 4 vCPU, no Cloud Run retries (a plan that is not
acked is delivered again by Pub/Sub), and a 900 s task timeout. It needs:

1. **Topic** `session-plans`, where the server publishes each plan, and
   **pull subscription** `session-plans-job` on it, for the job:
   - ack deadline 60 s (the job leases the plan while it plays, renewing
     at a third of `OBGL_SESSION_LEASE`);
   - a dead-letter policy: the plans' dead-letter topic (the worker's
     `sessions-plan-dead` subscription, above), max delivery attempts 5.
     Pub/Sub's own service agent needs publish on that topic and
     subscribe on this subscription, as dead-lettering requires.
2. **Service account** `obgl-session`, the job's:
   - `roles/pubsub.subscriber` on `session-plans-job` only;
   - `roles/pubsub.publisher` on `session-records` only;
   - `roles/storage.objectViewer` on the bots' bucket (BOT-STORAGE.md),
     to fetch each seat's module and data.
3. **The web server**, which queues the sessions:
   - env `OBGL_SESSION_PLANS_TOPIC=projects/<p>/topics/session-plans`;
     unset, no session is queued and the server is as before;
   - env `OBGL_SESSION_JOB=projects/<p>/locations/<r>/jobs/obgl-session`,
     the job it starts for each session queued;
   - env `OBGL_SESSION_MEMORY=8589934592`, the job's memory in bytes. The
     server sizes each session's tables to it, so it must be what
     `session-job.yaml` gives the job;
   - the bots in their bucket (`OBGL_BOT_STORE=gcs:<bucket>`,
     BOT-STORAGE.md) and the session pages (`OBGL_SESSION_HANDS_BUCKET`,
     above): the server refuses to start a queue without them;
   - its service account gains `roles/pubsub.publisher` on
     `session-plans` and `roles/run.invoker` on the job.
4. **The house pool**, the defenders a session draws from: the image's
   `/app/session-pool.json` (`OBGL_SESSION_POOL`, set by the image), with
   each bot's measured memory peak. Its files go in the bots' bucket under
   `house/<sha256>`, where the job fetches them. Run this from the image
   (or a tree of it) to list them:

       OBGL_BOT_STORE=gcs:<bucket> python mcp/session_start.py pool

   It prints one `<file> gs://<bucket>/house/<sha256>` line per file.
   Copy each file there for each new image. The names are content
   shas, so a file already there is the same file.

## The wave jobs

Each size class has its own job; a wave of a session's tables is one
execution of one class's job, stopped by a marker in the run bucket.
Sessions in this version are played by the session job above. Each
class's job is the same but for its vCPU and memory; write them all with

    python mcp/session_jobs.py --image IMAGE --project PROJECT [--bucket BUCKET] --out DIR

and `gcloud run jobs replace DIR/obgl-session-<class>.yaml` for each.
They need:

- the account `obgl-session` as above, and `roles/storage.objectViewer` on
  the run bucket (default `<project>-session-run`), to read each
  session's `request.json`, `secret` and `stop`;
- no `parallelism` (an execution can't override it): a wave's tasks all
  run at once;
- no retries: a task that dies has its tables replaced under new numbers.

A wave's execution sets `OBGL_SESSION_ID`, `OBGL_SESSION_FIRST`,
`OBGL_SESSION_TABLES`, `OBGL_SESSION_PER_TASK` and `OBGL_SESSION_DEADLINE`
on its tasks, with its task count and timeout (sessionjob's `main.go`
says what each is).

Coaches start sessions with `POST /table/sessions/api/new` from the
signed-in browser, or with the `start_session` tool from their agent
(mcp/session_start.py). A bot must be built for six seats.

## Answers it gives Pub/Sub

| Status | Meaning |
|---|---|
| 204 | Taken. It was filed, or it was a redelivery, or it was refused (logged as a warning `session message refused: ...`; delivering it again would not change it). |
| 503 | Not yet: a result before its plan echo or before every table's log is complete. |
| 500 | The store or bucket failed; redelivered. |
| 400 | Not a Pub/Sub push. |

## Why no OIDC check in the code

Cloud Run checks the push token before a request reaches the container, because the service is private and only the push account may invoke it. What the worker files is checked by each message's HMAC with its session's secret (session_wire.py), so who delivered a message never decides what is filed.
