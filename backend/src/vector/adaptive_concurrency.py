"""Adaptive limit on the number of provider calls in flight.

The limit starts at its ceiling, so a run that is never throttled behaves like a
fixed-size pool. A throttle halves it (additive increase, multiplicative
decrease, as TCP does); clean calls raise it again, one at a time.

Standard library only. Thread-safe.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

logger = logging.getLogger(__name__)

# Throttles closer together than this count as one decrease, so N workers throttled
# in the same moment do not collapse the limit to the floor.
DECREASE_COOLDOWN_S = 5.0


class AdaptiveLimiter:
    """Allows ``limit`` concurrent holders of :meth:`slot`; ``limit`` adapts."""

    def __init__(
        self,
        initial: int,
        minimum: int,
        maximum: int,
        decrease_cooldown_s: float = DECREASE_COOLDOWN_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not 1 <= minimum <= initial <= maximum:
            raise ValueError(
                f"need 1 <= minimum <= initial <= maximum, got {minimum}, {initial}, {maximum}"
            )
        self._minimum = minimum
        self._maximum = maximum
        self._limit = initial
        self._cooldown = decrease_cooldown_s
        self._clock = clock
        self._in_flight = 0
        self._streak = 0
        self._last_decrease: float | None = None
        self._cond = threading.Condition()

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    @contextmanager
    def slot(self) -> Iterator[None]:
        """Wait until fewer than ``limit`` calls are running, then hold a slot."""
        with self._cond:
            while self._in_flight >= self._limit:
                self._cond.wait()
            self._in_flight += 1
        try:
            yield
        finally:
            with self._cond:
                self._in_flight -= 1
                self._cond.notify_all()

    def on_throttle(self) -> None:
        """Halve the limit, at most once per cooldown. Running calls are not cancelled."""
        with self._cond:
            self._streak = 0
            now = self._clock()
            if self._last_decrease is not None and now - self._last_decrease < self._cooldown:
                return
            self._last_decrease = now
            self._set_limit(max(self._minimum, self._limit // 2), "throttled")

    def on_success(self, retried: bool = False) -> None:
        """A call succeeded. ``retried``: only after an SDK retry, which lowers by one."""
        with self._cond:
            if retried:
                self._streak = 0
                self._set_limit(max(self._minimum, self._limit - 1), "call needed an SDK retry")
                return
            self._streak += 1
            if self._streak >= self._limit:
                self._streak = 0
                self._set_limit(min(self._maximum, self._limit + 1), "calls succeeding")

    def _set_limit(self, new: int, reason: str) -> None:
        # Caller holds the condition.
        if new == self._limit:
            return
        logger.info(f"summarization: concurrency {self._limit} -> {new} ({reason})")
        raised = new > self._limit
        self._limit = new
        if raised:
            self._cond.notify_all()
