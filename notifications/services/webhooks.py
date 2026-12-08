import datetime
import enum
import hashlib
import hmac
import logging
import uuid
from typing import Any

from django.db import transaction

from notifications.models import (
    Delivery,
    DeliveryStatus,
    WebhookEvent,
)

logger = logging.getLogger(__name__)

SIGNATURE_HEADER = 'X-Fake-Provider-Signature'
TIMESTAMP_HEADER = 'X-Fake-Provider-Timestamp'
TIMESTAMP_TOLERANCE = datetime.timedelta(minutes=5)

# Statuses a delivery may be in for each webhook status to apply. Anything else would move it backwards and is
# ignored, e.g. a late "sent" after "delivered". "failed" can move forward: the provider knows better than our
# worker, which may have given up on timeouts for a message that did go out.
ALLOWED_PREVIOUS_STATUSES = {
    DeliveryStatus.SENT: (
        DeliveryStatus.PENDING,
        DeliveryStatus.SENDING,
        DeliveryStatus.FAILED,
    ),
    DeliveryStatus.DELIVERED: (
        DeliveryStatus.PENDING,
        DeliveryStatus.SENDING,
        DeliveryStatus.SENT,
        DeliveryStatus.FAILED,
    ),
    DeliveryStatus.FAILED: (
        DeliveryStatus.PENDING,
        DeliveryStatus.SENDING,
        DeliveryStatus.SENT,
    ),
}


class InvalidSignatureError(Exception):
    """The webhook is not signed by the provider, or the signature is too old to trust."""


class EventResult(enum.StrEnum):
    """What processing a status event did."""

    APPLIED = 'applied'
    IGNORED = 'ignored'
    DUPLICATE = 'duplicate'
    UNKNOWN_DELIVERY = 'unknown_delivery'


def compute_signature(
    body: bytes,
    timestamp: int,
    secret: str,
) -> str:
    """Compute the signature the provider is expected to send for a body and timestamp.

    Args:
        body: Raw request body, exactly as received.
        timestamp: Unix time in seconds, from TIMESTAMP_HEADER.
        secret: Secret shared with the provider.

    Returns:
        The HMAC-SHA256 of "<timestamp>.<body>", hex encoded and prefixed with the algorithm.
        signature: 'sha256=3f1c9a0e...'
    """
    digest = hmac.new(
        key=secret.encode(),
        msg=f'{timestamp}.'.encode() + body,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f'sha256={digest}'


def verify_signature(
    body: bytes,
    timestamp_header: str | None,
    signature_header: str | None,
    secret: str,
    now: datetime.datetime,
) -> None:
    """Check that a webhook comes from the provider and is recent.

    Args:
        body: Raw request body, exactly as received.
        timestamp_header: Value of TIMESTAMP_HEADER, if present.
        signature_header: Value of SIGNATURE_HEADER, if present.
        secret: Secret shared with the provider.
        now: Current time, to reject replays of old webhooks.

    Raises:
        InvalidSignatureError: If a header is missing, the timestamp is outside TIMESTAMP_TOLERANCE, or the
            signature does not match.
    """
    if not timestamp_header or not signature_header:
        raise InvalidSignatureError('Missing signature headers')
    try:
        timestamp = int(timestamp_header)
    except ValueError as exc:
        raise InvalidSignatureError('Malformed timestamp') from exc
    if abs(now.timestamp() - timestamp) > TIMESTAMP_TOLERANCE.total_seconds():
        raise InvalidSignatureError('Timestamp outside the allowed window')

    expected_signature = compute_signature(
        body=body,
        timestamp=timestamp,
        secret=secret,
    )
    # compare_digest takes the same time wherever the strings differ, so response times leak nothing.
    if not hmac.compare_digest(expected_signature, signature_header):
        raise InvalidSignatureError('Signature mismatch')


def process_status_event(
    provider_event_id: str,
    delivery_id: uuid.UUID,
    provider_message_id: str,
    status: DeliveryStatus,
    payload: dict[str, Any],
    now: datetime.datetime,
) -> EventResult:
    """Record a provider status event once and move its delivery forward if the event is newer than its status.

    Everything happens in one transaction: if anything fails, the event is not recorded either, so the provider's
    retry is processed from scratch.

    Args:
        provider_event_id: The provider's id for this event, used to drop duplicates.
        delivery_id: Idempotency key the message was sent with.
        provider_message_id: The provider's id for the message.
        status: Status reported by the provider: sent, delivered or failed.
        payload: Full event body, kept for auditing.
        now: Current time, stored as processed_at.

    Returns:
        Whether the event changed the delivery, was a duplicate, was out of order, or names an unknown delivery.
        result: EventResult.APPLIED
    """
    with transaction.atomic():
        # The row lock serialises this with the worker and with other webhooks for the same delivery.
        delivery = Delivery.objects.select_for_update().filter(delivery_id=delivery_id).first()
        webhook_event, is_new_event = WebhookEvent.objects.get_or_create(
            provider_event_id=provider_event_id,
            defaults={
                'delivery': delivery,
                'payload': payload,
            },
        )
        if not is_new_event:
            return EventResult.DUPLICATE
        if not delivery:
            logger.warning('Webhook %s names unknown delivery %s', provider_event_id, delivery_id)
            return EventResult.UNKNOWN_DELIVERY

        result = EventResult.IGNORED
        update_fields = []
        if delivery.status in ALLOWED_PREVIOUS_STATUSES[status]:
            delivery.status = status
            update_fields.append('status')
            result = EventResult.APPLIED
        # The worker never learns the id when its request timed out after the provider accepted the message.
        if not delivery.provider_message_id:
            delivery.provider_message_id = provider_message_id
            update_fields.append('provider_message_id')
        if update_fields:
            delivery.save(update_fields=[*update_fields, 'updated_at'])

        webhook_event.processed_at = now
        webhook_event.save(update_fields=['processed_at'])
    return result
