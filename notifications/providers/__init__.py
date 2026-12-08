from django.conf import settings

from notifications.providers.base import MessagingProvider
from notifications.providers.http_provider import HttpMessagingProvider


def get_provider() -> MessagingProvider:
    """Return the configured messaging provider.

    Returns:
        The provider reminders are sent through; switching providers is a settings change.
        provider: HttpMessagingProvider(url='http://web:8000/fake-provider/messages/')
    """
    return HttpMessagingProvider(url=settings.MESSAGING_PROVIDER_URL)
