"""Prometheus metrics exposition and telemetry tracking for FlowShield AI."""

from __future__ import annotations

from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from database import DatabaseManager


class PrometheusTelemetry:
    """Tracks workflow executions, failures, recoveries, durations, and system health."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.workflows_total = Counter(
            "flowshield_workflows_total",
            "Total workflows processed by final status",
            ["status", "source"],
            registry=self.registry,
        )
        self.failures_total = Counter(
            "flowshield_failures_total",
            "Total detected workflow failures by category and severity",
            ["category", "severity"],
            registry=self.registry,
        )
        self.recoveries_total = Counter(
            "flowshield_recoveries_total",
            "Total recovery attempts by strategy and verification outcome",
            ["strategy", "outcome"],
            registry=self.registry,
        )
        self.workflow_duration_ms = Histogram(
            "flowshield_workflow_duration_ms",
            "Workflow execution duration in milliseconds",
            buckets=(5, 15, 30, 60, 120, 250, 500, 1000, 2500, 5000),
            registry=self.registry,
        )
        self.recovery_duration_ms = Histogram(
            "flowshield_recovery_duration_ms",
            "Recovery execution duration in milliseconds",
            buckets=(5, 15, 50, 100, 250, 500, 1000, 3000, 10000),
            registry=self.registry,
        )
        self.active_incidents_gauge = Gauge(
            "flowshield_active_incidents",
            "Current number of open/active incidents",
            registry=self.registry,
        )
        self.system_health_gauge = Gauge(
            "flowshield_system_health",
            "Database and platform health status (1=healthy, 0=degraded)",
            registry=self.registry,
        )
        self.circuit_breaker_open_gauge = Gauge(
            "flowshield_circuit_breakers_open",
            "Number of services currently in OPEN circuit breaker state",
            registry=self.registry,
        )

    def observe_workflow(
        self,
        *,
        status: str,
        source: str = "ORDER_PIPELINE",
        duration_ms: float = 0.0,
    ) -> None:
        self.workflows_total.labels(status=status, source=source).inc()
        if duration_ms > 0:
            self.workflow_duration_ms.observe(duration_ms)

    def observe_failure(self, *, category: str, severity: str) -> None:
        self.failures_total.labels(category=category, severity=severity).inc()

    def observe_recovery(self, *, strategy: str, outcome: str, duration_ms: float = 0.0) -> None:
        self.recoveries_total.labels(strategy=strategy, outcome=outcome).inc()
        if duration_ms > 0:
            self.recovery_duration_ms.observe(duration_ms)

    def sync_gauges_from_db(self, db: DatabaseManager) -> dict[str, Any]:
        """Refresh live gauge metrics directly from SQLite before /metrics scrape."""
        try:
            health = db.health_check()
            self.system_health_gauge.set(1.0 if health["database_ok"] else 0.0)
            self.active_incidents_gauge.set(float(health.get("open_incidents", 0)))
            self.circuit_breaker_open_gauge.set(float(health.get("open_circuit_breakers", 0)))
            return health
        except Exception:
            self.system_health_gauge.set(0.0)
            return {"database_ok": False}

    def render_metrics(self, db: DatabaseManager | None = None) -> bytes:
        """Return Prometheus text exposition bytes."""
        if db is not None:
            self.sync_gauges_from_db(db)
        return generate_latest(self.registry)


_DEFAULT_TELEMETRY = PrometheusTelemetry()


def get_prometheus_telemetry() -> PrometheusTelemetry:
    return _DEFAULT_TELEMETRY
