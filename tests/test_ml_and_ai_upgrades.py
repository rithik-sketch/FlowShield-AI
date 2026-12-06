"""Tests for ML predictive risk scoring, Isolation Forest anomaly detection, and AI report upgrades."""

from __future__ import annotations

from unittest.mock import patch

from ai.analyzer import AIAnalyzer
from ai.evidence_graph import EvidenceGraphEngine
from ai.ml_predictor import WorkflowMLPredictor
from database import DatabaseManager
from engine.failure_detector import FailureRecord
from engine.orchestrator import FlowShieldOrchestrator


def test_ml_predictor_and_isolation_forest_scoring(tmp_path):
    db = DatabaseManager(str(tmp_path / "ml.db"))
    predictor = WorkflowMLPredictor(db)
    metrics = predictor.get_model_metrics()
    assert metrics["classifier_accuracy"] >= 75.0
    assert metrics["training_samples"] >= 200

    healthy = predictor.predict(
        {
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "DOCK-USBC-PRO",
            "quantity": 2,
        },
        duration_ms=15.0,
    )
    anomalous = predictor.predict(
        {
            "customer_id": "CUST-9999",
            "customer_email": "",
            "shipping_address": "",
            "sku": "SERVER-RACK-G4",
            "quantity": 50,
        },
        duration_ms=900.0,
        retry_count=3,
    )
    assert anomalous.risk_score > healthy.risk_score
    assert anomalous.risk_level in ("HIGH", "CRITICAL")
    assert anomalous.is_anomaly is True


def test_ai_investigation_generates_report_and_separates_assumptions(tmp_path):
    db = DatabaseManager(str(tmp_path / "ai_rpt.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.investigation is not None
    res = rep.investigation.result
    assert res.incident_report is not None
    assert res.incident_report.executive_summary
    assert len(res.assumptions) >= 1
    assert len(res.confirmed_facts) >= 2
    assert len(res.recovery_recommendations) >= 1

    ev_rows = db.list_evidence(rep.workflow_id)
    assert any(r["is_assumption"] == 0 for r in ev_rows)
    assert any(r["is_assumption"] == 1 for r in ev_rows)


def test_ai_analyzer_timeout_and_rate_limit_fallback(tmp_path, monkeypatch):
    db = DatabaseManager(str(tmp_path / "ai_tmo.db"))
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestSecretKeyValue123456")
    monkeypatch.setenv("GEMINI_TIMEOUT_SECONDS", "0.1")
    monkeypatch.setenv("GEMINI_MAX_RETRIES", "1")
    db.create_workflow("WF-TMO", "Order Processing", "ORD-T", "KEY-T", "FAILED", {"sku": "LAPTOP-PRO-15", "quantity": 1})
    db.record_failure(
        failure_id="FAIL-T1",
        workflow_id="WF-TMO",
        failed_step="verify_customer",
        failure_category="API_TIMEOUT",
        severity="HIGH",
        error_code="API_TIMEOUT",
        error_details="Request timed out",
        signature="SIG-TMO",
    )
    failure = FailureRecord(
        failure_id="FAIL-T1",
        workflow_id="WF-TMO",
        failed_step="verify_customer",
        failure_category="API_TIMEOUT",
        severity="HIGH",
        error_code="API_TIMEOUT",
        error_details="Request timed out",
        signature="SIG-TMO",
        timestamp="2026-12-05T00:00:00+00:00",
    )

    def _slow_call(*args, **kwargs):
        import time

        time.sleep(0.5)
        return "{}"

    analyzer = AIAnalyzer(db, force_disable_ai=False)
    with patch.object(AIAnalyzer, "_call_gemini", side_effect=_slow_call):
        outcome = analyzer.investigate(failure=failure, payload={"sku": "LAPTOP-PRO-15", "quantity": 1}, step_history=[])
    assert outcome.analysis_source == "DETERMINISTIC_FALLBACK"
    assert "timed out" in outcome.validation_note.lower()
    assert "AIzaSyTestSecretKeyValue123456" not in outcome.validation_note


def test_evidence_graph_plotly_figure_and_assumptions(tmp_path):
    db = DatabaseManager(str(tmp_path / "ev_plotly.db"))
    orch = FlowShieldOrchestrator(db, force_disable_ai=True, retry_delay_seconds=0.0)
    rep = orch.run_signature_demo(recoverable=True)
    assert rep.failure is not None
    bundle = EvidenceGraphEngine(db).build_bundle(workflow_id=rep.workflow_id, failure=rep.failure)
    fig = bundle.to_plotly_figure()
    assert len(fig.data) >= 2
