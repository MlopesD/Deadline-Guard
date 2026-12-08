import logging

from django.conf import settings
from django.db.models import QuerySet
from django.utils import timezone
from rest_framework import (
    mixins,
    status,
    viewsets,
)
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from config.api_params import id_query_param
from notifications.api.serializers import (
    ProviderStatusEventSerializer,
    ReminderSerializer,
)
from notifications.models import Reminder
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
    # Provider traffic, not user traffic: limiting it would only make the provider retry.
    throttle_classes = []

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
                {
                    'error': {
                        'code': 'invalid_signature',
                        'message': 'Invalid signature.',
                        'details': None,
                    },
                },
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


class ReminderViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Read the reminders of the requesting user's deadlines; filter the list with ?deadline=<id>."""

    serializer_class = ReminderSerializer

    def get_queryset(self) -> QuerySet[Reminder]:
        """The user's reminders with their deliveries, in one query.

        Returns:
            Reminders on matters owned by the requesting user, soonest first.
            reminders: <QuerySet [<Reminder: email to paralegal@example.com at 2026-12-22 09:00:00+00:00>]>
        """
        reminders = (
            Reminder.objects.filter(deadline__matter__owner_id=self.request.user.pk)
            .select_related('delivery')
            .order_by('scheduled_at', 'id')
        )
        deadline_id = id_query_param(
            request=self.request,
            param_name='deadline',
        )
        if deadline_id:
            reminders = reminders.filter(deadline_id=deadline_id)
        return reminders
