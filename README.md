# deadline-guard

A deadline and reminder engine. Matters have deadlines. When a deadline falls on a weekend
or a UK bank holiday, it rolls over to the next business day. Reminders before each deadline
are sent through a sandboxed messaging provider, which confirms delivery with signed webhooks.

Stack: Django 5.2, Django REST Framework, PostgreSQL 18, Celery 5 with Redis 8.

**Why this track.** It is a small domain with real reliability problems: messages must never
be sent twice, every step must be safe to retry, and callbacks arrive late, twice or out of
order. That maps directly to at-least-once queues, idempotency and signed webhooks, which is
the kind of backend work I do day to day. **Why GOV.UK bank holidays.** It is the official
source, free and keyless, and split by division (England and Wales, Scotland, Northern
Ireland). It also brings two real edge cases: the same date is a holiday in one division but
not another, and only a year or two ahead is published.

## Run it

```bash
docker compose up --build
```

You don't need any accounts, API keys or `.env` file. Every setting has a working default;
`.env.example` lists the ones you can override.

On startup, `web` runs the migrations and then sets up the demo data:

| What | Value |
|---|---|
| Demo user (API and admin) | `demo` / `dev-insecure-demo-password-change-me` |
| Health check | `GET http://localhost:8000/health/` returns `{"status": "ok"}` once Postgres and Redis both answer |
| Admin | http://localhost:8000/admin/ |
| API root | http://localhost:8000/api/ (after logging in to the admin, the API can also be browsed in HTML) |

### Data it loads and creates

- **UK bank holidays** come from `https://www.gov.uk/bank-holidays.json`, for each division:
  England and Wales, Scotland, Northern Ireland.
- **Example matters** are created for the demo user, once. Each one shows a different behaviour:

| Matter | Due date | What it shows |
|---|---|---|
| TM-DEMO-001 | next 25 Dec | Rolls over Christmas, the weekend and Boxing Day: 2026-12-25 becomes 2026-12-29 |
| TM-DEMO-002 | today | Reminders are due right away, so deliveries, retries and webhooks show up in the admin within a minute |
| TM-DEMO-003 | 2027-03-29 | Easter Monday in England and Wales: becomes 2027-03-30 |
| TM-DEMO-004 | 2027-03-29 | Same date in Scotland, where it is not a holiday: stays 2027-03-29 |
| TM-DEMO-005 | 2031-06-02 | GOV.UK has not published 2031 yet, so the date is kept and flagged `is_unverified` |

### Things to try

Follow the [manual test plan](#manual-test-plan): it walks through the API, the admin and
the failure cases, command by command.

### Tests

```bash
docker compose run --rm --build tests
```

Or run them locally against the compose Postgres:

```bash
poetry install && docker compose up -d db
poetry run pytest && poetry run ruff check . && poetry run mypy .
```

The tests use a real Postgres database, factory-boy factories, mocked HTTP, an in-memory
cache and eager Celery. They never call the network.

## How it works

![Deadline and reminder delivery flow](docs/Deadline-guard.png)

1. **Deadline created** (`POST /api/deadlines/`). The effective due date is worked out from
   the bank holidays already cached in Redis, so the request never waits for GOV.UK. One
   `Reminder` row is stored per reminder, scheduled for 09:00 Europe/London `days_before`
   days before the effective date.
2. **Dispatch** (Celery Beat, every 30 s). For each due reminder, a `Delivery` (status
   `pending`) is created, and a `send_delivery` task is queued in Redis once the
   transaction commits.
3. **Send** (Celery worker). The worker claims the delivery atomically (`sending`) and calls
   the provider with the delivery's UUID as the idempotency key. If the provider accepts it,
   the status becomes `sent`. If it fails, the worker retries with exponential backoff, up
   to 5 times. After that, or after a permanent error, the status becomes `failed`.
4. **Provider callback.** The fake provider posts signed status webhooks to
   `/webhooks/provider/`: `sent` after about 1 s, then `delivered` after about 3 s. Each
   event is stored as a `WebhookEvent` linked to its delivery, and moves the status forward:
   `delivered`.
5. **Manual re-drive.** A `failed` delivery can be sent again with
   `POST /api/deliveries/{id}/retry/`. This works like a dead-letter queue that is
   re-driven by hand.

```
pending -> sending -> sent -> delivered
              |                  ^
              v                  |  (late webhook)
            failed --(retry)--> pending
```

## Compose services

| Service | Role |
|---|---|
| `db` | PostgreSQL. Holds all application data |
| `redis` | Celery broker (the task queue) and Django cache |
| `web` | Django and DRF on gunicorn: API, admin, webhook receiver and the fake provider. Runs the migrations and the demo setup on start |
| `worker` | Celery worker: sends deliveries, refreshes bank holidays, posts the fake provider's webhooks |
| `beat` | Celery Beat: triggers the periodic tasks below |
| `tests` | Runs the test suite. Behind the `test` profile, so `up` never starts it |

The fake provider is a Django app inside `web`, at `/fake-provider/messages/`. Pointing
`MESSAGING_PROVIDER_URL` at a real provider replaces it.

## API

All endpoints except the token one need `Authorization: Token <token>`. Each user only
sees their own matters; anything else returns 404. Lists are paginated (20 per page).
Errors share one shape: `{"error": {"code", "message", "details"}}`.

| Endpoint | What it does |
|---|---|
| `POST /api/auth/token/` | Exchange `username` and `password` for a token |
| `GET, POST /api/matters/` | List or create your matters (`reference`, `title`, `division`) |
| `GET /api/matters/{id}/` | A matter with its deadlines |
| `GET, POST /api/deadlines/` | List (`?matter=`) or create a deadline with up to 10 reminders |
| `GET /api/deadlines/{id}/` | A deadline with its reminders and their delivery status |
| `GET /api/reminders/` | List reminders (`?deadline=`) with their delivery status |
| `GET /api/deliveries/` | List deliveries (`?status=`, `?reminder=`) with attempts, last error and provider events |
| `GET /api/deliveries/{id}/` | One delivery with its full event history |
| `POST /api/deliveries/{id}/retry/` | Re-send a `failed` delivery (202). Any other status returns 409 |
| `POST /webhooks/provider/` | Provider status callbacks, HMAC-signed. No token |
| `POST /fake-provider/messages/` | The sandboxed provider. No token |
| `GET /health/` | Checks Postgres and Redis. Returns 200 or 503 |

## Celery and Redis

| Task | Trigger | What it does |
|---|---|---|
| `dispatch_due_reminders` | Beat, every 30 s | Creates the deliveries for due reminders and queues one `send_delivery` per delivery. Also re-queues stalled or abandoned ones |
| `send_delivery` | Queued by dispatch | Sends one delivery. Retries with full-jitter backoff (5 s base, 300 s cap, 5 retries), rate limited to 20 per second |
| `refresh_effective_due_dates` | Worker start, Beat daily, and when a deadline was created without holiday data | Downloads the bank holidays and fills in effective dates that are missing or unverified |
| `post_webhook` | Queued by the fake provider | Delivers the signed `sent` and `delivered` callbacks, with retries |

What Redis stores:

- **The Celery queue.** Tasks are acknowledged late (`acks_late`) and taken one at a time
  (`prefetch_multiplier=1`), so a task whose worker crashes is redelivered.
- **The bank holidays cache.** A fresh copy that expires after 24 h, plus a last-good copy
  with no expiry, which is used when GOV.UK is down.
- **The fake provider's idempotency keys,** one per delivery UUID, so re-sending a message
  never produces a second one.

## Edge cases handled

- **Weekends and bank holidays roll forward,** using the division's calendar. Substitute
  days (for example when Christmas falls on a Saturday) are included.
- **GOV.UK down at create time.** The deadline is saved without an effective date and the
  refresh task fills it in later. API requests never block on GOV.UK.
- **Dates beyond the published years** are kept as entered and flagged `is_unverified`, then
  re-checked by the daily refresh.
- **Past due dates are rejected.** Reminders are always computed at 09:00 London time,
  including across daylight saving time changes.
- **Duplicate sends.** A reminder has at most one delivery (OneToOne). A delivery is claimed
  with `SELECT ... FOR UPDATE SKIP LOCKED`. The provider deduplicates on the delivery UUID.
- **Crashed workers.** A claim expires after 60 s and the delivery is picked up again. A
  delivery stuck in `pending` is re-queued after 10 minutes.
- **Provider timeouts and 5xx/429 responses** are temporary errors and are retried. Other
  4xx responses are permanent and fail the delivery straight away.
- **Webhooks**
  - **Forged or replayed:** rejected by the HMAC-SHA256 signature check and a 5-minute
    timestamp window.
  - **Duplicate:** ignored, since there is a unique event id.
  - **Out of order:** a status never moves backwards.
  - **Late:** a `delivered` webhook can still move a `failed` delivery forward.
- **The status always moves forward,** because every status write is a conditional UPDATE.
- **Throttling:** 30 requests per minute anonymous, 600 per minute per user. The webhook and
  the fake provider are exempt.

## Admin

Log in at `/admin/` as `demo`. You can follow a reminder end to end, from Matter to Deadline
to Reminder to Delivery to WebhookEvent:

- **Matters and Deadlines:** due date next to the effective date, and the `is_unverified` flag.
- **Reminders:** when each one is scheduled, and on which channel.
- **Deliveries:** filter by status. Each delivery shows its attempts, last error, provider
  message id and, inline, every webhook event received for it, with its payload and
  timestamps.
- **Webhook events:** the raw event log, linked back to its delivery.

## Scaling and performance

- **Sending is I/O-bound.** The worker spends its time waiting on the provider, so the GIL is
  not the limit. The lever is the Celery pool: more prefork processes, more workers, or a
  gevent pool for many concurrent HTTP calls. That is why the code has no threads or async.
- **No Memcached.** Redis is already there and serves as the cache.
- **No N+1.** List endpoints use `select_related` and `prefetch_related`; tests check the
  query count stays the same as the number of rows grows.
- **Slow work stays out of requests.** GOV.UK and the provider are only called from workers.
- **Profiling**, if needed: `django-silk` or `EXPLAIN ANALYZE` for the API queries, and
  Celery task timings plus queue depth (Flower or Redis `LLEN`) for the pipeline.

## Known limitations

- **Lost webhooks.** A delivery stays in `sent` if the provider's `delivered` webhook never
  arrives. Nothing asks the provider for the final status yet.
- **Effective dates on old reminders.** When a recomputed effective date changes, only
  reminders that have not been sent yet are rescheduled.
- **Manual re-drive only.** `failed` deliveries are only retried by hand.
- **Dates only.** Deadlines are dates, with no time of day. Bank holidays are UK only.

## What I would change before production

- **Reconciliation.** A periodic task that asks the provider for the status of deliveries
  stuck in `sent`, to cover lost webhooks.
- **Secrets.** Real secrets come from a secret manager, `DEBUG` is off, and `ALLOWED_HOSTS`
  is set explicitly.
- **A real provider.** Swap in a real provider, and have Redis persist to disk, or move to a
  managed broker such as SQS.
- **Monitoring.** Metrics and alerts on the failed-delivery rate and on queue depth, plus
  structured logs.
- **Data retention.** A policy for `WebhookEvent` payloads, which contain recipient data.

## How I used AI tools

I used Claude code to help me along the project, ask for django best practices since I needed to refresh my knowledge, and to review my code. 
I used it heavily with the fake provider, the webhook signing and testing.

## Manual test plan

Everything above runs with one command and the demo data loads on its own. This is the
manual part: a guided tour with 3 terminals and a browser. Start from a clean state so the
results match:

### 0. Start (terminal 1)

```bash
docker compose down -v
docker compose up --build
```

Check: the `web` log shows `Created demo user "demo".` and `Created demo data for "demo".`

### 1. Watch the worker (terminal 2)

```bash
docker compose logs -f worker
```

Leave it open: it shows the dispatch every 30 s, sends, retries with their countdown, and
the webhooks.

### 2. Health and token (terminal 3)

```bash
curl -s localhost:8000/health/

TOKEN=$(curl -s -X POST localhost:8000/api/auth/token/ \
  -d username=demo -d password=dev-insecure-demo-password-change-me \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['token'])")
echo $TOKEN
```

Check: `{"status": "ok"}` and a token.

### 3. Seeded deadlines (browser)

Open http://localhost:8000/admin/matters/deadline/ and log in as `demo` /
`dev-insecure-demo-password-change-me`.

Check: the effective dates from [the table above](#data-it-loads-and-creates). TM-DEMO-003
and TM-DEMO-004 have the same due date but different results: Easter Monday is a bank
holiday in England and Wales, not in Scotland. TM-DEMO-005 is flagged unverified.

![admin-matters-deadline](docs/admin-matters-deadline.png)

### 4. Delivery pipeline (browser, about a minute after startup)

Open http://localhost:8000/admin/notifications/delivery/

Check:
- The 2 TM-DEMO-002 deliveries are `delivered`.

![admin-notifications-delivery](docs/admin-notifications-delivery.png)

- Opening one shows, inline at the bottom, its 2 webhook events (`sent` and `delivered`)
  with their payloads. The links lead from Delivery to Reminder, Deadline and Matter.

![admin-notifications-delivery-details](docs/admin-notifications-delivery-details.png)

- A delivery with 2 or more attempts hit a fake provider failure or timeout; terminal 2
  shows the retry.
- With the admin session open, http://localhost:8000/api/deliveries/ shows the same data
  in the browsable API.

### 5. Create a deadline (terminal 3)

```bash
curl -s -X POST localhost:8000/api/deadlines/ -H "Authorization: Token $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"matter": 1, "due_date": "2027-12-25", "reminders": [
        {"days_before": 7, "channel": "email", "recipient": "paralegal@example.com"},
        {"days_before": 1, "channel": "sms", "recipient": "+447700900123"}]}' | python3 -m json.tool
```

Check: `effective_due_date` is `2027-12-29` (Saturday, Sunday and the two substitute days
skipped), reminders at `2027-12-22T09:00:00Z` and `2027-12-28T09:00:00Z`, and
`delivery_status` `null` because they are not due yet.

### 6. Validation and error format

```bash
curl -s -X POST localhost:8000/api/deadlines/ -H "Authorization: Token $TOKEN" \
  -H 'Content-Type: application/json' -d '{"matter": 1, "due_date": "2020-01-01"}'; echo
curl -s localhost:8000/api/matters/9999/ -H "Authorization: Token $TOKEN"; echo
curl -s localhost:8000/api/matters/; echo
```

Check: 3 errors with the same shape `{"error": {"code", "message", "details"}}`:
`validation_error` with the detail on `due_date`, then `not_found`, then
`not_authenticated`.

### 7. Unsigned webhook

```bash
curl -s -X POST localhost:8000/webhooks/provider/ -H 'Content-Type: application/json' -d '{}'; echo
```

Check: `invalid_signature` (401).

### 8. Worker down

```bash
docker compose stop worker

DEADLINE=$(curl -s -X POST localhost:8000/api/deadlines/ -H "Authorization: Token $TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"matter\": 2, \"due_date\": \"$(date +%F)\", \"reminders\": [
        {\"days_before\": 7, \"channel\": \"email\", \"recipient\": \"a@example.com\"}]}" \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['id'])")

# wait about 40 s
curl -s "localhost:8000/api/reminders/?deadline=$DEADLINE" -H "Authorization: Token $TOKEN" | python3 -m json.tool
```

Check: `delivery_status` is still `null`. Beat keeps queueing the dispatch in Redis, but
nothing runs it.

```bash
docker compose start worker
# wait about 45 s, then run the same GET again
```

Check: `delivered`, and only one new delivery in the admin. Nothing was lost or sent twice.
Restart `docker compose logs -f worker` in terminal 2, since it stops with the worker.

### 9. A provider that always fails

```bash
FAKE_PROVIDER_FAILURE_RATE=1 docker compose up -d web

curl -s -X POST localhost:8000/api/deadlines/ -H "Authorization: Token $TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"matter\": 3, \"due_date\": \"$(date +%F)\", \"reminders\": [
        {\"days_before\": 7, \"channel\": \"email\", \"recipient\": \"b@example.com\"}]}" > /dev/null

# terminal 2 shows the retries with a growing backoff; wait 2 to 3 minutes
curl -s "localhost:8000/api/deliveries/?status=failed" -H "Authorization: Token $TOKEN" | python3 -m json.tool
```

Check: one `failed` delivery with `attempts` 6 and `last_error` `Provider returned 503`.

### 10. Manual re-drive

```bash
docker compose up -d web   # back to the default failure rate

FAILED=$(curl -s "localhost:8000/api/deliveries/?status=failed" -H "Authorization: Token $TOKEN" \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['results'][0]['id'])")
curl -s -w "\n%{http_code}\n" -X POST localhost:8000/api/deliveries/$FAILED/retry/ -H "Authorization: Token $TOKEN"

# wait about 30 s
curl -s localhost:8000/api/deliveries/$FAILED/ -H "Authorization: Token $TOKEN" | python3 -m json.tool
curl -s -X POST localhost:8000/api/deliveries/$FAILED/retry/ -H "Authorization: Token $TOKEN"; echo
```

Check: the first retry returns 202 with status `pending`. The delivery then reaches
`delivered`, with 7 attempts and its webhook events (a default-rate failure can add a retry
or two). The second retry returns 409 `conflict`.
