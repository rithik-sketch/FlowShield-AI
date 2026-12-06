"""Read-only Counterfactual Recovery Simulator with state snapshots and stale-check validation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import Any

from ai.schemas import InvestigationResult
from database import DatabaseManager, new_id
from engine.failure_detector import FailureRecord
from engine.failure_memory import FailureMemoryEngine
from engine.recovery_engine import SafetyPolicyValidator


@dataclass
class CounterfactualOption:
    """Simulated outcome of one candidate recovery strategy (read-only)."""

    strategy: str
    permitted_by_policy: bool
    requires_human_approval: bool
    estimated_outcome: str  # LIKELY_RECOVERED | REQUIRES_HUMAN_APPROVAL | BLOCKED_BY_POLICY | UNLIKELY_TO_SUCCEED
    estimated_recovery_probability: float
    risk_level: str  # LOW | MEDIUM | HIGH
    expected_side_effects: list[str]
    historical_success_rate: float | None
    policy_note: str
    recommendation_reason: str = ""


@dataclass
class CounterfactualReport:
    """Persisted read-only simulation bundle tied to a specific business-state hash."""

    simulation_id: str
    workflow_id: str
    failure_id: str
    state_hash: str
    state_snapshot: dict[str, Any]
    options: list[CounterfactualOption]
    recommended_strategy: str
    recommendation_reason: str


class CounterfactualSimulator:
    """
    Compares candidate recovery strategies in read-only mode before execution.
    Never modifies orders, inventory, reservations, or invoices.
    """

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.policy = SafetyPolicyValidator()
        self.memory = FailureMemoryEngine(db)

    def capture_state_snapshot(self, workflow_id: str, payload: dict[str, Any]) -> tuple[dict[str, Any], str]:
        """Capture current relevant business state and compute a deterministic SHA-256 hash."""
        wf = self.db.get_workflow(workflow_id)
        order = self.db.get_order_by_workflow(workflow_id)
        sku = str(payload.get("sku", "")).strip().upper()
        item = self.db.get_inventory_item(sku) if sku else None
        reservations = self.db.get_reservations_for_workflow(workflow_id)
        invoices = self.db.get_invoices_for_workflow(workflow_id)

        snapshot = {
            "workflow_status": wf["status"] if wf else "UNKNOWN",
            "failed_step": wf["failed_step"] if wf else None,
            "order_status": order["status"] if order else "NOT_CREATED",
            "sku": sku,
            "quantity": payload.get("quantity"),
            "primary_stock": item["primary_stock"] if item else None,
            "backup_stock": item["backup_stock"] if item else None,
            "reservation_count": len(reservations),
            "invoice_count": len(invoices),
        }
        canonical = json.dumps(snapshot, sort_keys=True)
        state_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        return snapshot, state_hash

    def validate_simulation_freshness(self, simulation_id: str) -> tuple[bool, str]:
        """Reject stale simulations if relevant workflow/order/inventory state changed since simulation."""
        sim = self.db.get_simulation(simulation_id)
        if not sim:
            return False, f"Simulation '{simulation_id}' not found"
        wf = self.db.get_workflow(sim["workflow_id"])
        payload = wf["payload"] if wf else {}
        _, current_hash = self.capture_state_snapshot(sim["workflow_id"], payload)
        if current_hash != sim["state_hash"]:
            return (
                False,
                f"Stale simulation '{simulation_id}': business state changed ({sim['state_hash']} -> {current_hash}). Re-run simulation.",
            )
        return True, "Simulation state is current"

    def simulate_and_record(
        self,
        *,
        workflow_id: str,
        failure: FailureRecord,
        payload: dict[str, Any],
        persist: bool = True,
    ) -> CounterfactualReport:
        """Run read-only simulation across all 4 strategies, record for audit, and recommend best option."""
        snapshot, state_hash = self.capture_state_snapshot(workflow_id, payload)
        options = self.simulate_options(workflow_id=workflow_id, failure=failure, payload=payload)

        # Prefer highest estimated probability among permitted strategies; otherwise ESCALATE
        permitted = [o for o in options if o.permitted_by_policy]
        if permitted:
            best = max(permitted, key=lambda o: o.estimated_recovery_probability)
        else:
            best = next((o for o in options if o.strategy == "ESCALATE"), options[-1])

        sim_id = new_id("SIM")
        if persist:
            self.db.record_simulation(
                simulation_id=sim_id,
                workflow_id=workflow_id,
                failure_id=failure.failure_id,
                state_hash=state_hash,
                state_snapshot=snapshot,
                options=[asdict(o) for o in options],
                recommended_strategy=best.strategy,
            )
            self.db.record_audit_event(
                workflow_id=workflow_id,
                event_type="COUNTERFACTUAL_SIMULATION_RUN",
                actor="CounterfactualSimulator",
                summary=f"Simulated 4 recovery options (recommended={best.strategy}, state_hash={state_hash})",
                details={"simulation_id": sim_id, "state_hash": state_hash, "recommended": best.strategy},
            )

        return CounterfactualReport(
            simulation_id=sim_id,
            workflow_id=workflow_id,
            failure_id=failure.failure_id,
            state_hash=state_hash,
            state_snapshot=snapshot,
            options=options,
            recommended_strategy=best.strategy,
            recommendation_reason=best.recommendation_reason,
        )

    def simulate_options(
        self,
        *,
        workflow_id: str,
        failure: FailureRecord,
        payload: dict[str, Any],
    ) -> list[CounterfactualOption]:
        """Simulate RETRY, CORRECT_INPUT, FALLBACK, and ESCALATE without mutating DB state."""
        sku = str(payload.get("sku", "")).strip().upper()
        qty = payload.get("quantity", 0)
        inventory_snapshot = self.db.get_inventory_item(sku) if sku else None
        mem = self.memory.compare_strategies(
            signature=failure.signature,
            failure_category=failure.failure_category,
            exclude_workflow_id=workflow_id,
        )
        hist_rates = {s.strategy: s.success_rate for s in mem["strategy_stats"]}

        candidates = [
            ("RETRY", "TEMPORARY", "Retry failed step with bounded exponential backoff and idempotency key"),
            ("CORRECT_INPUT", "INPUT_ERROR", "Apply deterministic whitespace/case normalization"),
            ("FALLBACK", "TEMPORARY", "Switch fulfillment to authorized BACKUP warehouse"),
            ("ESCALATE", "PERMANENT", "Pause workflow and escalate to human reviewer"),
        ]

        options: list[CounterfactualOption] = []
        for strategy, f_type, desc in candidates:
            probe_inv = InvestigationResult(
                root_cause=f"Counterfactual probe for {failure.failure_category} at {failure.failed_step}",
                failure_type=f_type,  # type: ignore[arg-type]
                evidence=[f"Step {failure.failed_step} failed with {failure.error_code}"],
                recommended_action=strategy,  # type: ignore[arg-type]
                reason=desc,
                confidence=0.85,
                requires_human_approval=(strategy == "ESCALATE"),
            )
            decision = self.policy.validate(
                failure=failure,
                investigation=probe_inv,
                payload=payload,
                inventory_snapshot=inventory_snapshot,
            )
            permitted = decision.approved_strategy == strategy and not decision.requires_human_approval

            side_effects: list[str] = []
            hist_rate = hist_rates.get(strategy)
            if strategy == "RETRY":
                side_effects.append("Re-executes failed step using idempotency key (no duplicate reservation/invoice).")
                if failure.failure_category not in ("TEMPORARY_SERVICE_FAILURE", "API_TIMEOUT"):
                    est, risk, prob = "BLOCKED_BY_POLICY", "HIGH", 0.0
                    rec_reason = "Retry is unsafe for non-transient failures."
                elif decision.requires_human_approval:
                    est, risk, prob = "REQUIRES_HUMAN_APPROVAL", "MEDIUM", 0.70
                    rec_reason = "Transient failure may recover on retry after human approval."
                else:
                    est, risk = "LIKELY_RECOVERED", "LOW"
                    prob = round((hist_rate / 100.0) if hist_rate is not None else 0.92, 2)
                    rec_reason = "Safe idempotent retry for transient outage."
            elif strategy == "CORRECT_INPUT":
                side_effects.append("Normalizes SKU/email whitespace and casing only.")
                if decision.approved_strategy != "CORRECT_INPUT":
                    est, risk, prob = "BLOCKED_BY_POLICY", "HIGH", 0.0
                    rec_reason = "Input cannot be safely corrected automatically."
                elif decision.requires_human_approval:
                    est, risk, prob = "REQUIRES_HUMAN_APPROVAL", "MEDIUM", 0.80
                    rec_reason = "Safe formatting fix requires human approval (e.g., high-value order)."
                else:
                    est, risk, prob = "LIKELY_RECOVERED", "LOW", 0.95
                    rec_reason = "Deterministic formatting normalization resolves input error safely."
            elif strategy == "FALLBACK":
                backup_stock = inventory_snapshot.get("backup_stock", 0) if inventory_snapshot else 0
                side_effects.append(f"Reserves {qty} unit(s) of {sku} from BACKUP warehouse (available={backup_stock}).")
                if decision.approved_strategy != "FALLBACK":
                    est, risk, prob = "BLOCKED_BY_POLICY", "HIGH", 0.0
                    rec_reason = "Backup warehouse fallback not applicable or insufficient stock."
                elif decision.requires_human_approval:
                    est, risk, prob = "REQUIRES_HUMAN_APPROVAL", "MEDIUM", 0.85
                    rec_reason = "Backup warehouse available; human approval required by policy."
                else:
                    est, risk, prob = "LIKELY_RECOVERED", "LOW", 0.85
                    rec_reason = "Authorized backup warehouse can fulfill order cleanly."
            else:
                side_effects.append("No automatic business mutation; queues single-use approval request.")
                est, risk, prob = "REQUIRES_HUMAN_APPROVAL", "LOW", 1.0
                rec_reason = "Safest fallback when automated recovery is blocked or uncertain."

            options.append(
                CounterfactualOption(
                    strategy=strategy,
                    permitted_by_policy=permitted,
                    requires_human_approval=decision.requires_human_approval,
                    estimated_outcome=est,
                    estimated_recovery_probability=prob,
                    risk_level=risk,
                    expected_side_effects=side_effects,
                    historical_success_rate=hist_rate,
                    policy_note=decision.policy_note,
                    recommendation_reason=rec_reason,
                )
            )

        return options
