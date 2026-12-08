import datetime
from unittest.mock import MagicMock

import pytest
import time_machine
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from pytest_django.fixtures import Settings
from pytest_mock import MockerFixture
from rest_framework.test import APIClient

from matters.models import (
    Deadline,
    User,
)
from matters.services.holidays import (
    FRESH_CACHE_KEY,
    BankHolidaysPayload,
)
from notifications.models import Reminder
from tests.factories import (
    DeliveryFactory,
    MatterFactory,
    ReminderFactory,
)

pytestmark = pytest.mark.django_db

# Before the Christmas 2026 deadlines used below, so they are not in the past.
TODAY = datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC)


@pytest.fixture(autouse=True)
def frozen_today(time_machine: time_machine.TimeMachineFixture) -> None:
    """Pin the clock to TODAY, so due date validation does not depend on when the tests run.

    Args:
        time_machine: time-machine fixture.
    """
    time_machine.move_to(TODAY)


@pytest.fixture
def cached_holidays(bank_holidays_payload: BankHolidaysPayload) -> None:
    """Put the GOV.UK snapshot in the cache, as the worker does on startup.

    Args:
        bank_holidays_payload: The GOV.UK snapshot.
    """
    cache.set(
        key=FRESH_CACHE_KEY,
        value=bank_holidays_payload,
    )


def christmas_deadline(matter_id: int) -> dict[str, object]:
    """Request body for a deadline on Friday 25 December 2026 with an email and an SMS reminder.

    Args:
        matter_id: Matter to create the deadline on.

    Returns:
        The request body.
        body: {
            'matter': 1,
            'due_date': '2026-12-25',
            'reminders': [
                {'days_before': 7, 'channel': 'email', 'recipient': 'paralegal@example.com'},
                {'days_before': 1, 'channel': 'sms', 'recipient': '+447700900123'},
            ],
        }
    """
    return {
        'matter': matter_id,
        'due_date': '2026-12-25',
        'reminders': [
            {
                'days_before': 7,
                'channel': 'email',
                'recipient': 'paralegal@example.com',
            },
            {
                'days_before': 1,
                'channel': 'sms',
                'recipient': '+447700900123',
            },
        ],
    }


def test_requests_without_a_token_are_rejected_in_the_standard_error_format() -> None:
    response = APIClient().get('/api/matters/')

    assert response.status_code == 401
    assert response.json()['error']['code'] == 'not_authenticated'


def test_demo_user_created_on_startup_can_get_a_token_and_use_the_api(settings: Settings) -> None:
    settings.DEMO_USERNAME = 'demo'
    settings.DEMO_PASSWORD = 'demo-password'
    call_command('ensure_demo_user')
    call_command('ensure_demo_user')
    client = APIClient()

    token_response = client.post(
        '/api/auth/token/',
        data={
            'username': 'demo',
            'password': 'demo-password',
        },
    )
    client.credentials(HTTP_AUTHORIZATION=f'Token {token_response.json()["token"]}')
    matters_response = client.get('/api/matters/')

    assert User.objects.filter(username='demo').count() == 1
    assert token_response.status_code == 200
    assert matters_response.status_code == 200


def test_user_logged_in_to_the_admin_can_browse_the_api(user: User) -> None:
    client = APIClient()
    client.force_login(user)

    response = client.get(
        '/api/matters/',
        HTTP_ACCEPT='text/html',
    )

    assert response.status_code == 200
    assert response['Content-Type'].startswith('text/html')


def test_users_only_see_their_own_matters(
    api_client: APIClient,
    user: User,
) -> None:
    own_matter = MatterFactory.create(owner=user)
    other_matter = MatterFactory.create()

    listing = api_client.get('/api/matters/')
    other_detail = api_client.get(f'/api/matters/{other_matter.pk}/')

    assert [matter['id'] for matter in listing.json()['results']] == [own_matter.pk]
    assert other_detail.status_code == 404
    assert other_detail.json()['error']['code'] == 'not_found'


def test_created_matter_belongs_to_the_requesting_user(
    api_client: APIClient,
    user: User,
) -> None:
    response = api_client.post(
        '/api/matters/',
        data={
            'reference': 'TM-2026-001',
            'title': 'Trademark renewal',
            'division': 'scotland',
        },
    )

    assert response.status_code == 201
    assert user.matters.get().reference == 'TM-2026-001'


def test_invalid_matter_is_rejected_with_field_details(api_client: APIClient) -> None:
    MatterFactory.create(reference='TM-2026-001')

    response = api_client.post(
        '/api/matters/',
        data={
            'reference': 'TM-2026-001',
            'title': 'Trademark renewal',
            'division': 'wales',
        },
    )

    error = response.json()['error']
    assert response.status_code == 400
    assert error['code'] == 'validation_error'
    assert set(error['details']) == {'reference', 'division'}


@pytest.mark.usefixtures('cached_holidays')
def test_christmas_deadline_moves_to_next_business_day_and_schedules_reminders(
    api_client: APIClient,
    user: User,
) -> None:
    matter = MatterFactory.create(owner=user)

    response = api_client.post(
        '/api/deadlines/',
        data=christmas_deadline(matter_id=matter.pk),
        format='json',
    )

    body = response.json()
    assert response.status_code == 201
    assert body['effective_due_date'] == '2026-12-29'
    assert body['is_unverified'] is False
    # 09:00 in London is 09:00 UTC in winter.
    assert [reminder['scheduled_at'] for reminder in body['reminders']] == [
        '2026-12-22T09:00:00Z',
        '2026-12-28T09:00:00Z',
    ]
    assert {reminder['delivery_status'] for reminder in body['reminders']} == {None}


def test_deadline_without_cached_holidays_is_saved_and_completed_in_the_background(
    api_client: APIClient,
    user: User,
    mocker: MockerFixture,
    bank_holidays_payload: BankHolidaysPayload,
) -> None:
    matter = MatterFactory.create(owner=user)
    gov_uk_get = mocker.patch(
        'matters.services.holidays.requests.get',
        return_value=MagicMock(json=MagicMock(return_value=bank_holidays_payload)),
    )

    response = api_client.post(
        '/api/deadlines/',
        data=christmas_deadline(matter_id=matter.pk),
        format='json',
    )

    deadline = Deadline.objects.get(pk=response.json()['id'])
    scheduled = list(deadline.reminders.order_by('scheduled_at').values_list('scheduled_at', flat=True))
    assert response.status_code == 201
    assert response.json()['effective_due_date'] is None
    assert gov_uk_get.call_count == 1
    assert deadline.effective_due_date == datetime.date(2026, 12, 29)
    assert scheduled == [
        datetime.datetime(2026, 12, 22, 9, 0, tzinfo=datetime.UTC),
        datetime.datetime(2026, 12, 28, 9, 0, tzinfo=datetime.UTC),
    ]


@pytest.mark.parametrize(
    'change, field',
    [
        ({'due_date': '2026-11-30'}, 'due_date'),
        ({'reminders': [{'days_before': 1, 'channel': 'sms', 'recipient': 'paralegal@example.com'}]}, 'reminders'),
        ({'reminders': [{'days_before': 400, 'channel': 'email', 'recipient': 'paralegal@example.com'}]}, 'reminders'),
    ],
    ids=['past-due-date', 'sms-to-email-address', 'too-many-days-before'],
)
def test_invalid_deadline_is_rejected(
    api_client: APIClient,
    user: User,
    change: dict[str, object],
    field: str,
) -> None:
    matter = MatterFactory.create(owner=user)

    response = api_client.post(
        '/api/deadlines/',
        data={
            **christmas_deadline(matter_id=matter.pk),
            **change,
        },
        format='json',
    )

    assert response.status_code == 400
    assert field in response.json()['error']['details']
    assert not Deadline.objects.exists()


def test_deadline_on_someone_elses_matter_is_rejected_as_if_it_did_not_exist(api_client: APIClient) -> None:
    other_matter = MatterFactory.create()

    response = api_client.post(
        '/api/deadlines/',
        data=christmas_deadline(matter_id=other_matter.pk),
        format='json',
    )

    assert response.status_code == 400
    assert response.json()['error']['details']['matter'] == [f'Invalid pk "{other_matter.pk}" - object does not exist.']


def create_deadlines_with_reminders(
    user: User,
    count: int,
) -> None:
    """Create deadlines for user, each with one delivered and one pending reminder.

    Args:
        user: Owner of the matters.
        count: How many deadlines to create.
    """
    for _ in range(count):
        reminder = ReminderFactory.create(deadline__matter__owner=user)
        DeliveryFactory.create(reminder=reminder)
        ReminderFactory.create(deadline=reminder.deadline)


@pytest.mark.parametrize(
    'url',
    ['/api/deadlines/', '/api/reminders/'],
)
def test_list_queries_do_not_grow_with_the_number_of_rows(
    api_client: APIClient,
    user: User,
    url: str,
) -> None:
    create_deadlines_with_reminders(
        user=user,
        count=1,
    )
    with CaptureQueriesContext(connection) as few_rows:
        api_client.get(url)

    create_deadlines_with_reminders(
        user=user,
        count=5,
    )
    with CaptureQueriesContext(connection) as many_rows:
        response = api_client.get(url)

    assert response.json()['count'] in {6, 12}
    assert len(many_rows) == len(few_rows)


def test_reminders_can_be_filtered_by_deadline(
    api_client: APIClient,
    user: User,
) -> None:
    create_deadlines_with_reminders(
        user=user,
        count=2,
    )
    deadline = Deadline.objects.first()
    assert deadline

    response = api_client.get(f'/api/reminders/?deadline={deadline.pk}')

    assert {reminder['deadline'] for reminder in response.json()['results']} == {deadline.pk}
    assert response.json()['count'] == Reminder.objects.filter(deadline=deadline).count()
