from rest_framework import serializers

from notifications.models import DeliveryStatus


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
