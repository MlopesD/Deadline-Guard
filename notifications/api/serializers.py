import re
from typing import Any

from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.validators import EmailValidator
from rest_framework import serializers

from notifications.models import (
    Channel,
    Delivery,
    DeliveryStatus,
    Reminder,
    WebhookEvent,
)

PHONE_NUMBER = re.compile(r'^\+[1-9]\d{6,14}$')


class ProviderStatusEventSerializer(serializers.Serializer):
    """Body of a delivery status webhook sent by the provider."""

    event_id = serializers.CharField(max_length=255)
    delivery_id = serializers.UUIDField()
    provider_message_id = serializers.CharField(max_length=255)
    status = serializers.ChoiceField(
        choices=[
            DeliveryStatus.SENT,
            DeliveryStatus.DELIVERED,
            DeliveryStatus.FAILED,
        ],
    )


class ReminderInputSerializer(serializers.Serializer):
    """A reminder requested together with a deadline."""

    days_before = serializers.IntegerField(
        min_value=0,
        max_value=365,
    )
    channel = serializers.ChoiceField(choices=Channel.choices)
    recipient = serializers.CharField(max_length=255)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        """Check the recipient matches the channel: an email address for email, an E.164 number for SMS.

        Args:
            attrs: Field values after field-level validation.

        Returns:
            The same values.
            attrs: {'days_before': 7, 'channel': 'sms', 'recipient': '+447700900123'}

        Raises:
            serializers.ValidationError: If the recipient does not fit the channel.
        """
        if attrs['channel'] == Channel.EMAIL:
            try:
                EmailValidator()(attrs['recipient'])
            except DjangoValidationError as exc:
                raise serializers.ValidationError({'recipient': ['Enter a valid email address.']}) from exc
        elif not PHONE_NUMBER.match(attrs['recipient']):
            raise serializers.ValidationError(
                {'recipient': ['Enter a phone number in international format, for example +447700900123.']},
            )
        return attrs


class ReminderSerializer(serializers.ModelSerializer):
    """A scheduled reminder and the status of its delivery, if it has been sent."""

    delivery_status = serializers.SerializerMethodField()

    class Meta:
        model = Reminder
        fields = ['id', 'deadline', 'days_before', 'channel', 'recipient', 'scheduled_at', 'delivery_status']

    def get_delivery_status(self, reminder: Reminder) -> str | None:
        """Read the delivery status, expecting the delivery to be loaded with select_related.

        Args:
            reminder: The reminder being serialised.

        Returns:
            The delivery's status, or None while the reminder has no delivery yet.
            delivery_status: 'delivered'
        """
        # A missing reverse one-to-one raises RelatedObjectDoesNotExist, which is an AttributeError.
        delivery = getattr(reminder, 'delivery', None)
        return delivery.status if delivery else None


class WebhookEventSerializer(serializers.ModelSerializer):
    """A status event the provider reported for a delivery."""

    class Meta:
        model = WebhookEvent
        fields = ['provider_event_id', 'payload', 'received_at', 'processed_at']


class DeliverySerializer(serializers.ModelSerializer):
    """A delivery with its send history: attempts, last error and the provider's status events."""

    webhook_events = WebhookEventSerializer(
        many=True,
        read_only=True,
    )

    class Meta:
        model = Delivery
        fields = [
            'id',
            'delivery_id',
            'reminder',
            'status',
            'attempts',
            'provider_message_id',
            'last_error',
            'claimed_at',
            'created_at',
            'updated_at',
            'webhook_events',
        ]
