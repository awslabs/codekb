"""Recognising and pacing provider throttling.

A throttle is the provider saying "slower", not "down". Callers that talk to a
rate-limited provider use :func:`is_throttle` to tell the two apart, wait
:func:`backoff_delay` seconds and try again, and raise :class:`ProviderThrottled`
once the retries are used up.

Pure helpers with no imports from the rest of ``src``, so they are easy to unit
test and to reuse from other callers.
"""

from __future__ import annotations

import random

# Error codes that mean "rate limited, try again later". Matched against
# ``exc.response["Error"]["Code"]`` of a botocore ``ClientError``.
THROTTLE_ERROR_CODES = frozenset(
    {
        "ThrottlingException",
        "Throttling",
        "ThrottledException",
        "RequestThrottledException",
        "TooManyRequestsException",
        "RequestLimitExceeded",
        "ProvisionedThroughputExceededException",
        "ServiceQuotaExceededException",
        "SlowDown",
        "LimitExceededException",
    }
)


class ProviderThrottled(RuntimeError):
    """The provider was still throttling after every retry was used."""


def is_throttle(exc: BaseException) -> bool:
    """True when ``exc`` is a ``ClientError``-shaped error with a throttle code."""
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    error = response.get("Error")
    if not isinstance(error, dict):
        return False
    return error.get("Code") in THROTTLE_ERROR_CODES


def backoff_delay(attempt: int, base: float, cap: float, rng: random.Random | None = None) -> float:
    """Seconds to wait before retry number ``attempt`` (0-based).

    Exponential (``base * 2**attempt``), capped at ``cap``, with full jitter: a
    uniform draw from ``[0, ceiling]`` so concurrent workers do not retry in
    lockstep. Never negative.
    """
    ceiling = max(0.0, min(float(cap), float(base) * (2 ** max(0, attempt))))
    return (rng or random).uniform(0.0, ceiling)
