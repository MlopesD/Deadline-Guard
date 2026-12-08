from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class OutgoingMessage:
    """A message handed to a provider.

    Attributes:
        delivery_id: Idempotency key; sending the same delivery_id twice must not send the message twice.
        channel: "email" or "sms".
        recipient: Email address or phone number.
        body: Message text.
    """

    delivery_id: str
    channel: str
    recipient: str
    body: str


@dataclass(frozen=True, slots=True)
class SendResult:
    """What a provider returns for an accepted message.

    Attributes:
        provider_message_id: The provider's id for the message, used to match its status webhooks.
    """

    provider_message_id: str


class ProviderError(Exception):
    """Base class for provider failures."""


class ProviderTemporaryError(ProviderError):
    """The provider could not take the message right now (timeout, connection error, 5xx); safe to retry."""


class ProviderPermanentError(ProviderError):
    """The provider rejected the message (4xx); retrying would fail the same way."""


class MessagingProvider(Protocol):
    """Anything that can send a message; implementations must honour delivery_id as an idempotency key."""

    def send(self, message: OutgoingMessage) -> SendResult:
        """Hand a message to the provider.

        Args:
            message: The message to send.

        Returns:
            The provider's id for the accepted message.
            result: SendResult(provider_message_id='msg_9b2f...')

        Raises:
            ProviderTemporaryError: If the attempt failed in a way that may succeed on retry.
            ProviderPermanentError: If the provider rejected the message.
        """
        ...
