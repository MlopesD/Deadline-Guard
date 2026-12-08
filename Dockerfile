FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app


FROM base AS builder

ENV POETRY_VIRTUALENVS_IN_PROJECT=1 \
    POETRY_NO_INTERACTION=1

RUN pip install --no-cache-dir poetry==2.5.2

COPY pyproject.toml poetry.lock ./
RUN poetry install --no-root --only main --no-ansi


FROM builder AS test-builder

RUN poetry install --no-root --with dev --no-ansi


FROM base AS app-base

ENV PATH="/app/.venv/bin:$PATH"

RUN useradd --create-home --shell /bin/bash appuser


FROM app-base AS test

COPY --from=test-builder /app/.venv /app/.venv
COPY . .

RUN chown -R appuser:appuser /app

USER appuser

CMD ["pytest"]


FROM app-base AS runtime

COPY --from=builder /app/.venv /app/.venv
COPY . .

RUN python manage.py collectstatic --noinput

RUN chown -R appuser:appuser /app

USER appuser

EXPOSE 8000

CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--threads", "4"]
