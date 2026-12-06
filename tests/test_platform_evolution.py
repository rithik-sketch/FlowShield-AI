"""Tests for Visual Workflow Builder, Predictive Intelligence, Evidence Graph, Notifications, RBAC, and Adapters."""

from __future__ import annotations

import pytest

from auth import AuthService, AuthorizationError, hash_password, verify_password
from database import DatabaseManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.visual_builder import (
    VisualWorkflowDefinition,
    VisualWorkflowService,
    WorkflowEdge,
    WorkflowNode,
    default_order_visual_workflow,
    validate_visual_workflow,
)
from integrations.adapters import SalesforceAdapterInterface, ShopifyAdapterInterface


def test_visual_workflow_validation_and_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_ADMIN_PASSWORD", "AdminTest@123")
    db = DatabaseManager(str(tmp_path / "vis.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    svc = VisualWorkflowService(db)

    defn = default_order_visual_workflow()
    ok, errs = validate_visual_workflow(defn)
    assert ok and errs == []
    svc.save(defn, created_by="admin")
    loaded = svc.load(defn.name)
    assert loaded is not None and len(loaded.nodes) == 7

    # Invalid cycle / reversed step order must be rejected
    bad = VisualWorkflowDefinition(
        name="Bad Graph",
        description="Invalid order",
        nodes=[
            WorkflowNode("N1", "receive_order", "Receive"),
            WorkflowNode("N2", "check_inventory", "Check"),
            WorkflowNode("N3", "verify_customer", "Verify"),
            WorkflowNode("N4", "reserve_inventory", "Reserve"),
            WorkflowNode("N5", "generate_invoice", "Invoice"),
            WorkflowNode("N6", "confirm_order", "Confirm"),
        ],
        edges=[
            WorkflowEdge("N2", "N1", "ON_SUCCESS"),
            WorkflowEdge("N1", "N2", "ON_SUCCESS"),
            WorkflowEdge("N2", "N3", "ON_SUCCESS"),
            WorkflowEdge("N3", "N4", "ON_SUCCESS"),
            WorkflowEdge("N4", "N5", "ON_SUCCESS"),
            WorkflowEdge("N5", "N6", "ON_SUCCESS"),
        ],
    )
    ok_bad, errs_bad = validate_visual_workflow(bad)
    assert not ok_bad and len(errs_bad) >= 1

    # Execute valid visual workflow through real WorkflowEngine
    admin = orch.auth.authenticate("admin", "AdminTest@123")
    rep = orch.run_visual_workflow(
        defn,
        {
            "order_id": "ORD-VIS-01",
            "idempotency_key": "KEY-VIS-01",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "DOCK-USBC-PRO",
            "quantity": 2,
            "currency": "USD",
        },
        actor=admin,
    )
    assert rep.final_status == "SUCCESS"


def test_predictive_risk_detection_and_non_blocking_advisory(tmp_path):
    db = DatabaseManager(str(tmp_path / "pred.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    # Seed 2 historical 503 failures at reserve_inventory
    for i in (1, 2):
        orch.run_signature_demo(recoverable=True)

    # Healthy order should still succeed even when predictive engine flags historical 503 advisory risk
    rep = orch.run_order_workflow(
        {
            "order_id": "ORD-PRED-01",
            "idempotency_key": "KEY-PRED-01",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "DOCK-USBC-PRO",
            "quantity": 1,
            "currency": "USD",
        }
    )
    assert rep.final_status == "SUCCESS"
    assert any(r.predicted_category == "TEMPORARY_SERVICE_FAILURE" and not r.intervention_required for r in rep.predicted_risks)


def test_evidence_graph_handles_missing_history_and_populates_facts(tmp_path):
    db = DatabaseManager(str(tmp_path / "evg.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    rep = orch.run_order_workflow(
        {
            "order_id": "ORD-EVG-01",
            "idempotency_key": "KEY-EVG-01",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
            "currency": "USD",
        }
    )
    assert rep.investigation is not None
    res = rep.investigation.result
    assert len(res.confirmed_facts) >= 2
    assert any("customer_email is missing" in g for g in res.missing_or_conflicting_evidence)
    assert any("No prior matching historical incidents" in g for g in res.missing_or_conflicting_evidence)


def test_duplicate_notifications_prevented_and_acknowledgement(tmp_path):
    db = DatabaseManager(str(tmp_path / "ntf.db"))
    c1 = db.create_notification_idempotent(
        workflow_id=None,
        dedupe_key="ALERT-KEY-1",
        severity="CRITICAL",
        category="FAILURE_DETECTED",
        title="Test Alert",
        message="Duplicate check",
    )
    c2 = db.create_notification_idempotent(
        workflow_id=None,
        dedupe_key="ALERT-KEY-1",
        severity="CRITICAL",
        category="FAILURE_DETECTED",
        title="Test Alert",
        message="Duplicate check",
    )
    assert c1 is True
    assert c2 is False
    unread = db.list_notifications(unacknowledged_only=True)
    assert len(unread) == 1
    assert db.acknowledge_notification(unread[0]["notification_id"], "operator") is True
    assert db.list_notifications(unacknowledged_only=True) == []


def test_authentication_password_hashing_and_backend_rbac(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_OPERATOR_PASSWORD", "OperatorTest@123")
    monkeypatch.setenv("FLOWSHIELD_APPROVER_PASSWORD", "ApproverTest@123")
    db = DatabaseManager(str(tmp_path / "auth.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    hashed = hash_password("Secret123!")
    assert "Secret123!" not in hashed
    assert verify_password("Secret123!", hashed) is True
    assert verify_password("WrongPass!", hashed) is False

    operator = orch.auth.authenticate("operator", "OperatorTest@123")
    approver = orch.auth.authenticate("approver", "ApproverTest@123")
    assert operator is not None and approver is not None

    # Approver cannot execute workflows
    with pytest.raises(AuthorizationError):
        orch.run_order_workflow(
            {
                "order_id": "ORD-RBAC-1",
                "idempotency_key": "KEY-RBAC-1",
                "customer_id": "CUST-1001",
                "customer_email": "alice.johnson@acme-corp.com",
                "shipping_address": "500 Tech Park Blvd",
                "sku": "DOCK-USBC-PRO",
                "quantity": 1,
                "currency": "USD",
            },
            actor=approver,
        )

    # Operator can trigger workflow but cannot approve human escalations
    rep = orch.run_order_workflow(
        {
            "order_id": "ORD-RBAC-2",
            "idempotency_key": "KEY-RBAC-2",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
            "currency": "USD",
        },
        actor=operator,
    )
    apr_id = db.list_human_approvals(status="PENDING")[0]["approval_id"]
    with pytest.raises(AuthorizationError):
        orch.submit_human_decision(
            approval_id=apr_id,
            approved=True,
            reviewer=operator.username,
            reviewer_notes="Unauthorized attempt",
            corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
            actor=operator,
        )

    # Approver CAN approve
    ver = orch.submit_human_decision(
        approval_id=apr_id,
        approved=True,
        reviewer=approver.username,
        reviewer_notes="Authorized approval",
        corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
        actor=approver,
    )
    assert ver.outcome == "RECOVERED"


def test_adapter_interfaces_and_health_check(tmp_path):
    db = DatabaseManager(str(tmp_path / "health.db"))
    health = db.health_check()
    assert health["database_ok"] is True

    with pytest.raises(NotImplementedError):
        ShopifyAdapterInterface().normalize_inbound_event({})
    with pytest.raises(NotImplementedError):
        SalesforceAdapterInterface().push_workflow_outcome("WF-1", {})
