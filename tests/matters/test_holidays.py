import datetime
from unittest.mock import MagicMock

import pytest
import requests
from django.core.cache import cache
from pytest_django.fixtures import Settings
from pytest_mock import MockerFixture

from matters.models import Division
from matters.services.holidays import (
    FRESH_CACHE_KEY,
    LAST_GOOD_CACHE_KEY,
    REQUEST_TIMEOUT_SECONDS,
    BankHolidaysPayload,
    HolidayDataUnavailableError,
    get_holiday_calendar,
    parse_division,
)


def mock_gov_uk(
    mocker: MockerFixture,
    payload: object = None,
    error: Exception | None = None,
) -> MagicMock:
    """Patch requests.get so GOV.UK either returns payload or raises error.

    Args:
        mocker: pytest-mock fixture.
        payload: JSON body the fake response returns.
        error: Exception raised by requests.get instead of returning a response.

    Returns:
        The patched requests.get mock, to assert how it was called.
        get_mock: <MagicMock name='get' id='...'>
    """
    response = mocker.MagicMock()
    response.json.return_value = payload
    return mocker.patch(
        'matters.services.holidays.requests.get',
        return_value=response,
        side_effect=error,
    )


def test_parse_division_keeps_divisions_apart(bank_holidays_payload: BankHolidaysPayload) -> None:
    """The Scottish World Cup holiday belongs to Scotland only."""
    scotland = parse_division(
        payload=bank_holidays_payload,
        division=Division.SCOTLAND,
    )
    england = parse_division(
        payload=bank_holidays_payload,
        division=Division.ENGLAND_AND_WALES,
    )

    assert datetime.date(2026, 6, 15) in scotland.holidays
    assert datetime.date(2026, 6, 15) not in england.holidays
    assert scotland.last_covered_year == 2029


def test_successful_download_is_cached_and_reused(
    mocker: MockerFixture,
    settings: Settings,
    bank_holidays_payload: BankHolidaysPayload,
) -> None:
    """GOV.UK is called once with an explicit timeout; the second lookup is served from the cache."""
    get = mock_gov_uk(
        mocker=mocker,
        payload=bank_holidays_payload,
    )

    first = get_holiday_calendar(division=Division.ENGLAND_AND_WALES)
    second = get_holiday_calendar(division=Division.SCOTLAND)

    get.assert_called_once_with(
        url=settings.BANK_HOLIDAYS_URL,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    assert datetime.date(2026, 12, 25) in first.holidays
    assert datetime.date(2026, 6, 15) in second.holidays
    assert cache.get(FRESH_CACHE_KEY) == bank_holidays_payload
    assert cache.get(LAST_GOOD_CACHE_KEY) == bank_holidays_payload


@pytest.mark.parametrize(
    'error',
    [
        pytest.param(requests.ConnectionError('connection refused'), id='connection-error'),
        pytest.param(requests.Timeout('read timed out'), id='timeout'),
        pytest.param(requests.HTTPError('503 Service Unavailable'), id='http-error'),
    ],
)
def test_outage_falls_back_to_last_good_copy(
    mocker: MockerFixture,
    bank_holidays_payload: BankHolidaysPayload,
    error: requests.RequestException,
) -> None:
    """When GOV.UK fails after the fresh entry expired, the last good copy is used."""
    cache.set(
        key=LAST_GOOD_CACHE_KEY,
        value=bank_holidays_payload,
        timeout=None,
    )
    mock_gov_uk(
        mocker=mocker,
        error=error,
    )

    calendar = get_holiday_calendar(division=Division.ENGLAND_AND_WALES)

    assert datetime.date(2026, 12, 25) in calendar.holidays


def test_outage_without_any_cached_copy_raises(mocker: MockerFixture) -> None:
    """With GOV.UK down and an empty cache there is no data, and the caller is told so."""
    mock_gov_uk(
        mocker=mocker,
        error=requests.Timeout('read timed out'),
    )

    with pytest.raises(HolidayDataUnavailableError):
        get_holiday_calendar(division=Division.ENGLAND_AND_WALES)


def test_malformed_payload_is_never_cached(mocker: MockerFixture) -> None:
    """A feed missing divisions is rejected and does not overwrite the cache."""
    mock_gov_uk(
        mocker=mocker,
        payload={
            'scotland': {
                'division': 'scotland',
                'events': [],
            },
        },
    )

    with pytest.raises(HolidayDataUnavailableError):
        get_holiday_calendar(division=Division.SCOTLAND)

    assert cache.get(FRESH_CACHE_KEY) is None
    assert cache.get(LAST_GOOD_CACHE_KEY) is None
