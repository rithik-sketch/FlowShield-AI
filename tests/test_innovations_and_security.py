"""Tests for Counterfactual Simulator, Evidence Graph, Failure Memory, Session TTL, Rate Limiting, and Concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from ai.evidence_graph import EvidenceGraphEngine
from auth import AuthService, AuthenticatedUser, AuthorizationError, RateLimitError
from database import DatabaseManager
from engine.counterfactual import CounterfactualSimulator
from engine.failure_detector import FailureRecord
from engine.failure_memory import FailureMemoryEngine
from engine.orchestrator import FlowShieldOrchestrator


def test_counterfactual_simulator_is_read_only_and_compares_strategies(tmp_path):
    db = DatabaseManager(str(tmp_path / "cf.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=False)  # MAX_RETRIES_REACHED
    assert rep.failure is not None

    before_res = db.get_reservations_for_workflow(rep.workflow_id)
    before_inv = db.get_invoices_for_workflow(rep.workflow_id)
    before_stock = db.get_inventory_item("LAPTOP-PRO-15")["primary_stock"]

    wf_row = db.get_workflow(rep.workflow_id)
    sim = CounterfactualSimulator(db)
    options = sim.simulate_options(
        workflow_id=rep.workflow_id,
        failure=rep.failure,
        payload=wf_row["payload"],
    )
    assert len(options) == 4
    by_strat = {o.strategy: o for o in options}
    assert by_strat["RETRY"].permitted_by_policy is True
    assert by_strat["CORRECT_INPUT"].estimated_outcome == "BLOCKED_BY_POLICY"
    assert by_strat["ESCALATE"].estimated_outcome == "REQUIRES_HUMAN_APPROVAL"

    # Must NOT mutate any business records
    assert db.get_reservations_for_workflow(rep.workflow_id) == before_res
    assert db.get_invoices_for_workflow(rep.workflow_id) == before_inv
    assert db.get_inventory_item("LAPTOP-PRO-15")["primary_stock"] == before_stock


def test_evidence_graph_nodes_edges_and_svg_generation(tmp_path):
    db = DatabaseManager(str(tmp_path / "ev_graph.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    orch.run_signature_demo(recoverable=True)
    rep2 = orch.run_signature_demo(recoverable=True)
    assert rep2.failure is not None

    bundle = EvidenceGraphEngine(db).build_bundle(workflow_id=rep2.workflow_id, failure=rep2.failure)
    node_types = {n.node_type for n in bundle.nodes}
    assert "FAILURE" in node_types
    assert "WORKFLOW_STEP" in node_types
    assert "HISTORICAL_INCIDENT" in node_types
    assert len(bundle.edges) >= 2
    svg = bundle.to_svg()
    assert svg.startswith("<svg") and svg.endswith("</svg>")


def test_failure_memory_compares_historical_recovery_strategies(tmp_path):
    db = DatabaseManager(str(tmp_path / "mem.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    r1 = orch.run_signature_demo(recoverable=True)
    r2 = orch.run_signature_demo(recoverable=False)
    assert r1.failure is not None and r2.failure is not None

    mem = FailureMemoryEngine(db).compare_strategies(
        signature=r2.failure.signature,
        failure_category=r2.failure.failure_category,
    )
    assert mem["matching_incident_count"] == 2
    retry_stat = next(s for s in mem["strategy_stats"] if s.strategy == "RETRY")
    assert retry_stat.total_attempts == 2
    assert retry_stat.recovered_count == 1
    assert retry_stat.success_rate == 50.0


def test_session_expiration_and_login_rate_limiting(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_ADMIN_PASSWORD", "StrongPass@123")
    db = DatabaseManager(str(tmp_path / "sec_auth.db"))
    auth = AuthService(db, session_ttl_seconds=300, max_login_attempts=3, lockout_seconds=60)

    # Expired session rejected
    expired_user = AuthenticatedUser(
        user_id="USR-1",
        username="admin",
        role="Admin",
        expires_at="2020-01-01T00:00:00+00:00",
    )
    assert expired_user.is_expired() is True
    with pytest.raises(AuthorizationError, match="expired"):
        auth.authorize(expired_user, "workflow:run")

    # Rate limit triggers after 3 bad attempts
    for _ in range(3):
        assert auth.authenticate("admin", "WrongPass!") is None
    with pytest.raises(RateLimitError, match="Too many failed login attempts"):
        auth.authenticate("admin", "StrongPass@123")


def test_concurrent_workflow_execution_and_idempotency(tmp_path):
    db = DatabaseManager(str(tmp_path / "conc_wf.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)

    def _run_one(idx: int):
        return orch.run_order_workflow(
            {
                "order_id": f"ORD-CONC-{idx}",
                "idempotency_key": f"KEY-CONC-{idx}",
                "customer_id": "CUST-1001",
                "customer_email": "alice.johnson@acme-corp.com",
                "shipping_address": "500 Tech Park Blvd",
                "sku": "DOCK-USBC-PRO",
                "quantity": 1,
                "currency": "USD",
            }
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        reports = list(pool.map(_run_one, range(8)))

    assert len(reports) == 8
    assert all(r.final_status == "SUCCESS" for r in reports)
    assert len(db.list_workflows(include_eval=False)) == 8


def test_drag_and_drop_node_positions_persist_across_reload(tmp_path):
    from engine.visual_builder import VisualWorkflowService, apply_node_positions, default_order_visual_workflow

    db = DatabaseManager(str(tmp_path / "dnd.db"))
    svc = VisualWorkflowService(db)
    defn = default_order_visual_workflow()

    dragged_json = '{"N1": {"x": 111, "y": 222}, "N4": {"x": 444, "y": 155}}'
    apply_node_positions(defn, dragged_json)
    svc.save(defn, created_by="admin")

    reloaded = svc.load(defn.name)
    assert reloaded is not None
    by_id = {n.node_id: n for n in reloaded.nodes}
    assert (by_id["N1"].x, by_id["N1"].y) == (111, 222)
    assert (by_id["N4"].x, by_id["N4"].y) == (444, 155)


def test_stale_simulation_rejected_when_business_state_changes(tmp_path):
    db = DatabaseManager(str(tmp_path / "stale_sim.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_order_workflow(
        {
            "order_id": "ORD-STALE-1",
            "idempotency_key": "KEY-STALE-1",
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 2,
            "currency": "USD",
        }
    )
    assert rep.failure is not None and rep.investigation is not None
    wf_row = db.get_workflow(rep.workflow_id)
    sim_report = CounterfactualSimulator(db).simulate_and_record(
        workflow_id=rep.workflow_id,
        failure=rep.failure,
        payload=wf_row["payload"],
        persist=True,
    )
    assert db.get_simulation(sim_report.simulation_id) is not None

    # Mutate inventory stock after simulation -> simulation becomes stale
    with db.connect() as conn:
        conn.execute("UPDATE inventory SET primary_stock = 0 WHERE sku = 'MONITOR-4K-27'")

    with pytest.raises(ValueError, match="Stale simulation"):
        orch.recovery_engine.recover(
            workflow_id=rep.workflow_id,
            failure=rep.failure,
            investigation=rep.investigation.result,
            simulation_id=sim_report.simulation_id,
        )


def test_evidence_graph_includes_recovery_verification_and_inference_nodes(tmp_path):
    db = DatabaseManager(str(tmp_path / "ev_full.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.failure is not None

    bundle = EvidenceGraphEngine(db).build_bundle(workflow_id=rep.workflow_id, failure=rep.failure)
    node_types = {n.node_type for n in bundle.nodes}
    assert "RECOVERY_ATTEMPT" in node_types
    assert "VERIFICATION_RESULT" in node_types
    assert "INFERENCE" in node_types
    assert all(n.source and n.timestamp and n.workflow_id == rep.workflow_id for n in bundle.nodes)


def test_failure_memory_retains_verified_root_cause_and_strategies(tmp_path):
    db = DatabaseManager(str(tmp_path / "mem_rich.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.failure is not None

    mem = FailureMemoryEngine(db).compare_strategies(
        signature=rep.failure.signature,
        failure_category=rep.failure.failure_category,
    )
    assert mem["matching_incident_count"] == 1
    inc = mem["recent_incidents"][0]
    assert inc["verified_root_cause"]
    assert inc["verification_outcome"] == "RECOVERED"
    assert inc["recovery_succeeded"] is True


def test_role_escalation_blocked_on_backend(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_OPERATOR_PASSWORD", "OpPass@123")
    db = DatabaseManager(str(tmp_path / "esc.db"))
    auth = AuthService(db)
    op = auth.authenticate("operator", "OpPass@123")
    assert op is not None
    with pytest.raises(AuthorizationError):
        auth.update_user_role(actor=op, username="operator", new_role="Admin")


def test_orchestrator_runs_counterfactual_simulation_end_to_end(tmp_path):
    db = DatabaseManager(str(tmp_path / "e2e_sim.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.final_status == "RECOVERED"
    assert rep.simulation is not None
    assert rep.simulation.recommended_strategy == "RETRY"
    sims = db.list_simulations(workflow_id=rep.workflow_id)
    assert len(sims) == 1
    assert sims[0]["state_hash"] == rep.simulation.state_hash


def test_evidence_graph_filtering_and_no_silent_truncation(tmp_path):
    db = DatabaseManager(str(tmp_path / "ev_filt.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.failure is not None
    bundle = EvidenceGraphEngine(db).build_bundle(workflow_id=rep.workflow_id, failure=rep.failure)
    svg_all = bundle.to_svg()
    svg_only_fail = bundle.to_svg(node_type_filter=["FAILURE"])
    assert len(svg_all) > len(svg_only_fail)
    assert "FAILURE" in svg_only_fail


def test_approval_decision_visible_across_accounts(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_ADMIN_PASSWORD", "AdmPass@123")
    monkeypatch.setenv("FLOWSHIELD_OPERATOR_PASSWORD", "OpPass@123")
    db = DatabaseManager(str(tmp_path / "apr_vis.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    admin = orch.auth.authenticate("admin", "AdmPass@123")
    operator = orch.auth.authenticate("operator", "OpPass@123")
    assert admin is not None and operator is not None

    orch.run_order_workflow(
        {
            "order_id": "ORD-VIS-APR",
            "idempotency_key": "KEY-VIS-APR",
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
    ver = orch.submit_human_decision(
        approval_id=apr_id,
        approved=True,
        reviewer=admin.username,
        reviewer_notes="Approved by admin",
        corrected_input={"customer_email": "clara.chen@vertexlabs.ai"},
        actor=admin,
    )
    assert ver.outcome == "RECOVERED"
    history = db.list_human_approvals()
    assert history[0]["status"] == "APPROVED"
    assert history[0]["reviewer"] == "admin"
