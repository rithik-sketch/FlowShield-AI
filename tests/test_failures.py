"""Tests for deterministic failure detection, classification, and fingerprinting."""

from __future__ import annotations

from database import DatabaseManager
from engine.failure_detector import FailureDetector
from engine.fingerprint import FailureFingerprinter


def test_deterministic_failure_classifications(tmp_path):
    db = DatabaseManager(str(tmp_path / "fail.db"))
    detector = FailureDetector(db)

    assert detector.classify("SERVICE_UNAVAILABLE", "HTTP 503")[0] == "TEMPORARY_SERVICE_FAILURE"
    assert detector.classify("API_TIMEOUT", "Request timed out")[0] == "API_TIMEOUT"
    assert detector.classify("MISSING_CUSTOMER_EMAIL", "Missing email")[0] == "MISSING_INFORMATION"
    assert detector.classify("INVALID_QUANTITY", "Quantity -1")[0] == "INVALID_INPUT"
    assert detector.classify("INVENTORY_SHORTAGE", "Stock low")[0] == "INVENTORY_SHORTAGE"
    assert detector.classify("DUPLICATE_EXECUTION", "Duplicate key")[0] == "DUPLICATE_EXECUTION"
    assert detector.classify("ACCOUNT_SUSPENDED", "Suspended")[0] == "PERMANENT_BUSINESS_RULE"


def test_failure_fingerprinting_groups_similar_failures(tmp_path):
    db = DatabaseManager(str(tmp_path / "fp.db"))
    detector = FailureDetector(db)

    for idx in (1, 2, 3):
        wf_id = f"WF-FP-{idx}"
        db.create_workflow(wf_id, "Order Processing", f"ORD-{idx}", f"KEY-{idx}", "FAILED", {"sku": "LAPTOP-PRO-15"})
        detector.detect_and_record(
            workflow_id=wf_id,
            failed_step="reserve_inventory",
            error_code="SERVICE_UNAVAILABLE",
            error_details=f"Order ORD-ABC{idx} failed: Inventory service unavailable HTTP 503",
        )

    fingerprinter = FailureFingerprinter(db)
    patterns = fingerprinter.get_failure_patterns()
    assert len(patterns) == 1
    assert patterns[0]["occurrence_count"] == 3
    assert patterns[0]["affected_workflow_count"] == 3
    assert patterns[0]["failure_category"] == "TEMPORARY_SERVICE_FAILURE"
