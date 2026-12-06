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
5. **The web server** reads the sessions back (mcp/session_store.py):
   - env `OBGL_SESSION_HANDS_BUCKET=<the hand-log bucket>` on the server, which turns the session pages on, read from the store and that bucket (do not also set `OBGL_SESSIONS_DIR`: the server refuses both);
   - its service account gains `roles/storage.objectViewer` on the hand-log bucket only: the pages build a playing session's boards from its chunks, and the owner downloads its hand logs through the server.

## Answers it gives Pub/Sub

| Status | Meaning |
|---|---|
| 204 | Taken. It was filed, or it was a redelivery, or it was refused (logged as a warning `session message refused: ...`; delivering it again would not change it). |
| 503 | Not yet: a result before its plan echo or before every table's log is complete. |
| 500 | The store or bucket failed; redelivered. |
| 400 | Not a Pub/Sub push. |

## Why no OIDC check in the code

Cloud Run checks the push token before a request reaches the container, because the service is private and only the push account may invoke it. What the worker files is checked by each message's HMAC with its session's secret (session_wire.py), so who delivered a message never decides what is filed.
