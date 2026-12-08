import datetime

import pytest
import time_machine
from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone
from pytest_django.fixtures import Settings

from matters.models import Matter
from matters.services.holidays import (
    FRESH_CACHE_KEY,
    BankHolidaysPayload,
)
from notifications.models import Reminder

pytestmark = pytest.mark.django_db


def test_demo_data_is_seeded_once_and_shows_each_behaviour(
    settings: Settings,
    time_machine: time_machine.TimeMachineFixture,
    bank_holidays_payload: BankHolidaysPayload,
) -> None:
    time_machine.move_to(datetime.datetime(2026, 12, 1, 12, 0, tzinfo=datetime.UTC))
    settings.DEMO_USERNAME = 'demo'
    cache.set(
        key=FRESH_CACHE_KEY,
        value=bank_holidays_payload,
    )
    call_command('ensure_demo_user')

    call_command('seed_demo_data')
    call_command('seed_demo_data')

    deadlines = {
        matter.reference: matter.deadlines.get()
        for matter in Matter.objects.prefetch_related('deadlines')
    }
    send_now_reminders = Reminder.objects.filter(deadline__matter__reference='TM-DEMO-002')
    assert len(deadlines) == 5
    assert deadlines['TM-DEMO-001'].effective_due_date == datetime.date(2026, 12, 29)
    assert deadlines['TM-DEMO-003'].effective_due_date == datetime.date(2027, 3, 30)
    assert deadlines['TM-DEMO-004'].effective_due_date == datetime.date(2027, 3, 29)
    assert deadlines['TM-DEMO-005'].is_unverified is True
    assert len(send_now_reminders) == 2
    assert all(reminder.scheduled_at <= timezone.now() for reminder in send_now_reminders)
