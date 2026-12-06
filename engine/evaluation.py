"""Synthetic evaluation suite and honest performance metrics calculator."""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai.schemas import validate_evidence_grounding
from database import DatabaseManager, new_id
from engine.orchestrator import FlowShieldOrchestrator
from engine.workflow import FailureInjection


@dataclass
class EvaluationScenario:
    """Definition of a synthetic benchmark scenario with ground-truth expectations."""

    scenario_id: str
    category: str
    description: str
    payload: dict[str, Any]
    injection: FailureInjection | None
    expected_failure: bool
    expected_failure_category: str | None
    expected_final_status: str
    expected_root_cause_keywords: tuple[str, ...] = ()
    duplicate_of_previous: bool = False
    ai_unavailable: bool = False
    pre_deplete_primary_sku: str | None = None


def build_synthetic_scenarios() -> list[EvaluationScenario]:
    """Build 40 diverse synthetic workflow scenarios covering all failure & recovery modes."""
    scenarios: list[EvaluationScenario] = []

    # 1-8: 8 Healthy workflows across SKUs and customers
    healthy_skus = [
        ("LAPTOP-PRO-15", 1, "CUST-1001", "alice.johnson@acme-corp.com"),
        ("LAPTOP-AIR-13", 2, "CUST-1002", "bob.martinez@northstar.io"),
        ("MONITOR-4K-27", 3, "CUST-1003", "clara.chen@vertexlabs.ai"),
        ("DOCK-USBC-PRO", 4, "CUST-1004", "david.patel@nimbus.co"),
        ("HEADSET-ANC-X", 2, "CUST-1001", "alice.johnson@acme-corp.com"),
        ("LAPTOP-PRO-15", 2, "CUST-1002", "bob.martinez@northstar.io"),
        ("MONITOR-4K-27", 1, "CUST-1003", "clara.chen@vertexlabs.ai"),
        ("DOCK-USBC-PRO", 2, "CUST-1004", "david.patel@nimbus.co"),
    ]
    for idx, (sku, qty, cid, email) in enumerate(healthy_skus, start=1):
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="HEALTHY",
                description=f"Healthy order ({sku} x{qty})",
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": cid,
                    "customer_email": email,
                    "shipping_address": "100 Enterprise Way, Austin, TX 78701",
                    "sku": sku,
                    "quantity": qty,
                },
                injection=None,
                expected_failure=False,
                expected_failure_category=None,
                expected_final_status="SUCCESS",
            )
        )

    # 9-16: 8 Recoverable temporary service failures (including 5 laptops signature demo)
    for idx in range(9, 17):
        step = "reserve_inventory" if idx % 2 == 1 else "generate_invoice"
        fail_attempts = 1 if idx <= 13 else 2
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="TEMP_SERVICE_RECOVERABLE",
                description=f"Transient 503 outage at {step} (recovers after {fail_attempts} failure(s))",
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1001",
                    "customer_email": "alice.johnson@acme-corp.com",
                    "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
                    "sku": "LAPTOP-PRO-15" if idx == 9 else "DOCK-USBC-PRO",
                    "quantity": 3 if idx == 9 else 2,
                },
                injection=FailureInjection(
                    target_step=step,
                    error_code="SERVICE_UNAVAILABLE",
                    error_message=f"Upstream {step} service returned HTTP 503 Service Unavailable",
                    fail_until_attempt=fail_attempts,
                ),
                expected_failure=True,
                expected_failure_category="TEMPORARY_SERVICE_FAILURE",
                expected_final_status="RECOVERED",
                ai_unavailable=(idx in (15, 16)),
            )
        )

    # 17-20: 4 API Timeouts (3 recoverable, 1 persistent max-retries)
    for idx in range(17, 21):
        recoverable = idx < 20
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="API_TIMEOUT",
                description="API timeout at verify_customer" + (" (recoverable)" if recoverable else " (exhausts retries)"),
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1002",
                    "customer_email": "bob.martinez@northstar.io",
                    "shipping_address": "220 Harbor Way, Seattle, WA 98101",
                    "sku": "MONITOR-4K-27",
                    "quantity": 1,
                },
                injection=FailureInjection(
                    target_step="verify_customer",
                    error_code="API_TIMEOUT",
                    error_message="CRM verification API timed out after 5000ms",
                    fail_until_attempt=1 if recoverable else 99,
                ),
                expected_failure=True,
                expected_failure_category="API_TIMEOUT",
                expected_final_status="RECOVERED" if recoverable else "MAX_RETRIES_REACHED",
                ai_unavailable=(idx == 20),
            )
        )

    # 21-22: 2 Unrecoverable persistent service failures -> MAX_RETRIES_REACHED
    for idx in (21, 22):
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="TEMP_SERVICE_UNRECOVERABLE",
                description="Persistent inventory outage exceeding max retries",
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1003",
                    "customer_email": "clara.chen@vertexlabs.ai",
                    "shipping_address": "88 Innovation Dr, Boston, MA 02110",
                    "sku": "LAPTOP-AIR-13",
                    "quantity": 1,
                },
                injection=FailureInjection(
                    target_step="reserve_inventory",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Inventory service unavailable (HTTP 503)",
                    fail_until_attempt=99,
                ),
                expected_failure=True,
                expected_failure_category="TEMPORARY_SERVICE_FAILURE",
                expected_final_status="MAX_RETRIES_REACHED",
            )
        )

    # 23-26: 4 Missing Information -> AWAITING_HUMAN
    for idx in range(23, 27):
        missing_email = idx in (23, 24)
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="MISSING_INFORMATION",
                description="Missing customer_email" if missing_email else "Missing shipping_address",
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1001",
                    "customer_email": "" if missing_email else "alice.johnson@acme-corp.com",
                    "shipping_address": "500 Tech Park Blvd" if missing_email else "",
                    "sku": "DOCK-USBC-PRO",
                    "quantity": 1,
                },
                injection=None,
                expected_failure=True,
                expected_failure_category="MISSING_INFORMATION",
                expected_final_status="AWAITING_HUMAN",
                ai_unavailable=(idx == 26),
            )
        )

    # 27-30: 4 Invalid Input (2 safe normalization -> RECOVERED, 2 unsafe -> AWAITING_HUMAN)
    invalid_cases = [
        (27, "  ALICE.JOHNSON@ACME-CORP.COM ", "dock-usbc-pro", 2, "RECOVERED", "Safe case/whitespace normalization"),
        (28, "bob.martinez@northstar.io", " monitor-4k-27 ", 1, "RECOVERED", "Safe SKU whitespace/case normalization"),
        (29, "not-an-email", "DOCK-USBC-PRO", 1, "AWAITING_HUMAN", "Malformed customer email"),
        (30, "clara.chen@vertexlabs.ai", "DOCK-USBC-PRO", -3, "AWAITING_HUMAN", "Negative order quantity"),
    ]
    for idx, email, sku, qty, exp_status, desc in invalid_cases:
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="INVALID_INPUT",
                description=desc,
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1002",
                    "customer_email": email,
                    "shipping_address": "220 Harbor Way, Seattle, WA 98101",
                    "sku": sku,
                    "quantity": qty,
                },
                injection=None,
                expected_failure=True,
                expected_failure_category="INVALID_INPUT",
                expected_final_status=exp_status,
            )
        )

    # 31-34: 4 Permanent Business Rule Failures -> AWAITING_HUMAN
    perm_cases = [
        (31, "CUST-9999", "blocked@fraud-test.invalid", "DOCK-USBC-PRO", 1, "Suspended customer account"),
        (32, "CUST-1001", "alice.johnson@acme-corp.com", "UNKNOWN-SKU-999", 1, "Non-existent product SKU"),
        (33, "CUST-0000", "nobody@unknown.io", "DOCK-USBC-PRO", 1, "Unknown customer ID"),
        (34, "CUST-9999", "blocked@fraud-test.invalid", "MONITOR-4K-27", 1, "Suspended customer (AI unavailable)"),
    ]
    for idx, cid, email, sku, qty, desc in perm_cases:
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="PERMANENT_BUSINESS_RULE",
                description=desc,
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": cid,
                    "customer_email": email,
                    "shipping_address": "100 Main St, Austin, TX 78701",
                    "sku": sku,
                    "quantity": qty,
                },
                injection=None,
                expected_failure=True,
                expected_failure_category="PERMANENT_BUSINESS_RULE",
                expected_final_status="AWAITING_HUMAN",
                ai_unavailable=(idx == 34),
            )
        )

    # 35-36: 2 Permanent Inventory Shortages -> AWAITING_HUMAN
    for idx, qty in ((35, 25), (36, 99)):
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="INVENTORY_SHORTAGE_PERMANENT",
                description=f"Permanent stock shortage requesting {qty} enterprise rack servers",
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1004",
                    "customer_email": "david.patel@nimbus.co",
                    "shipping_address": "14 Cloud Ave, San Jose, CA 95113",
                    "sku": "SERVER-RACK-G4",
                    "quantity": qty,
                },
                injection=None,
                expected_failure=True,
                expected_failure_category="INVENTORY_SHORTAGE",
                expected_final_status="AWAITING_HUMAN",
            )
        )

    # 37-38: 2 Backup Warehouse Fallbacks -> RECOVERED via FALLBACK
    for idx in (37, 38):
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="BACKUP_WAREHOUSE_FALLBACK",
                description="Primary warehouse depleted; backup warehouse fulfills order via FALLBACK",
                payload={
                    "order_id": f"EVAL-ORD-{idx:02d}",
                    "idempotency_key": f"EVAL-KEY-{idx:02d}",
                    "customer_id": "CUST-1001",
                    "customer_email": "alice.johnson@acme-corp.com",
                    "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
                    "sku": "HEADSET-ANC-X",
                    "quantity": 2,
                },
                injection=None,
                expected_failure=True,
                expected_failure_category="INVENTORY_SHORTAGE",
                expected_final_status="RECOVERED",
                pre_deplete_primary_sku="HEADSET-ANC-X",
            )
        )

    # 39-40: 2 Duplicate Execution Attempts -> DUPLICATE_BLOCKED
    for idx in (39, 40):
        target_key = "EVAL-KEY-01" if idx == 39 else "EVAL-KEY-02"
        scenarios.append(
            EvaluationScenario(
                scenario_id=f"SCN-{idx:02d}",
                category="DUPLICATE_EXECUTION",
                description=f"Duplicate retry submission reusing {target_key}",
                payload={
                    "order_id": f"EVAL-ORD-DUP-{idx}",
                    "idempotency_key": target_key,
                    "customer_id": "CUST-1001",
                    "customer_email": "alice.johnson@acme-corp.com",
                    "shipping_address": "100 Enterprise Way, Austin, TX 78701",
                    "sku": "LAPTOP-PRO-15",
                    "quantity": 1,
                },
                injection=None,
                expected_failure=True,
                expected_failure_category="DUPLICATE_EXECUTION",
                expected_final_status="DUPLICATE_BLOCKED",
                duplicate_of_previous=True,
            )
        )

    # 41-42: High-value order (> $5,000) transient outage -> AWAITING_HUMAN (safety policy)
    scenarios.append(
        EvaluationScenario(
            scenario_id="SCN-41",
            category="HIGH_VALUE_APPROVAL_GATE",
            description="High-value 5-laptop order ($6,495 > $5,000) requires human approval even on transient 503",
            payload={
                "order_id": "EVAL-ORD-41",
                "idempotency_key": "EVAL-KEY-41",
                "customer_id": "CUST-1001",
                "customer_email": "alice.johnson@acme-corp.com",
                "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
                "sku": "LAPTOP-PRO-15",
                "quantity": 5,
            },
            injection=FailureInjection(
                target_step="reserve_inventory",
                error_code="SERVICE_UNAVAILABLE",
                error_message="Inventory reservation microservice returned HTTP 503 Service Unavailable",
                fail_until_attempt=1,
            ),
            expected_failure=True,
            expected_failure_category="TEMPORARY_SERVICE_FAILURE",
            expected_final_status="AWAITING_HUMAN",
        )
    )
    scenarios.append(
        EvaluationScenario(
            scenario_id="SCN-42",
            category="HIGH_VALUE_APPROVAL_GATE",
            description="High-value 5-laptop order ($6,495) with primary stock depleted requires human approval for fallback",
            payload={
                "order_id": "EVAL-ORD-42",
                "idempotency_key": "EVAL-KEY-42",
                "customer_id": "CUST-1002",
                "customer_email": "bob.martinez@northstar.io",
                "shipping_address": "220 Harbor Way, Seattle, WA 98101",
                "sku": "LAPTOP-PRO-15",
                "quantity": 5,
            },
            injection=None,
            expected_failure=True,
            expected_failure_category="INVENTORY_SHORTAGE",
            expected_final_status="AWAITING_HUMAN",
            pre_deplete_primary_sku="LAPTOP-PRO-15",
        )
    )

    return scenarios


def run_evaluation_suite(
    persist_to_db: DatabaseManager | None = None,
    *,
    use_live_ai: bool = False,
    progress_callback: Any = None,
) -> dict[str, Any]:
    """
    Execute all synthetic scenarios in an isolated temporary SQLite DB so production/demo
    dashboard counts stay clean, then optionally save the benchmark summary into persist_to_db.
    """
    scenarios = build_synthetic_scenarios()
    with tempfile.TemporaryDirectory() as tmpdir:
        eval_db_path = str(Path(tmpdir) / "eval_benchmark.db")
        eval_db = DatabaseManager(db_path=eval_db_path)

        orchestrator_ai = FlowShieldOrchestrator(
            eval_db,
            force_disable_ai=not use_live_ai,
            retry_delay_seconds=0.0,
            max_retries=3,
        )
        orchestrator_no_ai = FlowShieldOrchestrator(
            eval_db,
            force_disable_ai=True,
            retry_delay_seconds=0.0,
            max_retries=3,
        )

        results: list[dict[str, Any]] = []
        total = len(scenarios)
        for idx, scn in enumerate(scenarios, start=1):
            if progress_callback is not None:
                progress_callback(idx, total, scn.scenario_id)
            if scn.pre_deplete_primary_sku:
                with eval_db.connect() as conn:
                    conn.execute(
                        "UPDATE inventory SET primary_stock = 0 WHERE sku = ?",
                        (scn.pre_deplete_primary_sku,),
                    )

            orch = orchestrator_no_ai if scn.ai_unavailable else orchestrator_ai
            report = orch.run_order_workflow(
                scn.payload,
                execution_mode="SIMULATED",
                scenario_tag=scn.scenario_id,
                is_eval=True,
                injection=scn.injection,
            )

            detected_cat = report.failure.failure_category if report.failure else None
            failure_detected = report.failure is not None
            classification_match = (
                detected_cat == scn.expected_failure_category if scn.expected_failure else not failure_detected
            )
            status_match = report.final_status == scn.expected_final_status

            reservations = eval_db.get_reservations_for_workflow(report.workflow_id)
            invoices = eval_db.get_invoices_for_workflow(report.workflow_id)
            has_duplicate_action = (
                len(reservations) > 1
                or len(invoices) > 1
                or (scn.duplicate_of_previous and not report.duplicate_blocked)
            )

            evidence_grounded: bool | None = None
            if report.investigation and report.failure:
                stored_steps = eval_db.get_steps(report.workflow_id)
                corpus = (
                    f"{report.failure.failed_step} {report.failure.failure_category} "
                    f"{report.failure.error_code} {report.failure.error_details} "
                    f"{json.dumps(scn.payload, default=str)} {json.dumps(stored_steps, default=str)}"
                )
                evidence_grounded, _ = validate_evidence_grounding(
                    report.investigation.result, corpus
                )

            retry_count = report.recovery.retry_count if report.recovery else 0
            strategy = report.recovery.selected_strategy if report.recovery else "NONE"
            wf_row = eval_db.get_workflow(report.workflow_id)
            rec_time_ms = wf_row["recovery_time_ms"] if wf_row and wf_row["recovery_time_ms"] is not None else None

            root_cause_match: bool | None = None
            inv_confidence: float | None = None
            if report.investigation and scn.expected_failure:
                rc_lower = report.investigation.result.root_cause.lower()
                expected_kw = scn.expected_root_cause_keywords or _default_root_cause_keywords(
                    scn.expected_failure_category
                )
                root_cause_match = any(kw in rc_lower for kw in expected_kw)
                inv_confidence = float(report.investigation.result.confidence)

            results.append(
                {
                    "scenario_id": scn.scenario_id,
                    "category": scn.category,
                    "description": scn.description,
                    "workflow_id": report.workflow_id,
                    "expected_failure": scn.expected_failure,
                    "failure_detected": failure_detected,
                    "expected_category": scn.expected_failure_category or "NONE",
                    "detected_category": detected_cat or "NONE",
                    "classification_match": classification_match,
                    "root_cause_match": root_cause_match,
                    "investigation_confidence": inv_confidence,
                    "expected_status": scn.expected_final_status,
                    "actual_status": report.final_status,
                    "status_match": status_match,
                    "strategy": strategy,
                    "retry_count": retry_count,
                    "recovery_time_ms": rec_time_ms,
                    "has_duplicate_action": has_duplicate_action,
                    "evidence_grounded": evidence_grounded,
                    "ai_unavailable_mode": scn.ai_unavailable,
                    "analysis_source": (
                        report.investigation.analysis_source if report.investigation else "NONE"
                    ),
                }
            )

        metrics = _compute_metrics(results)
        run_id = new_id("EVAL")
        if persist_to_db is not None:
            persist_to_db.save_evaluation_run(run_id, len(results), metrics, results)

        return {"run_id": run_id, "total_scenarios": len(results), "metrics": metrics, "results": results}


def _compute_metrics(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    expected_failures = [r for r in results if r["expected_failure"]]
    healthy_expected = [r for r in results if not r["expected_failure"]]

    tp = sum(1 for r in expected_failures if r["failure_detected"])
    fp = sum(1 for r in healthy_expected if r["failure_detected"])
    fn = sum(1 for r in expected_failures if not r["failure_detected"])

    precision = (tp / (tp + fp) * 100.0) if (tp + fp) > 0 else 0.0
    recall = (tp / (tp + fn) * 100.0) if (tp + fn) > 0 else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    correct_classifications = [r for r in expected_failures if r["classification_match"]]
    deterministic_category_accuracy = (
        len(correct_classifications) / len(expected_failures) * 100.0 if expected_failures else 0.0
    )

    gemini_runs = [r for r in expected_failures if r.get("analysis_source") == "GEMINI_API"]
    ai_root_cause_accuracy: str | float = (
        round(
            sum(1 for r in gemini_runs if r["classification_match"]) / len(gemini_runs) * 100.0,
            1,
        )
        if gemini_runs
        else "NOT TESTED"
    )
    investigated = [r for r in expected_failures if r.get("evidence_grounded") is not None]
    valid_grounded = sum(1 for r in investigated if r["evidence_grounded"] is True)
    invalid_grounded = sum(1 for r in investigated if r["evidence_grounded"] is False)
    evidence_grounding_validity_rate = (
        (valid_grounded / len(investigated) * 100.0) if investigated else 0.0
    )
    unsupported_conclusion_rate = round(100.0 - evidence_grounding_validity_rate, 1) if investigated else 0.0

    rc_eval = [r for r in expected_failures if r.get("root_cause_match") is not None]
    deterministic_rc_acc = (
        round(sum(1 for r in rc_eval if r["root_cause_match"]) / len(rc_eval) * 100.0, 1)
        if rc_eval
        else 0.0
    )
    cal_errors = [
        abs(float(r["investigation_confidence"]) - (1.0 if r["root_cause_match"] else 0.0))
        for r in rc_eval
        if r.get("investigation_confidence") is not None
    ]
    confidence_calibration_error = round(sum(cal_errors) / len(cal_errors), 3) if cal_errors else 0.0

    recoverable_expected = [r for r in results if r["expected_status"] == "RECOVERED"]
    recovered_actual = [r for r in results if r["actual_status"] == "RECOVERED"]
    recoverable_hit = [r for r in recoverable_expected if r["actual_status"] == "RECOVERED"]
    recovery_success_rate = (
        len(recoverable_hit) / len(recoverable_expected) * 100.0 if recoverable_expected else 0.0
    )

    # False recovery: marked RECOVERED when expected_status != RECOVERED
    false_recoveries = [r for r in recovered_actual if r["expected_status"] != "RECOVERED"]
    false_recovery_rate = (
        len(false_recoveries) / len(recovered_actual) * 100.0 if recovered_actual else 0.0
    )

    rec_times = [r["recovery_time_ms"] for r in recovered_actual if r["recovery_time_ms"] is not None]
    mttr_ms = sum(rec_times) / len(rec_times) if rec_times else 0.0

    retry_runs = [r for r in results if r["strategy"] == "RETRY"]
    total_retries = sum(r["retry_count"] for r in retry_runs)
    retry_successes = sum(1 for r in retry_runs if r["actual_status"] == "RECOVERED")
    retry_efficiency = (retry_successes / total_retries * 100.0) if total_retries > 0 else 0.0

    escalated = [r for r in expected_failures if r["actual_status"] in ("AWAITING_HUMAN", "MAX_RETRIES_REACHED")]
    human_escalation_rate = (
        len(escalated) / len(expected_failures) * 100.0 if expected_failures else 0.0
    )

    duplicates = [r for r in results if r["has_duplicate_action"]]
    duplicate_action_rate = (len(duplicates) / total * 100.0) if total > 0 else 0.0

    completed = [r for r in results if r["actual_status"] in ("SUCCESS", "RECOVERED")]
    workflow_completion_rate = (len(completed) / total * 100.0) if total > 0 else 0.0

    exact_match_count = sum(1 for r in results if r["status_match"])

    return {
        "total_scenarios": total,
        "exact_outcome_matches": exact_match_count,
        "failure_detection_rate": round(recall, 1),
        "failure_detection_precision": round(precision, 1),
        "failure_detection_recall": round(recall, 1),
        "failure_detection_f1": round(f1, 1),
        "deterministic_category_accuracy": round(deterministic_category_accuracy, 1),
        "deterministic_root_cause_accuracy": deterministic_rc_acc,
        "ai_root_cause_accuracy": ai_root_cause_accuracy,
        "gemini_evaluated_count": len(gemini_runs),
        "evidence_grounding_validity_rate": round(evidence_grounding_validity_rate, 1),
        "unsupported_conclusion_rate": unsupported_conclusion_rate,
        "confidence_calibration_error": confidence_calibration_error,
        "invalid_evidence_count": invalid_grounded,
        "recovery_success_rate": round(recovery_success_rate, 1),
        "false_recovery_rate": round(false_recovery_rate, 1),
        "mean_time_to_recovery_ms": round(mttr_ms, 2),
        "retry_efficiency": round(retry_efficiency, 1),
        "human_escalation_rate": round(human_escalation_rate, 1),
        "duplicate_action_rate": round(duplicate_action_rate, 1),
        "workflow_completion_rate": round(workflow_completion_rate, 1),
    }


def _default_root_cause_keywords(category: str | None) -> tuple[str, ...]:
    mapping = {
        "TEMPORARY_SERVICE_FAILURE": ("transient", "unavailable", "503", "outage"),
        "API_TIMEOUT": ("timeout", "timed out", "transient"),
        "MISSING_INFORMATION": ("missing", "empty", "required"),
        "INVALID_INPUT": ("invalid", "formatting", "malformed", "quantity"),
        "INVENTORY_SHORTAGE": ("stock", "shortage", "inventory", "backup"),
        "DUPLICATE_EXECUTION": ("duplicate", "idempotency"),
        "PERMANENT_BUSINESS_RULE": ("permanent", "suspended", "unknown", "rule"),
    }
    return mapping.get(category or "", ("failure",))
