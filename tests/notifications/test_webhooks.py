import json
import time
import uuid
from typing import (
    TYPE_CHECKING,
    Any,
)
from unittest.mock import MagicMock

import pytest
from django.test import Client
from pytest_django.fixtures import Settings
from pytest_mock import MockerFixture

from fake_provider.signing import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    compute_signature,
)
from notifications.models import (
    Delivery,
    DeliveryStatus,
    WebhookEvent,
)
from tests.factories import DeliveryFactory

if TYPE_CHECKING:
    # Only defined in django-stubs: the test client's response type, which adds .json().
    from django.test.client import _MonkeyPatchedWSGIResponse as TestResponse

pytestmark = pytest.mark.django_db

WEBHOOK_URL = '/webhooks/provider/'
WEBHOOK_SECRET = 'test-webhook-secret'


@pytest.fixture(autouse=True)
def webhook_settings(settings: Settings) -> None:
    """Share one webhook secret between the fake provider and the receiver.

    Args:
        settings: pytest-django settings wrapper, restored after each test.
    """
    settings.WEBHOOK_SECRET = WEBHOOK_SECRET


def status_event(
    delivery: Delivery,
    status: str,
) -> dict[str, str]:
    """Build a provider status event for a delivery, with a fresh event id.

    Args:
        delivery: Delivery the event is about.
        status: Reported status.

    Returns:
        The event body.
        event: {
            'event_id': '5d1c...',
            'delivery_id': '0b9e4c1a-...',
            'provider_message_id': 'msg_1',
            'status': 'delivered',
        }
    """
    return {
        'event_id': str(uuid.uuid4()),
        'delivery_id': str(delivery.delivery_id),
        'provider_message_id': 'msg_1',
        'status': status,
    }


def post_event(
    client: Client,
    event: dict[str, str],
    secret: str = WEBHOOK_SECRET,
    timestamp: int | None = None,
) -> 'TestResponse':
    """POST an event to the receiver, signed the way the fake provider signs it.

    Args:
        client: Django test client.
        event: Event body.
        secret: Secret to sign with; a different one than the receiver's makes the signature invalid.
        timestamp: Unix time to sign with; defaults to now.

    Returns:
        The test response.
        response: <Response status_code=200, "application/json">
    """
    body = json.dumps(event).encode()
    signed_at = timestamp or int(time.time())
    return client.post(
        WEBHOOK_URL,
        data=body,
        content_type='application/json',
        headers={
            TIMESTAMP_HEADER: str(signed_at),
            SIGNATURE_HEADER: compute_signature(
                body=body,
                timestamp=signed_at,
                secret=secret,
            ),
        },
    )


def test_valid_event_moves_delivery_forward_and_is_recorded(client: Client) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENDING)
    event = status_event(
        delivery=delivery,
        status=DeliveryStatus.SENT,
    )

    response = post_event(
        client=client,
        event=event,
    )

    delivery.refresh_from_db()
    webhook_event = WebhookEvent.objects.get(provider_event_id=event['event_id'])
    assert response.status_code == 200
    assert response.json() == {'result': 'applied'}
    assert delivery.status == DeliveryStatus.SENT
    assert delivery.provider_message_id == 'msg_1'
    assert webhook_event.delivery == delivery
    assert webhook_event.processed_at


@pytest.mark.parametrize(
    'secret, seconds_ago',
    [
        ('wrong-secret', 0),
        (WEBHOOK_SECRET, 301),
    ],
    ids=['wrong-secret', 'stale-timestamp'],
)
def test_badly_signed_or_stale_event_is_rejected_and_not_recorded(
    client: Client,
    secret: str,
    seconds_ago: int,
) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENT)

    response = post_event(
        client=client,
        event=status_event(
            delivery=delivery,
            status=DeliveryStatus.DELIVERED,
        ),
        secret=secret,
        timestamp=int(time.time()) - seconds_ago,
    )

    delivery.refresh_from_db()
    assert response.status_code == 401
    assert delivery.status == DeliveryStatus.SENT
    assert not WebhookEvent.objects.exists()


def test_event_without_signature_headers_is_rejected(client: Client) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENT)

    response = client.post(
        WEBHOOK_URL,
        data=status_event(
            delivery=delivery,
            status=DeliveryStatus.DELIVERED,
        ),
        content_type='application/json',
    )

    assert response.status_code == 401
    assert not WebhookEvent.objects.exists()


def test_tampered_body_is_rejected(client: Client) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENT)
    body = json.dumps(
        status_event(
            delivery=delivery,
            status=DeliveryStatus.SENT,
        ),
    ).encode()
    timestamp = int(time.time())
    signature = compute_signature(
        body=body,
        timestamp=timestamp,
        secret=WEBHOOK_SECRET,
    )

    response = client.post(
        WEBHOOK_URL,
        data=body.replace(b'"sent"', b'"failed"'),
        content_type='application/json',
        headers={
            TIMESTAMP_HEADER: str(timestamp),
            SIGNATURE_HEADER: signature,
        },
    )

    delivery.refresh_from_db()
    assert response.status_code == 401
    assert delivery.status == DeliveryStatus.SENT


def test_invalid_event_body_is_rejected(client: Client) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENT)

    response = post_event(
        client=client,
        event=status_event(
            delivery=delivery,
            status='lost-in-the-post',
        ),
    )

    assert response.status_code == 400
    assert 'status' in response.json()['error']['details']


def test_duplicate_event_is_recorded_and_applied_once(client: Client) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENT)
    event = status_event(
        delivery=delivery,
        status=DeliveryStatus.DELIVERED,
    )

    first = post_event(
        client=client,
        event=event,
    )
    second = post_event(
        client=client,
        event=event,
    )

    assert first.json() == {'result': 'applied'}
    assert second.status_code == 200
    assert second.json() == {'result': 'duplicate'}
    assert WebhookEvent.objects.filter(provider_event_id=event['event_id']).count() == 1


def test_out_of_order_events_never_move_a_delivery_backwards(client: Client) -> None:
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENDING)

    delivered = post_event(
        client=client,
        event=status_event(
            delivery=delivery,
            status=DeliveryStatus.DELIVERED,
        ),
    )
    late_sent = post_event(
        client=client,
        event=status_event(
            delivery=delivery,
            status=DeliveryStatus.SENT,
        ),
    )

    delivery.refresh_from_db()
    assert delivered.json() == {'result': 'applied'}
    assert late_sent.json() == {'result': 'ignored'}
    assert delivery.status == DeliveryStatus.DELIVERED
    assert delivery.webhook_events.count() == 2


def test_provider_confirmation_overrides_a_failure_recorded_by_our_worker(client: Client) -> None:
    delivery = DeliveryFactory.create(
        status=DeliveryStatus.FAILED,
        last_error='Provider unreachable: read timed out',
    )

    response = post_event(
        client=client,
        event=status_event(
            delivery=delivery,
            status=DeliveryStatus.DELIVERED,
        ),
    )

    delivery.refresh_from_db()
    assert response.json() == {'result': 'applied'}
    assert delivery.status == DeliveryStatus.DELIVERED
    assert delivery.provider_message_id == 'msg_1'


def test_event_for_unknown_delivery_is_kept_unprocessed(client: Client) -> None:
    event = {
        'event_id': str(uuid.uuid4()),
        'delivery_id': str(uuid.uuid4()),
        'provider_message_id': 'msg_unknown',
        'status': DeliveryStatus.DELIVERED,
    }

    response = post_event(
        client=client,
        event=event,
    )

    webhook_event = WebhookEvent.objects.get(provider_event_id=event['event_id'])
    assert response.status_code == 200
    assert response.json() == {'result': 'unknown_delivery'}
    assert webhook_event.delivery is None
    assert webhook_event.processed_at is None


def test_fake_provider_webhooks_take_a_delivery_to_delivered(
    client: Client,
    mocker: MockerFixture,
    settings: Settings,
) -> None:
    settings.FAKE_PROVIDER_FAILURE_RATE = 0.0
    settings.FAKE_PROVIDER_TIMEOUT_RATE = 0.0
    delivery = DeliveryFactory.create(status=DeliveryStatus.SENDING)

    def forward_to_receiver(**kwargs: Any) -> MagicMock:
        headers = {name: value for name, value in kwargs['headers'].items() if name != 'Content-Type'}
        response = client.post(
            WEBHOOK_URL,
            data=kwargs['data'],
            content_type='application/json',
            headers=headers,
        )
        assert response.status_code == 200
        return MagicMock()

    mocker.patch(
        'fake_provider.tasks.requests.post',
        side_effect=forward_to_receiver,
    )

    accepted = client.post(
        '/fake-provider/messages/',
        data={
            'delivery_id': str(delivery.delivery_id),
            'channel': 'email',
            'recipient': 'paralegal@example.com',
            'body': 'Deadline reminder',
        },
        content_type='application/json',
    )

    delivery.refresh_from_db()
    assert accepted.status_code == 202
    assert delivery.status == DeliveryStatus.DELIVERED
    assert delivery.provider_message_id == accepted.json()['provider_message_id']
    assert delivery.webhook_events.count() == 2
