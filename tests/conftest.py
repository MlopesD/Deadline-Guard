import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.core.cache import cache
from pytest_django.fixtures import Settings

from config.celery import app as celery_app
from matters.services.holidays import BankHolidaysPayload

FIXTURES_DIR = Path(__file__).parent / 'fixtures'


@pytest.fixture(autouse=True)
def locmem_cache(settings: Settings) -> Iterator[None]:
    """Swap the Redis cache for an empty in-memory cache, so tests never need Redis.

    Args:
        settings: pytest-django settings wrapper, restored after each test.

    Yields:
        Nothing; the cache is in place for the duration of the test.
    """
    settings.CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        },
    }
    cache.clear()
    yield


@pytest.fixture(autouse=True)
def eager_celery() -> Iterator[None]:
    """Run Celery tasks inline instead of sending them to Redis, so tests exercise the real task code.

    Yields:
        Nothing; tasks run eagerly for the duration of the test.
    """
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    yield
    celery_app.conf.task_always_eager = False
    celery_app.conf.task_eager_propagates = False


@pytest.fixture
def bank_holidays_payload() -> BankHolidaysPayload:
    """Load the GOV.UK bank holidays snapshot used as test data.

    Returns:
        The parsed JSON, in the same shape GOV.UK returns.
        payload: {'england-and-wales': {'division': 'england-and-wales', 'events': [...]}, 'scotland': {...}, ...}
    """
    with (FIXTURES_DIR / 'bank-holidays.json').open(encoding='utf-8') as file:
        payload: BankHolidaysPayload = json.load(file)
    return payload
