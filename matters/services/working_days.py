import datetime
from collections.abc import Iterator
from dataclasses import dataclass

SATURDAY = 5


@dataclass(frozen=True, slots=True)
class HolidayCalendar:
    """Bank holidays for one division, plus the last year the data covers.

    Attributes:
        holidays: Every bank holiday date in the division.
        last_covered_year: Last year the source publishes holidays for; later dates cannot be checked.
    """

    holidays: frozenset[datetime.date]
    last_covered_year: int


@dataclass(frozen=True, slots=True)
class EffectiveDueDate:
    """A due date moved to a business day, and whether the holiday data could confirm it.

    Attributes:
        effective_due_date: The first business day on or after the original due date.
        is_unverified: True when the date is beyond the holiday data's horizon.
    """

    effective_due_date: datetime.date
    is_unverified: bool


def iter_days(start: datetime.date) -> Iterator[datetime.date]:
    """Yield consecutive calendar days, starting with start itself.

    Args:
        start: First day to yield.

    Yields:
        start, start + 1 day, start + 2 days, and so on.
        eg:
            days: (
                datetime.date(2026, 12, 25),
                datetime.date(2026, 12, 26),
                datetime.date(2026, 12, 27),
                ...,
            )
    """
    day = start
    while True:
        yield day
        day += datetime.timedelta(days=1)


def is_business_day(
    day: datetime.date,
    holidays: frozenset[datetime.date],
) -> bool:
    """Tell whether a day is neither a weekend day nor a bank holiday.

    Args:
        day: Day to check.
        holidays: Bank holidays of the relevant division.

    Returns:
        True if the day is a business day.
        is_business_day: False (for Friday 2026-12-25, Christmas Day)
    """
    return day.weekday() < SATURDAY and day not in holidays


def adjust_to_business_day(
    due_date: datetime.date,
    holidays: frozenset[datetime.date],
) -> datetime.date:
    """Move a date forward to the first business day on or after it.

    Args:
        due_date: Original date.
        holidays: Bank holidays of the relevant division.

    Returns:
        due_date itself if it is a business day, otherwise the next business day.
        eg:
            business_day: datetime.date(2026, 12, 29) (for due_date 2026-12-25 in England and Wales)
    """
    return next(
        day
        for day in iter_days(start=due_date)
        if is_business_day(
            day=day,
            holidays=holidays,
        )
    )


def is_beyond_horizon(
    day: datetime.date,
    last_covered_year: int,
) -> bool:
    """Tell whether a day falls after the last year the holiday data covers.

    Args:
        day: Day to check.
        last_covered_year: Last year with published holiday data.

    Returns:
        True if holidays for that day are unknown, so any adjustment is weekends-only.
        is_beyond_horizon: True (for day 2030-01-01 and last_covered_year 2029)
    """
    return day.year > last_covered_year


def compute_effective_due_date(
    due_date: datetime.date,
    calendar: HolidayCalendar,
) -> EffectiveDueDate:
    """Compute the business-day-adjusted due date and flag it if the data cannot confirm it.

    Args:
        due_date: Original due date.
        calendar: Bank holidays of the matter's division.

    Returns:
        The adjusted date and whether it is beyond the holiday data's horizon.
        eg:
            effective_due_date: EffectiveDueDate(
                effective_due_date=datetime.date(2026, 12, 29),
                is_unverified=False,
            )
    """
    effective_due_date = adjust_to_business_day(
        due_date=due_date,
        holidays=calendar.holidays,
    )
    return EffectiveDueDate(
        effective_due_date=effective_due_date,
        is_unverified=is_beyond_horizon(
            day=effective_due_date,
            last_covered_year=calendar.last_covered_year,
        ),
    )
