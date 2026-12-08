import datetime
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
import requests
from django.utils import timezone
from pytest_mock import MockerFixture

from config.celery import app as celery_app
from notifications.models import (
    Delivery,
    DeliveryStatus,
)
from notifications.services.dispatch import (
    CLAIM_LEASE,
    claim_delivery,
)
from notifications.tasks import (
    MAX_SEND_RETRIES,
    dispatch_due_reminders,
    send_delivery,
)
from tests.factories import (
    DeliveryFactory,
    ReminderFactory,
)

pytestmark = pytest.mark.django_db


def provider_response(
    status_code: int,
    provider_message_id: str = 'msg_1',
) -> MagicMock:
    """Build a stand-in for the provider's HTTP response.

    Args:
        status_code: HTTP status code.
        provider_message_id: Id returned in the body of a success response.

    Returns:
        An object with the parts of requests.Response the provider client reads.
        response: <MagicMock status_code=202>
    """
    response = MagicMock(status_code=status_code, text='')
    response.json.return_value = {'provider_message_id': provider_message_id}
    return response


@pytest.fixture
def provider_post(mocker: MockerFixture) -> MagicMock:
    """Replace the provider's HTTP call, the only external dependency of the send path.

    Args:
        mocker: pytest-mock fixture.

    Returns:
        The mock standing in for requests.post, answering 202 unless a test changes it.
        provider_post: MagicMock(name='post')
    """
    return mocker.patch(
        'notifications.providers.http_provider.requests.post',
        return_value=provider_response(status_code=202),
    )


@pytest.fixture
def inline_retries() -> None:
    """Let eager tasks run their retries inline instead of raising celery.exceptions.Retry to the test.

    The eager_celery fixture restores the setting after the test.
    """
    celery_app.conf.task_eager_propagates = False


def test_sending_the_same_delivery_twice_calls_the_provider_once(provider_post: MagicMock) -> None:
    delivery = DeliveryFactory.create()

    send_delivery.delay(delivery_pk=delivery.pk)
    send_delivery.delay(delivery_pk=delivery.pk)

    delivery.refresh_from_db()
    assert provider_post.call_count == 1
    assert delivery.status == DeliveryStatus.SENT
    assert delivery.provider_message_id == 'msg_1'
    assert delivery.attempts == 1


@pytest.mark.usefixtures('inline_retries')
def test_temporary_failures_are_retried_with_the_same_delivery_id(provider_post: MagicMock) -> None:
    delivery = DeliveryFactory.create()
    provider_post.side_effect = [
        provider_response(status_code=503),
        requests.Timeout('read timed out'),
        provider_response(status_code=202),
    ]

    send_delivery.delay(delivery_pk=delivery.pk)

    delivery.refresh_from_db()
    sent_delivery_ids = {call.kwargs['json']['delivery_id'] for call in provider_post.call_args_list}
    assert delivery.status == DeliveryStatus.SENT
    assert delivery.attempts == 3
    assert delivery.last_error == ''
    assert sent_delivery_ids == {str(delivery.delivery_id)}


@pytest.mark.usefixtures('inline_retries')
def test_delivery_fails_once_retries_are_exhausted(provider_post: MagicMock) -> None:
    delivery = DeliveryFactory.create()
    provider_post.return_value = provider_response(status_code=503)

    send_delivery.delay(delivery_pk=delivery.pk)

    delivery.refresh_from_db()
    assert delivery.status == DeliveryStatus.FAILED
    assert delivery.attempts == MAX_SEND_RETRIES + 1
    assert '503' in delivery.last_error


def test_rejected_message_fails_without_retrying(provider_post: MagicMock) -> None:
    delivery = DeliveryFactory.create()
    provider_post.return_value = provider_response(status_code=400)

    send_delivery.delay(delivery_pk=delivery.pk)

    delivery.refresh_from_db()
    assert provider_post.call_count == 1
    assert delivery.status == DeliveryStatus.FAILED
    assert '400' in delivery.last_error


def test_late_provider_response_does_not_undo_a_webhook_update(provider_post: MagicMock) -> None:
    delivery = DeliveryFactory.create()

    def deliver_by_webhook_then_accept(**kwargs: Any) -> MagicMock:
        Delivery.objects.filter(pk=delivery.pk).update(status=DeliveryStatus.DELIVERED)
        return provider_response(status_code=202)

    provider_post.side_effect = deliver_by_webhook_then_accept

    send_delivery.delay(delivery_pk=delivery.pk)

    delivery.refresh_from_db()
    assert delivery.status == DeliveryStatus.DELIVERED
    assert delivery.provider_message_id == 'msg_1'


@pytest.mark.parametrize(
    'status, claimed_ago, is_claimable',
    [
        (DeliveryStatus.PENDING, None, True),
        (DeliveryStatus.SENDING, datetime.timedelta(seconds=5), False),
        (DeliveryStatus.SENDING, CLAIM_LEASE + datetime.timedelta(seconds=1), True),
        (DeliveryStatus.SENT, None, False),
        (DeliveryStatus.FAILED, None, False),
    ],
)
def test_claim_takes_only_pending_or_abandoned_deliveries(
    status: DeliveryStatus,
    claimed_ago: datetime.timedelta | None,
    is_claimable: bool,
) -> None:
    now = timezone.now()
    delivery = DeliveryFactory.create(
        status=status,
        claimed_at=now - claimed_ago if claimed_ago else None,
    )

    claimed = claim_delivery(
        delivery_pk=delivery.pk,
        now=now,
    )

    assert bool(claimed) == is_claimable


def test_dispatch_creates_one_delivery_per_due_reminder_and_ignores_future_ones(
    provider_post: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    due_reminder = ReminderFactory.create()
    future_reminder = ReminderFactory.create(scheduled_at=timezone.now() + datetime.timedelta(days=1))

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due_reminders.delay()
    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due_reminders.delay()

    assert Delivery.objects.filter(reminder=due_reminder).count() == 1
    assert not Delivery.objects.filter(reminder=future_reminder).exists()
    assert Delivery.objects.get(reminder=due_reminder).status == DeliveryStatus.SENT
    assert provider_post.call_count == 1


def test_dispatch_requeues_a_delivery_abandoned_by_a_dead_worker(
    provider_post: MagicMock,
    django_capture_on_commit_callbacks: Callable[..., Any],
) -> None:
    delivery = DeliveryFactory.create(
        status=DeliveryStatus.SENDING,
        attempts=1,
        claimed_at=timezone.now() - CLAIM_LEASE - datetime.timedelta(seconds=1),
    )

    with django_capture_on_commit_callbacks(execute=True):
        dispatch_due_reminders.delay()

    delivery.refresh_from_db()
    assert delivery.status == DeliveryStatus.SENT
    assert delivery.attempts == 2
