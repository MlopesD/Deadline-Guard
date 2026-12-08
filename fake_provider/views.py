import time
import uuid

from django.conf import settings
from django.core.cache import cache as redis_cache
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from fake_provider.outcomes import (
    Outcome,
    choose_outcome,
)
from fake_provider.serializers import SendMessageSerializer
from fake_provider.tasks import schedule_status_events

STATE_TTL_SECONDS = 24 * 60 * 60


def count_attempt(delivery_id: str) -> int:
    """Record one more send attempt for a delivery_id.

    Args:
        delivery_id: Idempotency key of the message.

    Returns:
        The attempt number, starting at 1.
        attempt: 2
    """
    key = f'fake_provider:attempts:{delivery_id}'
    redis_cache.add(
        key=key,
        value=0,
        timeout=STATE_TTL_SECONDS,
    )
    return redis_cache.incr(key=key)


class SendMessageView(APIView):
    """Sandbox messaging provider: accepts messages, sometimes fails or hangs, reports delivery by signed webhooks.

    Idempotent by delivery_id: once a message is accepted, sending the same delivery_id again returns the same
    provider_message_id and sends nothing new.
    """

    authentication_classes = []
    permission_classes = [AllowAny]
    # The sandbox simulates its own failures; API throttling would add 429s nobody configured.
    throttle_classes = []

    def post(self, request: Request) -> Response:
        """Accept a message, or simulate a failure or a timeout.

        Args:
            request: JSON body with delivery_id, channel, recipient and body.

        Returns:
            202 with the new provider_message_id, 200 with the existing one for a repeated delivery_id,
            503 for a simulated failure, or 400 for an invalid body.
            response: Response({'provider_message_id': 'msg_9b2f...'}, status=202)
        """
        serializer = SendMessageSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        delivery_id = str(serializer.validated_data['delivery_id'])
        message_key = f'fake_provider:message:{delivery_id}'

        existing_message_id = redis_cache.get(message_key)
        if existing_message_id is not None:
            # message was already accepted, return the same provider_message_id and send no new webhooks.
            return Response(
                {'provider_message_id': existing_message_id},
                status=status.HTTP_200_OK,
            )

        # Pick the outcome of this send attempt, deterministically from its inputs.
        outcome = choose_outcome(
            seed=settings.FAKE_PROVIDER_SEED,
            delivery_id=delivery_id,
            attempt=count_attempt(delivery_id=delivery_id),
            failure_rate=settings.FAKE_PROVIDER_FAILURE_RATE,
            timeout_rate=settings.FAKE_PROVIDER_TIMEOUT_RATE,
        )
        if outcome == Outcome.FAIL:
            return Response(
                {'detail': 'Simulated provider failure.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        provider_message_id = f'msg_{uuid.uuid4().hex}'
        is_new_message = redis_cache.add(
            key=message_key,
            value=provider_message_id,
            timeout=STATE_TTL_SECONDS,
        )
        if not is_new_message:
            # message was accepted by another worker in the meantime,
            # return the same provider_message_id and send no new webhooks.
            return Response(
                {'provider_message_id': redis_cache.get(message_key)},
                status=status.HTTP_200_OK,
            )

        schedule_status_events(
            delivery_id=delivery_id,
            provider_message_id=provider_message_id,
        )

        # A simulated timeout still accepts the message: the client gives up, but the message was sent.
        if outcome == Outcome.TIMEOUT:
            time.sleep(settings.FAKE_PROVIDER_TIMEOUT_SECONDS)

        return Response(
            {'provider_message_id': provider_message_id},
            status=status.HTTP_202_ACCEPTED,
        )
