from rest_framework import serializers


class SendMessageSerializer(serializers.Serializer):
    """Request body of the fake provider's send endpoint."""

    delivery_id = serializers.UUIDField()
    channel = serializers.ChoiceField(choices=['email', 'sms'])
    recipient = serializers.CharField(max_length=255)
    body = serializers.CharField(max_length=2000)
