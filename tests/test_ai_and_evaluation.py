"""Tests for AI schema validation, grounding checks, fallback, and 40-scenario evaluation."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ai.analyzer import AIAnalyzer
from ai.schemas import InvestigationResult, validate_evidence_grounding
from database import DatabaseManager
from engine.evaluation import _compute_metrics, run_evaluation_suite


def test_pydantic_rejects_invalid_ai_output():
    with pytest.raises(ValidationError):
        InvestigationResult(
            root_cause="short",
            failure_type="INVALID_TYPE",  # type: ignore[arg-type]
            evidence=[],
            recommended_action="RETRY",
            reason="Because",
            confidence=1.5,
            requires_human_approval=False,
        )


def test_grounding_validator_rejects_fabricated_evidence():
    res = InvestigationResult(
        root_cause="Database kernel panic on cluster alpha-9",
        failure_type="TEMPORARY",
        evidence=["Quantum flux capacitor overheated in sector 7G"],
        recommended_action="RETRY",
        reason="Wait for cooling cycle before retrying",
        confidence=0.88,
        requires_human_approval=False,
    )
    ok, _ = validate_evidence_grounding(
        res,
        "reserve_inventory TEMPORARY_SERVICE_FAILURE SERVICE_UNAVAILABLE HTTP 503 LAPTOP-PRO-15",
    )
    assert ok is False


def test_parse_and_validate_accepts_grounded_json():
    raw = """{
      "root_cause": "Inventory reservation returned HTTP 503 during reserve_inventory",
      "failure_type": "TEMPORARY",
      "evidence": ["Step reserve_inventory failed with SERVICE_UNAVAILABLE HTTP 503"],
      "recommended_action": "RETRY",
      "reason": "Transient HTTP 503 errors are safe to retry with idempotency protection.",
      "confidence": 0.93,
      "requires_human_approval": false
    }"""
    parsed = AIAnalyzer._parse_and_validate(
        raw,
        "reserve_inventory SERVICE_UNAVAILABLE HTTP 503 TEMPORARY_SERVICE_FAILURE",
    )
    assert parsed.recommended_action == "RETRY"


def test_evaluation_suite_42_scenarios(tmp_path):
    db = DatabaseManager(str(tmp_path / "eval_persist.db"))
    summary = run_evaluation_suite(persist_to_db=db)
    assert summary["total_scenarios"] == 42
    m = summary["metrics"]
    assert m["failure_detection_rate"] == 100.0
    assert m["failure_detection_f1"] == 100.0
    assert m["deterministic_category_accuracy"] == 100.0
    assert m["ai_root_cause_accuracy"] == "NOT TESTED"
    assert m["recovery_success_rate"] == 100.0
    assert m["false_recovery_rate"] == 0.0
    assert m["duplicate_action_rate"] == 0.0
    assert m["exact_outcome_matches"] == 42
    saved = db.get_latest_evaluation_run()
    assert saved is not None
    assert saved["total_scenarios"] == 42


def test_ai_root_cause_accuracy_uses_root_cause_match():
    result = {
        "expected_failure": True,
        "failure_detected": True,
        "classification_match": True,
        "root_cause_match": False,
        "analysis_source": "GEMINI_API",
        "evidence_grounded": True,
        "expected_status": "RECOVERED",
        "actual_status": "RECOVERED",
        "strategy": "RETRY",
        "retry_count": 1,
        "recovery_time_ms": 1.0,
        "has_duplicate_action": False,
        "status_match": True,
    }

    assert _compute_metrics([result])["ai_root_cause_accuracy"] == 0.0
