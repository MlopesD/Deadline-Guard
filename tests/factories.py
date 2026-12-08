import datetime

import factory
from django.utils import timezone
from factory.django import DjangoModelFactory

from matters.models import (
    Deadline,
    Division,
    Matter,
)
from notifications.models import (
    Channel,
    Delivery,
    Reminder,
)


class MatterFactory(DjangoModelFactory[Matter]):
    """A matter in England and Wales with a unique reference."""

    class Meta:
        model = Matter

    title = factory.Sequence(lambda number: f'Trademark renewal {number}')
    reference = factory.Sequence(lambda number: f'TM-{number:05d}')
    division = Division.ENGLAND_AND_WALES


class DeadlineFactory(DjangoModelFactory[Deadline]):
    """The Christmas 2026 deadline: due Friday 25 December, effective Tuesday 29 December."""

    class Meta:
        model = Deadline

    matter = factory.SubFactory(MatterFactory)
    due_date = datetime.date(2026, 12, 25)
    effective_due_date = datetime.date(2026, 12, 29)
    is_unverified = False


class ReminderFactory(DjangoModelFactory[Reminder]):
    """An email reminder that is already due."""

    class Meta:
        model = Reminder

    deadline = factory.SubFactory(DeadlineFactory)
    scheduled_at = factory.LazyFunction(lambda: timezone.now() - datetime.timedelta(minutes=1))
    channel = Channel.EMAIL
    recipient = 'paralegal@example.com'


class DeliveryFactory(DjangoModelFactory[Delivery]):
    """A pending delivery for a due reminder."""

    class Meta:
        model = Delivery

    reminder = factory.SubFactory(ReminderFactory)
