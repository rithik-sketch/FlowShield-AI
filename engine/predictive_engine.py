"""Predictive Failure Intelligence Engine: combines rules, history, ML risk scoring, and Isolation Forest anomaly detection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ai.ml_predictor import MLPredictionResult, WorkflowMLPredictor
from config import SUPPORTED_CURRENCIES, get_settings
from database import DatabaseManager, new_id
from engine.fingerprint import FailureFingerprinter

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class PredictedRisk:
    """Structured pre-execution risk prediction (distinct from actual detected failures)."""

    prediction_id: str
    workflow_id: str
    affected_step: str
    predicted_category: str
    risk_level: str  # LOW | MEDIUM | HIGH | CRITICAL
    confidence: float
    supporting_evidence: list[str]
    explanation: str
    recommended_preventive_action: str
    intervention_required: bool
    prediction_method: str = "DETERMINISTIC_RULES_AND_ML"
    record_kind: str = "PREDICTED_RISK"
    risk_score: float = 0.0
    anomaly_score: float = 0.0
    is_anomaly: bool = False


class PredictiveFailureEngine:
    """
    Evaluates workflow risk BEFORE execution using deterministic state checks,
    inventory/customer state, historical failure fingerprints, RandomForest risk scoring,
    and Isolation Forest anomaly detection.
    Does NOT automatically block business operations merely on uncertain historical/ML predictions.
    """

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.fingerprinter = FailureFingerprinter(db)
        self.ml_predictor = WorkflowMLPredictor(db)

    def score_workflow_ml(
        self,
        payload: dict[str, Any],
        *,
        duration_ms: float = 20.0,
        retry_count: int = 0,
    ) -> MLPredictionResult:
        """Run Isolation Forest anomaly detection and RandomForest failure risk scoring."""
        return self.ml_predictor.predict(payload, duration_ms=duration_ms, retry_count=retry_count)

    def get_ml_model_metrics(self) -> dict[str, Any]:
        """Return validation metrics for the ML predictive & anomaly detection models."""
        return self.ml_predictor.get_model_metrics()

    def rank_workflows_by_risk(self, *, include_eval: bool = False, limit: int = 50) -> list[dict[str, Any]]:
        """Score and rank recorded workflows by ML risk score and anomaly flag."""
        workflows = self.db.list_workflows(include_eval=include_eval, limit=limit)
        ranked: list[dict[str, Any]] = []
        for wf in workflows:
            payload = wf.get("payload", {})
            ml_res = self.score_workflow_ml(
                payload,
                duration_ms=float(wf.get("total_duration_ms") or 20.0),
            )
            ranked.append(
                {
                    "workflow_id": wf["workflow_id"],
                    "order_id": wf["order_id"],
                    "status": wf["status"],
                    "sku": payload.get("sku", "-"),
                    "quantity": payload.get("quantity", 0),
                    "risk_score": ml_res.risk_score,
                    "risk_level": ml_res.risk_level,
                    "failure_probability": ml_res.failure_probability,
                    "is_anomaly": ml_res.is_anomaly,
                    "anomaly_score": ml_res.anomaly_score,
                    "top_risk_factor": ml_res.top_risk_factors[0] if ml_res.top_risk_factors else "-",
                    "created_at": wf["created_at"],
                }
            )
        ranked.sort(key=lambda r: (r["risk_score"], r["anomaly_score"]), reverse=True)
        return ranked

    def assess_workflow(
        self,
        *,
        workflow_id: str,
        payload: dict[str, Any],
        persist: bool = True,
    ) -> list[PredictedRisk]:
        """Evaluate all pre-execution risk signals (deterministic + ML + Isolation Forest)."""
        risks: list[PredictedRisk] = []
        settings = get_settings()

        ml_res = self.score_workflow_ml(payload)

        sku_raw = str(payload.get("sku") or "")
        sku = sku_raw.strip().upper()
        qty = payload.get("quantity")
        cid = str(payload.get("customer_id") or "").strip()
        email_raw = str(payload.get("customer_email") or "")
        addr_raw = str(payload.get("shipping_address") or "")
        idem_key = str(payload.get("idempotency_key") or "")

        # 1. Duplicate idempotency / existing order/reservation check
        if idem_key:
            existing_wf = self.db.get_workflow_by_idempotency_key(idem_key)
            if existing_wf and existing_wf["workflow_id"] != workflow_id:
                risks.append(
                    PredictedRisk(
                        prediction_id=new_id("PRED"),
                        workflow_id=workflow_id,
                        affected_step="receive_order",
                        predicted_category="DUPLICATE_EXECUTION",
                        risk_level="HIGH",
                        confidence=0.99,
                        supporting_evidence=[
                            f"Idempotency key '{idem_key}' already exists on workflow {existing_wf['workflow_id']} (status={existing_wf['status']})"
                        ],
                        explanation="Submitting an already-processed idempotency key risks duplicate order/reservation.",
                        recommended_preventive_action="Block duplicate execution via idempotency guard.",
                        intervention_required=True,
                        risk_score=max(ml_res.risk_score, 85.0),
                        anomaly_score=ml_res.anomaly_score,
                        is_anomaly=ml_res.is_anomaly,
                    )
                )

        # 2. Input & Missing Data Checks
        if not email_raw.strip() or not addr_raw.strip():
            missing = [f for f, v in (("customer_email", email_raw), ("shipping_address", addr_raw)) if not v.strip()]
            risks.append(
                PredictedRisk(
                    prediction_id=new_id("PRED"),
                    workflow_id=workflow_id,
                    affected_step="verify_customer",
                    predicted_category="MISSING_INFORMATION",
                    risk_level="HIGH",
                    confidence=0.98,
                    supporting_evidence=[f"Missing required field(s) in payload: {', '.join(missing)}"],
                    explanation=f"Customer verification will fail because {', '.join(missing)} is empty.",
                    recommended_preventive_action="Request missing customer details from operator before fulfillment.",
                    intervention_required=True,
                    risk_score=max(ml_res.risk_score, 80.0),
                    anomaly_score=ml_res.anomaly_score,
                    is_anomaly=ml_res.is_anomaly,
                )
            )
        elif email_raw != email_raw.strip().lower() or not EMAIL_REGEX.match(email_raw.strip().lower()):
            is_format_only = EMAIL_REGEX.match(email_raw.strip().lower()) is not None
            risks.append(
                PredictedRisk(
                    prediction_id=new_id("PRED"),
                    workflow_id=workflow_id,
                    affected_step="verify_customer",
                    predicted_category="INVALID_INPUT",
                    risk_level="LOW" if is_format_only else "MEDIUM",
                    confidence=0.95,
                    supporting_evidence=[f"Unnormalized or malformed email '{email_raw}'"],
                    explanation="Email formatting issue detected before verify_customer step.",
                    recommended_preventive_action=(
                        "Safe whitespace/lowercase normalization" if is_format_only else "Escalate malformed email to human"
                    ),
                    intervention_required=not is_format_only,
                    risk_score=ml_res.risk_score,
                    anomaly_score=ml_res.anomaly_score,
                    is_anomaly=ml_res.is_anomaly,
                )
            )

        if sku_raw and sku_raw != sku:
            risks.append(
                PredictedRisk(
                    prediction_id=new_id("PRED"),
                    workflow_id=workflow_id,
                    affected_step="receive_order",
                    predicted_category="INVALID_INPUT",
                    risk_level="LOW",
                    confidence=0.95,
                    supporting_evidence=[f"SKU '{sku_raw}' requires uppercase/whitespace normalization to '{sku}'"],
                    explanation="SKU format mismatch detected prior to order intake.",
                    recommended_preventive_action="Normalize SKU at order intake.",
                    intervention_required=False,
                    risk_score=ml_res.risk_score,
                    anomaly_score=ml_res.anomaly_score,
                    is_anomaly=ml_res.is_anomaly,
                )
            )

        # 3. Currency & High-Value Policy Pre-Check
        if "currency" in payload:
            ccy = payload.get("currency")
            if not isinstance(ccy, str) or not ccy.strip() or ccy.strip().upper() not in SUPPORTED_CURRENCIES:
                risks.append(
                    PredictedRisk(
                        prediction_id=new_id("PRED"),
                        workflow_id=workflow_id,
                        affected_step="generate_invoice",
                        predicted_category="INVALID_INPUT",
                        risk_level="HIGH",
                        confidence=0.97,
                        supporting_evidence=[f"Currency '{ccy}' is missing or not in {sorted(SUPPORTED_CURRENCIES)}"],
                        explanation="Missing or unsupported currency prevents safe automated pricing/recovery.",
                        recommended_preventive_action="Escalate for explicit currency verification.",
                        intervention_required=True,
                        risk_score=max(ml_res.risk_score, 75.0),
                        anomaly_score=ml_res.anomaly_score,
                        is_anomaly=ml_res.is_anomaly,
                    )
                )

        # 4. Inventory Availability & Existing Reservations Check
        item = self.db.get_inventory_item(sku) if sku else None
        if sku and not item:
            risks.append(
                PredictedRisk(
                    prediction_id=new_id("PRED"),
                    workflow_id=workflow_id,
                    affected_step="check_inventory",
                    predicted_category="PERMANENT_BUSINESS_RULE",
                    risk_level="CRITICAL",
                    confidence=0.99,
                    supporting_evidence=[f"SKU '{sku}' does not exist in inventory catalog"],
                    explanation="Order references an unknown product SKU.",
                    recommended_preventive_action="Reject or escalate unknown SKU before reservation.",
                    intervention_required=True,
                    risk_score=max(ml_res.risk_score, 90.0),
                    anomaly_score=ml_res.anomaly_score,
                    is_anomaly=True,
                )
            )
        elif item and isinstance(qty, int) and qty > 0:
            primary = item["primary_stock"]
            backup = item["backup_stock"]
            order_value = float(item["unit_price"]) * qty
            if primary + backup < qty:
                risks.append(
                    PredictedRisk(
                        prediction_id=new_id("PRED"),
                        workflow_id=workflow_id,
                        affected_step="check_inventory",
                        predicted_category="INVENTORY_SHORTAGE",
                        risk_level="CRITICAL",
                        confidence=0.99,
                        supporting_evidence=[
                            f"SKU {sku}: requested={qty}, primary={primary}, backup={backup}"
                        ],
                        explanation="Combined primary and backup stock is insufficient to fulfill this order.",
                        recommended_preventive_action="Escalate shortage for backorder or restock.",
                        intervention_required=True,
                        risk_score=max(ml_res.risk_score, 92.0),
                        anomaly_score=ml_res.anomaly_score,
                        is_anomaly=True,
                    )
                )
            elif primary < qty and backup >= qty:
                risks.append(
                    PredictedRisk(
                        prediction_id=new_id("PRED"),
                        workflow_id=workflow_id,
                        affected_step="check_inventory",
                        predicted_category="INVENTORY_SHORTAGE",
                        risk_level="MEDIUM",
                        confidence=0.93,
                        supporting_evidence=[
                            f"Primary stock low for {sku} ({primary} < {qty}), backup stock available ({backup})"
                        ],
                        explanation="Primary warehouse cannot fulfill order; backup warehouse fallback is viable.",
                        recommended_preventive_action="Prepare authorized BACKUP warehouse fallback.",
                        intervention_required=order_value > settings.high_value_threshold,
                        risk_score=max(ml_res.risk_score, 60.0),
                        anomaly_score=ml_res.anomaly_score,
                        is_anomaly=ml_res.is_anomaly,
                    )
                )

            if order_value > settings.high_value_threshold:
                risks.append(
                    PredictedRisk(
                        prediction_id=new_id("PRED"),
                        workflow_id=workflow_id,
                        affected_step="reserve_inventory",
                        predicted_category="HIGH_VALUE_POLICY_GATE",
                        risk_level="MEDIUM",
                        confidence=1.0,
                        supporting_evidence=[
                            f"Order value {item.get('currency', 'USD')} {order_value:,.2f} exceeds threshold {settings.high_value_threshold_currency} {settings.high_value_threshold:,.2f}"
                        ],
                        explanation="If any failure occurs, automated recovery will be gated on human approval.",
                        recommended_preventive_action="Notify approver on standby if failure occurs.",
                        intervention_required=False,
                        risk_score=ml_res.risk_score,
                        anomaly_score=ml_res.anomaly_score,
                        is_anomaly=ml_res.is_anomaly,
                    )
                )

        # 5. Customer Account Pre-Check
        customer = self.db.get_customer(cid) if cid else None
        if cid and (not customer or customer["status"] != "ACTIVE" or not customer["verified"]):
            risks.append(
                PredictedRisk(
                    prediction_id=new_id("PRED"),
                    workflow_id=workflow_id,
                    affected_step="verify_customer",
                    predicted_category="PERMANENT_BUSINESS_RULE",
                    risk_level="CRITICAL",
                    confidence=0.99,
                    supporting_evidence=[
                        f"Customer '{cid}' status={customer['status'] if customer else 'NOT_FOUND'}"
                    ],
                    explanation="Customer account is missing, suspended, or unverified.",
                    recommended_preventive_action="Block automated fulfillment and escalate to compliance.",
                    intervention_required=True,
                    risk_score=max(ml_res.risk_score, 95.0),
                    anomaly_score=ml_res.anomaly_score,
                    is_anomaly=True,
                )
            )

        # 6. Historical Failure Fingerprints (Advisory — NEVER auto-blocks!)
        patterns = self.fingerprinter.get_failure_patterns(include_eval=False)
        for pat in patterns:
            if pat["occurrence_count"] >= 2 and pat["failure_category"] in (
                "TEMPORARY_SERVICE_FAILURE",
                "API_TIMEOUT",
                "NETWORK_FAILURE",
                "DB_CONNECTION_FAILURE",
            ):
                risks.append(
                    PredictedRisk(
                        prediction_id=new_id("PRED"),
                        workflow_id=workflow_id,
                        affected_step=pat["failed_step"],
                        predicted_category=pat["failure_category"],
                        risk_level="MEDIUM" if pat["occurrence_count"] < 4 else "HIGH",
                        confidence=min(0.55 + 0.08 * pat["occurrence_count"], 0.88),
                        supporting_evidence=[
                            f"Historical signature {pat['signature']} occurred {pat['occurrence_count']} times across {pat['affected_workflow_count']} workflows at '{pat['failed_step']}'",
                            f"Common error: {pat['common_error_message']}",
                        ],
                        explanation=(
                            f"Recurring pattern detected at '{pat['failed_step']}'; advisory risk only "
                            "(execution remains permitted)."
                        ),
                        recommended_preventive_action=pat["suggested_preventive_action"],
                        intervention_required=False,
                        risk_score=ml_res.risk_score,
                        anomaly_score=ml_res.anomaly_score,
                        is_anomaly=ml_res.is_anomaly,
                    )
                )

        # 7. ML Isolation Forest Anomaly Signal (Advisory)
        if ml_res.is_anomaly or ml_res.risk_score >= 55.0:
            risks.append(
                PredictedRisk(
                    prediction_id=new_id("PRED"),
                    workflow_id=workflow_id,
                    affected_step="pipeline_telemetry",
                    predicted_category="ML_ANOMALY_SIGNAL" if ml_res.is_anomaly else "ML_ELEVATED_RISK",
                    risk_level=ml_res.risk_level,
                    confidence=ml_res.failure_probability,
                    supporting_evidence=ml_res.top_risk_factors,
                    explanation=(
                        f"ML Risk Scorer ({ml_res.risk_score}/100) & Isolation Forest "
                        f"(anomaly={ml_res.is_anomaly}, score={ml_res.anomaly_score}) flagged elevated telemetry risk."
                    ),
                    recommended_preventive_action="Monitor step execution closely and ensure circuit breaker/retry readiness.",
                    intervention_required=False,
                    prediction_method=ml_res.model_source,
                    record_kind="ML_ANOMALY" if ml_res.is_anomaly else "ML_RISK_SCORE",
                    risk_score=ml_res.risk_score,
                    anomaly_score=ml_res.anomaly_score,
                    is_anomaly=ml_res.is_anomaly,
                )
            )

        if persist and risks:
            for r in risks:
                self.db.record_predicted_risk(
                    prediction_id=r.prediction_id,
                    workflow_id=workflow_id,
                    affected_step=r.affected_step,
                    predicted_category=r.predicted_category,
                    risk_level=r.risk_level,
                    confidence=r.confidence,
                    supporting_evidence=r.supporting_evidence,
                    explanation=r.explanation,
                    recommended_preventive_action=r.recommended_preventive_action,
                    intervention_required=r.intervention_required,
                    risk_score=r.risk_score,
                    anomaly_score=r.anomaly_score,
                    is_anomaly=r.is_anomaly,
                    record_kind=r.record_kind,
                )
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="PREDICTIVE_RISK_ASSESSED",
                actor="PredictiveFailureEngine",
                summary=f"Assessed {len(risks)} pre-execution risk signal(s) (ml_score={ml_res.risk_score}/100)",
                details={
                    "ml_risk_score": ml_res.risk_score,
                    "is_anomaly": ml_res.is_anomaly,
                    "anomaly_score": ml_res.anomaly_score,
                    "predictions": [
                        {
                            "prediction_id": r.prediction_id,
                            "affected_step": r.affected_step,
                            "predicted_category": r.predicted_category,
                            "risk_level": r.risk_level,
                            "intervention_required": r.intervention_required,
                        }
                        for r in risks
                    ],
                },
            )

        return risks
