"""Deterministic failure fingerprinting and pattern intelligence."""

from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from typing import Any

from database import DatabaseManager

PREVENTIVE_SUGGESTIONS: dict[str, str] = {
    "TEMPORARY_SERVICE_FAILURE": "Configure circuit breaker, exponential backoff retries, and secondary warehouse fallback.",
    "API_TIMEOUT": "Increase upstream timeout threshold, add async queue buffering, and enable idempotent retries.",
    "MISSING_INFORMATION": "Enforce required field validation at order intake API and pre-fill customer profile defaults.",
    "INVALID_INPUT": "Add schema normalization and strict input sanitization at checkout before workflow launch.",
    "INVENTORY_SHORTAGE": "Enable real-time low-stock alerts, safety stock buffers, and automated supplier reorder triggers.",
    "DUPLICATE_EXECUTION": "Enforce client-side request deduplication and idempotency keys at the API gateway.",
    "PERMANENT_BUSINESS_RULE": "Block suspended accounts and invalid SKUs during pre-checkout validation.",
}


def normalize_error_message(error_message: str) -> str:
    """Normalize variable identifiers, timestamps, and numbers into a stable error template."""
    text = error_message.strip().lower()
    text = re.sub(r"\b(wf|ord|cust|res|inv|fail|act|ver|aud)-[a-z0-9]+\b", "<id>", text)
    text = re.sub(r"\b[0-9a-f]{8,}\b", "<hex>", text)
    text = re.sub(r"\b\d+(\.\d+)?\b", "<num>", text)
    text = re.sub(r"\s+", " ", text)
    return text


def compute_failure_signature(failed_step: str, failure_category: str, error_message: str) -> str:
    """Return a deterministic short signature hash for grouping similar failures."""
    normalized = f"{failed_step.lower()}|{failure_category.upper()}|{normalize_error_message(error_message)}"
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:10].upper()
    return f"SIG-{failure_category[:4].upper()}-{digest}"


class FailureFingerprinter:
    """Groups recurring workflow failures into deterministic intelligence patterns."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def get_failure_patterns(self, include_eval: bool = False) -> list[dict[str, Any]]:
        """Aggregate failures by signature and summarize root causes, counts, and outcomes."""
        failures = self.db.list_failures(include_eval=include_eval)
        investigations = self.db.list_investigations(include_eval=include_eval)
        inv_by_failure: dict[str, dict[str, Any]] = {
            inv["failure_id"]: inv for inv in investigations
        }

        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for failure in failures:
            groups[failure["signature"]].append(failure)

        patterns: list[dict[str, Any]] = []
        for signature, items in groups.items():
            categories = Counter(item["failure_category"] for item in items)
            steps = Counter(item["failed_step"] for item in items)
            messages = Counter(item["error_details"] for item in items)
            outcomes = Counter(item["workflow_status"] for item in items)

            root_causes: Counter[str] = Counter()
            for item in items:
                inv = inv_by_failure.get(item["failure_id"])
                if inv:
                    root_causes[inv["root_cause"]] += 1

            primary_category = categories.most_common(1)[0][0]
            affected_workflows = sorted({item["workflow_id"] for item in items})
            patterns.append(
                {
                    "signature": signature,
                    "failure_category": primary_category,
                    "failed_step": steps.most_common(1)[0][0],
                    "occurrence_count": len(items),
                    "affected_workflow_count": len(affected_workflows),
                    "affected_workflows": affected_workflows,
                    "common_error_message": messages.most_common(1)[0][0],
                    "normalized_template": normalize_error_message(messages.most_common(1)[0][0]),
                    "most_frequent_root_cause": root_causes.most_common(1)[0][0] if root_causes else "Pending investigation",
                    "recovery_outcomes": dict(outcomes),
                    "suggested_preventive_action": PREVENTIVE_SUGGESTIONS.get(
                        primary_category,
                        "Review recurring failure telemetry and add pre-flight validation.",
                    ),
                    "latest_seen": items[0]["timestamp"],
                }
            )

        patterns.sort(key=lambda p: (p["occurrence_count"], p["affected_workflow_count"]), reverse=True)
        return patterns
