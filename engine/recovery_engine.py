"""Intelligent Recovery Engine with safety policy enforcement, retry jitter, circuit breaker, DB reconnection, and rollback."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ai.schemas import InvestigationResult
from config import SUPPORTED_CURRENCIES, get_settings
from database import DatabaseManager, new_id
from engine.circuit_breaker import CircuitBreakerManager
from engine.failure_detector import FailureRecord
from engine.retry_manager import RetryLoopGuardError, RetryManager
from engine.rollback_manager import RollbackManager
from engine.workflow import FailureInjection, WorkflowEngine

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ALLOWED_APPROVAL_CORRECTION_FIELDS = frozenset({"customer_email", "shipping_address"})
TRANSIENT_CATEGORIES = frozenset(
    {
        "TEMPORARY_SERVICE_FAILURE",
        "API_TIMEOUT",
        "DB_CONNECTION_FAILURE",
        "NETWORK_FAILURE",
    }
)


@dataclass
class PolicyDecision:
    """Result of validating a proposed recovery action against safety policies."""

    approved_strategy: str
    requires_human_approval: bool
    policy_note: str
    allowed: bool = True


@dataclass
class RecoveryExecutionResult:
    """Structured outcome of executing a recovery strategy."""

    action_id: str
    selected_strategy: str
    execution_status: str  # EXECUTED_SUCCESS | EXECUTED_FAILED | MAX_RETRIES_REACHED | AWAITING_HUMAN | REJECTED | TIMED_OUT
    retry_count: int
    reason: str
    policy_decision: str
    before_state: dict[str, Any]
    after_state: dict[str, Any]
    requires_human_approval: bool
    approval_id: str | None = None
    rollback_triggered: bool = False


class SafetyPolicyValidator:
    """Enforces deterministic safety rules before any recovery action executes."""

    @staticmethod
    def validate_currency_and_value(
        payload: dict[str, Any],
        inventory_snapshot: dict[str, Any] | None = None,
        *,
        require_explicit_currency: bool = False,
    ) -> tuple[bool, float, str, str]:
        """
        Validate explicit currency and compute order value in threshold currency.
        Returns (currency_ok, order_value, currency_code, note).
        """
        settings = get_settings()
        threshold_ccy = settings.high_value_threshold_currency
        catalog_ccy = (
            str(inventory_snapshot.get("currency", threshold_ccy)).strip().upper()
            if inventory_snapshot
            else threshold_ccy
        )

        has_ccy_key = "currency" in payload
        raw_ccy = payload.get("currency")
        if has_ccy_key or require_explicit_currency:
            if not isinstance(raw_ccy, str) or not raw_ccy.strip():
                return False, 0.0, "MISSING", "Missing or empty currency code; escalated for human review."
            ccy = raw_ccy.strip().upper()
            if ccy not in SUPPORTED_CURRENCIES:
                return False, 0.0, ccy, f"Invalid/unsupported currency '{ccy}'; escalated for human review."
            if ccy != catalog_ccy or ccy != threshold_ccy:
                return (
                    False,
                    0.0,
                    ccy,
                    f"Mixed currency '{ccy}' vs catalog/threshold '{catalog_ccy}/{threshold_ccy}'; escalated.",
                )
        else:
            ccy = catalog_ccy

        qty = payload.get("quantity")
        order_value = 0.0
        if inventory_snapshot and isinstance(qty, int) and not isinstance(qty, bool) and qty > 0:
            order_value = float(inventory_snapshot.get("unit_price", 0.0)) * qty
        elif isinstance(payload.get("total_amount"), (int, float)):
            order_value = float(payload["total_amount"])

        return True, order_value, ccy, "Currency validated"

    def validate(
        self,
        *,
        failure: FailureRecord,
        investigation: InvestigationResult,
        payload: dict[str, Any],
        inventory_snapshot: dict[str, Any] | None = None,
    ) -> PolicyDecision:
        cat = failure.failure_category
        rec = investigation.recommended_action
        settings = get_settings()

        # Rule 0a: Currency safety check (missing/invalid/mixed -> escalate)
        ccy_ok, order_value, order_ccy, ccy_note = self.validate_currency_and_value(
            payload, inventory_snapshot
        )
        if not ccy_ok:
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note=ccy_note,
            )

        # Rule 0b: High-value order protection applies to EVERY automatic recovery strategy
        if order_value > settings.high_value_threshold:
            safe_strategy = rec if rec in ("RETRY", "CORRECT_INPUT", "FALLBACK") else "ESCALATE"
            return PolicyDecision(
                approved_strategy=safe_strategy,
                requires_human_approval=True,
                policy_note=(
                    f"High-value order ({order_ccy} {order_value:,.2f} > "
                    f"{settings.high_value_threshold_currency} {settings.high_value_threshold:,.2f}) "
                    f"requires human approval before executing {safe_strategy}."
                ),
            )

        # Rule 1: Never auto-retry permanent, unknown, duplicate, missing info, or invalid input failures
        if rec == "RETRY" and (
            cat not in TRANSIENT_CATEGORIES
            or investigation.failure_type in ("PERMANENT", "UNKNOWN")
        ):
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note=f"Policy blocked RETRY for {cat}/{investigation.failure_type}; escalated to human.",
            )

        # Rule 2: Missing information, duplicate risks, or permanent rules ALWAYS require human escalation
        if cat in (
            "MISSING_INFORMATION",
            "DUPLICATE_EXECUTION",
            "DUPLICATE_PAYMENT_RISK",
            "PERMANENT_BUSINESS_RULE",
            "RECOVERY_TIMEOUT",
        ):
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note=f"Policy requires human review for {cat}.",
            )

        # Rule 3: Safe input correction only allowed for deterministic whitespace/case formatting
        if rec == "CORRECT_INPUT" or cat == "INVALID_INPUT":
            if failure.error_code in ("INVALID_SKU_FORMAT", "INVALID_EMAIL_FORMAT"):
                email_cleaned = str(payload.get("customer_email") or "").strip().lower()
                if failure.error_code == "INVALID_EMAIL_FORMAT" and not EMAIL_REGEX.match(email_cleaned):
                    return PolicyDecision(
                        approved_strategy="ESCALATE",
                        requires_human_approval=True,
                        policy_note="Email remains malformed after safe trimming; human input required.",
                    )
                return PolicyDecision(
                    approved_strategy="CORRECT_INPUT",
                    requires_human_approval=False,
                    policy_note="Policy approved deterministic whitespace/case normalization.",
                )
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note=f"Policy prohibits guessing correction for {failure.error_code}; escalated.",
            )

        # Rule 4: Fallback only allowed if same-SKU backup warehouse or backup service is authorized
        if rec == "FALLBACK":
            if cat == "INVENTORY_SHORTAGE":
                qty = payload.get("quantity", 0)
                if inventory_snapshot and isinstance(qty, int) and inventory_snapshot.get("backup_stock", 0) >= qty:
                    unit_price = float(inventory_snapshot.get("unit_price", 0.0))
                    if unit_price * qty > settings.high_value_threshold:
                        return PolicyDecision(
                            approved_strategy="FALLBACK",
                            requires_human_approval=True,
                            policy_note="Backup warehouse fallback requires human approval for high-value order.",
                        )
                    return PolicyDecision(
                        approved_strategy="FALLBACK",
                        requires_human_approval=False,
                        policy_note="Policy approved authorized backup warehouse fulfillment for identical SKU.",
                    )
                return PolicyDecision(
                    approved_strategy="ESCALATE",
                    requires_human_approval=True,
                    policy_note="Backup warehouse also lacks sufficient stock; escalated to human.",
                )
            if cat in TRANSIENT_CATEGORIES:
                return PolicyDecision(
                    approved_strategy="FALLBACK",
                    requires_human_approval=False,
                    policy_note="Policy approved secondary service endpoint fallback.",
                )
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note=f"Policy disallowed fallback for category {cat}; escalated.",
            )

        # Rule 5: Low AI confidence requires human approval unless deterministic transient retry
        if investigation.confidence < settings.min_ai_confidence and cat not in TRANSIENT_CATEGORIES:
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note=f"AI confidence ({investigation.confidence:.2f}) below threshold; escalated.",
            )

        # Rule 6: Respect AI's human approval flag for non-transient cases
        if investigation.requires_human_approval and rec != "RETRY":
            return PolicyDecision(
                approved_strategy="ESCALATE",
                requires_human_approval=True,
                policy_note="Policy enforced human approval flag from investigation.",
            )

        return PolicyDecision(
            approved_strategy=rec,
            requires_human_approval=False,
            policy_note="Policy validated recovery action.",
        )


class RecoveryEngine:
    """Executes validated recovery strategies with jittered retries, circuit breakers, DB reconnect, and rollback."""

    def __init__(
        self,
        db: DatabaseManager,
        workflow_engine: WorkflowEngine,
        *,
        retry_delay_seconds: float | None = None,
        max_retries: int | None = None,
        recovery_timeout_seconds: float | None = None,
    ) -> None:
        self.db = db
        self.workflow_engine = workflow_engine
        settings = get_settings()
        self.retry_delay_seconds = (
            settings.retry_delay_seconds if retry_delay_seconds is None else retry_delay_seconds
        )
        self.max_backoff_seconds = settings.max_backoff_seconds
        self.max_retries = settings.max_retries if max_retries is None else max_retries
        self.recovery_timeout_seconds = (
            settings.recovery_timeout_seconds
            if recovery_timeout_seconds is None
            else recovery_timeout_seconds
        )
        self.retry_manager = RetryManager(
            max_retries=self.max_retries,
            base_delay_seconds=self.retry_delay_seconds,
            max_backoff_seconds=self.max_backoff_seconds,
            jitter_ratio=settings.retry_jitter_ratio,
        )
        self.circuit_breaker = CircuitBreakerManager(db)
        self.rollback_manager = RollbackManager(db)
        self.policy = SafetyPolicyValidator()

    def recover(
        self,
        *,
        workflow_id: str,
        failure: FailureRecord,
        investigation: InvestigationResult,
        injection: FailureInjection | None = None,
        simulation_id: str | None = None,
        executed_by: str = "RecoveryEngine",
    ) -> RecoveryExecutionResult:
        """Select, policy-check, and execute a recovery strategy (idempotent per failure)."""
        if simulation_id:
            from engine.counterfactual import CounterfactualSimulator

            fresh, stale_msg = CounterfactualSimulator(self.db).validate_simulation_freshness(simulation_id)
            if not fresh:
                self.db.record_audit_event(
                    workflow_id=workflow_id,
                    event_type="STALE_SIMULATION_REJECTED",
                    category="RECOVERY",
                    actor="RecoveryEngine",
                    summary=stale_msg,
                    details={"simulation_id": simulation_id},
                )
                raise ValueError(stale_msg)

        existing_action = self.db.get_recovery_action_by_failure(failure.failure_id)
        if existing_action:
            return RecoveryExecutionResult(
                action_id=existing_action["action_id"],
                selected_strategy=existing_action["selected_strategy"],
                execution_status=existing_action["execution_status"],
                retry_count=existing_action["retry_count"],
                reason=existing_action["reason"],
                policy_decision=f"Idempotent reuse: {existing_action['policy_decision']}",
                before_state=existing_action.get("before_state", {}),
                after_state=existing_action.get("after_state", {}),
                requires_human_approval=existing_action["execution_status"] == "AWAITING_HUMAN",
            )

        wf = self.db.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow {workflow_id} not found")

        payload: dict[str, Any] = dict(wf["payload"])
        sku = str(payload.get("sku", "")).strip().upper()
        inventory_snapshot = self.db.get_inventory_item(sku) if sku else None

        decision = self.policy.validate(
            failure=failure,
            investigation=investigation,
            payload=payload,
            inventory_snapshot=inventory_snapshot,
        )
        strategy = decision.approved_strategy
        action_id = new_id("ACT")
        before_state = {
            "workflow_status": wf["status"],
            "failed_step": wf["failed_step"],
            "payload": payload,
            "reservations": len(self.db.get_reservations_for_workflow(workflow_id)),
            "invoices": len(self.db.get_invoices_for_workflow(workflow_id)),
        }

        # Circuit breaker check on target service step
        service_name = failure.failed_step
        if strategy == "RETRY" and not decision.requires_human_approval:
            if not self.circuit_breaker.allow_request(service_name):
                cb_state = self.circuit_breaker.get_status(service_name)
                self.db.record_audit_event(
                    workflow_id=workflow_id,
                    event_type="CIRCUIT_BREAKER_BLOCKED",
                    category="RECOVERY",
                    actor="CircuitBreaker",
                    summary=f"Circuit breaker OPEN for '{service_name}' (failures={cb_state.failure_count}); escalating instead of retrying.",
                    details={"service_name": service_name, "state": cb_state.state},
                )
                strategy = "ESCALATE"
                decision = PolicyDecision(
                    approved_strategy="ESCALATE",
                    requires_human_approval=True,
                    policy_note=f"Circuit breaker is OPEN for '{service_name}'; escalated to prevent cascading failures.",
                )

        if decision.requires_human_approval or strategy == "ESCALATE":
            approval_id = new_id("APR")
            proposed_details = (
                f"Strategy={strategy} | Root cause: {investigation.root_cause} | "
                f"Policy: {decision.policy_note}"
            )
            self.db.update_workflow(workflow_id, status="AWAITING_HUMAN", recovery_status="AWAITING_HUMAN")
            self.db.record_recovery_action(
                action_id=action_id,
                workflow_id=workflow_id,
                failure_id=failure.failure_id,
                selected_strategy=strategy,
                reason=investigation.reason,
                execution_status="AWAITING_HUMAN",
                retry_count=0,
                before_state=before_state,
                after_state={"workflow_status": "AWAITING_HUMAN", "approval_id": approval_id},
                idempotency_key=f"REC-{workflow_id}-{failure.failure_id}",
                policy_decision=decision.policy_note,
                executed_by=executed_by,
            )
            self.db.create_human_approval(
                approval_id=approval_id,
                workflow_id=workflow_id,
                action_id=action_id,
                failure_id=failure.failure_id,
                proposed_strategy=strategy,
                proposed_details=proposed_details,
                requested_by=executed_by,
            )
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="HUMAN_ESCALATION_CREATED",
                category="APPROVAL",
                actor=executed_by,
                summary=f"Escalated workflow for human review ({strategy}): {decision.policy_note}",
                details={"action_id": action_id, "approval_id": approval_id},
            )
            return RecoveryExecutionResult(
                action_id=action_id,
                selected_strategy=strategy,
                execution_status="AWAITING_HUMAN",
                retry_count=0,
                reason=investigation.reason,
                policy_decision=decision.policy_note,
                before_state=before_state,
                after_state={"workflow_status": "AWAITING_HUMAN", "approval_id": approval_id},
                requires_human_approval=True,
                approval_id=approval_id,
            )

        # Automatic DB reconnection check if DB connection failure
        if failure.failure_category == "DB_CONNECTION_FAILURE":
            reconnect_res = self.db.connect_with_retry(max_attempts=3, delay_seconds=0.02)
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="DB_RECONNECTION_ATTEMPT",
                category="RECOVERY",
                actor="RecoveryEngine",
                summary=f"Database reconnection check: connected={reconnect_res['connected']} (attempts={reconnect_res['attempts']})",
                details=reconnect_res,
            )

        if strategy == "RETRY":
            return self._execute_retry(
                action_id=action_id,
                workflow_id=workflow_id,
                failure=failure,
                payload=payload,
                reason=investigation.reason,
                policy_note=decision.policy_note,
                before_state=before_state,
                injection=injection,
                executed_by=executed_by,
            )

        if strategy == "CORRECT_INPUT":
            return self._execute_correct_input(
                action_id=action_id,
                workflow_id=workflow_id,
                failure=failure,
                payload=payload,
                reason=investigation.reason,
                policy_note=decision.policy_note,
                before_state=before_state,
                injection=injection,
                executed_by=executed_by,
            )

        if strategy == "FALLBACK":
            return self._execute_fallback(
                action_id=action_id,
                workflow_id=workflow_id,
                failure=failure,
                payload=payload,
                reason=investigation.reason,
                policy_note=decision.policy_note,
                before_state=before_state,
                injection=injection,
                executed_by=executed_by,
            )

        raise ValueError(f"Unsupported recovery strategy: {strategy}")

    def _execute_retry(
        self,
        *,
        action_id: str,
        workflow_id: str,
        failure: FailureRecord,
        payload: dict[str, Any],
        reason: str,
        policy_note: str,
        before_state: dict[str, Any],
        injection: FailureInjection | None,
        executed_by: str,
    ) -> RecoveryExecutionResult:
        retry_count = 0
        last_error = failure.error_details
        succeeded = False
        timed_out = False
        t_start = time.perf_counter()
        loop_key = f"{workflow_id}:{failure.failure_id}:{failure.failed_step}"
        self.retry_manager.reset_key(loop_key)

        for retry_idx in range(1, self.max_retries + 1):
            elapsed = time.perf_counter() - t_start
            if self.recovery_timeout_seconds > 0 and elapsed >= self.recovery_timeout_seconds:
                timed_out = True
                last_error = f"Recovery exceeded timeout of {self.recovery_timeout_seconds:.1f}s"
                break

            try:
                self.retry_manager.register_attempt(loop_key)
            except RetryLoopGuardError as exc:
                last_error = str(exc)
                break

            retry_count = retry_idx
            attempt_number = retry_idx + 1
            delay = self.retry_manager.compute_delay(retry_idx)
            if delay > 0:
                time.sleep(delay)

            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="RECOVERY_RETRY_ATTEMPT",
                category="RECOVERY",
                actor=executed_by,
                summary=f"Retry {retry_idx}/{self.max_retries} from step '{failure.failed_step}' (backoff={delay:.3f}s)",
                details={"action_id": action_id, "attempt_number": attempt_number, "delay_seconds": delay},
            )
            exec_id = self.db.record_workflow_execution(
                workflow_id=workflow_id,
                attempt_number=attempt_number,
                execution_mode="RECOVERY_RETRY",
                status="RUNNING",
                triggered_by=executed_by,
            )
            run_res = self.workflow_engine.execute_steps(
                workflow_id=workflow_id,
                payload=payload,
                start_from_step=failure.failed_step,
                attempt_number=attempt_number,
                injection=injection,
            )
            self.db.complete_workflow_execution(
                exec_id,
                status="SUCCESS" if run_res.succeeded else "FAILED",
                duration_ms=run_res.total_duration_ms,
                error_code=run_res.error_code,
                error_message=run_res.error_message,
            )
            if run_res.succeeded:
                succeeded = True
                break
            last_error = run_res.error_message or last_error

        elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        if succeeded:
            self.circuit_breaker.record_success(failure.failed_step)
            exec_status = "EXECUTED_SUCCESS"
        else:
            cb_status = self.circuit_breaker.record_failure(failure.failed_step)
            exec_status = "EXECUTED_FAILED" if timed_out else "MAX_RETRIES_REACHED"
            if cb_status.state == "OPEN":
                self.db.record_audit_event(
                    workflow_id=workflow_id,
                    event_type="CIRCUIT_BREAKER_OPENED",
                    category="RECOVERY",
                    actor="CircuitBreaker",
                    summary=f"Circuit breaker OPENED for '{failure.failed_step}' after {cb_status.failure_count} consecutive failures",
                    details={"service_name": failure.failed_step, "failure_count": cb_status.failure_count},
                )

        rollback_triggered = False
        if not succeeded:
            # Compensate any partial mutations if downstream step partially mutated before timeout/exhaustion
            res_cnt = len(self.db.get_reservations_for_workflow(workflow_id))
            inv_cnt = len(self.db.get_invoices_for_workflow(workflow_id))
            if (res_cnt > 0 or inv_cnt > 0) and (
                res_cnt != inv_cnt or before_state.get("reservations", 0) < res_cnt
            ):
                self.rollback_manager.rollback_workflow(
                    workflow_id=workflow_id,
                    action_id=action_id,
                    reason=f"Partial side effects compensated after {exec_status}: {last_error}",
                    mark_workflow_rolled_back=False,
                )
                rollback_triggered = True

        after_state = {
            "workflow_status": "RECOVERED_CANDIDATE" if succeeded else exec_status,
            "retries_used": retry_count,
            "last_error": None if succeeded else last_error,
            "reservations": len(self.db.get_reservations_for_workflow(workflow_id)),
            "invoices": len(self.db.get_invoices_for_workflow(workflow_id)),
            "rollback_triggered": rollback_triggered,
        }
        if not succeeded:
            self.db.update_workflow(
                workflow_id,
                status="RECOVERY_FAILED" if timed_out else "MAX_RETRIES_REACHED",
                recovery_status="TIMED_OUT" if timed_out else "MAX_RETRIES_REACHED",
            )
        else:
            self.db.update_workflow(workflow_id, recovery_status="RETRY_EXECUTED")

        self.db.record_recovery_action(
            action_id=action_id,
            workflow_id=workflow_id,
            failure_id=failure.failure_id,
            selected_strategy="RETRY",
            reason=reason,
            execution_status=exec_status,
            retry_count=retry_count,
            before_state=before_state,
            after_state=after_state,
            idempotency_key=f"RETRY-{workflow_id}-{failure.failure_id}",
            policy_decision=policy_note,
            rollback_status="COMPLETED" if rollback_triggered else "NONE",
            timeout_ms=elapsed_ms,
            executed_by=executed_by,
        )
        return RecoveryExecutionResult(
            action_id=action_id,
            selected_strategy="RETRY",
            execution_status=exec_status,
            retry_count=retry_count,
            reason=reason,
            policy_decision=policy_note,
            before_state=before_state,
            after_state=after_state,
            requires_human_approval=False,
            rollback_triggered=rollback_triggered,
        )

    def _execute_correct_input(
        self,
        *,
        action_id: str,
        workflow_id: str,
        failure: FailureRecord,
        payload: dict[str, Any],
        reason: str,
        policy_note: str,
        before_state: dict[str, Any],
        injection: FailureInjection | None,
        executed_by: str,
    ) -> RecoveryExecutionResult:
        t_start = time.perf_counter()
        corrected = dict(payload)
        if "sku" in corrected and isinstance(corrected["sku"], str):
            corrected["sku"] = corrected["sku"].strip().upper()
        if "customer_email" in corrected and isinstance(corrected["customer_email"], str):
            corrected["customer_email"] = corrected["customer_email"].strip().lower()
        if "shipping_address" in corrected and isinstance(corrected["shipping_address"], str):
            corrected["shipping_address"] = corrected["shipping_address"].strip()

        self.db.update_workflow(workflow_id, payload=corrected, recovery_status="INPUT_CORRECTED")
        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="SAFE_INPUT_CORRECTED",
            category="RECOVERY",
            actor=executed_by,
            summary=f"Applied safe deterministic input normalization at '{failure.failed_step}'",
            details={"before": payload, "after": corrected},
        )
        run_res = self.workflow_engine.execute_steps(
            workflow_id=workflow_id,
            payload=corrected,
            start_from_step=failure.failed_step,
            attempt_number=2,
            injection=injection,
        )
        exec_status = "EXECUTED_SUCCESS" if run_res.succeeded else "EXECUTED_FAILED"
        after_state = {
            "workflow_status": run_res.workflow.status,
            "corrected_payload": corrected,
            "error": run_res.error_message,
        }
        self.db.record_recovery_action(
            action_id=action_id,
            workflow_id=workflow_id,
            failure_id=failure.failure_id,
            selected_strategy="CORRECT_INPUT",
            reason=reason,
            execution_status=exec_status,
            retry_count=1,
            before_state=before_state,
            after_state=after_state,
            idempotency_key=f"CORR-{workflow_id}-{failure.failure_id}",
            policy_decision=policy_note,
            timeout_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
            executed_by=executed_by,
        )
        return RecoveryExecutionResult(
            action_id=action_id,
            selected_strategy="CORRECT_INPUT",
            execution_status=exec_status,
            retry_count=1,
            reason=reason,
            policy_decision=policy_note,
            before_state=before_state,
            after_state=after_state,
            requires_human_approval=False,
        )

    def _execute_fallback(
        self,
        *,
        action_id: str,
        workflow_id: str,
        failure: FailureRecord,
        payload: dict[str, Any],
        reason: str,
        policy_note: str,
        before_state: dict[str, Any],
        injection: FailureInjection | None,
        executed_by: str,
    ) -> RecoveryExecutionResult:
        t_start = time.perf_counter()
        self.db.update_workflow(workflow_id, recovery_status="FALLBACK_EXECUTED")
        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="FALLBACK_SELECTED",
            category="RECOVERY",
            actor=executed_by,
            summary=f"Switched to authorized BACKUP warehouse/provider for '{failure.failed_step}': {reason}",
            details={"sku": payload.get("sku"), "quantity": payload.get("quantity"), "warehouse": "BACKUP"},
        )
        run_res = self.workflow_engine.execute_steps(
            workflow_id=workflow_id,
            payload=payload,
            start_from_step=failure.failed_step,
            attempt_number=2,
            injection=injection,
            warehouse="BACKUP",
            bypass_primary_outage_via_fallback=True,
        )
        exec_status = "EXECUTED_SUCCESS" if run_res.succeeded else "EXECUTED_FAILED"
        if run_res.succeeded:
            self.circuit_breaker.record_success(failure.failed_step)
        after_state = {
            "workflow_status": run_res.workflow.status,
            "warehouse": "BACKUP",
            "reservations": len(self.db.get_reservations_for_workflow(workflow_id)),
            "error": run_res.error_message,
        }
        self.db.record_recovery_action(
            action_id=action_id,
            workflow_id=workflow_id,
            failure_id=failure.failure_id,
            selected_strategy="FALLBACK",
            reason=reason,
            execution_status=exec_status,
            retry_count=1,
            before_state=before_state,
            after_state=after_state,
            idempotency_key=f"FBK-{workflow_id}-{failure.failure_id}",
            policy_decision=policy_note,
            timeout_ms=round((time.perf_counter() - t_start) * 1000.0, 2),
            executed_by=executed_by,
        )
        return RecoveryExecutionResult(
            action_id=action_id,
            selected_strategy="FALLBACK",
            execution_status=exec_status,
            retry_count=1,
            reason=reason,
            policy_decision=policy_note,
            before_state=before_state,
            after_state=after_state,
            requires_human_approval=False,
        )

    def resolve_human_approval(
        self,
        *,
        approval_id: str,
        approved: bool,
        reviewer: str,
        reviewer_notes: str,
        corrected_input: dict[str, Any] | None = None,
        warehouse_override: str | None = None,
    ) -> RecoveryExecutionResult:
        """
        Atomically consume a single-use human approval, validate allow-listed corrections,
        revalidate business state & safety policies, and execute recovery if safe.
        """
        approval = self.db.get_human_approval(approval_id)
        if not approval:
            raise ValueError(f"Human approval {approval_id} not found")
        if approval["status"] != "PENDING":
            raise ValueError(f"Approval {approval_id} already decided ({approval['status']})")
        if approval.get("expires_at"):
            expires_dt = datetime.fromisoformat(approval["expires_at"])
            if datetime.now(timezone.utc) > expires_dt:
                self.db.consume_human_approval(
                    approval_id, "EXPIRED", "System", "Approval TTL expired before human decision"
                )
                self.db.record_audit_event(
                    workflow_id=approval["workflow_id"],
                    event_type="HUMAN_APPROVAL_EXPIRED",
                    category="APPROVAL",
                    actor="RecoveryEngine",
                    summary=f"Approval {approval_id} expired at {approval['expires_at']}",
                    details={"approval_id": approval_id},
                )
                raise ValueError(f"Approval {approval_id} has expired")

        sanitized_corrections: dict[str, str] = {}
        if approved and corrected_input:
            disallowed = set(corrected_input.keys()) - ALLOWED_APPROVAL_CORRECTION_FIELDS
            if disallowed:
                raise ValueError(
                    f"Disallowed correction field(s): {', '.join(sorted(disallowed))}. "
                    f"Allowed fields: {', '.join(sorted(ALLOWED_APPROVAL_CORRECTION_FIELDS))}."
                )
            if "customer_email" in corrected_input and corrected_input["customer_email"] is not None:
                email_val = str(corrected_input["customer_email"]).strip().lower()
                if not EMAIL_REGEX.match(email_val):
                    raise ValueError(f"Corrected customer_email '{email_val}' is invalid")
                sanitized_corrections["customer_email"] = email_val
            if "shipping_address" in corrected_input and corrected_input["shipping_address"] is not None:
                addr_val = str(corrected_input["shipping_address"]).strip()
                if not addr_val:
                    raise ValueError("Corrected shipping_address cannot be empty")
                sanitized_corrections["shipping_address"] = addr_val

        target_status = "APPROVED" if approved else "REJECTED"
        consumed = self.db.consume_human_approval(
            approval_id,
            target_status,
            reviewer,
            reviewer_notes,
            sanitized_corrections or None,
        )
        if not consumed:
            raise ValueError(f"Approval {approval_id} was already consumed concurrently")

        workflow_id = approval["workflow_id"]
        wf = self.db.get_workflow(workflow_id)
        failure_row = self.db.get_latest_failure(workflow_id)
        if not wf or not failure_row:
            raise ValueError(f"Workflow or failure record missing for {workflow_id}")

        if not approved:
            self.db.update_workflow(workflow_id, status="FAILED", recovery_status="HUMAN_REJECTED")
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="HUMAN_DECISION_REJECTED",
                category="APPROVAL",
                actor=reviewer,
                summary=f"Human reviewer rejected recovery proposal: {reviewer_notes}",
                details={"approval_id": approval_id},
            )
            return RecoveryExecutionResult(
                action_id=approval["action_id"] or new_id("ACT"),
                selected_strategy="ESCALATE",
                execution_status="REJECTED",
                retry_count=0,
                reason=reviewer_notes or "Rejected by human reviewer",
                policy_decision="Human rejected proposed recovery",
                before_state={"workflow_status": wf["status"]},
                after_state={"workflow_status": "FAILED"},
                requires_human_approval=False,
                approval_id=approval_id,
            )

        original_payload = dict(wf["payload"])
        payload = dict(original_payload)
        if sanitized_corrections:
            payload.update(sanitized_corrections)
            self.db.update_workflow(workflow_id, payload=payload)

        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="HUMAN_DECISION_APPROVED",
            category="APPROVAL",
            actor=reviewer,
            summary=f"Human reviewer approved recovery: {reviewer_notes}",
            details={
                "approval_id": approval_id,
                "original_payload": original_payload,
                "approved_correction": sanitized_corrections,
            },
        )

        # Revalidate business state & policy before executing approved recovery
        failed_step = wf["failed_step"] or failure_row["failed_step"]
        if warehouse_override in ("PRIMARY", "BACKUP"):
            warehouse = warehouse_override
        else:
            warehouse = "BACKUP" if approval["proposed_strategy"] == "FALLBACK" else "PRIMARY"
        reval_ok, reval_reason = self._revalidate_before_approved_execution(
            wf=wf,
            payload=payload,
            warehouse=warehouse,
        )
        if not reval_ok:
            action_id = new_id("ACT")
            self.db.update_workflow(workflow_id, status="RECOVERY_FAILED", recovery_status="REVALIDATION_FAILED")
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="APPROVAL_REVALIDATION_FAILED",
                category="RECOVERY",
                actor="RecoveryEngine",
                summary=f"Stopped approved recovery after state revalidation failed: {reval_reason}",
                details={"approval_id": approval_id, "reason": reval_reason},
            )
            self.db.record_recovery_action(
                action_id=action_id,
                workflow_id=workflow_id,
                failure_id=failure_row["failure_id"],
                selected_strategy="HUMAN_APPROVED_RESUME",
                reason=reval_reason,
                execution_status="EXECUTED_FAILED",
                retry_count=0,
                before_state={"workflow_status": wf["status"], "failed_step": failed_step},
                after_state={"workflow_status": "RECOVERY_FAILED", "error": reval_reason},
                idempotency_key=f"HAPR-{approval_id}",
                policy_decision=f"Revalidation blocked execution: {reval_reason}",
                executed_by=reviewer,
            )
            return RecoveryExecutionResult(
                action_id=action_id,
                selected_strategy="HUMAN_APPROVED_RESUME",
                execution_status="EXECUTED_FAILED",
                retry_count=0,
                reason=reval_reason,
                policy_decision=f"Revalidation blocked execution: {reval_reason}",
                before_state={"workflow_status": wf["status"]},
                after_state={"workflow_status": "RECOVERY_FAILED"},
                requires_human_approval=False,
                approval_id=approval_id,
            )

        # Resume workflow from the failed step
        run_res = self.workflow_engine.execute_steps(
            workflow_id=workflow_id,
            payload=payload,
            start_from_step=failed_step,
            attempt_number=2,
            warehouse=warehouse,
        )
        action_id = new_id("ACT")
        exec_status = "EXECUTED_SUCCESS" if run_res.succeeded else "EXECUTED_FAILED"
        if run_res.succeeded:
            self.circuit_breaker.record_success(failed_step)
        self.db.record_recovery_action(
            action_id=action_id,
            workflow_id=workflow_id,
            failure_id=failure_row["failure_id"],
            selected_strategy="HUMAN_APPROVED_RESUME",
            reason=f"Approved by {reviewer}: {reviewer_notes}",
            execution_status=exec_status,
            retry_count=1,
            before_state={"workflow_status": wf["status"], "failed_step": failed_step},
            after_state={"workflow_status": run_res.workflow.status, "error": run_res.error_message},
            idempotency_key=f"HAPR-{approval_id}",
            policy_decision="Explicit human approval granted and business state revalidated",
            executed_by=reviewer,
        )
        return RecoveryExecutionResult(
            action_id=action_id,
            selected_strategy="HUMAN_APPROVED_RESUME",
            execution_status=exec_status,
            retry_count=1,
            reason=reviewer_notes or "Approved by human operator",
            policy_decision="Explicit human approval granted and business state revalidated",
            before_state={"workflow_status": wf["status"]},
            after_state={"workflow_status": run_res.workflow.status},
            requires_human_approval=False,
            approval_id=approval_id,
        )

    def _revalidate_before_approved_execution(
        self,
        *,
        wf: dict[str, Any],
        payload: dict[str, Any],
        warehouse: str,
    ) -> tuple[bool, str]:
        """Revalidate order, customer, currency, and inventory state before executing approved recovery."""
        if wf["status"] in ("SUCCESS", "RECOVERED"):
            return False, f"Workflow is already in terminal state '{wf['status']}'"

        order = self.db.get_order_by_workflow(wf["workflow_id"])
        if order and order["status"] in ("CONFIRMED", "CANCELLED"):
            return False, f"Order {order['order_id']} state '{order['status']}' is no longer valid for recovery"

        sku = str(payload.get("sku", "")).strip().upper()
        item = self.db.get_inventory_item(sku) if sku else None
        if not item:
            return False, f"Product SKU '{sku}' no longer exists in inventory"

        ccy_ok, _, _, ccy_note = self.policy.validate_currency_and_value(payload, item)
        if not ccy_ok:
            return False, ccy_note

        qty = payload.get("quantity")
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            return False, f"Invalid order quantity '{qty}'"

        stock_col = "primary_stock" if warehouse == "PRIMARY" else "backup_stock"
        if item[stock_col] < qty:
            return (
                False,
                f"Insufficient {warehouse.lower()} inventory for {sku}: requested {qty}, available {item[stock_col]}",
            )

        cid = str(payload.get("customer_id", ""))
        customer = self.db.get_customer(cid)
        if not customer or customer["status"] != "ACTIVE" or not customer["verified"]:
            return False, f"Customer '{cid}' is missing, suspended, or unverified"

        return True, "Business state revalidated"
