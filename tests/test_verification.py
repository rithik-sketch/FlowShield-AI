"""Tests for independent business-outcome recovery verification."""

from __future__ import annotations

from database import DatabaseManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.recovery_engine import RecoveryExecutionResult
from engine.verifier import RecoveryVerifier


def test_verifier_rejects_false_recovery_when_reservation_missing(tmp_path):
    db = DatabaseManager(str(tmp_path / "ver_fail.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_signature_demo(recoverable=True)
    assert report.final_status == "RECOVERED"

    # Simulate tampered/missing reservation in DB and re-verify
    with db.connect() as conn:
        conn.execute("DELETE FROM reservations WHERE workflow_id = ?", (report.workflow_id,))

    verifier = RecoveryVerifier(db)
    fake_rec = RecoveryExecutionResult(
        action_id="ACT-FAKE",
        selected_strategy="RETRY",
        execution_status="EXECUTED_SUCCESS",
        retry_count=1,
        reason="Simulated return true without real DB state",
        policy_decision="Test",
        before_state={},
        after_state={},
        requires_human_approval=False,
    )
    ver = verifier.verify(workflow_id=report.workflow_id, recovery_result=fake_rec)
    assert ver.outcome == "RECOVERY_FAILED"
    assert ver.checks["inventory_reserved_exact"] is False
    assert db.get_workflow(report.workflow_id)["status"] == "RECOVERY_FAILED"
