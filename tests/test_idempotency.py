"""Tests for idempotency protection against duplicate workflows, reservations, and invoices."""

from __future__ import annotations

from database import DatabaseManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.workflow import FailureInjection


def test_duplicate_workflow_idempotency_blocked(tmp_path):
    db = DatabaseManager(str(tmp_path / "idem_wf.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    payload = {
        "order_id": "ORD-IDEM-01",
        "idempotency_key": "IDEM-KEY-01",
        "customer_id": "CUST-1001",
        "customer_email": "alice.johnson@acme-corp.com",
        "shipping_address": "500 Tech Park Blvd",
        "sku": "LAPTOP-PRO-15",
        "quantity": 2,
    }
    first = orch.run_order_workflow(payload)
    assert first.final_status == "SUCCESS"

    second = orch.run_order_workflow(payload)
    assert second.duplicate_blocked is True
    assert second.final_status == "DUPLICATE_BLOCKED"
    assert len(db.get_reservations_for_workflow(first.workflow_id)) == 1
    assert len(db.get_invoices_for_workflow(first.workflow_id)) == 1


def test_retry_after_downstream_invoice_failure_does_not_double_reserve(tmp_path):
    db = DatabaseManager(str(tmp_path / "idem_retry.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    initial_item = db.get_inventory_item("LAPTOP-PRO-15")
    assert initial_item is not None
    initial_stock = initial_item["primary_stock"]

    # reserve_inventory succeeds on attempt 1, then generate_invoice fails on attempt 1 and succeeds on retry
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-IDEM-02",
            "idempotency_key": "IDEM-KEY-02",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "LAPTOP-PRO-15",
            "quantity": 3,
        },
        injection=FailureInjection(
            target_step="generate_invoice",
            error_code="SERVICE_UNAVAILABLE",
            error_message="Invoice microservice 503",
            fail_until_attempt=1,
        ),
    )
    assert report.final_status == "RECOVERED"
    assert len(db.get_reservations_for_workflow(report.workflow_id)) == 1
    assert len(db.get_invoices_for_workflow(report.workflow_id)) == 1
    after_item = db.get_inventory_item("LAPTOP-PRO-15")
    assert after_item["primary_stock"] == initial_stock - 3
