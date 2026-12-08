import datetime
import zoneinfo
from dataclasses import dataclass

from django.db import transaction
from django.db.models import (
    Prefetch,
    Q,
)
from django.utils import timezone

from matters.models import (
    Deadline,
    Matter,
)
from matters.services.holidays import (
    get_cached_holiday_calendar,
    get_holiday_calendar,
)
from matters.services.working_days import (
    HolidayCalendar,
    compute_effective_due_date,
)
from notifications.models import Reminder

REMINDER_TIME = datetime.time(hour=9)
REMINDER_TIMEZONE = zoneinfo.ZoneInfo('Europe/London')


@dataclass(frozen=True, slots=True)
class ReminderRequest:
    """A reminder to create with a deadline.

    Attributes:
        days_before: Days before the effective due date to send it.
        channel: "email" or "sms".
        recipient: Email address or phone number.
    """

    days_before: int
    channel: str
    recipient: str


def reminder_scheduled_at(
    target_date: datetime.date,
    days_before: int,
) -> datetime.datetime:
    """When to send a reminder: 09:00 UK time, a number of days before a date.

    Args:
        target_date: The date the reminder is about, normally the effective due date.
        days_before: Days before target_date.

    Returns:
        A timezone-aware datetime; 09:00 in London is 09:00 UTC in winter and 08:00 UTC in summer.
        scheduled_at: datetime.datetime(2026, 12, 22, 9, 0, tzinfo=zoneinfo.ZoneInfo('Europe/London'))
    """
    return datetime.datetime.combine(
        target_date - datetime.timedelta(days=days_before),
        REMINDER_TIME,
        tzinfo=REMINDER_TIMEZONE,
    )


def apply_calendar(
    deadline: Deadline,
    calendar: HolidayCalendar,
) -> None:
    """Set a deadline's effective due date and unverified flag from a holiday calendar, without saving.

    Args:
        deadline: Deadline to update.
        calendar: Bank holidays of the deadline's division.
    """
    result = compute_effective_due_date(
        due_date=deadline.due_date,
        calendar=calendar,
    )
    deadline.effective_due_date = result.effective_due_date
    deadline.is_unverified = result.is_unverified


def create_deadline(
    matter: Matter,
    due_date: datetime.date,
    reminders: list[ReminderRequest],
) -> Deadline:
    """Create a deadline and its reminders, computing the effective due date from cached holiday data only.

    Without cached data the deadline is stored with no effective date, and its reminders are scheduled from the
    original due date; the caller queues refresh_effective_due_dates to fix both once the data is available.

    Args:
        matter: Matter the deadline belongs to.
        due_date: Due date as entered.
        reminders: Reminders to schedule before the deadline.

    Returns:
        The saved deadline.
        deadline: Deadline(
            due_date=datetime.date(2026, 12, 25),
            effective_due_date=datetime.date(2026, 12, 29),
            is_unverified=False,
        )
    """
    deadline = Deadline(
        matter=matter,
        due_date=due_date,
    )
    calendar = get_cached_holiday_calendar(division=matter.division)
    if calendar:
        apply_calendar(
            deadline=deadline,
            calendar=calendar,
        )
    # at this moment the target date is either the effective due date or the original due date
    # this still works since the reminders are scheduled from the target_date minus days_before, so the reminders are
    # still good. Either way the background task will recompute the effective due date and reschedule the reminders
    # once the holiday data is available.
    target_date = deadline.effective_due_date or deadline.due_date

    with transaction.atomic():
        deadline.save()
        Reminder.objects.bulk_create(
            [
                Reminder(
                    deadline=deadline,
                    days_before=reminder.days_before,
                    scheduled_at=reminder_scheduled_at(
                        target_date=target_date,
                        days_before=reminder.days_before,
                    ),
                    channel=reminder.channel,
                    recipient=reminder.recipient,
                )
                for reminder in reminders
            ],
        )
    return deadline


def recompute_effective_due_dates() -> int:
    """Compute deadlines that have no effective date yet or lie beyond the data horizon, and reschedule their
    reminders that have not been sent.

    Uses get_holiday_calendar, which may download the feed, so it belongs in a background task. Holiday data is
    loaded once per division, and every deadline and reminder is read and written in a fixed number of queries.

    Returns:
        How many deadlines changed.
        changed: 3

    Raises:
        HolidayDataUnavailableError: If no holiday data can be obtained at all.
    """
    deadlines = (
        Deadline.objects.filter(Q(effective_due_date__isnull=True) | Q(is_unverified=True))
        .select_related('matter')
        .prefetch_related(
            Prefetch(
                'reminders',
                queryset=Reminder.objects.filter(delivery__isnull=True),
            ),
        )
    )
    now = timezone.now()
    calendars: dict[str, HolidayCalendar] = {}
    changed_deadlines = []
    changed_reminders = []
    for deadline in deadlines:
        division = deadline.matter.division
        if division not in calendars:
            calendars[division] = get_holiday_calendar(division=division)

        previous = (deadline.effective_due_date, deadline.is_unverified)
        apply_calendar(
            deadline=deadline,
            calendar=calendars[division],
        )
        if not deadline.effective_due_date or (deadline.effective_due_date, deadline.is_unverified) == previous:
            continue

        deadline.updated_at = now
        changed_deadlines.append(deadline)
        for reminder in deadline.reminders.all():
            reminder.scheduled_at = reminder_scheduled_at(
                target_date=deadline.effective_due_date,
                days_before=reminder.days_before,
            )
            reminder.updated_at = now
            changed_reminders.append(reminder)

    with transaction.atomic():
        Deadline.objects.bulk_update(
            changed_deadlines,
            fields=['effective_due_date', 'is_unverified', 'updated_at'],
        )
        Reminder.objects.bulk_update(
            changed_reminders,
            fields=['scheduled_at', 'updated_at'],
        )
    return len(changed_deadlines)
