"""Tests for the 7 required failure scenarios, RetryManager, CircuitBreaker, RollbackManager, and DB reconnect."""

from __future__ import annotations

import random

import pytest

from database import DatabaseManager
from engine.circuit_breaker import CircuitBreakerManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.recovery_engine import RecoveryExecutionResult
from engine.retry_manager import RetryLoopGuardError, RetryManager
from engine.rollback_manager import RollbackManager
from engine.verifier import RecoveryVerifier
from engine.workflow import FailureInjection


def _base_payload(order_id: str, sku: str = "DOCK-USBC-PRO", qty: int = 2) -> dict:
    return {
        "order_id": order_id,
        "idempotency_key": f"KEY-{order_id}",
        "customer_id": "CUST-1001",
        "customer_email": "alice.johnson@acme-corp.com",
        "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
        "sku": sku,
        "quantity": qty,
        "currency": "USD",
    }


def test_scenario_1_api_timeout_recovers(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_timeout.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(
        _base_payload("ORD-TMO-1"),
        injection=FailureInjection(
            target_step="verify_customer",
            error_code="API_TIMEOUT",
            error_message="CRM verification API timed out after 5000ms",
            fail_until_attempt=1,
        ),
    )
    assert rep.failure is not None
    assert rep.failure.failure_category == "API_TIMEOUT"
    assert rep.final_status == "RECOVERED"


def test_scenario_2_database_connection_failure_auto_reconnects_and_recovers(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_db.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(
        _base_payload("ORD-DBC-1"),
        injection=FailureInjection(
            target_step="reserve_inventory",
            error_code="DB_CONNECTION_ERROR",
            error_message="Database connection pool exhausted",
            fail_until_attempt=1,
        ),
    )
    assert rep.failure is not None
    assert rep.failure.failure_category == "DB_CONNECTION_FAILURE"
    assert rep.final_status == "RECOVERED"
    events = [e["event_type"] for e in db.list_audit_events(workflow_id=rep.workflow_id)]
    assert "DB_RECONNECTION_ATTEMPT" in events


def test_scenario_3_network_failure_recovers(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_net.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(
        _base_payload("ORD-NET-1"),
        injection=FailureInjection(
            target_step="generate_invoice",
            error_code="NETWORK_ERROR",
            error_message="Network connection reset by peer",
            fail_until_attempt=1,
        ),
    )
    assert rep.failure is not None
    assert rep.failure.failure_category == "NETWORK_FAILURE"
    assert rep.final_status == "RECOVERED"


def test_scenario_4_inventory_shortage_escalates(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_inv.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(_base_payload("ORD-INV-1", sku="SERVER-RACK-G4", qty=20))
    assert rep.failure is not None
    assert rep.failure.failure_category == "INVENTORY_SHORTAGE"
    assert rep.final_status == "AWAITING_HUMAN"


def test_scenario_5_duplicate_payment_risk_blocked_and_escalated(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_duppay.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(
        _base_payload("ORD-DPAY-1"),
        injection=FailureInjection(
            target_step="generate_invoice",
            error_code="DUPLICATE_PAYMENT_RISK",
            error_message="Duplicate payment risk detected for transaction",
            fail_until_attempt=99,
        ),
    )
    assert rep.failure is not None
    assert rep.failure.failure_category == "DUPLICATE_PAYMENT_RISK"
    assert rep.final_status == "AWAITING_HUMAN"
    assert rep.recovery is not None and rep.recovery.requires_human_approval is True


def test_scenario_6_repeated_service_failures_trip_circuit_breaker(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_cb.db"))
    cb = CircuitBreakerManager(db, failure_threshold=3, reset_timeout_seconds=0.05)
    assert cb.get_status("reserve_inventory").state == "CLOSED"

    for _ in range(3):
        st_cb = cb.record_failure("reserve_inventory")
    assert st_cb.state == "OPEN"
    assert cb.allow_request("reserve_inventory") is False

    import time

    time.sleep(0.08)
    half_open = cb.get_status("reserve_inventory")
    assert half_open.state == "HALF_OPEN"
    assert cb.allow_request("reserve_inventory") is True

    closed = cb.record_success("reserve_inventory")
    assert closed.state == "CLOSED"


def test_scenario_7_recovery_verification_failure_and_rollback(tmp_path):
    db = DatabaseManager(str(tmp_path / "scn_verfail.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    initial_stock = db.get_inventory_item("LAPTOP-PRO-15")["primary_stock"]
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.final_status == "RECOVERED"
    assert db.get_inventory_item("LAPTOP-PRO-15")["primary_stock"] == initial_stock - 3

    # Corrupt invoice in DB and re-verify -> verifier rejects
    with db.connect() as conn:
        conn.execute("DELETE FROM invoices WHERE workflow_id = ?", (rep.workflow_id,))
    ver = RecoveryVerifier(db).verify(
        workflow_id=rep.workflow_id,
        recovery_result=RecoveryExecutionResult(
            action_id=rep.recovery.action_id,
            selected_strategy="RETRY",
            execution_status="EXECUTED_SUCCESS",
            retry_count=1,
            reason="Test",
            policy_decision="Test",
            before_state={},
            after_state={},
            requires_human_approval=False,
        ),
    )
    assert ver.outcome == "RECOVERY_FAILED"
    assert ver.checks["invoice_generated_valid"] is False

    # Rollback manager restores reserved stock & marks order ROLLED_BACK
    rb = RollbackManager(db).rollback_workflow(
        workflow_id=rep.workflow_id,
        reason="Verification failed; compensating reservation",
    )
    assert rb.status == "COMPLETED"
    assert rb.restored_entities["reservations_released"] == 1
    assert db.get_inventory_item("LAPTOP-PRO-15")["primary_stock"] == initial_stock
    assert db.get_workflow(rep.workflow_id)["status"] == "ROLLED_BACK"


def test_retry_manager_exponential_backoff_jitter_and_loop_guard():
    rm = RetryManager(max_retries=2, base_delay_seconds=0.5, max_backoff_seconds=4.0, jitter_ratio=0.25)
    rng = random.Random(7)
    d1 = rm.compute_delay(1, rng=rng)
    d2 = rm.compute_delay(2, rng=rng)
    assert 0.4 <= d1 <= 0.65
    assert 0.8 <= d2 <= 1.25

    rm.register_attempt("wf:step")
    rm.register_attempt("wf:step")
    with pytest.raises(RetryLoopGuardError):
        rm.register_attempt("wf:step")
