import redis
from django.conf import settings
from django.db import Error as DjangoDBError
from django.db import connection
from django.http import HttpRequest, JsonResponse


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
