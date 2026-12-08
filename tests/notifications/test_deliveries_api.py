from unittest.mock import MagicMock

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pytest_mock import MockerFixture
from rest_framework.test import APIClient

from matters.models import User
from notifications.models import (
    Delivery,
    DeliveryStatus,
    WebhookEvent,
)
from tests.factories import DeliveryFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def provider_post(mocker: MockerFixture) -> MagicMock:
    """Replace the provider's HTTP call with one that accepts every message.

    Args:
        mocker: pytest-mock fixture.

    Returns:
        The mock standing in for requests.post.
        provider_post: MagicMock(name='post')
    """
    response = MagicMock(status_code=202)
    response.json.return_value = {'provider_message_id': 'msg_retried'}
    return mocker.patch(
        'notifications.providers.http_provider.requests.post',
        return_value=response,
    )


def failed_delivery(owner: User) -> Delivery:
    """A delivery that ran out of retries, owned by owner.

    Args:
        owner: Owner of the delivery's matter.

    Returns:
        The saved delivery.
        delivery: Delivery(status='failed', attempts=6, last_error='Provider returned 503')
    """
    return DeliveryFactory.create(
        reminder__deadline__matter__owner=owner,
        status=DeliveryStatus.FAILED,
        attempts=6,
        last_error='Provider returned 503',
    )


def test_failed_deliveries_can_be_listed_as_a_dead_letter_queue(
    api_client: APIClient,
    user: User,
) -> None:
    own_failed = failed_delivery(owner=user)
    DeliveryFactory.create(
        reminder__deadline__matter__owner=user,
        status=DeliveryStatus.DELIVERED,
    )
    failed_delivery(owner=DeliveryFactory.create().reminder.deadline.matter.owner)

    response = api_client.get('/api/deliveries/?status=failed')

    results = response.json()['results']
    assert [delivery['id'] for delivery in results] == [own_failed.pk]
    assert results[0]['last_error'] == 'Provider returned 503'
    assert results[0]['attempts'] == 6


def test_unknown_status_filter_is_rejected(api_client: APIClient) -> None:
    response = api_client.get('/api/deliveries/?status=lost')

    assert response.status_code == 400
    assert 'status' in response.json()['error']['details']


def test_delivery_detail_shows_the_providers_events_in_order(
    api_client: APIClient,
    user: User,
) -> None:
    delivery = DeliveryFactory.create(
        reminder__deadline__matter__owner=user,
        status=DeliveryStatus.DELIVERED,
    )
    for event_status in ('sent', 'delivered'):
        WebhookEvent.objects.create(
            provider_event_id=f'evt_{event_status}',
            delivery=delivery,
            payload={'status': event_status},
        )

    response = api_client.get(f'/api/deliveries/{delivery.pk}/')

    events = response.json()['webhook_events']
    assert [event['provider_event_id'] for event in events] == ['evt_sent', 'evt_delivered']


def test_retrying_a_failed_delivery_sends_it_again_with_the_same_delivery_id(
    api_client: APIClient,
    user: User,
    provider_post: MagicMock,
) -> None:
    delivery = failed_delivery(owner=user)

    response = api_client.post(f'/api/deliveries/{delivery.pk}/retry/')

    delivery.refresh_from_db()
    assert response.status_code == 202
    assert response.json()['status'] == DeliveryStatus.PENDING
    assert provider_post.call_args.kwargs['json']['delivery_id'] == str(delivery.delivery_id)
    assert delivery.status == DeliveryStatus.SENT
    assert delivery.attempts == 7
    assert delivery.provider_message_id == 'msg_retried'


@pytest.mark.parametrize(
    'delivery_status',
    [
        DeliveryStatus.PENDING,
        DeliveryStatus.SENDING,
        DeliveryStatus.SENT,
        DeliveryStatus.DELIVERED,
    ],
)
def test_only_failed_deliveries_can_be_retried(
    api_client: APIClient,
    user: User,
    provider_post: MagicMock,
    delivery_status: DeliveryStatus,
) -> None:
    delivery = DeliveryFactory.create(
        reminder__deadline__matter__owner=user,
        status=delivery_status,
    )

    response = api_client.post(f'/api/deliveries/{delivery.pk}/retry/')

    delivery.refresh_from_db()
    assert response.status_code == 409
    assert response.json()['error']['code'] == 'conflict'
    assert delivery.status == delivery_status
    provider_post.assert_not_called()


def test_another_users_delivery_cannot_be_seen_or_retried(
    api_client: APIClient,
    provider_post: MagicMock,
) -> None:
    other_delivery = failed_delivery(owner=DeliveryFactory.create().reminder.deadline.matter.owner)

    detail = api_client.get(f'/api/deliveries/{other_delivery.pk}/')
    retry = api_client.post(f'/api/deliveries/{other_delivery.pk}/retry/')

    other_delivery.refresh_from_db()
    assert detail.status_code == 404
    assert retry.status_code == 404
    assert other_delivery.status == DeliveryStatus.FAILED
    provider_post.assert_not_called()


def create_deliveries_with_events(
    user: User,
    count: int,
) -> None:
    """Create delivered deliveries for user, each with two provider events.

    Args:
        user: Owner of the matters.
        count: How many deliveries to create.
    """
    for _ in range(count):
        delivery = DeliveryFactory.create(
            reminder__deadline__matter__owner=user,
            status=DeliveryStatus.DELIVERED,
        )
        WebhookEvent.objects.bulk_create(
            [
                WebhookEvent(
                    provider_event_id=f'evt_{delivery.pk}_{event_status}',
                    delivery=delivery,
                    payload={'status': event_status},
                )
                for event_status in ('sent', 'delivered')
            ],
        )


def test_delivery_list_queries_do_not_grow_with_the_number_of_rows(
    api_client: APIClient,
    user: User,
) -> None:
    create_deliveries_with_events(
        user=user,
        count=1,
    )
    with CaptureQueriesContext(connection) as few_rows:
        api_client.get('/api/deliveries/')

    create_deliveries_with_events(
        user=user,
        count=5,
    )
    with CaptureQueriesContext(connection) as many_rows:
        response = api_client.get('/api/deliveries/')

    assert response.json()['count'] == 6
    assert len(many_rows) == len(few_rows)
