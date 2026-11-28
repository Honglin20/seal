"""Instance-local, thread-safe admission before ingest body allocation or SQL."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

INGEST_REQUESTS_PER_SECOND = 10.0
INGEST_BURST = 64
INGEST_MAX_INFLIGHT = 8


@dataclass(frozen=True)
class Admission:
    allowed: bool
    retry_after: int = 0


class IngestAdmission:
    """One token bucket and concurrent request count per application instance.

    Each admitted attempt consumes a token, including malformed/empty requests.
    A rejected attempt consumes neither a token nor a concurrent-request slot.
    Query/authentication policy is handled outside this admission primitive.
    """

    def __init__(
        self,
        *,
        rate: float = INGEST_REQUESTS_PER_SECOND,
        burst: int = INGEST_BURST,
        max_inflight: int = INGEST_MAX_INFLIGHT,
        clock: Callable[[], float] = time.monotonic,
    ):
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError("rate must be finite and positive")
        if type(burst) is not int or burst < 1:
            raise ValueError("burst must be a positive integer")
        if type(max_inflight) is not int or max_inflight < 1:
            raise ValueError("max_inflight must be a positive integer")
        self._rate, self._burst, self._maximum = rate, burst, max_inflight
        self._clock = clock
        self._lock = threading.Lock()
        self._tokens = float(burst)
        self._updated_at = clock()
        self._inflight = 0

    def acquire(self) -> Admission:
        """Nonblocking admission; the caller must release every admitted request."""
        with self._lock:
            now = self._clock()
            elapsed = max(0.0, now - self._updated_at)
            self._updated_at = max(now, self._updated_at)
            self._tokens = min(self._burst, self._tokens + elapsed * self._rate)
            if self._inflight >= self._maximum:
                return Admission(False, retry_after=1)
            if self._tokens < 1.0:
                return Admission(
                    False, retry_after=max(1, math.ceil((1.0 - self._tokens) / self._rate))
                )
            self._tokens -= 1.0
            self._inflight += 1
            return Admission(True)

    def release(self) -> None:
        with self._lock:
            if self._inflight < 1:
                raise RuntimeError("ingest admission released without an admitted request")
            self._inflight -= 1
