from rest_framework.exceptions import ValidationError
from rest_framework.request import Request


def id_query_param(
    request: Request,
    param_name: str,
) -> int | None:
    """Read an optional id filter from the query string.

    Args:
        request: The API request.
        param_name: Query parameter name, for example "matter" in ?matter=12.

    Returns:
        The id, or None when the parameter is absent.
        matter_id: 12

    Raises:
        ValidationError: If the parameter is present but its value is not a positive integer.
    """
    value = request.query_params.get(param_name)
    if value is None:
        return None
    if not value.isdigit():
        raise ValidationError({param_name: ['Must be a numeric id.']})
    return int(value)
