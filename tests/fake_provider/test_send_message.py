import json
import uuid
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from django.test import Client
from pytest_django.fixtures import Settings
from pytest_mock import MockerFixture

from fake_provider.outcomes import (
    Outcome,
    choose_outcome,
)
from fake_provider.signing import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    compute_signature,
)

if TYPE_CHECKING:
    # Only defined in django-stubs: the test client's response type, which adds .json().
    from django.test.client import _MonkeyPatchedWSGIResponse as TestResponse

SEND_URL = '/fake-provider/messages/'
WEBHOOK_SECRET = 'test-webhook-secret'


@pytest.fixture(autouse=True)
def provider_settings(settings: Settings) -> None:
    """Make every attempt succeed instantly unless a test says otherwise.

    Args:
        settings: pytest-django settings wrapper, restored after each test.
    """
    settings.FAKE_PROVIDER_FAILURE_RATE = 0.0
    settings.FAKE_PROVIDER_TIMEOUT_RATE = 0.0
    settings.FAKE_PROVIDER_TIMEOUT_SECONDS = 0
    settings.WEBHOOK_URL = 'http://testserver/webhooks/provider/'
    settings.WEBHOOK_SECRET = WEBHOOK_SECRET


@pytest.fixture
def webhook_post(mocker: MockerFixture) -> MagicMock:
    """Replace the outgoing webhook HTTP call, the only external dependency of the fake provider.

    Args:
        mocker: pytest-mock fixture.

    Returns:
        The mock standing in for requests.post.
        webhook_post: MagicMock(name='post')
    """
    return mocker.patch('fake_provider.tasks.requests.post')


@pytest.fixture
def message() -> dict[str, str]:
    """A valid send request body with a fresh delivery_id.

    Returns:
        The request body.
        message: {
            'delivery_id': '0b9e4c1a-...',
            'channel': 'email',
            'recipient': 'paralegal@example.com',
            'body': 'Deadline for TM-2026-001 is due on 2026-12-29.',
        }
    """
    return {
        'delivery_id': str(uuid.uuid4()),
        'channel': 'email',
        'recipient': 'paralegal@example.com',
        'body': 'Deadline for TM-2026-001 is due on 2026-12-29.',
    }


def send(
    client: Client,
    message: dict[str, str],
) -> 'TestResponse':
    """POST a message to the fake provider.

    Args:
        client: Django test client.
        message: Request body.

    Returns:
        The test response.
        response: <Response status_code=202, "application/json">
    """
    return client.post(
        SEND_URL,
        data=message,
        content_type='application/json',
    )


def test_accepted_message_schedules_sent_and_delivered_webhooks(
    client: Client,
    message: dict[str, str],
    webhook_post: MagicMock,
) -> None:
    response = send(
        client=client,
        message=message,
    )

    assert response.status_code == 202
    assert response.json()['provider_message_id'].startswith('msg_')
    events = [json.loads(call.kwargs['data']) for call in webhook_post.call_args_list]
    assert [event['status'] for event in events] == ['sent', 'delivered']
    assert {event['delivery_id'] for event in events} == {message['delivery_id']}
    assert len({event['event_id'] for event in events}) == 2


def test_repeated_delivery_id_returns_same_message_and_sends_nothing_new(
    client: Client,
    message: dict[str, str],
    webhook_post: MagicMock,
) -> None:
    first = send(
        client=client,
        message=message,
    )
    second = send(
        client=client,
        message=message,
    )

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()['provider_message_id'] == first.json()['provider_message_id']
    assert webhook_post.call_count == 2


def test_simulated_failure_accepts_nothing_and_a_retry_can_succeed(
    client: Client,
    message: dict[str, str],
    webhook_post: MagicMock,
    settings: Settings,
) -> None:
    settings.FAKE_PROVIDER_FAILURE_RATE = 1.0
    failed = send(
        client=client,
        message=message,
    )

    settings.FAKE_PROVIDER_FAILURE_RATE = 0.0
    retried = send(
        client=client,
        message=message,
    )

    assert failed.status_code == 503
    assert retried.status_code == 202
    assert webhook_post.call_count == 2


def test_simulated_timeout_still_sends_so_a_retry_gets_the_same_message(
    client: Client,
    message: dict[str, str],
    webhook_post: MagicMock,
    settings: Settings,
) -> None:
    settings.FAKE_PROVIDER_TIMEOUT_RATE = 1.0
    timed_out = send(
        client=client,
        message=message,
    )
    retried = send(
        client=client,
        message=message,
    )

    assert timed_out.status_code == 202
    assert retried.status_code == 200
    assert retried.json()['provider_message_id'] == timed_out.json()['provider_message_id']
    assert webhook_post.call_count == 2


def test_webhook_signature_matches_body_and_rejects_tampering(
    client: Client,
    message: dict[str, str],
    webhook_post: MagicMock,
) -> None:
    send(
        client=client,
        message=message,
    )
    call_kwargs = webhook_post.call_args_list[0].kwargs
    body: bytes = call_kwargs['data']
    timestamp = int(call_kwargs['headers'][TIMESTAMP_HEADER])
    signature = call_kwargs['headers'][SIGNATURE_HEADER]

    tampered_body = body.replace(b'"sent"', b'"delivered"')

    assert signature == compute_signature(
        body=body,
        timestamp=timestamp,
        secret=WEBHOOK_SECRET,
    )
    assert signature != compute_signature(
        body=tampered_body,
        timestamp=timestamp,
        secret=WEBHOOK_SECRET,
    )
    assert signature != compute_signature(
        body=body,
        timestamp=timestamp + 1,
        secret=WEBHOOK_SECRET,
    )


@pytest.mark.parametrize(
    'field, value',
    [
        ('delivery_id', 'not-a-uuid'),
        ('channel', 'carrier-pigeon'),
        ('recipient', ''),
    ],
)
def test_invalid_message_is_rejected(
    client: Client,
    message: dict[str, str],
    webhook_post: MagicMock,
    field: str,
    value: str,
) -> None:
    response = send(
        client=client,
        message={
            **message,
            field: value,
        },
    )

    assert response.status_code == 400
    assert field in response.json()['error']['details']
    webhook_post.assert_not_called()


def test_outcomes_are_reproducible_and_follow_the_configured_rates() -> None:
    attempts = range(1, 1001)

    first_run = [
        choose_outcome(
            seed='seed',
            delivery_id='delivery',
            attempt=attempt,
            failure_rate=0.2,
            timeout_rate=0.1,
        )
        for attempt in attempts
    ]
    second_run = [
        choose_outcome(
            seed='seed',
            delivery_id='delivery',
            attempt=attempt,
            failure_rate=0.2,
            timeout_rate=0.1,
        )
        for attempt in attempts
    ]

    assert first_run == second_run
    assert 150 < first_run.count(Outcome.FAIL) < 250
    assert 50 < first_run.count(Outcome.TIMEOUT) < 150
