import logging

from django.conf import settings
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from notifications.api.serializers import ProviderStatusEventSerializer
from notifications.services.webhooks import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    InvalidSignatureError,
    process_status_event,
    verify_signature,
)

logger = logging.getLogger(__name__)


class ProviderWebhookView(APIView):
    """Receives delivery status events from the messaging provider.

    Authenticated by the provider's HMAC signature instead of a user session, so there is no session or CSRF check.
    """

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        """Verify, deduplicate and apply one status event.

        Args:
            request: Signed JSON body with event_id, delivery_id, provider_message_id and status.

        Returns:
            200 with what processing did (also for duplicates and unknown deliveries, so the provider stops
            retrying), 401 for a bad or stale signature, or 400 for an invalid body.
            response: Response({'result': 'applied'}, status=200)
        """
        # Read the raw bytes before DRF parses them: the signature covers the exact body, not a re-serialised one.
        body = request.body
        try:
            verify_signature(
                body=body,
                timestamp_header=request.headers.get(TIMESTAMP_HEADER),
                signature_header=request.headers.get(SIGNATURE_HEADER),
                secret=settings.WEBHOOK_SECRET,
                now=timezone.now(),
            )
        except InvalidSignatureError as exc:
            logger.warning('Rejected provider webhook: %s', exc)
            return Response(
                {'detail': 'Invalid signature.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        serializer = ProviderStatusEventSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        event = serializer.validated_data
        result = process_status_event(
            provider_event_id=event['event_id'],
            delivery_id=event['delivery_id'],
            provider_message_id=event['provider_message_id'],
            status=event['status'],
            payload=serializer.initial_data,
            now=timezone.now(),
        )
        return Response(
            {'result': result},
            status=status.HTTP_200_OK,
        )
