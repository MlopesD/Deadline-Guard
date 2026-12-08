import logging

from django.conf import settings
from django.db.models import (
    Prefetch,
    QuerySet,
)
from django.utils import timezone
from rest_framework import (
    mixins,
    status,
    viewsets,
)
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from config.api_errors import Conflict
from config.api_params import id_query_param
from notifications.api.serializers import (
    DeliverySerializer,
    ProviderStatusEventSerializer,
    ReminderSerializer,
)
from notifications.models import (
    Delivery,
    DeliveryStatus,
    Reminder,
    WebhookEvent,
)
from notifications.services.dispatch import redrive_failed_delivery
from notifications.services.webhooks import (
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    InvalidSignatureError,
    process_status_event,
    verify_signature,
)
from notifications.tasks import send_delivery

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


class DeliveryViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Read the deliveries of the requesting user's reminders, and send failed ones again.

    Filter the list with ?status=<status> (for example ?status=failed, the dead-letter queue) and ?reminder=<id>.
    """

    serializer_class = DeliverySerializer

    def get_queryset(self) -> QuerySet[Delivery]:
        """The user's deliveries with their provider events, in a fixed number of queries.

        Returns:
            Deliveries on matters owned by the requesting user, most recently created first.
            deliveries: <QuerySet [<Delivery: Delivery 0b9e4c1a-... (failed)>]>

        Raises:
            ValidationError: If ?status= is not a delivery status.
        """
        deliveries = (
            Delivery.objects.filter(reminder__deadline__matter__owner_id=self.request.user.pk)
            .prefetch_related(
                Prefetch(
                    'webhook_events',
                    queryset=WebhookEvent.objects.order_by('received_at', 'id'),
                ),
            )
            .order_by('-created_at', '-id')
        )
        delivery_status = self.request.query_params.get('status')
        if delivery_status:
            if delivery_status not in DeliveryStatus.values:
                raise ValidationError({'status': [f'Must be one of: {", ".join(DeliveryStatus.values)}.']})
            deliveries = deliveries.filter(status=delivery_status)
        reminder_id = id_query_param(
            request=self.request,
            param_name='reminder',
        )
        if reminder_id:
            deliveries = deliveries.filter(reminder_id=reminder_id)
        return deliveries

    @action(
        detail=True,
        methods=['post'],
    )
    def retry(
        self,
        request: Request,
        pk: str | None = None,
    ) -> Response:
        """Send a failed delivery again: back to pending, then a new send task with a fresh set of retries.

        Args:
            request: The API request, with no body.
            pk: Id of the delivery, from the URL.

        Returns:
            202 with the delivery as it is when queued, before the worker picks it up.
            response: Response({'id': 7, 'status': 'pending', 'attempts': 6, ...}, status=202)

        Raises:
            Conflict: If the delivery is not failed.
        """
        delivery = self.get_object()
        if not redrive_failed_delivery(delivery_pk=delivery.pk):
            raise Conflict(f'Only failed deliveries can be retried; this one is {delivery.status}.')

        response_data = self.get_serializer(self.get_object()).data
        send_delivery.delay(delivery_pk=delivery.pk)
        return Response(
            response_data,
            status=status.HTTP_202_ACCEPTED,
        )
