"""Regression tests for high-value safety, approval expiry, idempotency, and mocked Gemini failures."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from ai.analyzer import AIAnalyzer
from ai.schemas import InvestigationResult
from database import DatabaseManager
from engine.failure_detector import FailureRecord
from engine.orchestrator import FlowShieldOrchestrator
from engine.recovery_engine import SafetyPolicyValidator
from engine.workflow import FailureInjection


def test_high_value_order_requires_human_approval_on_transient_retry(tmp_path):
    db = DatabaseManager(str(tmp_path / "hv_retry.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    # 5 * $1299 = $6495 > $5000 threshold
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-HV-01",
            "idempotency_key": "KEY-HV-01",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "LAPTOP-PRO-15",
            "quantity": 5,
        },
        injection=FailureInjection(
            target_step="reserve_inventory",
            error_code="SERVICE_UNAVAILABLE",
            error_message="Inventory service 503",
            fail_until_attempt=1,
        ),
    )
    assert report.final_status == "AWAITING_HUMAN"
    assert report.recovery is not None
    assert report.recovery.requires_human_approval is True


def test_expired_and_reused_approvals_are_blocked(tmp_path):
    db = DatabaseManager(str(tmp_path / "apr_exp.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-EXP-01",
            "idempotency_key": "KEY-EXP-01",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
        }
    )
    assert report.final_status == "AWAITING_HUMAN"
    pending = db.list_human_approvals(status="PENDING")
    assert len(pending) == 1
    apr_id = pending[0]["approval_id"]

    # Force expiry in DB
    with db.connect() as conn:
        conn.execute(
            "UPDATE human_approvals SET expires_at = '2020-01-01T00:00:00+00:00' WHERE approval_id = ?",
            (apr_id,),
        )

    with pytest.raises(ValueError, match="expired"):
        orch.submit_human_decision(
            approval_id=apr_id,
            approved=True,
            reviewer="ops@flowshield.ai",
            reviewer_notes="Late approval",
            corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
        )
    assert db.get_human_approval(apr_id)["status"] == "EXPIRED"

    # Re-submitting an already-decided approval must also fail
    with pytest.raises(ValueError, match="already decided"):
        orch.submit_human_decision(
            approval_id=apr_id,
            approved=True,
            reviewer="ops@flowshield.ai",
            reviewer_notes="Replay",
        )


def test_repeated_recovery_execution_for_same_failure_is_idempotent(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_idem.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_signature_demo(recoverable=True)
    assert report.final_status == "RECOVERED"
    assert report.failure is not None
    assert report.investigation is not None

    # Calling recover() a second time for the exact same failure_id must not re-execute
    second = orch.recovery_engine.recover(
        workflow_id=report.workflow_id,
        failure=report.failure,
        investigation=report.investigation.result,
    )
    assert second.policy_decision.startswith("Idempotent reuse:")
    assert len(db.get_reservations_for_workflow(report.workflow_id)) == 1


@pytest.mark.parametrize(
    "mock_behavior",
    [
        lambda *a, **kw: "{not valid json",
        TimeoutError("Gemini request timed out"),
        RuntimeError("429 RESOURCE_EXHAUSTED rate limit exceeded"),
    ],
)
def test_gemini_malformed_timeout_ratelimit_falls_back_safely(tmp_path, monkeypatch, mock_behavior):
    db = DatabaseManager(str(tmp_path / "ai_mock.db"))
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyDummySecretKeyForTesting123456")
    db.create_workflow("WF-MOCK-1", "Order Processing", "ORD-M1", "KEY-M1", "FAILED", {"sku": "LAPTOP-PRO-15", "quantity": 1})
    failure = FailureRecord(
        failure_id="FAIL-M1",
        workflow_id="WF-MOCK-1",
        failed_step="reserve_inventory",
        failure_category="TEMPORARY_SERVICE_FAILURE",
        severity="HIGH",
        error_code="SERVICE_UNAVAILABLE",
        error_details="Inventory service 503",
        signature="SIG-TEMP-TEST",
        timestamp="2026-12-02T00:00:00+00:00",
    )

    analyzer = AIAnalyzer(db, force_disable_ai=False)
    with patch.object(AIAnalyzer, "_call_gemini", side_effect=mock_behavior):
        outcome = analyzer.investigate(
            failure=failure,
            payload={"sku": "LAPTOP-PRO-15", "quantity": 1},
            step_history=[],
        )
    assert outcome.analysis_source == "DETERMINISTIC_FALLBACK"
    assert outcome.result.recommended_action == "RETRY"
    assert "AIzaSyDummySecretKeyForTesting123456" not in outcome.validation_note


def test_disallowed_approval_correction_fields_rejected(tmp_path):
    db = DatabaseManager(str(tmp_path / "apr_allow.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-ALW-01",
            "idempotency_key": "KEY-ALW-01",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
            "currency": "USD",
        }
    )
    assert report.final_status == "AWAITING_HUMAN"
    apr_id = db.list_human_approvals(status="PENDING")[0]["approval_id"]

    for forbidden in ({"quantity": 99}, {"sku": "LAPTOP-PRO-15"}, {"unit_price": 1.0}, {"customer_id": "CUST-1001"}):
        with pytest.raises(ValueError, match="Disallowed correction field"):
            orch.submit_human_decision(
                approval_id=apr_id,
                approved=True,
                reviewer="ops@flowshield.ai",
                reviewer_notes="Attempt forbidden mutation",
                corrected_input=forbidden,
            )
    assert db.get_human_approval(apr_id)["status"] == "PENDING"


def test_concurrent_approval_execution_only_succeeds_once(tmp_path):
    db = DatabaseManager(str(tmp_path / "apr_conc.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-CONC-01",
            "idempotency_key": "KEY-CONC-01",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
            "currency": "USD",
        }
    )
    apr_id = db.list_human_approvals(status="PENDING")[0]["approval_id"]

    def _approve():
        return orch.submit_human_decision(
            approval_id=apr_id,
            approved=True,
            reviewer="ops@flowshield.ai",
            reviewer_notes="Concurrent approve",
            corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_approve)
        f2 = pool.submit(_approve)
        outcomes = []
        errors = []
        for f in (f1, f2):
            try:
                outcomes.append(f.result())
            except Exception as exc:
                errors.append(exc)

    assert len(outcomes) == 1
    assert outcomes[0].outcome == "RECOVERED"
    assert len(errors) == 1
    assert len(db.get_reservations_for_workflow(report.workflow_id)) == 1


def test_revalidation_blocks_execution_when_inventory_depleted_after_approval(tmp_path):
    db = DatabaseManager(str(tmp_path / "apr_reval.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-REVAL-01",
            "idempotency_key": "KEY-REVAL-01",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 2,
            "currency": "USD",
        }
    )
    apr_id = db.list_human_approvals(status="PENDING")[0]["approval_id"]

    # Deplete inventory before human approves
    with db.connect() as conn:
        conn.execute("UPDATE inventory SET primary_stock = 0 WHERE sku = 'MONITOR-4K-27'")

    ver = orch.submit_human_decision(
        approval_id=apr_id,
        approved=True,
        reviewer="ops@flowshield.ai",
        reviewer_notes="Approved after stock ran out",
        corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
    )
    assert ver.outcome == "RECOVERY_FAILED"
    assert db.get_workflow(report.workflow_id)["status"] == "RECOVERY_FAILED"


def test_revalidation_blocks_execution_when_order_state_changed(tmp_path):
    db = DatabaseManager(str(tmp_path / "apr_ord_state.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-STATE-01",
            "idempotency_key": "KEY-STATE-01",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
            "currency": "USD",
        }
    )
    apr_id = db.list_human_approvals(status="PENDING")[0]["approval_id"]

    with db.connect() as conn:
        conn.execute("UPDATE orders SET status = 'CANCELLED' WHERE workflow_id = ?", (report.workflow_id,))

    ver = orch.submit_human_decision(
        approval_id=apr_id,
        approved=True,
        reviewer="ops@flowshield.ai",
        reviewer_notes="Approved on cancelled order",
        corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
    )
    assert ver.outcome == "RECOVERY_FAILED"


@pytest.mark.parametrize(
    "currency_val,expected_strategy,expected_human",
    [
        ("USD", "RETRY", False),
        ("", "ESCALATE", True),
        (None, "ESCALATE", True),
        ("XYZ", "ESCALATE", True),
        ("EUR", "ESCALATE", True),
    ],
)
def test_currency_validation_and_mixed_currency_escalation(tmp_path, currency_val, expected_strategy, expected_human):
    validator = SafetyPolicyValidator()
    failure = FailureRecord(
        failure_id="FAIL-CCY",
        workflow_id="WF-CCY",
        failed_step="reserve_inventory",
        failure_category="TEMPORARY_SERVICE_FAILURE",
        severity="HIGH",
        error_code="SERVICE_UNAVAILABLE",
        error_details="HTTP 503",
        signature="SIG-CCY",
        timestamp="2026-12-03T00:00:00+00:00",
    )
    investigation = InvestigationResult(
        root_cause="Transient service outage during inventory reservation",
        failure_type="TEMPORARY",
        evidence=["Step reserve_inventory failed with SERVICE_UNAVAILABLE"],
        recommended_action="RETRY",
        reason="Safe transient retry",
        confidence=0.92,
        requires_human_approval=False,
    )
    decision = validator.validate(
        failure=failure,
        investigation=investigation,
        payload={"sku": "LAPTOP-PRO-15", "quantity": 1, "currency": currency_val},
        inventory_snapshot={"unit_price": 1299.0, "currency": "USD", "primary_stock": 10, "backup_stock": 5},
    )
    assert decision.approved_strategy == expected_strategy
    assert decision.requires_human_approval is expected_human
