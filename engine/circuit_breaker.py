"""Stateful Circuit Breaker with CLOSED, OPEN, and HALF_OPEN states persisted in SQLite."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from config import get_settings
from database import DatabaseManager, utc_now_iso


@dataclass(frozen=True)
class CircuitBreakerStatus:
    """Snapshot of a service's circuit breaker state."""

    service_name: str
    state: str  # CLOSED | OPEN | HALF_OPEN
    failure_count: int
    success_count: int
    last_failure_at: str | None
    opened_at: str | None


class CircuitBreakerOpenError(RuntimeError):
    """Raised when a call is blocked because the circuit breaker is OPEN."""


class CircuitBreakerManager:
    """Thread-safe, DB-backed Circuit Breaker managing CLOSED, OPEN, and HALF_OPEN transitions."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        failure_threshold: int | None = None,
        reset_timeout_seconds: float | None = None,
    ) -> None:
        self.db = db
        settings = get_settings()
        self.failure_threshold = max(
            1, settings.circuit_breaker_threshold if failure_threshold is None else failure_threshold
        )
        self.reset_timeout_seconds = max(
            0.01,
            settings.circuit_breaker_reset_seconds if reset_timeout_seconds is None else reset_timeout_seconds,
        )
        self._lock = threading.Lock()

    def get_status(self, service_name: str) -> CircuitBreakerStatus:
        """Return current circuit breaker state, promoting OPEN -> HALF_OPEN after reset timeout."""
        with self._lock:
            row = self.db.get_circuit_breaker_state(service_name)
            if not row:
                return CircuitBreakerStatus(
                    service_name=service_name,
                    state="CLOSED",
                    failure_count=0,
                    success_count=0,
                    last_failure_at=None,
                    opened_at=None,
                )
            state = row["state"]
            if state == "OPEN" and row.get("opened_at"):
                opened_dt = datetime.fromisoformat(row["opened_at"])
                if datetime.now(timezone.utc) >= opened_dt + timedelta(seconds=self.reset_timeout_seconds):
                    state = "HALF_OPEN"
                    self.db.upsert_circuit_breaker_state(
                        service_name=service_name,
                        state="HALF_OPEN",
                        failure_count=row["failure_count"],
                        success_count=0,
                        opened_at=row["opened_at"],
                    )
            return CircuitBreakerStatus(
                service_name=service_name,
                state=state,
                failure_count=int(row["failure_count"]),
                success_count=int(row["success_count"]),
                last_failure_at=row.get("last_failure_at"),
                opened_at=row.get("opened_at"),
            )

    def allow_request(self, service_name: str) -> bool:
        """Return True if requests to service_name are currently permitted."""
        status = self.get_status(service_name)
        return status.state in ("CLOSED", "HALF_OPEN")

    def record_success(self, service_name: str) -> CircuitBreakerStatus:
        """Record successful call; closes HALF_OPEN circuit back to CLOSED."""
        with self._lock:
            row = self.db.get_circuit_breaker_state(service_name)
            prev_state = row["state"] if row else "CLOSED"
            prev_succ = int(row["success_count"]) if row else 0
            new_state = "CLOSED"
            self.db.upsert_circuit_breaker_state(
                service_name=service_name,
                state=new_state,
                failure_count=0,
                success_count=prev_succ + 1,
                opened_at=None,
            )
            return CircuitBreakerStatus(
                service_name=service_name,
                state=new_state,
                failure_count=0,
                success_count=prev_succ + 1,
                last_failure_at=row.get("last_failure_at") if row else None,
                opened_at=None,
            )

    def record_failure(self, service_name: str) -> CircuitBreakerStatus:
        """Record failure; transitions CLOSED -> OPEN at threshold or HALF_OPEN -> OPEN immediately."""
        with self._lock:
            row = self.db.get_circuit_breaker_state(service_name)
            prev_state = row["state"] if row else "CLOSED"
            fail_count = (int(row["failure_count"]) if row else 0) + 1
            succ_count = int(row["success_count"]) if row else 0
            now = utc_now_iso()

            if prev_state == "HALF_OPEN" or fail_count >= self.failure_threshold:
                new_state = "OPEN"
                opened_at = now
            else:
                new_state = "CLOSED"
                opened_at = None

            self.db.upsert_circuit_breaker_state(
                service_name=service_name,
                state=new_state,
                failure_count=fail_count,
                success_count=succ_count,
                last_failure_at=now,
                opened_at=opened_at,
            )
            return CircuitBreakerStatus(
                service_name=service_name,
                state=new_state,
                failure_count=fail_count,
                success_count=succ_count,
                last_failure_at=now,
                opened_at=opened_at,
            )

    def reset(self, service_name: str) -> CircuitBreakerStatus:
        """Manually reset a circuit breaker to CLOSED."""
        with self._lock:
            self.db.upsert_circuit_breaker_state(
                service_name=service_name,
                state="CLOSED",
                failure_count=0,
                success_count=0,
                opened_at=None,
            )
            return CircuitBreakerStatus(
                service_name=service_name,
                state="CLOSED",
                failure_count=0,
                success_count=0,
                last_failure_at=None,
                opened_at=None,
            )

    def list_all(self) -> list[dict[str, Any]]:
        """List all tracked service circuit breakers with live HALF_OPEN promotion applied."""
        rows = self.db.list_circuit_breakers()
        return [self.get_status(r["service_name"]).__dict__ for r in rows]
