# deadline-guard

Backend service for a deadline and reminder engine: matters have deadlines, deadlines
that fall on a weekend or a UK bank holiday roll over to the next business day, and
reminders go out through a swappable, sandboxed messaging provider. This is a
work-in-progress take-home project. This document currently covers the skeleton
(project layout, Poetry, Docker, Celery wiring), the data model, the business-day
calculation, the bank holidays client, the fake messaging provider, the delivery
pipeline, the webhook receiver and the API, and will grow to cover the manual test plan
and example requests.

## Running it

One command, no accounts or API keys required:

```bash
docker compose up --build
```

This starts 5 services: `db` (PostgreSQL), `redis`, `web` (Django + DRF via gunicorn),
`worker` (Celery worker) and `beat` (Celery beat). `web` runs database migrations and
creates a demo user on startup before serving. Once it reports healthy:

```bash
curl http://localhost:8000/health/
```

returns `{"status": "ok"}` after checking both the database and Redis. All services
work with the built-in defaults; see `.env.example` for the variables you can override
by copying it to `.env`.

A quick tour of the API with the demo user (`demo` /
`dev-insecure-demo-password-change-me`, also valid for `/admin/`):

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/token/ \
  -d username=demo -d password=dev-insecure-demo-password-change-me \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['token'])")

curl -s -X POST localhost:8000/api/matters/ -H "Authorization: Token $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"reference": "TM-2026-001", "title": "Trademark renewal", "division": "england-and-wales"}'

curl -s -X POST localhost:8000/api/deadlines/ -H "Authorization: Token $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"matter": 1, "due_date": "2026-12-25",
       "reminders": [{"days_before": 7, "channel": "email", "recipient": "paralegal@example.com"}]}'
```

The deadline comes back with `effective_due_date` `2026-12-29` (Christmas Day, the
weekend and the Boxing Day substitute skipped) and a reminder scheduled for
`2026-12-22T09:00:00Z`.

## Running the tests

Also one command, inside Docker, so nothing needs to be installed locally:

```bash
docker compose run --rm --build tests
```

The `tests` service is behind a compose profile, so `docker compose up` never starts it.
With Poetry installed locally, the same suite and the static checks run against the
compose Postgres, published on `localhost:5432` (set `POSTGRES_HOST_PORT` to use another
host port, and `POSTGRES_PORT` to match):

```bash
poetry install
docker compose up -d db
poetry run pytest
poetry run ruff check .
poetry run mypy .
```

Tests that need the database use a real Postgres test database (pytest-django creates and
drops it) and build their rows with the factory-boy factories in `tests/factories.py`.
They never touch the network or Redis: outgoing HTTP is mocked, the cache is swapped for
Django's in-memory cache and Celery tasks run eagerly, all in `tests/conftest.py`.

## Project layout

```
config/              Settings, URLs, Celery app, /health/, API error handler
matters/             Matters and deadlines
matters/api/         Matter and deadline endpoints
matters/services/    Business-day calculation, GOV.UK bank holidays client, deadline creation
notifications/       Reminders, deliveries, provider integration, webhooks
notifications/api/   Reminder endpoints and the provider webhook receiver
fake_provider/       Sandbox messaging provider (fails/times out on purpose, signs webhooks)
tests/               pytest suite, plus a snapshot of the GOV.UK feed in tests/fixtures/
```

Three flat apps at the repo root, no `apps/` wrapper directory: the domain is small
enough that the extra nesting would not pay for itself.

## Data model

```
matters:        User 1--* Matter 1--* Deadline
notifications:  Deadline 1--* Reminder 1--1 Delivery 1--* WebhookEvent
```

- **Matter**: a case or file, owned by one user, who is the only one who can see it and
  everything under it. `reference` is unique; `division` is one of
  `england-and-wales`, `scotland`, `northern-ireland`, the exact keys of the GOV.UK
  bank holidays feed, so it picks which holiday calendar applies.
- **Deadline**: `due_date` is the date as entered; `effective_due_date` is the same
  date moved to the next business day if it falls on a weekend or bank holiday.
  It is nullable so a deadline can still be stored while the holiday feed is
  unavailable, and `is_unverified` marks dates beyond the feed's horizon (GOV.UK only
  publishes a few years ahead).
- **Reminder**: when to notify, through which channel, and to whom. `days_before` is
  kept next to `scheduled_at` so the reminder can be rescheduled if the effective due
  date changes.
- **Delivery**: the send job for one reminder, and the equivalent of a job-tracking
  table (`status`, `attempts`, `last_error`, `claimed_at`). See below.
- **WebhookEvent**: every delivery-status callback received from the provider, stored
  once per `provider_event_id`. Its nullable `delivery` link (null for events naming an
  unknown delivery) gives each delivery an audit trail of what the provider reported,
  shown inline in the admin.

Normal flow: Celery beat finds reminders whose `scheduled_at` has passed and that have
no delivery yet, creates a `pending` delivery for each and enqueues a send task. The
worker claims the delivery (`pending -> sending`), calls the provider and records
`sent` plus the provider's message id. Later the provider calls back with a signed
webhook; the webhook view stores a `WebhookEvent` and moves the matching delivery
forward to `delivered` or `failed`.

**`Delivery` is the job record, so there is no separate jobs table.** It plays the role
a DynamoDB job table plays next to SQS: one row per unit of work with its status. The
duplicate protection does not come from reading the status (two workers can both read
`pending`), it comes from the database:
- `OneToOneField` to `Reminder`: a reminder can never get a second delivery; retries
  increment `attempts` on the same row instead of creating new rows.
- `delivery_id` (UUID, unique) is sent to the provider as the idempotency key, so a
  retry after a crash that happened after the provider accepted the message does not
  produce a second message.
- `claimed_at` lets a periodic task find deliveries stuck in `sending` (worker died
  mid-send) and re-queue them.

**`WebhookEvent` is the same idea for inbound traffic.** `Delivery` deduplicates what we
send; `WebhookEvent.provider_event_id` (unique) deduplicates what we receive, since
providers retry webhooks and can deliver the same event more than once.

**`provider_message_id` is `null=True` together with `unique=True`.** Django's
convention is to avoid `null` on text fields and use `""` instead, with a documented
exception for exactly this case: several deliveries without a provider id yet would all
be `""` and violate the unique constraint, while several `NULL` values do not. The
unique constraint also gives the webhook lookup by provider message id an index.

**Indexes follow the queries that will run.** (`matter`, `effective_due_date`) for
listing a matter's deadlines by date, `Reminder.scheduled_at` for the periodic "which
reminders are due" scan, and `Delivery.status` for finding stuck or pending deliveries.

## Business days and bank holidays

Data source: `https://www.gov.uk/bank-holidays.json`, free and keyless. It returns one
calendar per division (`england-and-wales`, `scotland`, `northern-ireland`), each a list
of events with `title`, `date`, `notes` and `bunting`.

**The calculation is pure.** `matters/services/working_days.py` has no I/O: it takes a
date and a `HolidayCalendar` (a frozen set of holiday dates plus the last year the data
covers) and walks forward day by day until it finds one that is neither a weekend day
nor a holiday. That makes it trivially testable and lets the same function be used from
the API and from background tasks. Divisions genuinely differ, which the tests pin down
with real dates: Easter Monday is a holiday in England and Wales and in Northern
Ireland but not in Scotland, and the 2026 World Cup bank holiday (15 June) exists only
in Scotland.

**Dates beyond the data horizon are flagged, not refused.** GOV.UK only publishes a few
years ahead (currently up to 2029). A deadline after the last covered year is still
moved off weekends, but `is_unverified` is set because unannounced holidays cannot be
checked. This matters for long-lived deadlines such as trademark renewals.

**The client degrades in three steps.** `matters/services/holidays.py`:
1. Serves the feed from a Redis cache entry that expires after 24 hours.
2. On a miss, downloads it with explicit connect/read timeouts (3.05s / 5s), validates
   every division, and only then stores it, both as the 24-hour entry and as a
   "last good copy" with no expiry. A malformed feed is never cached.
3. If GOV.UK is down or returns bad data, it falls back to that last good copy. If there
   is no copy at all, it raises `HolidayDataUnavailableError`; the caller leaves
   `effective_due_date` empty so it can be computed once the feed is back.

**No bundled copy of the feed as a final fallback.** It would remove the "no data at
all" case, but GOV.UK adds holidays at short notice (the 2022 Platinum Jubilee, the
2022 State Funeral, the 2026 World Cup holiday in Scotland). A copy shipped with the code
silently ages, and a wrong deadline is worse than one visibly marked as not computed
yet. The snapshot in `tests/fixtures/` is test data only.

**The API request never calls GOV.UK.** Creating a deadline reads the holiday data from
the cache only (fresh or last good copy). If nothing is cached, the deadline is saved
with an empty `effective_due_date`, its reminders are scheduled from the original due
date, and the request queues `refresh_effective_due_dates`. That task downloads the feed
(retrying with backoff while GOV.UK is down), computes the missing dates and reschedules
the reminders that have not been sent. The same task runs when a worker starts, so the
cache is warm before the first request, and daily through Beat, which also re-checks
`is_unverified` deadlines in case GOV.UK has published another year.

## Fake messaging provider

A sandbox provider at `POST /fake-provider/messages/` (app `fake_provider`). It takes
`delivery_id`, `channel`, `recipient` and `body`, and behaves like an unreliable real
provider:
- `202` with a new `provider_message_id` when it accepts a message.
- `503` for a share of attempts (`FAKE_PROVIDER_FAILURE_RATE`, default 0.2). Nothing is
  accepted, so a retry is safe.
- For another share (`FAKE_PROVIDER_TIMEOUT_RATE`, default 0.1) it accepts the message
  and then answers only after `FAKE_PROVIDER_TIMEOUT_SECONDS` (default 10), longer than
  any sensible client timeout. This is the dangerous case in real life: the client gives
  up, but the message did go out.
- Idempotent by `delivery_id`: once a message is accepted, the same `delivery_id`
  returns `200` with the same `provider_message_id` and sends nothing new. That is what
  makes the timeout case safe to retry.
- After accepting, it sends a `sent` and then a `delivered` webhook to `WEBHOOK_URL`,
  each with its own `event_id`, signed with HMAC-SHA256 over `"<timestamp>.<body>"`
  (headers `X-Fake-Provider-Timestamp` and `X-Fake-Provider-Signature`). Each webhook is a
  separate Celery task with a delay, so they can arrive out of order. If the receiver is
  unreachable, the task retries with exponential backoff and jitter, reusing the same
  `event_id` so the receiver can deduplicate.

**Called over HTTP even though it lives in the same project.** Calling the view as a
Python function would make timeouts, connection errors and serialization impossible to
exercise. Going through HTTP keeps the client honest and means swapping in a real
provider is a URL and credentials change.

**Deterministic failures without shared state.** Each attempt's outcome comes from a hash
of `FAKE_PROVIDER_SEED`, the `delivery_id` and the attempt number, not from a shared
random generator. The same requests behave the same way across gunicorn workers and
restarts, and a retry (a new attempt number) can get a different outcome than the first
try, as a real flaky provider would.

**State in Redis, not in the database.** Accepted messages and attempt counters live in
the cache for 24 hours, written with `add` (Redis `SET NX`), so two concurrent requests
with the same `delivery_id` cannot both be accepted. It is a sandbox; a database table
would be schema for something that does not exist in production.

**Known gap: no authentication on the fake provider.** A real provider would require an
API key. It was left out because the endpoint only exists to be called by this service
inside the compose network.

## Delivery pipeline

Celery over Redis is at-least-once: a task can run twice (a redelivered message, Beat
queueing the same delivery again, a retry after a timeout that actually got through).
The pipeline does not try to prevent duplicate runs; it makes them harmless.

1. **Beat, every 30 seconds** (`dispatch_due_reminders`): creates a `Delivery` for every
   reminder whose `scheduled_at` has passed and has none yet, with
   `bulk_create(ignore_conflicts=True)`. The one-to-one link between reminder and delivery
   means overlapping runs cannot create a second one. It queues a send task per new
   delivery with `transaction.on_commit`, so a worker never looks for a row that is not
   committed yet.
2. **Worker** (`send_delivery`): claims the delivery inside a transaction with
   `select_for_update(skip_locked=True)`. Only a `pending` delivery, or a `sending` one
   whose claim is older than 60 seconds, can be claimed; the claim moves it to `sending`,
   increments `attempts` and stores `claimed_at`. A second worker skips the locked row
   instead of waiting, and a run that finds nothing to claim does nothing.
3. **Send**: the message goes to the provider with `delivery_id` as its idempotency key
   and explicit connect/read timeouts.
   - Accepted: stores `provider_message_id` and moves `sending` to `sent` in one
     conditional `UPDATE`, so a webhook that already set `delivered` is not undone.
   - Timeout, connection error, 429 or 5xx: back to `pending` with `last_error`, retried
     with exponential backoff and full jitter (up to 5 retries, 5s base, 300s cap). If a
     timed-out attempt did reach the provider, the retry gets the same
     `provider_message_id` back instead of a second message.
   - Other 4xx, or the last retry failing: `failed`, with the error in `last_error`.
4. **Recovery**: the same Beat run re-queues deliveries that look lost: `sending` with an
   expired claim (the worker died mid-send) or `pending` for more than 10 minutes (the
   queued task was lost). `task_acks_late` and `task_reject_on_worker_lost` also make Redis
   redeliver a task whose worker died, after the broker's visibility timeout (1 hour by
   default); the Beat sweep is what recovers it within a minute.

**The `Delivery` table is the dead-letter queue.** Celery over Redis has no native DLQ. A
delivery that runs out of retries stays in the table as `failed`, with `attempts` and
`last_error`. It is durable (Postgres, not Redis), listed by `GET
/api/deliveries/?status=failed` and in the admin, and re-driven by `POST
/api/deliveries/{id}/retry/`, which moves it back to `pending` and queues a new send task
with a fresh set of retries. That is safe because the delivery keeps its `delivery_id`: if
the provider did accept an earlier attempt, it returns the same message instead of
sending a second one.

**Re-driving is manual on purpose.** A delivery fails for good either on a `4xx` (a
recipient or message the provider rejects, which would fail again on every retry) or
after an outage longer than the retry window. Retrying all of them automatically would
loop on the first kind and could send reminders for deadlines that have already passed.
As with an SQS dead-letter queue, a person looks at the error and decides; in production
the number of `failed` deliveries would also raise an alert.

**The provider is a `Protocol`.** `notifications/providers/base.py` defines
`MessagingProvider.send(OutgoingMessage) -> SendResult` and two errors (temporary,
permanent). `HttpMessagingProvider` is the only implementation; the URL comes from
`MESSAGING_PROVIDER_URL`, which points at the fake provider by default.

**Rate limiting.** `send_delivery` has a Celery `rate_limit` (`MESSAGING_PROVIDER_RATE_LIMIT`,
default `20/s`). It applies per worker process, so the real ceiling is that times the
number of workers; a global limit would need a shared token bucket in Redis.

## Webhook receiver

`POST /webhooks/provider/` takes the provider's status events (`event_id`,
`delivery_id`, `provider_message_id`, `status` of `sent`, `delivered` or `failed`).

1. **Signature first, on the raw body.** The HMAC-SHA256 of `"<timestamp>.<body>"` is
   checked against the raw request bytes before DRF parses anything, since re-serialising
   the JSON could change the bytes. The comparison uses `hmac.compare_digest`, which
   takes the same time wherever the strings differ. A timestamp more than 5 minutes away
   from now is rejected, so a captured webhook cannot be replayed later. Any failure
   returns `401` with a generic message; the specific reason only goes to the log.
2. **Deduplicate.** The event is stored with `get_or_create` on the unique
   `provider_event_id`; a second copy returns `200` with `duplicate` and changes nothing.
3. **Only move forward.** The delivery row is locked (`select_for_update`) and the new
   status is applied only from an allowed previous status: `sent` from
   `pending`/`sending`/`failed`, `delivered` from those plus `sent`, `failed` from
   `pending`/`sending`/`sent`. A late `sent` after `delivered` is stored but `ignored`.
   `failed` can move forward because the provider knows better than our worker, which
   may have given up on timeouts for a message that did go out.
4. **Fill in the provider's message id** if the worker never got it (its request timed
   out after the provider had accepted).

Steps 2 to 4 run in one transaction: if anything fails, the event is not stored either,
the provider gets a `5xx` and retries. Events for an unknown `delivery_id` are stored
unprocessed (`processed_at` empty, no delivery link) and answered with `200`; a `4xx`
would make the provider retry forever something that can never succeed.

**The receiver has its own signature code instead of importing the fake provider's.**
The receiver implements the provider's documented scheme; the sandbox app would not
exist in production. A test signs with the fake provider's code and verifies with the
receiver's, so the two cannot drift apart.

## API

All endpoints are under `/api/`, JSON in and out.

| Method and path | What it does |
|---|---|
| `POST /api/auth/token/` | Exchange `username` and `password` for a token |
| `GET, POST /api/matters/` | List or create your matters |
| `GET /api/matters/{id}/` | A matter with its deadlines |
| `GET, POST /api/deadlines/` | List (`?matter=<id>`) or create deadlines, with their reminders |
| `GET /api/deadlines/{id}/` | A deadline with its reminders and their delivery status |
| `GET /api/reminders/` | List reminders (`?deadline=<id>`) with their delivery status |
| `GET /api/deliveries/` | List deliveries (`?status=`, `?reminder=<id>`) with attempts, last error and provider events |
| `GET /api/deliveries/{id}/` | A delivery with its full history |
| `POST /api/deliveries/{id}/retry/` | Send a `failed` delivery again (`202`); any other status is a `409` |

**Authentication: DRF tokens.** Every endpoint except the token one requires
`Authorization: Token <key>`. Tokens over Basic auth so the password is sent once, not on
every request. The token endpoint keeps the anonymous rate limit (DRF's built-in view
disables it), so passwords cannot be guessed at full speed.

**Each user only sees their own data.** Querysets are filtered by the owner of the
matter, so another user's matter, deadline or reminder is a `404`, not a `403`, and
creating a deadline on another user's matter fails with the same error as a matter id
that does not exist. Neither response reveals that the object exists.

**Creating a deadline creates its reminders.** The body takes `matter`, `due_date` (today
or later) and up to 10 `reminders`, each `{days_before, channel, recipient}`. A reminder
is scheduled at 09:00 UK time `days_before` days before the effective due date, which is
09:00 UTC in winter and 08:00 UTC in summer. The recipient is checked against the
channel: an email address for email, an international (E.164) number for SMS. A reminder
whose time has already passed is sent on the next Beat run rather than rejected: for a
legal deadline, late is better than never.

**One error format.** A custom DRF exception handler turns every error into:

```json
{"error": {"code": "validation_error", "message": "Invalid input.", "details": {"due_date": ["Due date cannot be in the past."]}}}
```

`code` is stable for clients to branch on (`validation_error`, `not_authenticated`,
`not_found`, `throttled`, ...); `details` holds per-field messages for validation errors
and is `null` otherwise. The webhook receiver uses the same shape for its `401`.

**Pagination, throttling and no N+1.** Lists are paginated (`?page=`, 20 per page).
Authenticated users are limited to 600 requests a minute and anonymous clients to 30,
counted in Redis. The provider-facing endpoints (webhook receiver, fake provider) are
exempt: limiting them would only make the provider retry. Every list and detail loads
its related rows with `select_related`/`prefetch_related`, and a test checks that the
number of queries for the deadline and reminder lists does not grow with the number of
rows.

## Testing approach

Few tests, aimed at what would hurt in production:
- Business-day calculation, parametrized with real dates from the GOV.UK feed: the
  Christmas 2026 case (Friday 25 to Tuesday 29, skipping the weekend and the Boxing
  Day substitute), Easter per division, Scotland-only holidays, Northern Ireland
  substitute days, and both sides of the 2029/2030 data horizon.
- Holidays client: a successful download is cached and reused and the request carries
  its timeout; connection errors, timeouts and HTTP errors fall back to the last good
  copy; no copy at all raises; a malformed feed is rejected and never cached.
- Fake provider: a repeated `delivery_id` returns the same message and sends nothing new;
  a simulated failure accepts nothing and a retry can succeed; a simulated timeout still
  accepts, so the retry gets the same message; webhook signatures match the body and
  change if the body or timestamp is tampered with; invalid bodies are rejected; outcomes
  are reproducible and follow the configured rates.
- Delivery pipeline, against the real database: running the send task twice calls the
  provider once; temporary failures (503, timeout) are retried with the same
  `delivery_id` until sent; exhausted retries end in `failed` with the error kept; a 4xx
  fails without retrying; a late provider answer does not undo a `delivered` set by a
  webhook; the claim only takes pending or abandoned deliveries; the Beat scan creates
  one delivery per due reminder however often it runs, ignores future reminders, and
  picks up a delivery abandoned by a dead worker.
- Webhook receiver, against the real database: a valid event moves the delivery forward
  and is linked to it; a wrong secret, a stale timestamp, missing headers or a tampered
  body give `401` and store nothing; an invalid body gives `400`; a duplicate event is
  stored and applied once; out-of-order events never move a delivery backwards; the
  provider's `delivered` overrides a `failed` recorded by our worker; an unknown delivery
  is kept unprocessed. One integration test runs the fake provider's real webhook task
  with its HTTP call routed into the receiver, and checks the delivery ends `delivered`.
- API, with real token authentication: requests without a token get `401` in the
  standard error format; the demo user created on startup can get a token and use it;
  users only see their own matters, and another user's matter is a `404`; the Christmas
  2026 deadline comes back with `2026-12-29` and both reminders scheduled at 09:00 UK
  time; with no cached holiday data the deadline is saved without an effective date and
  the background task completes it and reschedules the reminders; past due dates, a
  recipient that does not fit its channel and out-of-range `days_before` are rejected;
  a deadline on another user's matter is rejected as if the matter did not exist; the
  query count of the deadline, reminder and delivery lists does not grow with the number
  of rows.
- Dead-letter queue: `?status=failed` lists only the user's failed deliveries with their
  error; a delivery's detail shows the provider's events in order; retrying a failed
  delivery sends it again with the same `delivery_id`; every other status gets `409` and
  the provider is not called; another user's delivery can be neither seen nor retried.

Only the external HTTP calls are mocked. Everything else (parsing, validation, the cache
logic, the database queries and locks, the Celery tasks and their retries, which run
eagerly) runs for real. The clock is pinned with `time-machine` where dates matter.

## Decisions made for this skeleton

**Custom user model from the start.** `matters.User` (a plain `AbstractUser` subclass,
`AUTH_USER_MODEL = "matters.User"`) replaces Django's default `auth.User`, with no extra
fields for now. The domain here (matters, deadlines, reminders, deliveries) has no
concept of a user at all; the only place Django's auth system is exercised is
`/admin/`. Swapping the user model later, after real migrations exist and other tables
may reference it, ranges from a bigger migration than it looks like to a rewrite of
the FKs involved; doing it now, before any other migration exists, costs one file and
one settings line. It lives in `matters` rather than a dedicated `accounts`/`users` app
to avoid a fourth app for a model with no custom fields.

**Poetry, non-package mode.** This is a service, not a library, so there is nothing to
build or publish; `package-mode = false` skips the packaging metadata Poetry would
otherwise require. `poetry.lock` is committed so the image and any local run install the
exact same resolved versions.

**Dependency pinning with `~=`.** Most dependencies use the compatible-release operator
(for example `celery (~=5.7)`, `django (~=5.2.0)`) instead of spelled-out
`>=x,<y` ranges. It expresses the same intent (take patch/minor fixes, never jump a
breaking major or minor) in less text. Five packages
(`djangorestframework`, `psycopg`, `requests`, `mypy`, `django-stubs`)
keep an explicit `>=a.b.c,<next-major` range instead, because their current minimum has
a patch component that `~=` cannot express without also narrowing the upper bound
further than intended.

**PostgreSQL from the start, no SQLite.** The target deployment is Postgres (needed for
`select_for_update(skip_locked=True)` claims later on), so the skeleton already points
at it through `psycopg[binary]` (psycopg 3, which Django 5.2 supports natively) instead
of deferring that switch to a later commit.

**Settings read from plain `os.environ`, no extra settings library.** `django-environ`
or `python-decouple` would add a dependency to parse what is, here, a handful of
strings with sensible defaults (`DJANGO_SECRET_KEY`, `DJANGO_DEBUG`,
`DJANGO_ALLOWED_HOSTS`, the `POSTGRES_*` and `REDIS_URL` variables). `os.environ.get`
with a default argument covers it.

**Celery without a result backend.** `config/celery.py` wires the Celery app to Django
settings and autodiscovers `tasks.py` per app, and `CELERY_BROKER_URL` points at Redis.
There is deliberately no result backend: delivery tasks are fire-and-forget and their
outcome is recorded in the `Delivery` model, not in a Celery result store, so a result
backend would be a piece with no reader.

**A dependency worth calling out: `packaging`.** `kombu` (Celery's transport layer)
imports `packaging.version.Version` when the Redis transport loads, but does not declare
`packaging` as one of its own dependencies. It was only present by accident, pulled in
transitively by the dev tools (ruff/mypy). `poetry install --no-root --only main` (the
command the Dockerfile uses) does not install dev-only dependencies, so `worker` and
`beat` crashed with `ModuleNotFoundError: No module named 'packaging'` the first time
they tried to connect to Redis. Fixed by adding `packaging` explicitly as a main
dependency.

**`/health/` checks the real dependencies, not just "the process is up".** It runs
`SELECT 1` against the default database connection and a `PING` against Redis, returning
503 if either fails. That is also what the `web` service's Docker healthcheck polls.

**Dockerfile: multi-stage, non-root user, gunicorn.** The builder stage installs Poetry
and resolves dependencies into an in-project virtualenv; the final stage copies only that
virtualenv and the application code, and runs as an unprivileged `appuser`. The image's
default command is `gunicorn config.wsgi:application`; `manage.py runserver` is a
development server and is not meant to run as the main process of a container.

**gunicorn with 3 workers and 4 threads each.** With gunicorn's default of a single
sync worker, one simulated provider timeout (a request sleeping inside `web`) would
block the whole API for its duration. Threads fit here because the work is I/O-bound.

**Separate `test` and `runtime` targets.** The `test` target adds the dev dependencies
(pytest, ruff, mypy) on top of the main ones; the `runtime` target never contains them.
`runtime` is the last stage, which makes it the default build target, and compose also
names it explicitly for `web`, `worker` and `beat`. One trade-off: `tests/` is in the
build context for the `test` target, so its files are also copied into the runtime
image. They are small and never executed there; keeping a single `COPY . .` was
preferred over maintaining a second list of paths.

**compose.yaml needs no `.env` file to exist.** Every variable is interpolated as
`${VAR:-default}` directly in `compose.yaml`, so `docker compose up --build` works with
zero setup. `.env.example` documents the variables available to override, and
`.env.example` is, by contents, also the right starting point if a real `.env` is ever
needed on a given machine (compose picks it up automatically if you create it; it is
intentionally not committed since `.env` is for local overrides, not shared defaults).
The `web`, `worker` and `beat` services share one environment block through a YAML
anchor (`x-django-env`) instead of repeating the same variables three times.

**Postgres volume mounted at `/var/lib/postgresql`, not `.../data`.** Starting with the
Postgres 18 image, the official entrypoint stores data under a major-version-specific
subdirectory and expects the volume mounted one level up, at `/var/lib/postgresql`;
mounting directly at `/var/lib/postgresql/data` (the pattern used by older Postgres
images) makes the container refuse to start.

**`.dockerignore` as an allowlist, not a blocklist.** It starts with `*` (ignore
everything) and then un-ignores only what the running service needs
(`manage.py`, `pyproject.toml`, `poetry.lock`, `config`, `matters`, `notifications`,
`fake_provider`, `tests`). Anything added to the repo later that is not explicitly allowed stays
out of the build context and the image by default, which also means local planning
material kept in the repo (for example `CONTEXT.md` or `claude_context/`) never needs to
be named in `.dockerignore` to be excluded, nor does it need to live outside the project
directory.

## Status

Done: Django project, Docker/compose, env-based settings, Celery wiring, `/health/`,
the data model with its migrations and admin registration, the business-day
calculation, the GOV.UK holidays client, the fake messaging provider, the delivery
pipeline (Beat scan, claim, send task with retries), the signed webhook receiver, and
the API for matters, deadlines, reminders and deliveries (token auth, per-user data,
one error format, pagination, throttling, manual retry of failed deliveries), and their
tests (runnable locally or in Docker). A reminder created through the API goes end to
end to `delivered`. Not done yet: the manual test plan and example requests.
