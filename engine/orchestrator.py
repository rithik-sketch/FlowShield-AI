"""End-to-end FlowShield AI lifecycle orchestrator."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

from ai.analyzer import AIAnalyzer, InvestigationOutcome
from auth import AuthService, AuthenticatedUser
from database import DatabaseManager, new_id
from engine.counterfactual import CounterfactualReport, CounterfactualSimulator
from engine.failure_detector import FailureDetector, FailureRecord
from engine.fingerprint import FailureFingerprinter
from engine.predictive_engine import PredictedRisk, PredictiveFailureEngine
from engine.recovery_engine import RecoveryEngine, RecoveryExecutionResult
from engine.rollback_manager import RollbackManager, RollbackResult
from engine.verifier import RecoveryVerifier, VerificationResult
from engine.visual_builder import VisualWorkflowDefinition, compile_execution_order
from engine.workflow import FailureInjection, WorkflowEngine, WorkflowRunResult
from integrations.prometheus_metrics import get_prometheus_telemetry
from integrations.slack_integration import SlackNotifier
from integrations.sponsor_integrations import BitsbeeHooksClient, N8nWebhookClient, OlostepClient


@dataclass
class LifecycleReport:
    """Complete end-to-end record of a single FlowShield workflow lifecycle run."""

    workflow_id: str
    run_result: WorkflowRunResult
    duplicate_blocked: bool
    failure: FailureRecord | None = None
    incident_id: str | None = None
    investigation: InvestigationOutcome | None = None
    simulation: CounterfactualReport | None = None
    recovery: RecoveryExecutionResult | None = None
    verification: VerificationResult | None = None
    predicted_risks: list[PredictedRisk] = None  # type: ignore[assignment]
    final_status: str = "UNKNOWN"

    def __post_init__(self) -> None:
        if self.predicted_risks is None:
            self.predicted_risks = []


class FlowShieldOrchestrator:
    """Coordinates execution, failure detection, AI investigation, recovery, rollback, and verification."""

    def __init__(
        self,
        db: DatabaseManager | None = None,
        *,
        force_disable_ai: bool = False,
        retry_delay_seconds: float | None = None,
        max_retries: int | None = None,
    ) -> None:
        self.db = db or DatabaseManager()
        self.workflow_engine = WorkflowEngine(self.db)
        self.detector = FailureDetector(self.db)
        self.analyzer = AIAnalyzer(self.db, force_disable_ai=force_disable_ai)
        self.recovery_engine = RecoveryEngine(
            self.db,
            self.workflow_engine,
            retry_delay_seconds=retry_delay_seconds,
            max_retries=max_retries,
        )
        self.rollback_manager = RollbackManager(self.db)
        self.verifier = RecoveryVerifier(self.db)
        self.fingerprinter = FailureFingerprinter(self.db)
        self.predictive_engine = PredictiveFailureEngine(self.db)
        self.simulator = CounterfactualSimulator(self.db)
        self.auth = AuthService(self.db)
        self.slack = SlackNotifier(self.db)
        self.olostep = OlostepClient(self.db)
        self.n8n = N8nWebhookClient(self.db)
        self.bitsbee = BitsbeeHooksClient(self.db)
        self.metrics = get_prometheus_telemetry()

    def run_order_workflow(
        self,
        payload: dict[str, Any],
        *,
        execution_mode: str = "SIMULATED",
        scenario_tag: str | None = None,
        is_eval: bool = False,
        injection: FailureInjection | None = None,
        auto_recover: bool = True,
        actor: AuthenticatedUser | None = None,
    ) -> LifecycleReport:
        """Execute a workflow and autonomously detect, investigate, recover, and verify on failure."""
        if actor is not None:
            self.auth.authorize(actor, "workflow:run")

        # Step 1: Pre-execution Predictive Risk Assessment (advisory; does not block execution)
        pre_risks = self.predictive_engine.assess_workflow(
            workflow_id="PRE-FLIGHT",
            payload=payload,
            persist=False,
        )

        run_res, duplicate_blocked = self.workflow_engine.start_workflow(
            payload,
            process_name="Order Processing",
            execution_mode=execution_mode,
            scenario_tag=scenario_tag,
            is_eval=is_eval,
            injection=injection,
        )
        workflow_id = run_res.workflow.workflow_id

        if not duplicate_blocked and pre_risks:
            for r in pre_risks:
                r.workflow_id = workflow_id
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

        if duplicate_blocked:
            failure = self.detector.detect_and_record(
                workflow_id=workflow_id,
                failed_step="receive_order",
                error_code="DUPLICATE_EXECUTION",
                error_details=run_res.error_message or "Duplicate execution attempt",
            )
            inc_id = self.db.create_incident(
                workflow_id=workflow_id,
                failure_id=failure.failure_id,
                title=f"Duplicate execution blocked on {workflow_id}",
                severity=failure.severity,
                category=failure.failure_category,
                description=failure.error_details,
                status="RESOLVED",
            )
            if not is_eval:
                self.metrics.observe_failure(category=failure.failure_category, severity=failure.severity)
                self.metrics.observe_workflow(status="DUPLICATE_BLOCKED", duration_ms=run_res.total_duration_ms)
            return LifecycleReport(
                workflow_id=workflow_id,
                run_result=run_res,
                duplicate_blocked=True,
                failure=failure,
                incident_id=inc_id,
                final_status="DUPLICATE_BLOCKED",
            )

        if run_res.succeeded:
            if not is_eval:
                self.metrics.observe_workflow(status="SUCCESS", duration_ms=run_res.total_duration_ms)
            return LifecycleReport(
                workflow_id=workflow_id,
                run_result=run_res,
                duplicate_blocked=False,
                predicted_risks=pre_risks,
                final_status="SUCCESS",
            )

        # Step 2-4: Detect & classify failure + open Incident
        failure = self.detector.detect_and_record(
            workflow_id=workflow_id,
            failed_step=run_res.failed_step or "unknown",
            error_code=run_res.error_code or "UNCLASSIFIED_ERROR",
            error_details=run_res.error_message or "Unknown step failure",
        )
        inc_id = self.db.create_incident(
            workflow_id=workflow_id,
            failure_id=failure.failure_id,
            title=f"{failure.failure_category} at {failure.failed_step}",
            severity=failure.severity,
            category=failure.failure_category,
            description=failure.error_details,
            status="INVESTIGATING",
        )
        if not is_eval:
            self.metrics.observe_failure(category=failure.failure_category, severity=failure.severity)

        # Step 5: AI Root-Cause Investigation (with grounded Pydantic validation & fallback)
        wf_row = self.db.get_workflow(workflow_id)
        step_history = self.db.get_steps(workflow_id)
        investigation = self.analyzer.investigate(
            failure=failure,
            payload=wf_row["payload"] if wf_row else payload,
            step_history=step_history,
            incident_id=inc_id,
        )

        if not auto_recover:
            if not is_eval:
                self.metrics.observe_workflow(status="FAILED", duration_ms=run_res.total_duration_ms)
            return LifecycleReport(
                workflow_id=workflow_id,
                run_result=run_res,
                duplicate_blocked=False,
                failure=failure,
                incident_id=inc_id,
                investigation=investigation,
                final_status="FAILED",
            )

        # Step 6: Counterfactual Recovery Simulation (read-only snapshot & strategy comparison)
        sim_payload = wf_row["payload"] if wf_row else payload
        simulation = self.simulator.simulate_and_record(
            workflow_id=workflow_id,
            failure=failure,
            payload=sim_payload,
            persist=(not is_eval),
        )

        # Step 7-8: Policy validation & controlled recovery execution (with stale-simulation check)
        t_rec_start = time.perf_counter()
        recovery = self.recovery_engine.recover(
            workflow_id=workflow_id,
            failure=failure,
            investigation=investigation.result,
            injection=injection,
            simulation_id=simulation.simulation_id if not is_eval else None,
            executed_by=actor.username if actor else "RecoveryEngine",
        )
        recovery_elapsed_ms = (time.perf_counter() - t_rec_start) * 1000.0

        # Step 9: Independent Business Outcome Verification
        verification = self.verifier.verify(
            workflow_id=workflow_id,
            recovery_result=recovery,
            recovery_elapsed_ms=recovery_elapsed_ms,
        )

        updated_wf = self.db.get_workflow(workflow_id)
        final_status = updated_wf["status"] if updated_wf else verification.outcome
        if not is_eval:
            self.metrics.observe_workflow(status=final_status, duration_ms=run_res.total_duration_ms)
            self.metrics.observe_recovery(
                strategy=recovery.selected_strategy,
                outcome=verification.outcome,
                duration_ms=recovery_elapsed_ms,
            )
            self._emit_notifications(
                workflow_id=workflow_id,
                failure=failure,
                investigation=investigation,
                recovery=recovery,
                verification=verification,
                final_status=final_status,
            )
        return LifecycleReport(
            workflow_id=workflow_id,
            run_result=run_res,
            duplicate_blocked=False,
            failure=failure,
            incident_id=inc_id,
            investigation=investigation,
            simulation=simulation,
            recovery=recovery,
            verification=verification,
            predicted_risks=pre_risks,
            final_status=final_status,
        )

    def manual_recover(
        self,
        *,
        workflow_id: str,
        actor: AuthenticatedUser | None = None,
    ) -> VerificationResult:
        """Manually trigger AI investigation (if missing) and controlled recovery for a failed workflow."""
        if actor is not None:
            self.auth.authorize(actor, "recovery:execute", workflow_id=workflow_id)
        wf = self.db.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow '{workflow_id}' not found")
        if wf["status"] in ("SUCCESS", "RECOVERED"):
            raise ValueError(f"Workflow '{workflow_id}' is already in terminal state '{wf['status']}'")
        failure_row = self.db.get_latest_failure(workflow_id)
        if not failure_row:
            raise ValueError(f"No failure record found for workflow '{workflow_id}'")

        failure = FailureRecord(
            failure_id=failure_row["failure_id"],
            workflow_id=failure_row["workflow_id"],
            failed_step=failure_row["failed_step"],
            failure_category=failure_row["failure_category"],
            severity=failure_row["severity"],
            error_code=failure_row["error_code"],
            error_details=failure_row["error_details"],
            signature=failure_row["signature"],
            timestamp=failure_row["timestamp"],
        )
        step_history = self.db.get_steps(workflow_id)
        inv_outcome = self.analyzer.investigate(
            failure=failure,
            payload=wf["payload"],
            step_history=step_history,
        )
        t0 = time.perf_counter()
        rec_res = self.recovery_engine.recover(
            workflow_id=workflow_id,
            failure=failure,
            investigation=inv_outcome.result,
            executed_by=actor.username if actor else "manual_operator",
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        ver = self.verifier.verify(
            workflow_id=workflow_id,
            recovery_result=rec_res,
            recovery_elapsed_ms=elapsed_ms,
        )
        self.slack.notify_recovery_status(
            workflow_id=workflow_id,
            strategy=rec_res.selected_strategy,
            outcome=ver.outcome,
            details=ver.details,
        )
        self._dispatch_sponsor_hooks(
            event_type="recovery_decision",
            payload={
                "workflow_id": workflow_id,
                "approval_id": approval_id,
                "approved": approved,
                "strategy": rec_res.selected_strategy,
                "verification_outcome": ver.outcome,
                "details": ver.details,
            },
        )
        return ver

    def _dispatch_sponsor_hooks(self, *, event_type: str, payload: dict[str, Any]) -> None:
        if self.n8n.is_configured:
            self.n8n.emit_event(event_type, payload)
        if self.bitsbee.is_configured:
            self.bitsbee.emit_event(event_type, payload)

    def rollback_workflow(
        self,
        *,
        workflow_id: str,
        reason: str,
        actor: AuthenticatedUser | None = None,
    ) -> RollbackResult:
        """Execute compensating rollback for a workflow with RBAC enforcement."""
        if actor is not None:
            self.auth.authorize(actor, "rollback:execute", workflow_id=workflow_id)
        return self.rollback_manager.rollback_workflow(
            workflow_id=workflow_id,
            reason=reason,
            executed_by=actor.username if actor else "RollbackManager",
        )

    def _emit_notifications(
        self,
        *,
        workflow_id: str,
        failure: FailureRecord,
        investigation: InvestigationOutcome,
        recovery: RecoveryExecutionResult,
        verification: VerificationResult,
        final_status: str,
    ) -> None:
        if failure.severity in ("HIGH", "CRITICAL"):
            self.db.create_notification_idempotent(
                workflow_id=workflow_id,
                dedupe_key=f"FAIL-{workflow_id}-{failure.failure_id}",
                severity="CRITICAL" if failure.severity == "CRITICAL" else "WARNING",
                category="FAILURE_DETECTED",
                title=f"{failure.failure_category} at {failure.failed_step}",
                message=failure.error_details,
            )
            self.slack.notify_failure(
                workflow_id=workflow_id,
                category=failure.failure_category,
                failed_step=failure.failed_step,
                error_details=failure.error_details,
            )

        self.slack.notify_investigation(
            workflow_id=workflow_id,
            root_cause=investigation.result.root_cause,
            recommended_action=investigation.result.recommended_action,
            confidence=investigation.result.confidence,
            source=investigation.analysis_source,
        )

        if recovery.requires_human_approval or final_status == "AWAITING_HUMAN":
            self.db.create_notification_idempotent(
                workflow_id=workflow_id,
                dedupe_key=f"APPROVAL-{workflow_id}-{recovery.approval_id or recovery.action_id}",
                severity="WARNING",
                category="PENDING_APPROVAL",
                title=f"Human approval required for {workflow_id}",
                message=recovery.policy_decision,
            )
            self.slack.notify_approval_required(
                workflow_id=workflow_id,
                approval_id=recovery.approval_id or recovery.action_id,
                strategy=recovery.selected_strategy,
                reason=recovery.policy_decision,
            )
        if verification.outcome in ("RECOVERY_FAILED", "MAX_RETRIES_REACHED"):
            self.db.create_notification_idempotent(
                workflow_id=workflow_id,
                dedupe_key=f"VERIFY-FAIL-{workflow_id}-{verification.verification_id}",
                severity="CRITICAL",
                category="RECOVERY_BLOCKED",
                title=f"Recovery halted ({verification.outcome}) on {workflow_id}",
                message=verification.details,
            )
        self.slack.notify_recovery_status(
            workflow_id=workflow_id,
            strategy=recovery.selected_strategy,
            outcome=verification.outcome,
            details=verification.details,
        )
        self._dispatch_sponsor_hooks(
            event_type="workflow_incident_lifecycle",
            payload={
                "workflow_id": workflow_id,
                "failure_category": failure.failure_category,
                "severity": failure.severity,
                "failed_step": failure.failed_step,
                "root_cause": investigation.result.root_cause,
                "recommended_action": investigation.result.recommended_action,
                "confidence": investigation.result.confidence,
                "selected_strategy": recovery.selected_strategy,
                "verification_outcome": verification.outcome,
                "final_status": final_status,
                "requires_human_approval": recovery.requires_human_approval,
            },
        )

    def run_visual_workflow(
        self,
        defn: VisualWorkflowDefinition,
        payload: dict[str, Any],
        *,
        injection: FailureInjection | None = None,
        actor: AuthenticatedUser | None = None,
    ) -> LifecycleReport:
        """Validate a visual workflow definition, compile its step plan, and execute it via WorkflowEngine."""
        if actor is not None:
            self.auth.authorize(actor, "workflow:run")
        ordered_steps = compile_execution_order(defn)
        enriched_payload = dict(payload)
        enriched_payload["visual_workflow_name"] = defn.name
        enriched_payload["compiled_steps"] = ordered_steps
        return self.run_order_workflow(
            enriched_payload,
            execution_mode="SIMULATED",
            scenario_tag=f"visual:{defn.name}",
            injection=injection,
            actor=actor,
        )

    def submit_human_decision(
        self,
        *,
        approval_id: str,
        approved: bool,
        reviewer: str,
        reviewer_notes: str,
        corrected_input: dict[str, Any] | None = None,
        warehouse_override: str | None = None,
        actor: AuthenticatedUser | None = None,
    ) -> VerificationResult:
        """Apply human approval/rejection and run recovery verification."""
        if actor is not None:
            approval_row = self.db.get_human_approval(approval_id)
            self.auth.authorize(
                actor,
                "recovery:approve",
                workflow_id=approval_row["workflow_id"] if approval_row else None,
            )
        t0 = time.perf_counter()
        rec_res = self.recovery_engine.resolve_human_approval(
            approval_id=approval_id,
            approved=approved,
            reviewer=reviewer,
            reviewer_notes=reviewer_notes,
            corrected_input=corrected_input,
            warehouse_override=warehouse_override,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        approval = self.db.get_human_approval(approval_id)
        assert approval is not None
        ver = self.verifier.verify(
            workflow_id=approval["workflow_id"],
            recovery_result=rec_res,
            recovery_elapsed_ms=elapsed_ms,
        )
        self.slack.notify_recovery_status(
            workflow_id=approval["workflow_id"],
            strategy=rec_res.selected_strategy,
            outcome=ver.outcome,
            details=ver.details,
        )
        return ver

    def run_signature_demo(self, *, recoverable: bool = True) -> LifecycleReport:
        """
        Signature Demo: Customer orders 3 laptops ($3,897 <= $5,000 threshold);
        inventory service fails during reservation.
        Set recoverable=True for transient outage recovery, or False for persistent outage -> escalation.
        """
        order_id = new_id("ORD-DEMO")
        payload = {
            "order_id": order_id,
            "idempotency_key": f"DEMO-{order_id}",
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
            "sku": "LAPTOP-PRO-15",
            "quantity": 3,
        }
        injection = FailureInjection(
            target_step="reserve_inventory",
            error_code="SERVICE_UNAVAILABLE",
            error_message="Inventory reservation microservice returned HTTP 503 Service Unavailable",
            fail_until_attempt=1 if recoverable else 99,
        )
        tag = "signature_demo_recovered" if recoverable else "signature_demo_unrecoverable"
        return self.run_order_workflow(
            payload,
            execution_mode="SIMULATED",
            scenario_tag=tag,
            injection=injection,
        )

    def run_demo_suite(self) -> list[LifecycleReport]:
        """Seed a multi-scenario live demo suite showcasing all FlowShield capabilities."""
        reports: list[LifecycleReport] = []

        # 1. Healthy order
        ord1 = new_id("ORD")
        reports.append(
            self.run_order_workflow(
                {
                    "order_id": ord1,
                    "idempotency_key": f"KEY-{ord1}",
                    "customer_id": "CUST-1002",
                    "customer_email": "bob.martinez@northstar.io",
                    "shipping_address": "220 Harbor Way, Seattle, WA 98101",
                    "sku": "MONITOR-4K-27",
                    "quantity": 2,
                },
                scenario_tag="healthy_order",
            )
        )

        # 2. Signature recoverable transient inventory service failure
        reports.append(self.run_signature_demo(recoverable=True))

        # 3. Repeated failure pattern (same reserve_inventory 503 outage)
        ord3 = new_id("ORD")
        reports.append(
            self.run_order_workflow(
                {
                    "order_id": ord3,
                    "idempotency_key": f"KEY-{ord3}",
                    "customer_id": "CUST-1003",
                    "customer_email": "clara.chen@vertexlabs.ai",
                    "shipping_address": "88 Innovation Dr, Boston, MA 02110",
                    "sku": "LAPTOP-AIR-13",
                    "quantity": 2,
                },
                scenario_tag="repeated_inventory_outage",
                injection=FailureInjection(
                    target_step="reserve_inventory",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Inventory reservation microservice returned HTTP 503 Service Unavailable",
                    fail_until_attempt=1,
                ),
            )
        )

        # 4. Safe automatic input normalization
        ord4 = new_id("ORD")
        reports.append(
            self.run_order_workflow(
                {
                    "order_id": ord4,
                    "idempotency_key": f"KEY-{ord4}",
                    "customer_id": "CUST-1001",
                    "customer_email": "  ALICE.JOHNSON@ACME-CORP.COM  ",
                    "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
                    "sku": "dock-usbc-pro",
                    "quantity": 3,
                },
                scenario_tag="safe_input_normalization",
            )
        )

        # 5. Missing customer email -> AWAITING_HUMAN
        ord5 = new_id("ORD")
        reports.append(
            self.run_order_workflow(
                {
                    "order_id": ord5,
                    "idempotency_key": f"KEY-{ord5}",
                    "customer_id": "CUST-1003",
                    "customer_email": "",
                    "shipping_address": "88 Innovation Dr, Boston, MA 02110",
                    "sku": "MONITOR-4K-27",
                    "quantity": 1,
                },
                scenario_tag="missing_customer_email",
            )
        )

        # 6. Permanent inventory shortage -> ESCALATED / AWAITING_HUMAN
        ord6 = new_id("ORD")
        reports.append(
            self.run_order_workflow(
                {
                    "order_id": ord6,
                    "idempotency_key": f"KEY-{ord6}",
                    "customer_id": "CUST-1004",
                    "customer_email": "david.patel@nimbus.co",
                    "shipping_address": "14 Cloud Ave, San Jose, CA 95113",
                    "sku": "SERVER-RACK-G4",
                    "quantity": 10,
                },
                scenario_tag="permanent_inventory_shortage",
            )
        )

        return reports
