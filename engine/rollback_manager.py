"""Rollback Manager: compensates partial reservations, invoices, and orders safely."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from database import DatabaseManager, new_id


@dataclass(frozen=True)
class RollbackResult:
    """Result of executing a compensating rollback for a workflow."""

    rollback_id: str
    workflow_id: str
    status: str  # COMPLETED | NO_OP | FAILED
    restored_entities: dict[str, Any]
    reason: str


class RollbackManager:
    """Safely reverts partial database side effects when recovery fails or is rolled back manually."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def rollback_workflow(
        self,
        *,
        workflow_id: str,
        reason: str,
        action_id: str | None = None,
        executed_by: str = "RollbackManager",
        mark_workflow_rolled_back: bool = True,
    ) -> RollbackResult:
        """Release reserved stock, void issued invoices, mark order ROLLED_BACK, and record audit."""
        wf = self.db.get_workflow(workflow_id)
        if not wf:
            raise ValueError(f"Workflow '{workflow_id}' not found for rollback")

        restored = self.db.rollback_workflow_state(workflow_id)
        has_mutations = any(int(v) > 0 for v in restored.values())
        status = "COMPLETED" if has_mutations else "NO_OP"
        rb_id = new_id("RBK")

        self.db.record_rollback(
            rollback_id=rb_id,
            workflow_id=workflow_id,
            action_id=action_id,
            reason=reason,
            status=status,
            restored_entities=restored,
            executed_by=executed_by,
        )
        if action_id:
            self.db.update_recovery_action_rollback(action_id, status)

        if mark_workflow_rolled_back and has_mutations:
            self.db.update_workflow(
                workflow_id,
                status="ROLLED_BACK",
                recovery_status="ROLLED_BACK",
            )

        self.db.record_audit_event(
            workflow_id=workflow_id,
            event_type="ROLLBACK_EXECUTED",
            category="RECOVERY",
            actor=executed_by,
            summary=f"Rollback {status}: released {restored['reservations_released']} reservation(s), voided {restored['invoices_voided']} invoice(s)",
            details={"rollback_id": rb_id, "reason": reason, "restored": restored},
        )
        return RollbackResult(
            rollback_id=rb_id,
            workflow_id=workflow_id,
            status=status,
            restored_entities=restored,
            reason=reason,
        )
