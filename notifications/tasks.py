import functools
import random

from celery import (
    Task,
    shared_task,
)
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from notifications.providers import get_provider
from notifications.services.dispatch import (
    AttemptResult,
    attempt_delivery,
    prepare_due_deliveries,
)

MAX_SEND_RETRIES = 5
BACKOFF_BASE_SECONDS = 5
BACKOFF_MAX_SECONDS = 300


def retry_countdown(retries: int) -> float:
    """Exponential backoff with full jitter, so retries after an outage do not all hit the provider at once.

    Args:
        retries: Retries already done for this task.

    Returns:
        Seconds to wait, random between 0 and BACKOFF_BASE_SECONDS * 2**retries, capped at BACKOFF_MAX_SECONDS.
        countdown: 13.7
    """
    return random.uniform(0, min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2**retries))


@shared_task(
    bind=True,
    max_retries=MAX_SEND_RETRIES,
    rate_limit=settings.MESSAGING_PROVIDER_RATE_LIMIT,
)
def send_delivery(
    self: Task,
    delivery_pk: int,
) -> str:
    """Send one delivery through the configured provider, retrying temporary failures with backoff.

    Running it twice for the same delivery is safe: the claim lets only one run send, and the provider deduplicates
    by delivery_id if a timed-out attempt actually got through.

    Args:
        self: The bound task, used for retries.
        delivery_pk: Delivery to send.

    Returns:
        The final outcome of this run.
        result: 'sent'

    Raises:
        celery.exceptions.Retry: When the attempt failed temporarily and retries remain.
    """
    result = attempt_delivery(
        delivery_pk=delivery_pk,
        provider=get_provider(),
        is_last_attempt=self.request.retries >= MAX_SEND_RETRIES,
    )
    if result == AttemptResult.RETRY:
        raise self.retry(countdown=retry_countdown(retries=self.request.retries))
    return result


@shared_task
def dispatch_due_reminders() -> int:
    """Create deliveries for due reminders and queue a send task for each, plus any delivery that looks lost.

    Send tasks are queued only after the transaction commits, so a worker never looks for a delivery that is not
    visible yet.

    Returns:
        Number of send tasks queued.
        queued: 3
    """
    with transaction.atomic():
        delivery_pks = prepare_due_deliveries(now=timezone.now())
        for delivery_pk in delivery_pks:
            transaction.on_commit(
                functools.partial(
                    send_delivery.delay,
                    delivery_pk=delivery_pk,
                ),
            )
    return len(delivery_pks)
