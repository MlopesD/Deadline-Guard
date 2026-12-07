import datetime

import pytest

from matters.models import Division
from matters.services.holidays import (
    BankHolidaysPayload,
    parse_division,
)
from matters.services.working_days import (
    HolidayCalendar,
    compute_effective_due_date,
    is_beyond_horizon,
)


@pytest.mark.parametrize(
    ('division', 'due_date', 'expected'),
    [
        pytest.param(
            Division.ENGLAND_AND_WALES,
            datetime.date(2026, 12, 2),
            datetime.date(2026, 12, 2),
            id='plain-wednesday-unchanged',
        ),
        pytest.param(
            Division.ENGLAND_AND_WALES,
            datetime.date(2026, 12, 5),
            datetime.date(2026, 12, 7),
            id='saturday-to-monday',
        ),
        pytest.param(
            Division.ENGLAND_AND_WALES,
            datetime.date(2026, 12, 25),
            datetime.date(2026, 12, 29),
            id='christmas-2026-skips-weekend-and-boxing-day-substitute',
        ),
        pytest.param(
            Division.ENGLAND_AND_WALES,
            datetime.date(2026, 4, 3),
            datetime.date(2026, 4, 7),
            id='good-friday-england-skips-easter-monday',
        ),
        pytest.param(
            Division.SCOTLAND,
            datetime.date(2026, 4, 3),
            datetime.date(2026, 4, 6),
            id='good-friday-scotland-has-no-easter-monday',
        ),
        pytest.param(
            Division.SCOTLAND,
            datetime.date(2026, 6, 15),
            datetime.date(2026, 6, 16),
            id='world-cup-holiday-scotland-only',
        ),
        pytest.param(
            Division.ENGLAND_AND_WALES,
            datetime.date(2026, 6, 15),
            datetime.date(2026, 6, 15),
            id='world-cup-day-is-a-business-day-in-england',
        ),
        pytest.param(
            Division.SCOTLAND,
            datetime.date(2026, 1, 1),
            datetime.date(2026, 1, 5),
            id='scotland-new-year-and-2nd-january-then-weekend',
        ),
        pytest.param(
            Division.NORTHERN_IRELAND,
            datetime.date(2026, 7, 12),
            datetime.date(2026, 7, 14),
            id='northern-ireland-boyne-substitute-monday',
        ),
    ],
)
def test_effective_due_date_moves_to_next_business_day(
    bank_holidays_payload: BankHolidaysPayload,
    division: Division,
    due_date: datetime.date,
    expected: datetime.date,
) -> None:
    """A due date on a weekend or a bank holiday of the matter's division moves to the next business day."""
    calendar = parse_division(
        payload=bank_holidays_payload,
        division=division,
    )

    result = compute_effective_due_date(
        due_date=due_date,
        calendar=calendar,
    )

    assert result.effective_due_date == expected
    assert result.is_unverified is False


def test_date_beyond_holiday_data_is_flagged_unverified(bank_holidays_payload: BankHolidaysPayload) -> None:
    """A date after the last published year still moves off weekends but is flagged as unverified."""
    calendar = parse_division(
        payload=bank_holidays_payload,
        division=Division.ENGLAND_AND_WALES,
    )

    result = compute_effective_due_date(
        due_date=datetime.date(2030, 3, 16),
        calendar=calendar,
    )

    assert calendar.last_covered_year == 2029
    assert result.effective_due_date == datetime.date(2030, 3, 18)
    assert result.is_unverified is True


def test_last_covered_day_rolling_within_the_year_stays_verified() -> None:
    """Saturday 2029-12-29 moves to Monday 2029-12-31, which is still inside the covered year."""
    calendar = HolidayCalendar(
        holidays=frozenset(),
        last_covered_year=2029,
    )

    result = compute_effective_due_date(
        due_date=datetime.date(2029, 12, 29),
        calendar=calendar,
    )

    assert result.effective_due_date == datetime.date(2029, 12, 31)
    assert result.is_unverified is False


@pytest.mark.parametrize(
    ('day', 'expected'),
    [
        pytest.param(datetime.date(2029, 12, 31), False, id='last-covered-day'),
        pytest.param(datetime.date(2030, 1, 1), True, id='first-uncovered-day'),
    ],
)
def test_is_beyond_horizon_boundary(
    day: datetime.date,
    expected: bool,
) -> None:
    """The horizon ends on the last day of the last covered year."""
    assert is_beyond_horizon(day=day, last_covered_year=2029) is expected
