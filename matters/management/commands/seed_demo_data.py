import datetime
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from matters.models import (
    Deadline,
    Division,
    Matter,
    User,
)
from matters.services.deadlines import (
    ReminderRequest,
    create_deadline,
)
from matters.services.holidays import (
    HolidayDataUnavailableError,
    load_bank_holidays,
)
from matters.tasks import refresh_effective_due_dates
from notifications.models import Channel

EMAIL_REMINDER = ReminderRequest(
    days_before=7,
    channel=Channel.EMAIL,
    recipient='paralegal@example.com',
)
SMS_REMINDER = ReminderRequest(
    days_before=1,
    channel=Channel.SMS,
    recipient='+447700900123',
)


@dataclass(frozen=True, slots=True)
class ExampleMatter:
    """A matter to seed, with one deadline and its reminders.

    Attributes:
        reference: Matter reference.
        title: Matter title.
        division: Bank holiday division.
        due_date: Deadline due date.
        reminders: Reminders to schedule.
        send_now: When True, the reminders are made due immediately, to show the delivery pipeline on startup.
    """

    reference: str
    title: str
    division: str
    due_date: datetime.date
    reminders: tuple[ReminderRequest, ...]
    send_now: bool = False


def next_christmas(today: datetime.date) -> datetime.date:
    """The next 25 December on or after today.

    Args:
        today: Current date.

    Returns:
        The date of the next Christmas Day.
        christmas: datetime.date(2026, 12, 25)
    """
    christmas = datetime.date(today.year, 12, 25)
    return christmas if christmas >= today else datetime.date(today.year + 1, 12, 25)


def example_matters(today: datetime.date) -> list[ExampleMatter]:
    """The demo data: one matter per behaviour worth showing.

    Args:
        today: Current date, so the data stays valid whenever the demo runs.

    Returns:
        The matters to create.
        examples: [ExampleMatter(reference='TM-DEMO-001', ...), ...]
    """
    return [
        # Christmas Day, the weekend and the Boxing Day substitute are skipped (2026: Friday 25 to Tuesday 29).
        ExampleMatter(
            reference='TM-DEMO-001',
            title='ACME Ltd trademark renewal',
            division=Division.ENGLAND_AND_WALES,
            due_date=next_christmas(today=today),
            reminders=(EMAIL_REMINDER, SMS_REMINDER),
        ),
        # Reminders due right away, so deliveries, retries and webhooks can be watched in the admin within a minute.
        ExampleMatter(
            reference='TM-DEMO-002',
            title='ACME Ltd opposition response',
            division=Division.ENGLAND_AND_WALES,
            due_date=today,
            reminders=(EMAIL_REMINDER, SMS_REMINDER),
            send_now=True,
        ),
        # Easter Monday 2027 is a bank holiday in England and Wales but not in Scotland: same date, different result.
        ExampleMatter(
            reference='TM-DEMO-003',
            title='Thames Brewing trademark renewal',
            division=Division.ENGLAND_AND_WALES,
            due_date=datetime.date(2027, 3, 29),
            reminders=(EMAIL_REMINDER,),
        ),
        ExampleMatter(
            reference='TM-DEMO-004',
            title='Highland Distillery trademark renewal',
            division=Division.SCOTLAND,
            due_date=datetime.date(2027, 3, 29),
            reminders=(EMAIL_REMINDER,),
        ),
        # Beyond the years GOV.UK has published, so the date cannot be checked and is flagged as unverified.
        ExampleMatter(
            reference='TM-DEMO-005',
            title='Belfast Linen trademark renewal',
            division=Division.NORTHERN_IRELAND,
            due_date=datetime.date(2031, 6, 2),
            reminders=(EMAIL_REMINDER,),
        ),
    ]


class Command(BaseCommand):
    """Seed example matters, deadlines and reminders for the demo user, once."""

    help = 'Create example matters, deadlines and reminders for the demo user, unless it already has matters.'

    def handle(
        self,
        *args: Any,
        **options: Any,
    ) -> None:
        """Create the demo data, leaving existing data untouched.

        Args:
            args: Unused positional arguments.
            options: Unused command options.
        """
        owner = User.objects.get(username=settings.DEMO_USERNAME)
        if owner.matters.exists():
            self.stdout.write('Demo data already exists.')
            return

        try:
            load_bank_holidays()
        except HolidayDataUnavailableError:
            # The worker computes the missing effective dates once GOV.UK answers.
            self.stdout.write('Bank holidays unavailable; effective dates will be computed in the background.')

        now = timezone.now()
        with transaction.atomic():
            for example in example_matters(today=timezone.localdate()):
                matter = Matter.objects.create(
                    owner=owner,
                    reference=example.reference,
                    title=example.title,
                    division=example.division,
                )
                deadline = create_deadline(
                    matter=matter,
                    due_date=example.due_date,
                    reminders=list(example.reminders),
                )
                if example.send_now:
                    deadline.reminders.update(scheduled_at=now)
        if Deadline.objects.filter(
            matter__owner=owner,
            effective_due_date__isnull=True,
        ).exists():
            refresh_effective_due_dates.delay()
        self.stdout.write(f'Created demo data for "{owner.username}".')
