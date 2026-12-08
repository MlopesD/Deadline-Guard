import redis
from django.conf import settings
from django.db import Error as DjangoDBError
from django.db import connection
from django.http import HttpRequest, JsonResponse
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.throttling import AnonRateThrottle


def health_view(request: HttpRequest) -> JsonResponse:
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
    except DjangoDBError:
        return JsonResponse(
            {
                'status': 'error',
                'detail': 'database unavailable',
            },
            status=503,
        )

    try:
        redis.Redis.from_url(settings.REDIS_URL).ping()
    except redis.RedisError:
        return JsonResponse(
            {
                'status': 'error',
                'detail': 'redis unavailable',
            },
            status=503,
        )

    return JsonResponse({'status': 'ok'})


class ThrottledObtainAuthToken(ObtainAuthToken):
    """Exchange a username and password for an API token.

    DRF's ObtainAuthToken disables throttling; this endpoint takes passwords, so it keeps the anonymous rate limit
    to slow down guessing.
    """

    throttle_classes = [AnonRateThrottle]
