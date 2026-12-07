# deadline-guard

Backend service for a deadline and reminder engine: matters have deadlines, deadlines
that fall on a weekend or a UK bank holiday roll over to the next business day, and
reminders go out through a swappable, sandboxed messaging provider. This is a
work-in-progress take-home project. This document currently covers the skeleton
(project layout, Poetry, Docker, Celery wiring) and the data model, and will grow to
cover the API, resilience design and test plan as those pieces land.

## Running it

One command, no accounts or API keys required:

```bash
docker compose up --build
```

This starts 5 services: `db` (PostgreSQL), `redis`, `web` (Django + DRF via gunicorn),
`worker` (Celery worker) and `beat` (Celery beat). `web` runs database migrations on
startup before serving. Once it reports healthy:

```bash
curl http://localhost:8000/health/
```

returns `{"status": "ok"}` after checking both the database and Redis. All services
work with the built-in defaults; see `.env.example` for the variables you can override
by copying it to `.env`.

## Project layout

```
config/           Django project settings, URLs, WSGI/ASGI, Celery app
matters/          Matters and deadlines (business-day calculation, holiday data)
notifications/    Reminders, deliveries, provider integration, webhooks
fake_provider/    Sandbox messaging provider (fails/times out on purpose, signs webhooks)
```

Three flat apps at the repo root, no `apps/` wrapper directory: the domain is small
enough that the extra nesting would not pay for itself.

## Data model

```
matters:        Matter 1--* Deadline
notifications:  Deadline 1--* Reminder 1--1 Delivery        WebhookEvent (standalone)
```

- **Matter**: a case or file. `reference` is unique; `division` is one of
  `england-and-wales`, `scotland`, `northern-ireland`, the exact keys of the GOV.UK
  bank holidays feed, so it picks which holiday calendar applies.
- **Deadline**: `due_date` is the date as entered; `effective_due_date` is the same
  date moved to the next business day if it falls on a weekend or bank holiday.
  It is nullable so a deadline can still be stored while the holiday feed is
  unavailable, and `is_unverified` marks dates beyond the feed's horizon (GOV.UK only
  publishes a few years ahead).
- **Reminder**: when to notify, through which channel, and to whom.
- **Delivery**: the send job for one reminder, and the equivalent of a job-tracking
  table (`status`, `attempts`, `last_error`, `claimed_at`). See below.
- **WebhookEvent**: every delivery-status callback received from the provider, stored
  once per `provider_event_id`.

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
breaking major or minor) in less text. Six packages
(`djangorestframework`, `psycopg`, `requests`, `factory-boy`, `mypy`, `django-stubs`)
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

**Celery configured, no tasks yet.** `config/celery.py` wires the Celery app to Django
settings and autodiscovers `tasks.py` per app, and `CELERY_BROKER_URL` points at Redis.
There is deliberately no result backend configured: delivery tasks will be fire-and-forget
(their outcome is recorded in the `Delivery` model, not in a Celery result store), so a
result backend would be a piece with no reader. `worker` and `beat` already start
cleanly against the real broker even though `matters/tasks.py` and
`notifications/tasks.py` do not exist yet.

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

**compose.yaml needs no `.env` file to exist.** Every variable is interpolated as
`${VAR:-default}` directly in `compose.yaml`, so `docker compose up --build` works with
zero setup. `.env.example` documents the variables available to override, and
`.env.example` is, by contents, also the right starting point if a real `.env` is ever
needed on a given machine (compose picks it up automatically if you create it; it is
intentionally not committed since `.env` is for local overrides, not shared defaults).
The `web`, `worker` and `beat` services share one environment block through a YAML
anchor (`x-django-env`) instead of repeating the same 9 variables three times.

**Postgres volume mounted at `/var/lib/postgresql`, not `.../data`.** Starting with the
Postgres 18 image, the official entrypoint stores data under a major-version-specific
subdirectory and expects the volume mounted one level up, at `/var/lib/postgresql`;
mounting directly at `/var/lib/postgresql/data` (the pattern used by older Postgres
images) makes the container refuse to start.

**`.dockerignore` as an allowlist, not a blocklist.** It starts with `*` (ignore
everything) and then un-ignores only what the running service needs
(`manage.py`, `pyproject.toml`, `poetry.lock`, `config`, `matters`, `notifications`,
`fake_provider`). Anything added to the repo later that is not explicitly allowed stays
out of the build context and the image by default, which also means local planning
material kept in the repo (for example `CONTEXT.md` or `claude_context/`) never needs to
be named in `.dockerignore` to be excluded, nor does it need to live outside the project
directory.

## Status

Done: Django project, Docker/compose, env-based settings, Celery wiring, `/health/`,
and the data model with its migrations and admin registration. Not done yet: business
logic (business-day calculation, holiday client, dispatch and webhook handling), API and
tests; those are the next commits.
