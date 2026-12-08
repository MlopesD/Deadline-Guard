from typing import Any

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import exception_handler


class Conflict(exceptions.APIException):
    """The request is valid but the resource is not in a state that allows it."""

    status_code = 409
    default_code = 'conflict'
    default_detail = 'The resource is not in a state that allows this action.'


def api_exception_handler(
    exc: Exception,
    context: dict[str, Any],
) -> Response | None:
    """Give every API error the same shape, so clients parse one format.

    Args:
        exc: The exception raised while handling the request.
        context: DRF context with the view and request.

    Returns:
        The error response, or None for unexpected exceptions, which Django turns into a 500.
        response: Response(
            {
                'error': {
                    'code': 'validation_error',
                    'message': 'Invalid input.',
                    'details': {'due_date': ['Due date cannot be in the past.']},
                },
            },
            status=400,
        )
    """
    if isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()

    response = exception_handler(exc, context)
    if response is None or not isinstance(exc, exceptions.APIException):
        return response

    if isinstance(exc, exceptions.ValidationError):
        error = {
            'code': 'validation_error',
            'message': 'Invalid input.',
            'details': response.data,
        }
    else:
        error = {
            'code': exc.get_codes(),
            'message': str(exc.detail),
            'details': None,
        }
    response.data = {'error': error}
    return response
