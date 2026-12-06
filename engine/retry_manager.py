"""Retry Manager with exponential backoff, jitter, configurable limits, and loop protection."""

from __future__ import annotations

import random
import time
from dataclasses import dataclass
from typing import Callable, TypeVar

T = TypeVar("T")


class RetryLoopGuardError(RuntimeError):
    """Raised when a workflow/step exceeds its maximum allowed retry budget."""


@dataclass(frozen=True)
class RetryAttemptRecord:
    """Metadata for a single retry attempt."""

    attempt: int
    delay_seconds: float
    succeeded: bool
    error: str | None = None


class RetryManager:
    """Manages bounded retries with exponential backoff, jitter, and infinite-loop protection."""

    def __init__(
        self,
        *,
        max_retries: int = 3,
        base_delay_seconds: float = 0.5,
        max_backoff_seconds: float = 4.0,
        jitter_ratio: float = 0.25,
        hard_attempt_cap: int = 10,
    ) -> None:
        self.max_retries = max(0, int(max_retries))
        self.base_delay_seconds = max(0.0, float(base_delay_seconds))
        self.max_backoff_seconds = max(0.0, float(max_backoff_seconds))
        self.jitter_ratio = max(0.0, min(1.0, float(jitter_ratio)))
        self.hard_attempt_cap = max(1, int(hard_attempt_cap))
        self._attempt_registry: dict[str, int] = {}

    def compute_delay(self, retry_index: int, *, rng: random.Random | None = None) -> float:
        """Compute exponential backoff delay with bounded randomized jitter."""
        if self.base_delay_seconds <= 0 or retry_index <= 0:
            return 0.0
        exp = min(self.base_delay_seconds * (2 ** (retry_index - 1)), self.max_backoff_seconds)
        if self.jitter_ratio <= 0:
            return round(exp, 4)
        generator = rng or random
        jitter_span = exp * self.jitter_ratio
        jittered = exp + generator.uniform(-jitter_span * 0.5, jitter_span)
        return round(max(0.0, min(self.max_backoff_seconds, jittered)), 4)

    def register_attempt(self, loop_key: str) -> int:
        """Increment and guard retry count against infinite retry loops."""
        count = self._attempt_registry.get(loop_key, 0) + 1
        effective_cap = min(self.max_retries, self.hard_attempt_cap) if self.max_retries > 0 else self.hard_attempt_cap
        if count > effective_cap:
            raise RetryLoopGuardError(
                f"Infinite retry loop prevented for '{loop_key}': attempt {count} exceeds limit {effective_cap}."
            )
        self._attempt_registry[loop_key] = count
        return count

    def reset_key(self, loop_key: str) -> None:
        self._attempt_registry.pop(loop_key, None)

    def execute_with_retry(
        self,
        fn: Callable[[], T],
        *,
        loop_key: str = "api_call",
        retryable_exceptions: tuple[type[BaseException], ...] = (TimeoutError, ConnectionError, OSError),
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> tuple[T, list[RetryAttemptRecord]]:
        """Execute a safe API/IO callable with bounded exponential backoff + jitter."""
        history: list[RetryAttemptRecord] = []
        total_attempts = max(1, self.max_retries + 1)
        last_exc: BaseException | None = None

        for idx in range(total_attempts):
            delay = 0.0
            if idx > 0:
                self.register_attempt(f"{loop_key}")
                delay = self.compute_delay(idx)
                if delay > 0:
                    sleep_fn(delay)
            try:
                res = fn()
                history.append(RetryAttemptRecord(attempt=idx + 1, delay_seconds=delay, succeeded=True))
                return res, history
            except retryable_exceptions as exc:
                last_exc = exc
                history.append(
                    RetryAttemptRecord(
                        attempt=idx + 1,
                        delay_seconds=delay,
                        succeeded=False,
                        error=str(exc),
                    )
                )
        assert last_exc is not None
        raise last_exc
