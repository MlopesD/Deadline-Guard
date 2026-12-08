from dataclasses import asdict

import requests

from notifications.providers.base import (
    OutgoingMessage,
    ProviderPermanentError,
    ProviderTemporaryError,
    SendResult,
)

REQUEST_TIMEOUT_SECONDS = (3.05, 5)


class HttpMessagingProvider:
    """Provider reached over HTTP: POST the message as JSON, get back a provider_message_id."""

    def __init__(self, url: str) -> None:
        """Create a provider client.

        Args:
            url: The provider's send endpoint.
        """
        self.url = url

    def send(self, message: OutgoingMessage) -> SendResult:
        """Send a message, mapping every failure to a temporary or permanent provider error.

        Args:
            message: The message to send.

        Returns:
            The provider's id for the accepted message.
            result: SendResult(provider_message_id='msg_9b2f...')

        Raises:
            ProviderTemporaryError: On connection errors, timeouts, 429, 5xx or an unreadable success response.
            ProviderPermanentError: On any other 4xx.
        """
        try:
            response = requests.post(
                url=self.url,
                json=asdict(message),
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.RequestException as exc:
            raise ProviderTemporaryError(f'Provider unreachable: {exc}') from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise ProviderTemporaryError(f'Provider returned {response.status_code}')
        if response.status_code >= 400:
            raise ProviderPermanentError(f'Provider rejected the message: {response.status_code} {response.text[:200]}')

        try:
            provider_message_id = response.json()['provider_message_id']
        except (ValueError, KeyError) as exc:
            # Retrying is safe: the provider deduplicates by delivery_id and returns the same id.
            raise ProviderTemporaryError('Provider returned an unreadable success response') from exc

        return SendResult(provider_message_id=provider_message_id)
