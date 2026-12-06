"""Tests for all 4 recovery strategies and safety policy enforcement."""

from __future__ import annotations

from database import DatabaseManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.workflow import FailureInjection


def test_signature_demo_retry_recovers_five_laptops(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_retry.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0, max_retries=3)

    report = orch.run_signature_demo(recoverable=True)
    assert report.final_status == "RECOVERED"
    assert report.failure is not None
    assert report.failure.failure_category == "TEMPORARY_SERVICE_FAILURE"
    assert report.recovery is not None
    assert report.recovery.selected_strategy == "RETRY"
    assert report.recovery.retry_count == 1
    assert report.verification is not None
    assert report.verification.outcome == "RECOVERED"


def test_persistent_outage_stops_at_max_retries_and_escalates(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_max.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0, max_retries=2)

    report = orch.run_signature_demo(recoverable=False)
    assert report.final_status == "MAX_RETRIES_REACHED"
    assert report.recovery is not None
    assert report.recovery.retry_count == 2
    assert report.verification is not None
    assert report.verification.outcome == "MAX_RETRIES_REACHED"
    pending = db.list_human_approvals(status="PENDING")
    assert len(pending) == 1


def test_safe_input_normalization_recovers(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_input.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    report = orch.run_order_workflow(
        {
            "order_id": "ORD-NORM-01",
            "idempotency_key": "KEY-NORM-01",
            "customer_id": "CUST-1001",
            "customer_email": "  ALICE.JOHNSON@ACME-CORP.COM ",
            "shipping_address": "500 Tech Park Blvd",
            "sku": " dock-usbc-pro ",
            "quantity": 2,
        }
    )
    assert report.final_status == "RECOVERED"
    assert report.recovery is not None
    assert report.recovery.selected_strategy == "CORRECT_INPUT"


def test_backup_warehouse_fallback_recovers(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_fbk.db"))
    with db.connect() as conn:
        conn.execute("UPDATE inventory SET primary_stock = 0 WHERE sku = 'HEADSET-ANC-X'")

    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    report = orch.run_order_workflow(
        {
            "order_id": "ORD-FBK-01",
            "idempotency_key": "KEY-FBK-01",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "HEADSET-ANC-X",
            "quantity": 2,
        }
    )
    assert report.final_status == "RECOVERED"
    assert report.recovery is not None
    assert report.recovery.selected_strategy == "FALLBACK"
    reservations = db.get_reservations_for_workflow(report.workflow_id)
    assert len(reservations) == 1
    assert reservations[0]["warehouse"] == "BACKUP"


def test_missing_email_escalates_and_human_approval_recovers(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_human.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    report = orch.run_order_workflow(
        {
            "order_id": "ORD-HUM-01",
            "idempotency_key": "KEY-HUM-01",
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

    ver_res = orch.submit_human_decision(
        approval_id=pending[0]["approval_id"],
        approved=True,
        reviewer="ops-lead@flowshield.ai",
        reviewer_notes="Verified customer email via CRM",
        corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
    )
    assert ver_res.outcome == "RECOVERED"
    assert db.get_workflow(report.workflow_id)["status"] == "RECOVERED"


def test_human_approval_backup_warehouse_and_no_re_escalation_loop(tmp_path):
    db = DatabaseManager(str(tmp_path / "rec_hum_bk.db"))
    # Set primary_stock=0, backup_stock=5 on LAPTOP-PRO-15 and order 5 (high-value -> AWAITING_HUMAN)
    with db.connect() as conn:
        conn.execute("UPDATE inventory SET primary_stock = 0, backup_stock = 5 WHERE sku = 'LAPTOP-PRO-15'")
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(
        {
            "order_id": "ORD-HBK-01",
            "idempotency_key": "KEY-HBK-01",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "LAPTOP-PRO-15",
            "quantity": 5,
        }
    )
    assert rep.final_status == "AWAITING_HUMAN"
    apr_id = db.list_human_approvals(status="PENDING")[0]["approval_id"]

    # Approving on PRIMARY fails revalidation and must NOT spawn a duplicate PENDING approval loop
    fail_ver = orch.submit_human_decision(
        approval_id=apr_id,
        approved=True,
        reviewer="admin",
        reviewer_notes="Tried primary",
        warehouse_override="PRIMARY",
    )
    assert fail_ver.outcome == "RECOVERY_FAILED"
    assert db.list_human_approvals(status="PENDING") == []

    # Now verify BACKUP warehouse approval works cleanly on a fresh high-value escalation
    rep2 = orch.run_order_workflow(
        {
            "order_id": "ORD-HBK-02",
            "idempotency_key": "KEY-HBK-02",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "LAPTOP-PRO-15",
            "quantity": 5,
        }
    )
    apr2 = db.list_human_approvals(status="PENDING")[0]["approval_id"]
    ok_ver = orch.submit_human_decision(
        approval_id=apr2,
        approved=True,
        reviewer="admin",
        reviewer_notes="Fulfill from backup warehouse",
        warehouse_override="BACKUP",
    )
    assert ok_ver.outcome == "RECOVERED"
    assert db.get_reservations_for_workflow(rep2.workflow_id)[0]["warehouse"] == "BACKUP"
