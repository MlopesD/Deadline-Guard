import datetime
import enum

from django.db import transaction
from django.db.models import (
    Case,
    F,
    Q,
    Value,
    When,
)
from django.utils import timezone

from notifications.models import (
    Delivery,
    DeliveryStatus,
    Reminder,
)
from notifications.providers.base import (
    MessagingProvider,
    OutgoingMessage,
    ProviderPermanentError,
    ProviderTemporaryError,
)

# Longer than the slowest possible provider call (connect + read timeout), so a live worker never loses its claim.
CLAIM_LEASE = datetime.timedelta(seconds=60)
# Longer than the longest retry backoff, so a pending delivery waiting for its retry is not picked up as lost.
STALLED_PENDING_AFTER = datetime.timedelta(minutes=10)


class AttemptResult(enum.StrEnum):
    """Outcome of one send attempt, as seen by the task that runs it."""

    SENT = 'sent'
    RETRY = 'retry'
    FAILED = 'failed'
    SKIPPED = 'skipped'


def prepare_due_deliveries(now: datetime.datetime) -> list[int]:
    """Create a delivery for every due reminder that has none, and list the deliveries that need a send task.

    Safe to run any number of times: the one-to-one link between reminder and delivery means a reminder never gets a
    second delivery, and sending a delivery that is already claimed or sent is a no-op.

    Args:
        now: Current time; reminders scheduled at or before it are due.

    Returns:
        Primary keys of new deliveries, plus deliveries that look lost: pending for too long, or claimed by a worker
        whose claim has expired (the worker died mid-send).
        delivery_pks: [12, 13, 7]
    """
    due_reminder_pks = Reminder.objects.filter(
        scheduled_at__lte=now,
        delivery__isnull=True,
    ).values_list('pk', flat=True)
    Delivery.objects.bulk_create(
        [Delivery(reminder_id=reminder_pk) for reminder_pk in due_reminder_pks],
        ignore_conflicts=True,
    )

    is_new = Q(
        status=DeliveryStatus.PENDING,
        attempts=0,
        created_at__gte=now,
    )
    is_stalled_pending = Q(status=DeliveryStatus.PENDING, updated_at__lt=now - STALLED_PENDING_AFTER)
    is_abandoned_claim = Q(status=DeliveryStatus.SENDING, claimed_at__lt=now - CLAIM_LEASE)
    return list(
        Delivery.objects.filter(is_new | is_stalled_pending | is_abandoned_claim).values_list('pk', flat=True),
    )


def claim_delivery(
    delivery_pk: int,
    now: datetime.datetime,
) -> Delivery | None:
    """Atomically take a delivery for sending, so two workers never send it at the same time.

    A delivery can be claimed when it is pending, or when it is sending but the claim has expired.
    skip_locked makes a second worker skip a row another worker is claiming instead of waiting for it.

    Args:
        delivery_pk: Delivery to claim.
        now: Current time, stored as claimed_at.

    Returns:
        The claimed delivery, with its reminder, deadline and matter loaded, or None if it cannot be claimed.
        delivery:
            Delivery(
                pk=12,
                status='sending',
                attempts=1,
                claimed_at=datetime.datetime(2026, 12, 29, 9, 0),
            )
    """
    with transaction.atomic():
        delivery = (
            Delivery.objects.select_for_update(
                skip_locked=True,
                of=('self',),
            )
            .select_related('reminder__deadline__matter')
            .filter(
                Q(status=DeliveryStatus.PENDING) | Q(status=DeliveryStatus.SENDING, claimed_at__lt=now - CLAIM_LEASE),
                pk=delivery_pk,
            )
            .first()
        )
        if not delivery:
            return None

        delivery.status = DeliveryStatus.SENDING
        delivery.attempts += 1
        delivery.claimed_at = now
        delivery.save(update_fields=['status', 'attempts', 'claimed_at', 'updated_at'])
    return delivery


def build_message(delivery: Delivery) -> OutgoingMessage:
    """Turn a delivery into the message handed to the provider.

    Args:
        delivery: Delivery with its reminder, deadline and matter loaded.

    Returns:
        The message, keyed by the delivery's idempotency key.
        message: OutgoingMessage(
            delivery_id='0b9e4c1a-...',
            channel='email',
            recipient='paralegal@example.com',
            body='Reminder: TM-2026-001 (Trademark renewal) is due on 2026-12-29.',
        )
    """
    reminder = delivery.reminder
    deadline = reminder.deadline
    due_date = deadline.effective_due_date or deadline.due_date
    body = f'Reminder: {deadline.matter.reference} ({deadline.matter.title}) is due on {due_date.isoformat()}.'
    if not deadline.effective_due_date or deadline.is_unverified:
        body += ' Bank holidays could not be checked for this date.'
    return OutgoingMessage(
        delivery_id=str(delivery.delivery_id),
        channel=reminder.channel,
        recipient=reminder.recipient,
        body=body,
    )


def record_failure(
    delivery_pk: int,
    status: DeliveryStatus,
    error: str,
) -> None:
    """Move a delivery this worker is sending back to pending, or to failed, keeping the error.

    Only applies while the delivery is still sending: if a webhook already moved it forward, it stays there.

    Args:
        delivery_pk: Delivery that failed.
        status: PENDING to retry later, FAILED to give up.
        error: Error message to keep in last_error.
    """
    Delivery.objects.filter(
        pk=delivery_pk,
        status=DeliveryStatus.SENDING,
    ).update(
        status=status,
        last_error=error,
        updated_at=timezone.now(),
    )


def attempt_delivery(
    delivery_pk: int,
    provider: MessagingProvider,
    is_last_attempt: bool,
) -> AttemptResult:
    """Claim a delivery and send it once through the provider, recording the outcome.

    Args:
        delivery_pk: Delivery to send.
        provider: Provider to send through.
        is_last_attempt: When True, a temporary error fails the delivery instead of leaving it for a retry.

    Returns:
        What happened, so the calling task knows whether to retry.
        result: AttemptResult.RETRY
    """
    delivery = claim_delivery(
        delivery_pk=delivery_pk,
        now=timezone.now(),
    )
    if not delivery:
        return AttemptResult.SKIPPED

    try:
        result = provider.send(message=build_message(delivery=delivery))
    except ProviderTemporaryError as exc:
        if is_last_attempt:
            record_failure(
                delivery_pk=delivery.pk,
                status=DeliveryStatus.FAILED,
                error=str(exc),
            )
            return AttemptResult.FAILED
        record_failure(
            delivery_pk=delivery.pk,
            status=DeliveryStatus.PENDING,
            error=str(exc),
        )
        return AttemptResult.RETRY
    except ProviderPermanentError as exc:
        record_failure(
            delivery_pk=delivery.pk,
            status=DeliveryStatus.FAILED,
            error=str(exc),
        )
        return AttemptResult.FAILED

    # One statement: store the provider's id, and move to sent only if a webhook has not already moved it further.
    Delivery.objects.filter(pk=delivery.pk).update(
        provider_message_id=result.provider_message_id,
        status=Case(
            When(
                status=DeliveryStatus.SENDING,
                then=Value(DeliveryStatus.SENT),
            ),
            default=F('status'),
        ),
        last_error='',
        updated_at=timezone.now(),
    )
    return AttemptResult.SENT


def redrive_failed_delivery(delivery_pk: int) -> bool:
    """Move a failed delivery back to pending so it is sent again; the caller queues the send task.

    Safe to repeat: the delivery keeps its delivery_id, so if the provider did accept an earlier attempt it returns
    the same message instead of sending a second one. attempts keeps counting across redrives, as history.

    Args:
        delivery_pk: Delivery to send again.

    Returns:
        True if the delivery was failed and is now pending, False if it was in any other status.
        redriven: True
    """
    updated = Delivery.objects.filter(
        pk=delivery_pk,
        status=DeliveryStatus.FAILED,
    ).update(
        status=DeliveryStatus.PENDING,
        updated_at=timezone.now(),
    )
    return bool(updated)
