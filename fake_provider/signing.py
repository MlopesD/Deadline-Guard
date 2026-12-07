import hashlib
import hmac

SIGNATURE_HEADER = 'X-Fake-Provider-Signature'
TIMESTAMP_HEADER = 'X-Fake-Provider-Timestamp'


def compute_signature(
    body: bytes,
    timestamp: int,
    secret: str,
) -> str:
    """Sign a webhook body together with its timestamp.

    The timestamp is part of the signed message, so an attacker cannot replay an old body under a fresh timestamp.

    Args:
        body: Raw request body, exactly as sent.
        timestamp: Unix time in seconds, also sent in TIMESTAMP_HEADER.
        secret: Shared secret between the provider and the receiver.

    Returns:
        The HMAC-SHA256 of "<timestamp>.<body>", hex encoded and prefixed with the algorithm.
        signature: 'sha256=3f1c9a0e...'
    """
    message = f'{timestamp}.'.encode() + body
    digest = hmac.new(
        key=secret.encode(),
        msg=message,
        digestmod=hashlib.sha256,
    ).hexdigest()
    return f'sha256={digest}'
