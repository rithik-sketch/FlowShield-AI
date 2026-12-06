"""Tests for sequential workflow execution and downstream step halting."""

from __future__ import annotations

from database import DatabaseManager
from engine.workflow import FailureInjection, WorkflowEngine


def test_healthy_order_executes_all_six_steps(tmp_path):
    db = DatabaseManager(str(tmp_path / "wf.db"))
    engine = WorkflowEngine(db)
    payload = {
        "order_id": "ORD-TEST-01",
        "idempotency_key": "KEY-TEST-01",
        "customer_id": "CUST-1001",
        "customer_email": "alice.johnson@acme-corp.com",
        "shipping_address": "500 Tech Park Blvd",
        "sku": "LAPTOP-PRO-15",
        "quantity": 2,
    }
    res, dup = engine.start_workflow(payload)
    assert not dup
    assert res.succeeded
    assert len(res.completed_steps) == 6
    steps = db.get_steps(res.workflow.workflow_id)
    assert len(steps) == 6
    assert all(s["status"] == "SUCCESS" for s in steps)
    order = db.get_order_by_workflow(res.workflow.workflow_id)
    assert order is not None
    assert order["status"] == "CONFIRMED"


def test_downstream_steps_halt_on_upstream_failure(tmp_path):
    db = DatabaseManager(str(tmp_path / "wf_halt.db"))
    engine = WorkflowEngine(db)
    payload = {
        "order_id": "ORD-TEST-02",
        "idempotency_key": "KEY-TEST-02",
        "customer_id": "CUST-1001",
        "customer_email": "alice.johnson@acme-corp.com",
        "shipping_address": "500 Tech Park Blvd",
        "sku": "LAPTOP-PRO-15",
        "quantity": 2,
    }
    injection = FailureInjection(
        target_step="verify_customer",
        error_code="API_TIMEOUT",
        error_message="CRM verification timeout",
        fail_until_attempt=1,
    )
    res, dup = engine.start_workflow(payload, injection=injection)
    assert not dup
    assert not res.succeeded
    assert res.failed_step == "verify_customer"
    steps = db.get_steps(res.workflow.workflow_id)
    # Only steps 1, 2, 3 should be recorded; steps 4, 5, 6 must NOT run
    assert [s["step_name"] for s in steps] == ["receive_order", "check_inventory", "verify_customer"]
    assert steps[-1]["status"] == "FAILED"
    assert db.get_reservations_for_workflow(res.workflow.workflow_id) == []
    assert db.get_invoices_for_workflow(res.workflow.workflow_id) == []
