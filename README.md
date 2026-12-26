# Snip

Snip is a company workspace app for creating and managing short links. It has a
plain HTML/CSS/JavaScript frontend, a FastAPI backend, PostgreSQL storage,
Redis-backed redirect rate limits, and RabbitMQ workers for background jobs.

This root README is the project map. The more operational backend notes are in
[`backend/README.md`](backend/README.md); the frontend behavior notes are in
[`frontend/README.MD`](frontend/README.MD).

## What the app does

- Companies sign up with a company domain and get a default workspace.
- Company admins manage company users and company roles. Workspace membership
  adds a separate workspace role: Coordinator, Member, or Viewer.
- Coordinators manage workspace members and workspace links. Members can manage
  links they created. Viewers can browse workspace links but cannot create or
  edit them.
- Members and Coordinators can create short links with custom aliases, edit
  links, view activity, export workspace links as CSV, and open downloadable
  SVG QR codes.
- Redirects return HTTP 302 responses. Per-IP and authenticated per-user
  limits use Redis rolling-window counters.
- Workspaces have analytics for 7, 30, or 90 days. Members see analytics for
  their own links; Coordinators can see workspace analytics.
- Eligible Coordinators and link-owning Members can share a link with an
  active Viewer in another workspace in the same company. A share can be
  indefinite or expire after 7 or 30 days.
- Links can be moved to Trash and restored during the 30-day retention period.
  A delayed queue removes links after retention; an hourly cleanup job is the
  fallback if a delayed event was missed.
- Workspace reports are generated asynchronously as CSV and can be downloaded
  for seven days. The Reports screen lets a user create a report, check its
  status, and download it when ready.
- Link shares create an in-app notification and an email job. Company admins
  can inspect email jobs and manually retry failed jobs.

## Architecture

```mermaid
flowchart LR
    Browser[Browser]
    Frontend[Static frontend<br/>HTML, CSS, JavaScript]
    API[FastAPI API]
    DB[(PostgreSQL)]
    Redis[(Redis<br/>rate limits and redirect cache)]
    MinIO[(MinIO<br/>QR SVG objects)]
    Rabbit[(RabbitMQ)]
    ClickWorker[Click worker]
    ReportWorker[Report worker]
    EmailWorker[Email worker]
    LinkWorker[Link expiry worker]
    TaskWorker[Demo task worker]
    SMTP[SMTP / Mailpit]

    Browser --> Frontend
    Frontend --> API
    API --> DB
    API --> Redis
    API --> MinIO
    API --> Rabbit
    Rabbit --> ClickWorker
    Rabbit --> ReportWorker
    Rabbit --> EmailWorker
    Rabbit --> TaskWorker
    ClickWorker --> DB
    ReportWorker --> DB
    EmailWorker --> DB
    EmailWorker --> SMTP
    LinkWorker --> DB
```

### Redirect and click flow

1. `GET /r/{alias}` resolves the link from an in-process cache and PostgreSQL
   on a cache miss.
2. The API increments Redis counters for the client IP and, when authenticated,
   the user. Requests over a configured limit receive HTTP 429 and a
   `Retry-After` header.
3. An allowed request gets a 302 response. Click tracking is handed to the
   `clicks.write` RabbitMQ queue rather than waiting for the click writer.
4. The click worker writes a click and visit activity idempotently using the
   event ID. It retries database failures and sends exhausted events to a DLQ.

The API has a bounded in-memory click buffer of 1,000 events while RabbitMQ is
unavailable. It can replay those events after RabbitMQ returns as long as the
API process remains running. The buffer is not persistent across an API
restart, and events that exceed capacity are dropped and logged.

### Core data model

| Model | Purpose |
|---|---|
| `Tenant` | Company boundary and company domain |
| `User` and `Role` | Company accounts, account status, and company-level role |
| `Workspace` and `WorkspaceMembership` | Work areas and each user's Coordinator, Member, or Viewer access |
| `Link` | Short alias, destination, owner, workspace, rate-limit settings, and trash timestamp |
| `LinkShare` | Direct link access for a Viewer, including optional expiry |
| `Click` and `LinkActivity` | Click-event records and human-readable link activity |
| `Report` | Asynchronous report status, CSV content, and download expiry |
| `Notification`, `EmailJob`, and `EmailLog` | Share notifications, queued email state, and delivery attempts |
| Password setup/reset models | Expiring setup links and password-recovery challenges |

SQLAlchemy definitions live in `backend/src/db/database.py`; schema history
lives in `backend/migrations/versions/`.

### Background queues

| Work | Main queue | Retry and failure handling |
|---|---|---|
| Click persistence | `clicks.write` | TTL retry queue, then `clicks.dlq` |
| Email delivery | `email.send` | Delayed queues default to 10 seconds, 60 seconds, and 600 seconds; exhausted jobs go to `email.dlq`. Priority is supported. |
| Report generation | `reports.build` | Delayed queues default to 10, 60, and 600 seconds; after three retries, the report is marked failed and the message goes to `reports.build.dlq`. |
| Demo task | `demo_tasks` | Delayed retries default to 10, 60, and 600 seconds, then `demo_tasks.dlq`. |

Queue delays can be changed through the variables shown in
[`backend/.env.example`](backend/.env.example). Retry queues are separate from
link-expiry scheduling, which uses PostgreSQL and does not use RabbitMQ.

## Technology

| Area | Implementation |
|---|---|
| Frontend | Static HTML, CSS, and browser JavaScript; served by Python's built-in HTTP server |
| API | Python 3.11, FastAPI, Pydantic, SQLAlchemy, Uvicorn |
| Database | PostgreSQL with Alembic migrations; SQLite is also used by isolated unit tests |
| Rate limits and cache | Redis; redirect rate-limit counters are not stored in a PostgreSQL `rate_limits` table |
| Messaging | RabbitMQ via `aio-pika` |
| Object storage | MinIO for SVG QR objects |
| Email | SMTP; Mailpit is the local development mailbox |
| Tests | Python `unittest` suite in `backend/tests` |

## Repository map

```text
.
├── README.md                         # This project and agent orientation guide
├── frontend/
│   ├── index.html                    # Auth screens, workspace shell, views, dialogs
│   ├── app.js                        # Frontend state, API calls, rendering, actions
│   ├── styles.css                    # Frontend styles and responsive layout
│   └── README.MD                     # Roles, workspace behavior, and frontend notes
└── backend/
    ├── main.py                       # Uvicorn import target: main:app
    ├── start-backend.ps1             # Windows launcher for API, workers, and frontend
    ├── compose.yaml                  # RabbitMQ, Mailpit, and worker containers
    ├── ac13_load_test.py             # Fixed-rate and until-break redirect load tests
    ├── ac14_click_queue_test.py      # Click queue/buffer failure drills
    ├── ac24_lab_report.py            # Combines backend test output and AC13 metrics
    ├── src/
    │   ├── app.py                    # FastAPI app, middleware, router registration
    │   ├── db/database.py            # SQLAlchemy models, engine, DB session helpers
    │   ├── features/                 # Auth, users, workspaces, links, reports, etc.
    │   ├── integrations/             # Redis, RabbitMQ, email, and queue setup
    │   └── jobs/                     # Click, email, report, task, and expiry workers
    ├── migrations/versions/          # Alembic schema history
    ├── tests/                        # unittest test cases
    ├── requirements.txt              # Python dependencies
    └── README.md                     # Backend setup and worker/failure-drill notes
```

## Local setup

### Requirements

- Python 3.11 or newer
- PostgreSQL
- Redis
- RabbitMQ
- MinIO
- Mailpit or another SMTP server for email flows

The frontend has no Node build step or `package.json`; it is served as static
files. Docker Compose starts RabbitMQ, Mailpit, and the worker containers. It
does **not** start PostgreSQL, Redis, MinIO, the FastAPI API, or the frontend.

### Configure the backend

From the repository root in PowerShell:

```powershell
if (-not (Test-Path backend\.env)) { Copy-Item backend\.env.example backend\.env }
```

Edit `backend/.env` and replace the placeholder values. At minimum, the API
needs `DATABASE_URL`, `REDIS_URL`, `RABBITMQ_URL`, `SESSION_SECRET`,
`JWT_SECRET`, `MINIO_ROOT_USER`, and `MINIO_ROOT_PASSWORD`. Point `MINIO_ENDPOINT`
to the running MinIO server. Set `MINIO_PUBLIC_ENDPOINT` to the endpoint the
browser can reach for signed report downloads; it defaults to `MINIO_ENDPOINT`.
Configure SMTP variables to use Mailpit locally.
Google sign-in also needs `CLIENT_ID`, `CLIENT_SECRET`, and
`GOOGLE_REDIRECT_URL`.

Backend Python entry points load `backend/.env` automatically. Do not commit
that file or put real secrets in `.env.example`.

### Install and migrate

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m alembic upgrade head
```

Apply migrations before using an existing database. The latest schema history
includes PostgreSQL row-level security for the `links` table. This is not a
claim that every table has RLS; other endpoints also enforce tenant and
workspace access in application code.

### Start the API, workers, and frontend

Start PostgreSQL, Redis, RabbitMQ, and MinIO first. Then open separate
PowerShell terminals from `backend` and run:

```powershell
python -m uvicorn main:app --reload --host 127.0.0.1 --port 8000
```

Start the workers that you need:

```powershell
python -m src.jobs.click_worker
python -m src.jobs.report_worker
python -m src.jobs.email_worker
python -m src.jobs.link_expiry_worker
python -m src.jobs.task_worker
```

From the repository root, serve the frontend in another terminal:

```powershell
cd frontend
python -m http.server 5500 --bind 127.0.0.1
```

Open <http://127.0.0.1:5500>. The FastAPI OpenAPI UI is at
<http://127.0.0.1:8000/docs>; the route browser is at
<http://127.0.0.1:8000/voyager>.

The convenience script `backend/start-backend.ps1` starts MinIO, Mailpit,
FastAPI, all five workers, and the frontend. It expects MinIO and Mailpit
executables at paths currently written into the script. If those paths do not
match your machine, start the services manually using the commands above or
update those local paths first. The script does not start PostgreSQL, Redis,
or RabbitMQ.

### Start RabbitMQ and Mailpit with Compose

From `backend`, after configuring `.env` and starting PostgreSQL/Redis/MinIO:

```powershell
docker compose up --build -d
```

This starts its own RabbitMQ and Mailpit containers plus click, report, task,
email, and link-expiry workers. The link-expiry worker connects only to
PostgreSQL; the other RabbitMQ workers use `rabbitmq` as the broker host.
If the API runs directly on Windows, it should use `localhost` in
`RABBITMQ_URL`; if the API or workers run in Docker and PostgreSQL is on the
Windows host, use `host.docker.internal` for the database host.

## Tests and load tools

From `backend`:

```powershell
python -m unittest discover -s tests -v
```

The unit tests use mocks and in-memory SQLite where possible. The current
`backend/tests` tree does not include a dedicated PostgreSQL RLS integration
test, although the frontend README mentions one. Do not aim destructive or
load tests at a shared or production database.

AC13 fixed-rate run:

```powershell
python .\ac13_load_test.py --url http://127.0.0.1:8000/r/smalleer --output .\ac13-results.json
```

The fixed mode uses four rates (default 10, 25, 50, and 100 requests/second)
for 60 seconds each. It records status counts, observed throughput, p50/p95
latency, Redis counter deltas, and click queue depth. It uses `X-Test-Run` by
default so the load run does not create click/activity rows.

To ramp up until a request fails or a configured p95 threshold is reached:

```powershell
python .\ac13_load_test.py --until-break --duration 10 --max-p95-ms 500 --output .\ac13-until-break.json
```

The ramp doubles from 10 to at most 1,000 requests/second, defaults to 254
simulated client IPs, and stops on the first non-302 response or request error.
The 1,000 RPS ceiling prevents this local test from running without a rate
bound. The script still does not report PostgreSQL connections, PostgreSQL
lock waits, or dead tuples; rate-limit state is in Redis and the old
`rate_limits` PostgreSQL table was removed by migration.

For click queue buffering drills and their service requirements, see the
AC14–16 instructions in [`backend/README.md`](backend/README.md). The AC24
report compares Module 2 and Module 4 load results and accepts six operational
failure drills only when evidence files are attached:

```powershell
python .\ac13_load_test.py --url http://127.0.0.1:8000/r/smalleer --rates 10,25,50,100 --duration 10 --record-clicks --output .\module2.json
python .\ac24_lab_report.py --init-drill-manifest .\ac24-drills.json
python .\ac24_lab_report.py --module2-report .\module2.json --drill-manifest .\ac24-drills.json --output .\AC24-module-4-lab-report.md
```

## Report worker failure drill

The Reports page includes a test-only **Simulate worker failure** checkbox.
It is disabled unless `REPORT_WORKER_FAILURE_SIMULATION_ENABLED=true` is set
in `backend/.env`. For a quick local drill, use:

```dotenv
REPORT_WORKER_FAILURE_SIMULATION_ENABLED=true
REPORT_RETRY_DELAYS_SECONDS=1,2,3
```

Restart the API and report worker, create a report with the checkbox selected,
then use **Check status**. The worker should fail the initial attempt and
three retries, mark the report failed, and send the final queue message to
`reports.build.dlq`. Disable the flag after the local test. Never enable this
setting in a deployed environment.

## API areas

| Area | Representative routes |
|---|---|
| Signup and sign-in | `POST /auth/signup`, `POST /login`, Google OAuth routes under `/login/google` |
| Password recovery | `/login/password-reset/*` and `/login/setup-password/confirm` |
| Company administration | `/users`, `/roles`, and `/admin` routes |
| Workspace access | `/workspaces/context`, `/workspaces`, and workspace member routes |
| Links | `POST /links`, `/workspaces/{id}/links`, `/links/{id}`, and public `GET /r/{alias}` |
| QR and exports | `/links/{id}/qr.svg`, `/workspaces/{id}/links/export.csv` |
| Analytics | `/workspaces/{id}/analytics?days=7|30|90` |
| Reports | `POST /reports`, `GET /reports/{id}`, and `GET /reports/{id}/download` |
| Notifications | `GET /notifications`, `POST /notifications/{id}/read` |
| Email jobs | `GET /email-jobs/{id}`, `POST /email-jobs/{id}/retry` |
| Demo queue | `POST /tasks/demo` |

## Context for coding agents and reviewers

Use the implementation as the source of truth. A useful reading order is:

1. This README for project shape and local setup.
2. `backend/src/app.py` for application startup and router registration.
3. The relevant feature router under `backend/src/features/` for HTTP behavior.
4. `backend/src/db/database.py` and `backend/migrations/versions/` for data
   models and schema changes.
5. `backend/src/integrations/` and `backend/src/jobs/` for queue setup and
   worker behavior.
6. `backend/tests/` for the existing acceptance and failure-path coverage.

Important implementation facts to keep claims aligned with code:

- Click events use RabbitMQ; Kafka is not part of this repository.
- The frontend is static HTML/CSS/JavaScript; it is not a Next.js or React app.
- Workspace report downloads are CSV, not PDF.
- Google OAuth lets users sign in with Google; this repository is not an
  OpenID Connect provider for third-party applications.
- Redirect rate-limit counters are held in Redis, not a PostgreSQL
  `rate_limits` table.
- PostgreSQL RLS is explicitly enabled for links. Do not describe every table
  as RLS-protected.
- The frontend README mentions an optional PostgreSQL RLS test, but there is no
  matching RLS test file or `SNIP_RLS_TEST_DATABASE_URL` reference in the
  current backend test tree. Verify this before claiming the RLS test passes.
- The report list currently remembers report IDs created in the same browser's
  local storage because there is no backend report-history list route.
- AC13 reports HTTP/Redis/queue measurements. It does not collect PostgreSQL
  connection counts, lock waits, or dead-tuple metrics.
- Queue retries are at-least-once delivery with idempotency where implemented;
  do not call them exactly-once processing.

When a feature or test expectation changes, update this root guide and the
more detailed backend/frontend README that owns the relevant workflow. Keep
service prerequisites, route behavior, and measured results tied to the code
or a dated run artifact rather than copying claims from another project.
