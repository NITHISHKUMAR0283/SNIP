# Backend workers

The API publishes click events to `clicks.write` and report jobs to
`reports.build`. Click events use a unique event ID so a redelivery or replay
cannot create duplicate click or visit rows. Report and demo-task workers use
durable TTL retry queues and dead-letter exhausted jobs. Link expiry uses
cancellable schedules in PostgreSQL and has no RabbitMQ queue. Report
jobs are retried after 10, 60, and 600 seconds by default; after the initial
attempt plus three retries, the report is marked `failed` and its message is
dead-lettered to `reports.build.dlq`.

## Database migration

Backend Python entry points load settings from `backend/.env` automatically
through [`src/__init__.py`](src/__init__.py). From this directory, create the
local env file from the safe template if you do not already have one, then edit
it with your local service URLs and secrets:

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
notepad .env
```

The existing `.env` is not overwritten. Keep real credentials there; `.env` is
git-ignored. Shell environment variables, if set, take precedence over values
in the file. The template is [`.env.example`](.env.example).

Apply the schema changes before starting the API or workers:

```powershell
python -m alembic upgrade head
```

For processes running directly on Windows, local services can use `localhost`.
If workers run in Docker while PostgreSQL is on the Windows host, set the
database host to `host.docker.internal` in `.env` for that Compose run.

## Start the API and workers on Windows

Start PostgreSQL, Redis, and RabbitMQ first. The launcher starts MinIO and
Mailpit from the configured Windows directories. Configure
`MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` in `.env` to match the MinIO
credentials. Then, from `backend`, run:

```powershell
.\start-backend.ps1
```

This opens separate PowerShell windows for MinIO, Mailpit, FastAPI, the click,
report, demo-task, email, and link-expiry workers, and the static frontend server. The
frontend is at `http://127.0.0.1:5500`. Backend processes load settings from
`.env`. Press Ctrl+C in a process window to stop that process. The MinIO
console is at `http://127.0.0.1:9001` and Mailpit at
`http://127.0.0.1:8025`. The script does not start PostgreSQL, Redis, or
RabbitMQ.

## Start the workers

```powershell
docker compose up --build -d
```

This Compose setup starts its own RabbitMQ container. Compose workers use the
internal hostname `rabbitmq`; the API can run on Windows and uses
`RABBITMQ_URL` from `.env`.

Report and demo-task retries use `*.retry.<delay>s` queues with TTL
dead-letter routing back to their main queues. Their delay lists are configured
with `REPORT_RETRY_DELAYS_SECONDS` and `TASK_RETRY_DELAYS_SECONDS` (default
`10,60,600`). The link-expiry worker polls cancellable expiry schedules stored
in PostgreSQL. Restoring a link deletes its pending schedule row.

### Simulate report worker failure from the frontend

For a local failure drill, set these values in `backend/.env`:

```dotenv
REPORT_WORKER_FAILURE_SIMULATION_ENABLED=true
REPORT_RETRY_DELAYS_SECONDS=1,2,3
```

Restart the FastAPI process and report worker so they load the settings. In
the frontend, open **Reports**, select **Simulate worker failure (test only)**,
and generate a report. The report worker intentionally fails all four
attempts (the initial attempt plus three retries). Use **Check status** until
the UI shows `failed`; RabbitMQ should show the final message in
`reports.build.dlq`. The
short delay list is for local testing only. Set the simulation flag back to
`false` after the drill. The simulation request is rejected by the API unless
the flag is explicitly enabled.

### Simulate retry failures in every worker

For a local retry drill across the click, email, report, and demo-task workers,
set this in `backend/.env`:

```dotenv
WORKER_FAILURE_SIMULATION_ENABLED=true
EMAIL_RETRY_DELAYS_SECONDS=1,2,3
REPORT_RETRY_DELAYS_SECONDS=1,2,3
TASK_RETRY_DELAYS_SECONDS=1,2,3
```

Restart the workers after changing `.env`. Each worker will raise a simulated
processing error inside its normal retry handler, so the job is scheduled on
its retry queue and eventually reaches that worker's normal exhausted-retry
behavior. This switch affects every worker, so turn it off and restart workers
to let queued retries process successfully. The report-only frontend drill
above remains available when only report failures are desired.
Click retries retain their configured delay (10 seconds by default); their
retry queue has a fixed name, so changing its TTL can conflict with a queue
that RabbitMQ already declared.

The buffering commands below are only for that Compose setup: they stop the
click-writer container, inspect the broker container's queue, then restart the
writer. They do not stop RabbitMQ:

```powershell
docker compose stop click-writer
docker compose exec rabbitmq rabbitmqctl list_queues name messages
docker compose start click-writer
```

If RabbitMQ is installed and running directly on Windows, run the click worker
on the host instead. Put the broker URL and test database URL in `.env`, then
start the worker from the `backend` directory:

```powershell
python -m src.jobs.click_worker
```

To check buffering in this setup, leave RabbitMQ running and stop the worker
with Ctrl+C. Send redirects to a test link with sufficient rate-limit capacity
while it is stopped, then run this from RabbitMQ's `sbin` directory (or use the
full path to `rabbitmqctl.bat`):

```powershell
.\rabbitmqctl.bat list_queues name messages
```

The `clicks.write` message count should increase. Start the same Python worker
command again to consume the queued events. Do not use the Docker-only
`docker compose exec rabbitmq` command here; it addresses only a RabbitMQ
container started by Compose. If the worker is in Docker but RabbitMQ is on
Windows, its `RABBITMQ_URL` must use `host.docker.internal` instead of
`localhost`.

The click publisher has a bounded in-memory buffer of 1,000 events. The buffer
survives RabbitMQ outages while the API process stays running; it is not
persistent across an API restart. Overflow events are dropped with a warning
and an increasing `overflow_count`.

For T14.1, keep the API, Redis, and RabbitMQ running, use a disposable test
database, and stop the click writer first. The queue must be empty. The script
temporarily raises the `smalleer` link's rate limit and restores it afterward.
It sends 1,000 redirects, verifies 302 responses and a queue depth of 1,000,
then exits without starting a worker or clearing the queue:

```powershell
python .\ac14_click_queue_test.py
```

The script always targets `http://127.0.0.1:8000/r/smalleer` and looks up its
active `links.link_id` from the database. Its default rate is 1,000 redirects
per second; use `--rate 10` for T14.3 so the 60-second PostgreSQL outage can
overlap the load. Progress prints every 100 requests. Add `--drain` to T14.1
to have the script start a worker and verify the queue reaches zero and the
click-row count increases by exactly 1,000. Otherwise start the writer
manually for T14.2.

The click writer prefetches 10 messages, so up to 10 deliveries may show as
unacknowledged while they are being processed. On a database failure, the worker
publishes the persistent event to one durable TTL retry queue and acknowledges
the original delivery only after that publish succeeds. After the retry queue's
TTL (10 seconds by default), RabbitMQ dead-letters the event back to
`clicks.write`; this repeats up to three retries, after which a further failure
is published to the durable `clicks.dlq` queue. If RabbitMQ is unavailable while
scheduling a retry or dead-letter, the original message is requeued. The
worker's database writes run off the event loop and SQLAlchemy checks stale
connections on checkout. The worker declares the retry queue and DLQ at startup,
so they appear in the RabbitMQ UI even when empty. Override the defaults with
`CLICK_RETRY_DELAY_SECONDS` and `CLICK_MAX_RETRIES` if needed. Existing
attempt-specific retry queues are not deleted automatically; drain them before
removing them from RabbitMQ. Restart an older worker process after deploying
these changes so its current unacknowledged deliveries are returned to RabbitMQ.

For T14.3, the script sends an untracked warm-up redirect before the measured
load. Stop PostgreSQL after load begins, keep it down for 60 seconds, and
restart it before the script finishes:

```powershell
python .\ac14_click_queue_test.py --rate 10
```

For T14.4, stop RabbitMQ and run 200 redirects:

```powershell
python .\ac14_click_queue_test.py --requests 200 --broker-down
```

For T14.5, keep RabbitMQ down and send 1,200 redirects. The API should retain
1,000 events and log/count 200 overflows:

```powershell
python .\ac14_click_queue_test.py --requests 1200 --broker-down
```

Restart RabbitMQ while leaving the API running; the background publisher
replays retained events. Start the click writer to persist them. The
`--broker-down` option verifies redirect statuses and reports the expected
buffer/overflow counts; confirm the actual overflow count in API logs.

For AC16, publish copies of one click event using the same event UUID. The
script selects the first active link and generates the UUID by default; pass
`--link-id` or `--event-id` to choose them yourself:

```powershell
python .\ac16_click_queue_idempotency_test.py --count 100
```

## Implementation map (AC14–AC24)

### AC19 duplicate share email delivery demo

Share a link with a Viewer through the app. In the link's Share dialog, each
current share shows a replay command and a **Copy replay command** button. The
Viewer must have share emails enabled so the share creates an email job. Run
the copied command from the `backend` directory, for example:

```powershell
python .\ac19_share_idempotency_test.py --share-id 123 --count 10
```

The script publishes ten copies of that share's existing email job, all using
the same `job_id`, to `email.send`. Keep the email worker running and check
Mailpit plus the `email_jobs` and `email_log` rows for the printed job ID. The
job should be sent once (`attempt_count` 1, one successful log row); its later
queue copies are acknowledged after the worker sees the job is already sent.
The original share continues to have one notification and one `shared` audit
row for its printed event ID. The script accepts `--count` to change the
number of duplicate queue messages.

The features below are implemented in the backend. Use the linked file and
function as the suggested starting point when tracing each behavior.

| Criteria | What is implemented | Where to read |
|---|---|---|
| AC14–AC16 | Redirect click events are queued durably and written idempotently, so a replay does not add duplicate click or visit records. | [`redirect_short_link()` and `_record_activity()`](src/features/links/router.py); [`_insert_click_once()` and `process_click_message()`](src/jobs/click_worker.py); queue name in [`click_queue.py`](src/integrations/click_queue.py) |
| AC17–AC18 | Workspace reports are queued, generated as CSV, downloadable for seven days, and retried before a failed job reaches the DLQ. | [`create_report()`, `get_report()`, `download_report()`](src/features/reports/router.py); [`build_report_csv()` and `process_report_message()`](src/jobs/report_worker.py) |
| AC19 | Sharing a link creates a deduplicated notification and audit event, and queues email unless the Viewer disabled share emails. Users can manage their preference and access only their own notifications. | [`share_link()`](src/features/links/router.py); [`record_share_event()`](src/features/links/events.py); notification routes in [`notifications/router.py`](src/features/notifications/router.py) |
| AC20 | Email delivery is asynchronous, records attempts, retries failures with delays, and sends exhausted jobs to the DLQ. Admins can inspect a job and retry it manually. | [`create_email_job()` and `publish_email_job()`](src/integrations/email_queue.py); [`process_email_message()` and `_record_email_failure()`](src/jobs/email_worker.py); [`get_email_job()` and `retry_email_job()`](src/features/email_jobs/router.py) |
| AC21 | Password-reset OTP emails receive higher queue priority than regular emails. Queue priority is passed to RabbitMQ when messages are published. | [`request_password_reset()`](src/features/auth/login_router.py); [`TaskQueue.publish_payload()`](src/integrations/task_queue.py); queue/job setup in [`email_queue.py`](src/integrations/email_queue.py) |
| AC22 | Moving a link to trash creates a cancellable database expiry schedule. Restoring removes that schedule; the worker purges due schedules, with periodic cleanup as a fallback. | [`move_link_to_trash()` and `restore_link()`](src/features/links/router.py); [`LinkExpirySchedule` and `purge_due_link_expiry_schedules()`](src/jobs/link_cleanup.py); [`run_schedule_worker()`](src/jobs/link_expiry_worker.py) |
| AC23 | `POST /links` accepts a user-scoped `Idempotency-Key` for 24 hours: matching retries return the existing link; a different payload returns 422; different users and keys create separate links. A unique constraint resolves concurrent inserts. | [`create_link()`](src/features/links/router.py); link fields and uniqueness constraint in [`database.py`](src/db/database.py); [`test_link_idempotency.py`](tests/test_link_idempotency.py) |
| AC24 | Compares Module 2 and Module 4 redirect p95 and sampled click-queue depth at matching rates; records six operational drills only when details and evidence files exist. | [`run_level()` and `click_queue_depth()`](ac13_load_test.py); [`DRILLS` and `_render_report()`](ac24_lab_report.py); [current lab report](AC24-module-4-lab-report.md) |

## AC13 local load ramp

The fixed four-rate benchmark defaults to 10, 100, 500, and 1,000 requests per
second. It records p50/p95 latency, achieved request rate, PostgreSQL
connections and lock waits sampled once per second, Redis counters, and click
queue depth. It also records OS/Python/tool details, PostgreSQL version and
`max_connections`, plus the app pool settings. Run it from the `backend`
directory:

```powershell
python .\ac13_load_test.py --output .\ac13-results.json
```

For a one-IP/one-link contention run, use `--client-ips 1`; this is likely to
hit the configured Redis rate limit and return 429 responses. The current app
stores rate-limit counters in Redis, not a PostgreSQL `rate_limits` table, so
the report marks `rate_limits_dead_tuples` unavailable and PostgreSQL row-lock
waits are not expected from rate limiting. The script reports observed lock
waits if other database work causes them. The rates are request rates, not
simulated concurrent-user counts.

The rolling Redis limiter does not reset at the minute boundary, so the old fixed-window 2x-at-the-edge expectation does not describe this implementation. The current runner does not schedule a precise boundary-aligned burst; T13.3 needs a separate timed scenario if that exact case must be recorded.

To increase load until a non-302 response, request error, or optional p95
threshold appears, run:

```powershell
python .\ac13_load_test.py --until-break --duration 10 --output .\ac13-until-break.json
```

The ramp doubles from 10 requests/second up to a 1,000 requests/second safety
ceiling. Each level runs for the selected duration. Add `--max-p95-ms 500` to
stop when p95 latency reaches 500 ms. `--client-ips` defaults to 254 to reduce
expected Redis rate-limit responses during the ramp. `--record-clicks` remains
opt-in because it adds click and activity data. Press Ctrl+C to stop early; the
JSON file contains completed levels and the stop reason. Configure the
PostgreSQL pool with `DB_POOL_SIZE`, `DB_MAX_OVERFLOW`, and
`DB_POOL_TIMEOUT_SECONDS` in `.env`; defaults are 5, 10, and 30 seconds.

### Supporting files

- Database models: [`database.py`](src/db/database.py)
- Schema migrations: [`2a7f6c1d9e40_reliable_clicks_and_reports.py`](migrations/versions/2a7f6c1d9e40_reliable_clicks_and_reports.py) and [`35c1a8e7d902_email_notifications_idempotency.py`](migrations/versions/35c1a8e7d902_email_notifications_idempotency.py)
- Local worker and Mailpit services: [`compose.yaml`](compose.yaml)
- Focused tests: [`test_click_worker.py`](tests/test_click_worker.py), [`test_reports.py`](tests/test_reports.py), [`test_report_worker.py`](tests/test_report_worker.py), [`test_email_delivery.py`](tests/test_email_delivery.py), [`test_link_expiry.py`](tests/test_link_expiry.py), and [`test_link_idempotency.py`](tests/test_link_idempotency.py)

The share flow writes one notification, one audit event, and one deduplicated
email job in the same database transaction. Notifications are available at
`GET /notifications`; admins can inspect email delivery at
`GET /email-jobs/{job_id}` and retry a failed job with
`POST /email-jobs/{job_id}/retry`. Email bodies are encrypted at rest using a
key derived from `JWT_SECRET` unless `EMAIL_ENCRYPTION_KEY` is configured.
For deployments, configure the same stable `EMAIL_ENCRYPTION_KEY` for the API
and email worker; do not rotate it while encrypted jobs are pending.
The email worker uses durable priority queues for `email.send`, its delayed
retry queues, and `email.dlq` (priority range 0–10). Password-reset OTPs,
password-reset links, and password-setup/resend links use priority 9; normal
email jobs default to priority 5. High-priority jobs are delivered ahead of
lower-priority messages waiting in the same queue. Retries are scheduled after
10 seconds, 1 minute, and 10 minutes, then the job is marked failed and routed
to `email.dlq`. Mailpit is available at `http://localhost:8025`.

Trash expirations are stored in `link_expiry_schedules`, so restoring a link
deletes its pending schedule immediately. The database-only expiry worker polls
due rows once per second and verifies the link still has the matching trash
timestamp before purging. For short-TTL checks, set
`LINK_RETENTION_SECONDS` to the same small value for the API and worker before
starting them. Apply the database migration before starting the API and
link-expiry worker.

For the API acceptance checks, confirm `POST /reports` returns `202`, poll
`GET /reports/{report_id}` until its status is `ready`, and download
`GET /reports/{report_id}/download`. Downloads return `410` at or after the
report's seven-day expiry.

## AC24 lab report

Run the Module 2 build with the desired four-rate load first and preserve its
AC13 JSON output. Then run the exact same rates and duration on Module 4. For
example, keep both reports and evidence artifacts under a local `ac24-evidence`
folder:

```powershell
python .\ac13_load_test.py --url http://127.0.0.1:8000/r/test-alias --rates 10,25,50,100 --duration 10 --record-clicks --output .\ac24-evidence\module2.json
python .\ac24_lab_report.py --init-drill-manifest .\ac24-evidence\drills.json
python .\ac24_lab_report.py --module2-report .\ac24-evidence\module2.json --drill-manifest .\ac24-evidence\drills.json --output .\AC24-module-4-lab-report.md
```

The reporter runs Module 4's live load unless `--module4-report` supplies an
existing AC13 JSON result. When a Module 2 report is supplied, its target, rates,
duration, client IP count, and click-write setting are reused automatically.
Comparisons are accepted only when those load settings match. Use
`--record-clicks` on the Module 2 run to exercise the click queue and observe
its depth rising and draining. Queue samples show whether depth
rose and subsequently drained during each level. Set `completed`, `what_done`,
`expected`, `observed`, and at least one existing screenshot or log path for
each drill in `drills.json`. Paths are relative to that manifest. A claimed
pass without those details and an existing evidence file is reported as
`REJECTED`; unit tests do not count as operational drills.

The six manifest IDs are `postgres_down`, `rabbitmq_down`, `writer_killed`,
`mailpit_down`, `otp_email_blast`, and `same_load_module4`. For queue outages,
capture queue depth and API buffer/replay behavior; for email and OTP, capture
the relevant Mailpit delivery and `email_log` result. Run outage drills only
against disposable local services and database state. The reporter does not
stop services or invent outcomes: operators perform and document the drill.
