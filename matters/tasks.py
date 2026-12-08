from typing import Any

from celery import shared_task
from celery.signals import worker_ready

from matters.services.deadlines import recompute_effective_due_dates
from matters.services.holidays import (
    HolidayDataUnavailableError,
    load_bank_holidays,
)


@shared_task(
    autoretry_for=(HolidayDataUnavailableError,),
    retry_backoff=30,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def refresh_effective_due_dates() -> int:
    """Download holiday data if needed and complete or correct effective due dates, retrying while GOV.UK is down.

    Queued when a deadline is created without cached holiday data, run daily by Beat to pick up newly published
    years, and run once when a worker starts so the cache is warm before the first request.

    Returns:
        How many deadlines changed.
        changed: 3

    Raises:
        HolidayDataUnavailableError: If GOV.UK is down and no copy is cached, after the last retry.
    """
    load_bank_holidays()
    return recompute_effective_due_dates()


@worker_ready.connect
def refresh_on_worker_start(**kwargs: Any) -> None:
    """Queue a refresh when a worker starts, so holiday data is cached before the first deadline is created.

    Args:
        kwargs: Signal arguments, unused.
    """
    refresh_effective_due_dates.delay()
