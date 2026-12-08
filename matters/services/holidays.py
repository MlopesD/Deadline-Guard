import datetime
import logging
from typing import TypedDict

import requests
from django.conf import settings
from django.core.cache import cache as redis_cache

from matters.models import Division
from matters.services.working_days import HolidayCalendar

logger = logging.getLogger(__name__)

FRESH_CACHE_KEY = 'bank_holidays:fresh'
LAST_GOOD_CACHE_KEY = 'bank_holidays:last_good'
FRESH_TTL_SECONDS = 24 * 60 * 60
REQUEST_TIMEOUT_SECONDS = (3.05, 5)


class HolidayEvent(TypedDict):
    """One bank holiday as published by GOV.UK."""

    title: str
    date: str
    notes: str
    bunting: bool


class DivisionHolidays(TypedDict):
    """All bank holidays of one division as published by GOV.UK."""

    division: str
    events: list[HolidayEvent]


BankHolidaysPayload = dict[str, DivisionHolidays]


class HolidayDataUnavailableError(Exception):
    """Raised when neither GOV.UK nor any cached copy can provide holiday data."""


def fetch_bank_holidays() -> BankHolidaysPayload:
    """Download the bank holidays feed from GOV.UK.

    Returns:
        The feed as returned by GOV.UK, keyed by division.
        eg:
            payload: {
                'england-and-wales': {
                    'division': 'england-and-wales',
                    'events': [
                        {
                            'title': 'Christmas Day',
                            'date': '2026-12-25',
                            'notes': '',
                            'bunting': True,
                        },
                        ...,
                    ],
                },
                'scotland': {...},
                'northern-ireland': {...},
            }

    Raises:
        requests.RequestException: On connection errors, timeouts, non-2xx responses or invalid JSON.
    """
    response = requests.get(
        url=settings.BANK_HOLIDAYS_URL,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    payload: BankHolidaysPayload = response.json()
    return payload


def parse_division(
    payload: BankHolidaysPayload,
    division: str,
) -> HolidayCalendar:
    """Extract one division's holidays from the feed.

    Args:
        payload: The GOV.UK feed.
        division: Division key, for example "england-and-wales".

    Returns:
        The division's holiday dates and the last year they cover.
        eg:
            holiday_calendar: HolidayCalendar(
                holidays=frozenset(
                    {
                        datetime.date(2026, 12, 25),
                        datetime.date(2026, 12, 28),
                        ...,
                    }
                ),
                last_covered_year=2029,
            )

    Raises:
        KeyError: If the division or an expected field is missing.
        ValueError: If a date is malformed or the division has no events.
        TypeError: If the payload does not have the expected shape.
    """
    holidays = frozenset(datetime.date.fromisoformat(event['date']) for event in payload[division]['events'])
    return HolidayCalendar(
        holidays=holidays,
        last_covered_year=max(day.year for day in holidays),
    )


def validate_payload(payload: BankHolidaysPayload) -> None:
    """Check that every known division parses, so a broken feed is never cached.

    Args:
        payload: The GOV.UK feed.

    Raises:
        KeyError: If a division or an expected field is missing.
        ValueError: If a date is malformed or a division has no events.
        TypeError: If the payload does not have the expected shape.
    """
    for division in Division.values:
        parse_division(
            payload=payload,
            division=division,
        )


def load_bank_holidays() -> BankHolidaysPayload:
    """Return the feed from the fresh cache, from GOV.UK, or from the last good copy, in that order.

    A successful download refreshes both cache entries: the fresh one expires after FRESH_TTL_SECONDS,
    the last good one never expires and is only used when GOV.UK cannot be reached or returns bad data.

    Returns:
        The GOV.UK feed, same shape as fetch_bank_holidays.
        eg:
            payload: {
                'england-and-wales': {
                    'division': 'england-and-wales',
                    'events': [...],
                },
                'scotland': {...},
                'northern-ireland': {...},
            }

    Raises:
        HolidayDataUnavailableError: If GOV.UK fails and there is no last good copy either.
    """
    cached_payload: BankHolidaysPayload | None = redis_cache.get(FRESH_CACHE_KEY)
    if cached_payload:
        return cached_payload

    try:
        payload = fetch_bank_holidays()
        validate_payload(payload=payload)
    except (requests.RequestException, KeyError, ValueError, TypeError) as exc:
        last_good_payload: BankHolidaysPayload | None = redis_cache.get(LAST_GOOD_CACHE_KEY)
        if last_good_payload is None:
            raise HolidayDataUnavailableError('GOV.UK bank holidays unavailable and no cached copy exists') from exc
        logger.warning('GOV.UK bank holidays unavailable, using last good copy: %s', exc)
        return last_good_payload

    redis_cache.set(
        key=FRESH_CACHE_KEY,
        value=payload,
        timeout=FRESH_TTL_SECONDS,
    )
    redis_cache.set(
        key=LAST_GOOD_CACHE_KEY,
        value=payload,
        timeout=None,
    )
    return payload


def get_holiday_calendar(division: str) -> HolidayCalendar:
    """Return the bank holidays of one division.

    Args:
        division: Division key, for example "england-and-wales".

    Returns:
        The division's holiday dates and the last year they cover.
        eg:
            holiday_calendar: HolidayCalendar(
                holidays=frozenset(
                    {
                        datetime.date(2026, 12, 25),
                        datetime.date(2026, 12, 28),
                         ...
                    }
                ),
                last_covered_year=2029,
            )

    Raises:
        HolidayDataUnavailableError: If no holiday data can be obtained at all.
    """
    return parse_division(
        payload=load_bank_holidays(),
        division=division,
    )


def get_cached_holiday_calendar(division: str) -> HolidayCalendar | None:
    """Return the bank holidays of one division from the cache only, never calling GOV.UK.

    For the request path: an API request must not wait on an external service. When nothing is cached, the caller
    stores the deadline without an effective date and leaves the download to a background task.

    Args:
        division: Division key, for example "england-and-wales".

    Returns:
        The division's holiday dates from the fresh or the last good copy, or None if neither is cached.
        holiday_calendar: HolidayCalendar(
            holidays=frozenset(
                {
                    datetime.date(2026, 12, 25),
                    datetime.date(2026, 12, 28),
                    ...,
                }
            ),
            last_covered_year=2029,
        )
    """
    cached = redis_cache.get_many(keys=[FRESH_CACHE_KEY, LAST_GOOD_CACHE_KEY])
    payload: BankHolidaysPayload | None = cached.get(FRESH_CACHE_KEY) or cached.get(LAST_GOOD_CACHE_KEY)
    if not payload:
        return None
    return parse_division(
        payload=payload,
        division=division,
    )
