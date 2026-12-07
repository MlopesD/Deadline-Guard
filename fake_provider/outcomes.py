import enum
import hashlib


class Outcome(enum.StrEnum):
    """What the fake provider does with one send attempt."""

    ACCEPT = 'accept'
    FAIL = 'fail'
    TIMEOUT = 'timeout'


def choose_outcome(
    seed: str,
    delivery_id: str,
    attempt: int,
    failure_rate: float,
    timeout_rate: float,
) -> Outcome:
    """Pick the outcome of one send attempt, deterministically from its inputs.

    Hashing the inputs instead of sharing a random generator keeps results reproducible across gunicorn workers
    and restarts, while a retry (a new attempt number) can still get a different outcome than the first try.

    Args:
        seed: Fixed seed, so the same run of requests always behaves the same.
        delivery_id: Idempotency key of the message.
        attempt: 1 for the first try of this delivery_id, 2 for the first retry, and so on.
        failure_rate: Share of attempts, between 0 and 1, that answer with a server error.
        timeout_rate: Share of attempts, between 0 and 1, that accept the message but answer too late.

    Returns:
        The outcome of this attempt.
        outcome: Outcome.FAIL
    """
    digest = hashlib.sha256(f'{seed}:{delivery_id}:{attempt}'.encode()).digest()
    roll = int.from_bytes(digest[:8]) / 2**64
    if roll < failure_rate:
        return Outcome.FAIL
    if roll < failure_rate + timeout_rate:
        return Outcome.TIMEOUT
    return Outcome.ACCEPT
