"""Recovery Verification Engine: validates real database business outcomes post-recovery."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from database import DatabaseManager, new_id
from engine.recovery_engine import RecoveryExecutionResult


@dataclass
class VerificationResult:
    """Result of independent business-outcome verification."""

    verification_id: str
    workflow_id: str
    outcome: str  # RECOVERED | RECOVERY_FAILED | AWAITING_HUMAN | MAX_RETRIES_REACHED
    checks: dict[str, bool]
    details: str


class RecoveryVerifier:
    """Independently verifies that recovery actually produced the expected business state."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def verify(
        self,
        *,
        workflow_id: str,
        recovery_result: RecoveryExecutionResult,
        recovery_elapsed_ms: float | None = None,
    ) -> VerificationResult:
        """Verify business invariants in SQLite before marking a workflow RECOVERED."""
        verification_id = new_id("VER")

        if recovery_result.execution_status == "AWAITING_HUMAN":
            outcome = "AWAITING_HUMAN"
            checks = {"human_escalation_queued": True}
            details = "Workflow paused safely awaiting human approval/input."
            self._persist(verification_id, workflow_id, recovery_result.action_id, outcome, checks, details)
            return VerificationResult(verification_id, workflow_id, outcome, checks, details)

        if recovery_result.execution_status == "MAX_RETRIES_REACHED":
            outcome = "MAX_RETRIES_REACHED"
            checks = {"within_retry_limit": False}
            details = f"Stopped after {recovery_result.retry_count} retries; unsafe to continue retrying. Escalating."
            self.db.update_workflow(workflow_id, status="MAX_RETRIES_REACHED", recovery_status="MAX_RETRIES_REACHED")
            self._persist(verification_id, workflow_id, recovery_result.action_id, outcome, checks, details)
            self._escalate_failed_recovery(workflow_id, details)
            return VerificationResult(verification_id, workflow_id, outcome, checks, details)

        if recovery_result.execution_status in ("EXECUTED_FAILED", "REJECTED"):
            outcome = "RECOVERY_FAILED"
            checks = {"recovery_execution_completed": False}
            details = f"Recovery execution did not succeed ({recovery_result.execution_status}): {recovery_result.reason}"
            if recovery_result.execution_status == "REJECTED":
                self.db.update_workflow(workflow_id, status="FAILED", recovery_status="HUMAN_REJECTED")
            else:
                self.db.update_workflow(workflow_id, status="RECOVERY_FAILED", recovery_status="RECOVERY_FAILED")
            self._persist(verification_id, workflow_id, recovery_result.action_id, outcome, checks, details)
            if (
                recovery_result.execution_status == "EXECUTED_FAILED"
                and recovery_result.selected_strategy != "HUMAN_APPROVED_RESUME"
            ):
                self._escalate_failed_recovery(workflow_id, details)
            return VerificationResult(verification_id, workflow_id, outcome, checks, details)

        # Verify actual database state independently!
        wf = self.db.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow {workflow_id} not found during verification")

        payload = wf["payload"]
        sku = str(payload.get("sku", "")).strip().upper()
        quantity = int(payload.get("quantity", 0))
        customer_id = str(payload.get("customer_id", ""))

        reservations = self.db.get_reservations_for_workflow(workflow_id)
        invoices = self.db.get_invoices_for_workflow(workflow_id)
        order = self.db.get_order_by_workflow(workflow_id)
        customer = self.db.get_customer(customer_id)
        item = self.db.get_inventory_item(sku)
        steps = self.db.get_steps(workflow_id)

        expected_total = round(float(item["unit_price"]) * quantity, 2) if item else -1.0
        successful_step_names = {s["step_name"] for s in steps if s["status"] == "SUCCESS"}

        checks = {
            "customer_verified": bool(
                customer
                and customer["status"] == "ACTIVE"
                and customer["verified"] == 1
                and str(payload.get("customer_email") or "").strip()
                and str(payload.get("shipping_address") or "").strip()
            ),
            "inventory_reserved_exact": bool(
                len(reservations) == 1
                and reservations[0]["status"] == "RESERVED"
                and reservations[0]["sku"] == sku
                and reservations[0]["quantity"] == quantity
            ),
            "no_duplicate_reservations": len(reservations) <= 1,
            "invoice_generated_valid": bool(
                len(invoices) == 1
                and invoices[0]["status"] == "ISSUED"
                and abs(float(invoices[0]["total_amount"]) - expected_total) < 0.01
            ),
            "no_duplicate_invoices": len(invoices) <= 1,
            "order_confirmed": bool(order and order["status"] == "CONFIRMED"),
            "all_six_steps_succeeded": len(successful_step_names) == 6,
        }

        if all(checks.values()):
            outcome = "RECOVERED"
            details = (
                f"Verified: reservation={reservations[0]['reservation_id']} ({reservations[0]['warehouse']}), "
                f"invoice={invoices[0]['invoice_id']} (${invoices[0]['total_amount']:.2f}), "
                f"order={order['order_id']} CONFIRMED, 0 duplicates."
            )
            self.db.update_workflow(
                workflow_id,
                status="RECOVERED",
                recovery_status="VERIFIED_RECOVERED",
                clear_failed_step=True,
                recovery_time_ms=round(recovery_elapsed_ms, 2) if recovery_elapsed_ms is not None else None,
            )
            self.db.resolve_incident_for_workflow(workflow_id, status="RESOLVED")
        else:
            failed_checks = [k for k, v in checks.items() if not v]
            outcome = "RECOVERY_FAILED"
            details = f"Verification failed business invariant checks: {', '.join(failed_checks)}"
            self.db.update_workflow(
                workflow_id,
                status="RECOVERY_FAILED",
                recovery_status="VERIFICATION_FAILED",
            )
            self._escalate_failed_recovery(workflow_id, details)

        self._persist(verification_id, workflow_id, recovery_result.action_id, outcome, checks, details)
        return VerificationResult(verification_id, workflow_id, outcome, checks, details)

    def _persist(
        self,
        verification_id: str,
        workflow_id: str,
        action_id: str | None,
        outcome: str,
        checks: dict[str, bool],
        details: str,
    ) -> None:
        self.db.record_verification(
            verification_id=verification_id,
            workflow_id=workflow_id,
            action_id=action_id,
            outcome=outcome,
            checks=checks,
            details=details,
        )
        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="VERIFICATION_COMPLETED",
            actor="RecoveryVerifier",
            summary=f"Verification outcome: {outcome} — {details}",
            details={"verification_id": verification_id, "outcome": outcome, "checks": checks},
        )

    def _escalate_failed_recovery(self, workflow_id: str, details: str) -> None:
        failure = self.db.get_latest_failure(workflow_id)
        if not failure:
            return
        existing_pending = [
            a for a in self.db.list_human_approvals(status="PENDING", include_eval=True)
            if a["workflow_id"] == workflow_id
        ]
        if existing_pending:
            return
        self.db.create_human_approval(
            approval_id=new_id("APR"),
            workflow_id=workflow_id,
            action_id=None,
            failure_id=failure["failure_id"],
            proposed_strategy="ESCALATE",
            proposed_details=f"Automated recovery stopped after verification/retry failure: {details}",
        )
