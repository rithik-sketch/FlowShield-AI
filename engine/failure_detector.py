"""Deterministic failure detection and classification engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from database import DatabaseManager, new_id, utc_now_iso
from engine.fingerprint import compute_failure_signature

FAILURE_CATEGORIES = (
    "TEMPORARY_SERVICE_FAILURE",
    "API_TIMEOUT",
    "DB_CONNECTION_FAILURE",
    "NETWORK_FAILURE",
    "MISSING_INFORMATION",
    "INVALID_INPUT",
    "INVENTORY_SHORTAGE",
    "DUPLICATE_EXECUTION",
    "DUPLICATE_PAYMENT_RISK",
    "RECOVERY_TIMEOUT",
    "PERMANENT_BUSINESS_RULE",
)


@dataclass
class FailureRecord:
    """Structured failure event detected by deterministic rules."""

    failure_id: str
    workflow_id: str
    failed_step: str
    failure_category: str
    severity: str
    error_code: str
    error_details: str
    signature: str
    timestamp: str


class WorkflowStepError(Exception):
    """Domain exception raised by workflow steps with structured error code."""

    def __init__(self, error_code: str, message: str, context: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.context = context or {}


class FailureDetector:
    """Rule-based failure detector that classifies step exceptions deterministically."""

    _CODE_TO_CLASSIFICATION: dict[str, tuple[str, str]] = {
        "SERVICE_UNAVAILABLE": ("TEMPORARY_SERVICE_FAILURE", "HIGH"),
        "TRANSIENT_DB_LOCK": ("TEMPORARY_SERVICE_FAILURE", "MEDIUM"),
        "DB_CONNECTION_ERROR": ("DB_CONNECTION_FAILURE", "HIGH"),
        "DB_DISCONNECTED": ("DB_CONNECTION_FAILURE", "HIGH"),
        "NETWORK_ERROR": ("NETWORK_FAILURE", "HIGH"),
        "DNS_FAILURE": ("NETWORK_FAILURE", "HIGH"),
        "CONNECTION_RESET": ("NETWORK_FAILURE", "HIGH"),
        "API_TIMEOUT": ("API_TIMEOUT", "HIGH"),
        "GATEWAY_TIMEOUT": ("API_TIMEOUT", "HIGH"),
        "RECOVERY_TIMEOUT": ("RECOVERY_TIMEOUT", "HIGH"),
        "MISSING_FIELD": ("MISSING_INFORMATION", "MEDIUM"),
        "MISSING_CUSTOMER_EMAIL": ("MISSING_INFORMATION", "MEDIUM"),
        "MISSING_SHIPPING_ADDRESS": ("MISSING_INFORMATION", "MEDIUM"),
        "INVALID_INPUT": ("INVALID_INPUT", "MEDIUM"),
        "INVALID_SKU_FORMAT": ("INVALID_INPUT", "LOW"),
        "INVALID_EMAIL_FORMAT": ("INVALID_INPUT", "MEDIUM"),
        "INVALID_QUANTITY": ("INVALID_INPUT", "MEDIUM"),
        "INVENTORY_SHORTAGE": ("INVENTORY_SHORTAGE", "HIGH"),
        "DUPLICATE_EXECUTION": ("DUPLICATE_EXECUTION", "MEDIUM"),
        "DUPLICATE_PAYMENT_RISK": ("DUPLICATE_PAYMENT_RISK", "CRITICAL"),
        "ACCOUNT_SUSPENDED": ("PERMANENT_BUSINESS_RULE", "CRITICAL"),
        "UNKNOWN_SKU": ("PERMANENT_BUSINESS_RULE", "HIGH"),
        "UNKNOWN_CUSTOMER": ("PERMANENT_BUSINESS_RULE", "HIGH"),
        "BUSINESS_RULE_VIOLATION": ("PERMANENT_BUSINESS_RULE", "CRITICAL"),
    }

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def classify(self, error_code: str, error_details: str) -> tuple[str, str]:
        """Classify failure category and severity using deterministic rules."""
        code_upper = (error_code or "").strip().upper()
        if code_upper in self._CODE_TO_CLASSIFICATION:
            return self._CODE_TO_CLASSIFICATION[code_upper]

        msg = (error_details or "").lower()
        if "timeout" in msg or "timed out" in msg:
            return "API_TIMEOUT", "HIGH"
        if any(tok in msg for tok in ("database connection", "db connection", "sqlite", "pool exhausted", "lost connection")):
            return "DB_CONNECTION_FAILURE", "HIGH"
        if any(tok in msg for tok in ("network", "dns", "unreachable", "socket", "econnrefused")):
            return "NETWORK_FAILURE", "HIGH"
        if any(tok in msg for tok in ("unavailable", "503", "connection reset", "temporarily")):
            return "TEMPORARY_SERVICE_FAILURE", "HIGH"
        if any(tok in msg for tok in ("double charge", "duplicate payment", "payment risk")):
            return "DUPLICATE_PAYMENT_RISK", "CRITICAL"
        if any(tok in msg for tok in ("duplicate", "already processed", "idempotency")):
            return "DUPLICATE_EXECUTION", "MEDIUM"
        if any(tok in msg for tok in ("insufficient", "out of stock", "shortage")):
            return "INVENTORY_SHORTAGE", "HIGH"
        if "missing" in msg or "required" in msg or "empty" in msg:
            return "MISSING_INFORMATION", "MEDIUM"
        if any(tok in msg for tok in ("invalid", "format", "malformed", "negative", "must be > 0")):
            return "INVALID_INPUT", "MEDIUM"
        if any(tok in msg for tok in ("suspended", "blocked", "not found in catalog", "unknown sku")):
            return "PERMANENT_BUSINESS_RULE", "CRITICAL"
        return "PERMANENT_BUSINESS_RULE", "HIGH"

    def detect_and_record(
        self,
        workflow_id: str,
        failed_step: str,
        error_code: str,
        error_details: str,
    ) -> FailureRecord:
        """Classify a workflow failure, compute its signature, and persist to SQLite."""
        category, severity = self.classify(error_code, error_details)
        signature = compute_failure_signature(failed_step, category, error_details)
        record = FailureRecord(
            failure_id=new_id("FAIL"),
            workflow_id=workflow_id,
            failed_step=failed_step,
            failure_category=category,
            severity=severity,
            error_code=error_code or "UNCLASSIFIED_ERROR",
            error_details=error_details,
            signature=signature,
            timestamp=utc_now_iso(),
        )
        self.db.record_failure(
            failure_id=record.failure_id,
            workflow_id=record.workflow_id,
            failed_step=record.failed_step,
            failure_category=record.failure_category,
            severity=record.severity,
            error_code=record.error_code,
            error_details=record.error_details,
            signature=record.signature,
        )
        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="FAILURE_DETECTED",
            category="FAILURE",
            actor="FailureDetector",
            summary=f"Detected {category} ({severity}) at step '{failed_step}'",
            details={
                "failure_id": record.failure_id,
                "error_code": record.error_code,
                "error_details": error_details,
                "signature": signature,
            },
        )
        return record
