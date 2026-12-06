"""Failure Memory Engine: retrieves similar historical incidents and compares recovery strategy outcomes."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from database import DatabaseManager


@dataclass
class StrategyOutcomeStats:
    """Historical performance of a single recovery strategy on matching failures."""

    strategy: str
    total_attempts: int
    recovered_count: int
    failed_count: int
    success_rate: float


class FailureMemoryEngine:
    """Compares historical recovery strategies for similar incidents without bypassing safety rules."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def compare_strategies(
        self,
        *,
        signature: str,
        failure_category: str,
        failed_step: str | None = None,
        exclude_workflow_id: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve matching historical incidents with verified root causes, evidence, and strategy outcomes."""
        failures = self.db.list_failures(include_eval=False)
        actions = self.db.list_recovery_actions(include_eval=False)
        investigations = self.db.list_investigations(include_eval=False)
        actions_by_failure = {a["failure_id"]: a for a in actions}
        inv_by_failure = {i["failure_id"]: i for i in investigations}

        matching = [
            f
            for f in failures
            if f["workflow_id"] != exclude_workflow_id
            and (
                f["signature"] == signature
                or f["failure_category"] == failure_category
                or (failed_step is not None and f["failed_step"] == failed_step)
            )
        ]

        by_strategy: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "recovered": 0, "failed": 0})
        incidents: list[dict[str, Any]] = []

        for f in matching:
            act = actions_by_failure.get(f["failure_id"])
            inv = inv_by_failure.get(f["failure_id"])
            ver = self.db.get_latest_verification(f["workflow_id"])
            sims = self.db.list_simulations(workflow_id=f["workflow_id"], limit=1)
            strategies_considered = (
                [o.get("strategy") for o in sims[0].get("options", [])]
                if sims
                else ([act["selected_strategy"]] if act else [])
            )

            strategy = act["selected_strategy"] if act else "NONE"
            ver_outcome = ver["outcome"] if ver else f["workflow_status"]
            recovered = ver_outcome == "RECOVERED" or f["workflow_status"] == "RECOVERED"
            similarity = 0.0
            if f["signature"] == signature:
                similarity += 0.55
            if f["failure_category"] == failure_category:
                similarity += 0.25
            if failed_step is not None and f["failed_step"] == failed_step:
                similarity += 0.20
            similarity = round(min(similarity, 1.0), 2)

            by_strategy[strategy]["total"] += 1
            if recovered:
                by_strategy[strategy]["recovered"] += 1
            elif f["workflow_status"] in ("FAILED", "RECOVERY_FAILED", "MAX_RETRIES_REACHED"):
                by_strategy[strategy]["failed"] += 1

            incidents.append(
                {
                    "workflow_id": f["workflow_id"],
                    "failure_id": f["failure_id"],
                    "failure_signature": f["signature"],
                    "failure_category": f["failure_category"],
                    "similarity_score": similarity,
                    "verified_root_cause": inv["root_cause"] if inv else f["error_details"],
                    "supporting_evidence": inv.get("evidence", []) if inv else [f["error_details"]],
                    "strategies_considered": strategies_considered,
                    "strategy_executed": strategy,
                    "recovery_succeeded": recovered,
                    "verification_outcome": ver_outcome,
                    "timestamp": f["timestamp"],
                }
            )
        incidents.sort(key=lambda inc: (inc["similarity_score"], inc["recovery_succeeded"], inc["timestamp"]), reverse=True)

        stats: list[StrategyOutcomeStats] = []
        for strat, counts in by_strategy.items():
            tot = counts["total"]
            rate = (counts["recovered"] / tot * 100.0) if tot > 0 else 0.0
            stats.append(
                StrategyOutcomeStats(
                    strategy=strat,
                    total_attempts=tot,
                    recovered_count=counts["recovered"],
                    failed_count=counts["failed"],
                    success_rate=round(rate, 1),
                )
            )
        stats.sort(key=lambda s: (s.success_rate, s.total_attempts), reverse=True)

        best_historical = stats[0].strategy if stats and stats[0].recovered_count > 0 else None
        return {
            "matching_incident_count": len(matching),
            "strategy_stats": stats,
            "best_historical_strategy": best_historical,
            "recent_incidents": incidents[:5],
            "safety_note": "Historical outcomes inform recommendations only; SafetyPolicyValidator and human approvals remain mandatory.",
        }
