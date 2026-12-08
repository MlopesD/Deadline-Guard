import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from django.core.cache import cache
from pytest_django.fixtures import Settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from config.celery import app as celery_app
from matters.models import User
from matters.services.holidays import BankHolidaysPayload
from tests.factories import UserFactory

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
def fast_password_hashing(settings: Settings) -> None:
    """Hash passwords with a fast, insecure hasher: tests create many users and do not need PBKDF2's cost.

    Args:
        settings: pytest-django settings wrapper, restored after each test.
    """
    settings.PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']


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


@pytest.fixture
def user(db: None) -> User:
    """The API user making requests in a test.

    Args:
        db: pytest-django fixture that enables database access.

    Returns:
        A saved user.
        user: User(username='user0')
    """
    return UserFactory.create()


@pytest.fixture
def api_client(user: User) -> APIClient:
    """An API client authenticated as user with a real token, the same way clients authenticate.

    Args:
        user: The user the token belongs to.

    Returns:
        A client sending "Authorization: Token <key>" on every request.
        api_client: <rest_framework.test.APIClient>
    """
    client = APIClient()
    token = Token.objects.create(user=user)
    client.credentials(HTTP_AUTHORIZATION=f'Token {token.key}')
    return client
