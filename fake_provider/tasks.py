import json
import time
import uuid

import requests
from celery import shared_task
from django.conf import settings

from fake_provider.signing import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    compute_signature,
)

REQUEST_TIMEOUT_SECONDS = (3.05, 5)

# The fake provider sends the "sent" webhook after 1 second and the "delivered" webhook after 3 seconds.
# more or less simulating a real provider's behavior, but the delays are short so tests run fast.
STATUS_EVENTS = (
    ('sent', 1),
    ('delivered', 3),
)


def schedule_status_events(
    delivery_id: str,
    provider_message_id: str,
) -> None:
    """Queue the "sent" and then "delivered" webhooks for an accepted message.

    Each event gets its event_id here, once, so retries of the same webhook carry the same id and the receiver can
    deduplicate them. The delays mean the two events are separate tasks and may arrive in either order.

    Args:
        delivery_id: Idempotency key the message was sent with.
        provider_message_id: Id the fake provider assigned to the message.
    """
    for event_status, countdown_seconds in STATUS_EVENTS:
        post_webhook.apply_async(
            kwargs={
                'event': {
                    'event_id': str(uuid.uuid4()),
                    'delivery_id': delivery_id,
                    'provider_message_id': provider_message_id,
                    'status': event_status,
                },
            },
            countdown=countdown_seconds,
        )


@shared_task(
    autoretry_for=(requests.RequestException,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=5,
)
def post_webhook(event: dict[str, str]) -> None:
    """Send one signed delivery status event to the webhook receiver, retrying with backoff if it is unreachable.

    Args:
        event: The status event, sent as the JSON body.

    Raises:
        requests.RequestException: When the receiver cannot be reached or answers with an error, after the last retry.
    """
    body = json.dumps(event).encode()
    timestamp = int(time.time())
    response = requests.post(
        url=settings.WEBHOOK_URL,
        data=body,
        headers={
            'Content-Type': 'application/json',
            TIMESTAMP_HEADER: str(timestamp),
            SIGNATURE_HEADER: compute_signature(
                body=body,
                timestamp=timestamp,
                secret=settings.WEBHOOK_SECRET,
            ),
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
