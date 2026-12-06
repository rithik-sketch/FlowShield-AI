"""Node-and-edge Evidence Graph Engine for grounded AI root-cause investigation."""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from typing import Any

from database import DatabaseManager
from engine.failure_detector import FailureRecord


@dataclass
class EvidenceNode:
    """A single typed node in the workflow evidence graph."""

    node_id: str
    node_type: str  # WORKFLOW_STEP | EVENT_LOG | DB_RECORD | FAILURE | PREDICTION | HISTORICAL_INCIDENT | RECOVERY_ATTEMPT | VERIFICATION_RESULT | ROLLBACK | INFERENCE | ASSUMPTION
    label: str
    source: str
    timestamp: str
    workflow_id: str = ""
    status: str = "OBSERVED"  # OBSERVED | INFERRED | ASSUMPTION | MISSING | CONFLICTING
    confidence: float | None = None


@dataclass
class EvidenceEdge:
    """Directed relationship between two evidence nodes."""

    source_id: str
    target_id: str
    relation: str  # TRIGGERED | RECORDED_IN | CORROBORATES | CONTRADICTS | SIMILAR_TO | SUPPORTS | MITIGATED_BY


@dataclass
class EvidenceBundle:
    """Structured evidence graph separating observed facts, assumptions, missing, and conflicting evidence."""

    confirmed_facts: list[str]
    missing_or_conflicting_evidence: list[str]
    conflicting_evidence: list[str]
    historical_incident_ids: list[str]
    historical_summaries: list[str]
    reconstructed_state: dict[str, Any]
    event_log_excerpt: list[dict[str, Any]]
    assumptions: list[str] = field(default_factory=list)
    historical_comparison: list[dict[str, Any]] = field(default_factory=list)
    nodes: list[EvidenceNode] = field(default_factory=list)
    edges: list[EvidenceEdge] = field(default_factory=list)

    def to_svg(
        self,
        *,
        node_type_filter: list[str] | None = None,
        max_nodes: int | None = None,
    ) -> str:
        """Render the evidence graph as a clean dark-navy SVG diagram with optional filtering."""
        visible_nodes = [
            n for n in self.nodes if not node_type_filter or n.node_type in node_type_filter
        ]
        if max_nodes is not None:
            visible_nodes = visible_nodes[:max_nodes]
        if not visible_nodes:
            return ""
        type_colors = {
            "WORKFLOW_STEP": ("#38bdf8", "#0c1f3f"),
            "DB_RECORD": ("#10b981", "#063b2d"),
            "EVENT_LOG": ("#a855f7", "#2e1065"),
            "PREDICTION": ("#f59e0b", "#451a03"),
            "FAILURE": ("#ef4444", "#450a0a"),
            "HISTORICAL_INCIDENT": ("#06b6d4", "#083344"),
            "RECOVERY_ATTEMPT": ("#3b82f6", "#172554"),
            "VERIFICATION_RESULT": ("#10b981", "#064e3b"),
            "ROLLBACK": ("#f97316", "#431407"),
            "INFERENCE": ("#eab308", "#422006"),
            "ASSUMPTION": ("#f43f5e", "#4c0519"),
        }
        cols = 3
        box_w, box_h = 225, 58
        gap_x, gap_y = 45, 36
        positions: dict[str, tuple[int, int]] = {}
        for idx, node in enumerate(visible_nodes):
            col = idx % cols
            row = idx // cols
            positions[node.node_id] = (20 + col * (box_w + gap_x), 20 + row * (box_h + gap_y))

        width = 20 + cols * (box_w + gap_x)
        rows = (len(visible_nodes) + cols - 1) // cols
        height = max(160, 20 + rows * (box_h + gap_y))

        parts = [
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" width="100%" height="{height}">',
            f'<rect width="{width}" height="{height}" rx="10" fill="#060e20" stroke="#1e3a8a" stroke-width="1"/>',
        ]
        for edge in self.edges:
            if edge.source_id in positions and edge.target_id in positions:
                x1, y1 = positions[edge.source_id]
                x2, y2 = positions[edge.target_id]
                color = "#ef4444" if edge.relation == "CONTRADICTS" else "#38bdf8"
                parts.append(
                    f'<line x1="{x1 + box_w // 2}" y1="{y1 + box_h // 2}" '
                    f'x2="{x2 + box_w // 2}" y2="{y2 + box_h // 2}" stroke="{color}" stroke-width="1.5" opacity="0.65"/>'
                )
        for node in visible_nodes:
            x, y = positions[node.node_id]
            stroke, fill = type_colors.get(node.node_type, ("#38bdf8", "#0f254a"))
            dash = ' stroke-dasharray="4,3"' if node.status in ("INFERRED", "ASSUMPTION") else ""
            lbl = html.escape(node.label[:28])
            meta = html.escape(f"{node.node_type} | {node.status}")
            parts.append(
                f'<rect x="{x}" y="{y}" width="{box_w}" height="{box_h}" rx="8" fill="{fill}" stroke="{stroke}" stroke-width="1.6"{dash}/>'
            )
            parts.append(
                f'<text x="{x + 10}" y="{y + 23}" font-family="Segoe UI, sans-serif" font-size="11" font-weight="700" fill="#f8fafc">{lbl}</text>'
            )
            parts.append(
                f'<text x="{x + 10}" y="{y + 42}" font-family="Segoe UI, sans-serif" font-size="9.5" fill="{stroke}">{meta}</text>'
            )
        parts.append("</svg>")
        return "".join(parts)

    def to_plotly_figure(self, *, node_type_filter: list[str] | None = None) -> Any:
        """Build an interactive Plotly scatter/network figure of evidence nodes and edges."""
        import plotly.graph_objects as go

        visible_nodes = [
            n for n in self.nodes if not node_type_filter or n.node_type in node_type_filter
        ]
        if not visible_nodes:
            return go.Figure()

        cols = 3
        positions: dict[str, tuple[float, float]] = {}
        for idx, node in enumerate(visible_nodes):
            col = idx % cols
            row = idx // cols
            positions[node.node_id] = (float(col * 2.5), float(-row * 1.6))

        edge_x: list[float | None] = []
        edge_y: list[float | None] = []
        for edge in self.edges:
            if edge.source_id in positions and edge.target_id in positions:
                x0, y0 = positions[edge.source_id]
                x1, y1 = positions[edge.target_id]
                edge_x.extend([x0, x1, None])
                edge_y.extend([y0, y1, None])

        color_map = {
            "OBSERVED": "#10b981",
            "INFERRED": "#f59e0b",
            "ASSUMPTION": "#f43f5e",
            "MISSING": "#94a3b8",
            "CONFLICTING": "#ef4444",
        }
        fig = go.Figure()
        if edge_x:
            fig.add_trace(
                go.Scatter(
                    x=edge_x,
                    y=edge_y,
                    mode="lines",
                    line={"width": 1.4, "color": "rgba(56, 189, 248, 0.45)"},
                    hoverinfo="none",
                    showlegend=False,
                )
            )
        for status_group in ("OBSERVED", "INFERRED", "ASSUMPTION", "CONFLICTING", "MISSING"):
            grp = [n for n in visible_nodes if n.status == status_group]
            if not grp:
                continue
            fig.add_trace(
                go.Scatter(
                    x=[positions[n.node_id][0] for n in grp],
                    y=[positions[n.node_id][1] for n in grp],
                    mode="markers+text",
                    name=f"{status_group} ({len(grp)})",
                    text=[n.label[:26] for n in grp],
                    textposition="top center",
                    hovertext=[
                        f"<b>{n.node_type}</b><br>{n.label}<br>Source: {n.source}<br>Status: {n.status}"
                        for n in grp
                    ],
                    hoverinfo="text",
                    marker={
                        "size": 18,
                        "color": color_map.get(status_group, "#38bdf8"),
                        "line": {"width": 1.5, "color": "#f8fafc"},
                    },
                )
            )
        fig.update_layout(
            template="plotly_dark",
            paper_bgcolor="rgba(6, 14, 32, 0.9)",
            plot_bgcolor="rgba(6, 14, 32, 0.9)",
            margin={"l": 20, "r": 20, "t": 30, "b": 20},
            height=340,
            xaxis={"showgrid": False, "zeroline": False, "showticklabels": False},
            yaxis={"showgrid": False, "zeroline": False, "showticklabels": False},
            legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
        )
        return fig


class EvidenceGraphEngine:
    """Constructs a node-and-edge evidence graph from steps, events, DB state, and failure memory."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def build_bundle(
        self,
        *,
        workflow_id: str,
        failure: FailureRecord,
        persist_evidence: bool = False,
        incident_id: str | None = None,
    ) -> EvidenceBundle:
        """Reconstruct workflow state and build a typed node-and-edge evidence graph."""
        wf = self.db.get_workflow(workflow_id)
        steps = self.db.get_steps(workflow_id)
        reservations = self.db.get_reservations_for_workflow(workflow_id)
        invoices = self.db.get_invoices_for_workflow(workflow_id)
        order = self.db.get_order_by_workflow(workflow_id)
        predictions = self.db.list_predicted_risks(workflow_id=workflow_id)
        audit_events = self.db.list_audit_events(workflow_id=workflow_id)
        rollbacks = self.db.list_rollbacks(workflow_id=workflow_id)

        nodes: list[EvidenceNode] = []
        edges: list[EvidenceEdge] = []

        fail_node_id = f"FAIL-{failure.failure_id}"
        nodes.append(
            EvidenceNode(
                node_id=fail_node_id,
                node_type="FAILURE",
                label=f"{failure.failure_category} ({failure.failed_step})",
                source="FailureDetector",
                timestamp=failure.timestamp,
                workflow_id=workflow_id,
                status="OBSERVED",
                confidence=1.0,
            )
        )

        confirmed_facts: list[str] = [
            f"Step '{failure.failed_step}' failed with error code [{failure.error_code}]: {failure.error_details}",
            f"Deterministic failure classification: {failure.failure_category} (severity={failure.severity}, signature={failure.signature})",
        ]

        for s in steps[-5:]:
            sid = f"STEP-{s['id']}"
            nodes.append(
                EvidenceNode(
                    node_id=sid,
                    node_type="WORKFLOW_STEP",
                    label=f"{s['step_name']} [{s['status']}]",
                    source="WorkflowEngine",
                    timestamp=s["timestamp"],
                    workflow_id=workflow_id,
                    status="OBSERVED",
                    confidence=1.0,
                )
            )
            if s["status"] == "FAILED":
                edges.append(EvidenceEdge(sid, fail_node_id, "TRIGGERED"))

        if steps:
            last = steps[-1]
            confirmed_facts.append(
                f"Last recorded step '{last['step_name']}' attempt={last.get('attempt_number', 1)} status={last['status']} duration={last.get('duration_ms', 0)}ms"
            )

        if order:
            oid = f"DB-ORD-{order['order_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=oid,
                    node_type="DB_RECORD",
                    label=f"Order {order['order_id']} ({order['status']})",
                    source="SQLite:orders",
                    timestamp=order["updated_at"],
                    workflow_id=workflow_id,
                    status="OBSERVED",
                )
            )
            edges.append(EvidenceEdge(oid, fail_node_id, "SUPPORTS"))
            confirmed_facts.append(
                f"Order {order['order_id']} current DB status={order['status']} (sku={order['sku']}, qty={order['quantity']})"
            )

        if reservations:
            confirmed_facts.append(f"Existing reservations for workflow: {len(reservations)}")
        if invoices:
            confirmed_facts.append(f"Existing invoices for workflow: {len(invoices)}")

        conflicting_evidence: list[str] = []
        assumptions: list[str] = []
        if predictions:
            for p in predictions[:2]:
                pid = f"PRED-{p['prediction_id']}"
                nodes.append(
                    EvidenceNode(
                        node_id=pid,
                        node_type="PREDICTION",
                        label=f"Pred: {p['predicted_category']} ({p['risk_level']})",
                        source="PredictiveEngine",
                        timestamp=p["timestamp"],
                        workflow_id=workflow_id,
                        status="INFERRED",
                        confidence=float(p.get("confidence", 0.5)),
                    )
                )
                if p["affected_step"] == failure.failed_step:
                    edges.append(EvidenceEdge(pid, fail_node_id, "CORROBORATES"))
                    confirmed_facts.append(
                        f"Pre-execution predictive engine flagged {p['predicted_category']} ({p['risk_level']}) at '{failure.failed_step}'"
                    )
                else:
                    edges.append(EvidenceEdge(pid, fail_node_id, "CONTRADICTS"))
                    conflicting_evidence.append(
                        f"Predicted risk was at '{p['affected_step']}' ({p['predicted_category']}), whereas actual failure occurred at '{failure.failed_step}'"
                    )

        for ev in audit_events[-3:]:
            ev_id = f"EVT-{ev['event_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=ev_id,
                    node_type="EVENT_LOG",
                    label=ev["event_type"],
                    source=ev["actor"],
                    timestamp=ev["timestamp"],
                    workflow_id=workflow_id,
                    status="OBSERVED",
                )
            )
            edges.append(EvidenceEdge(ev_id, fail_node_id, "RECORDED_IN"))

        missing_or_conflicting: list[str] = list(conflicting_evidence)
        payload = wf.get("payload", {}) if wf else {}
        if not str(payload.get("customer_email") or "").strip():
            missing_or_conflicting.append("customer_email is missing from workflow payload")
        if not str(payload.get("shipping_address") or "").strip():
            missing_or_conflicting.append("shipping_address is missing from workflow payload")
        if not steps:
            missing_or_conflicting.append("No step execution records found prior to failure")

        # Historical Incident Retrieval & Comparison (Failure Memory)
        all_failures = self.db.list_failures(include_eval=False)
        historical_matches = [
            f
            for f in all_failures
            if f["workflow_id"] != workflow_id
            and (
                f["signature"] == failure.signature
                or f["failed_step"] == failure.failed_step
                or f["failure_category"] == failure.failure_category
            )
        ][:5]

        historical_ids = [h["failure_id"] for h in historical_matches]
        historical_summaries = [
            f"{h['workflow_id']} ({h['failure_category']} at {h['failed_step']} -> outcome={h['workflow_status']})"
            for h in historical_matches
        ]
        historical_comparison: list[dict[str, Any]] = []
        for h in historical_matches:
            act = self.db.get_recovery_action_by_failure(h["failure_id"])
            ver = self.db.get_latest_verification(h["workflow_id"])
            similarity = 0.0
            if h["signature"] == failure.signature:
                similarity += 0.55
            if h["failure_category"] == failure.failure_category:
                similarity += 0.25
            if h["failed_step"] == failure.failed_step:
                similarity += 0.20
            historical_comparison.append(
                {
                    "workflow_id": h["workflow_id"],
                    "failure_id": h["failure_id"],
                    "failure_category": h["failure_category"],
                    "failed_step": h["failed_step"],
                    "similarity": round(min(1.0, similarity), 2),
                    "strategy_used": act["selected_strategy"] if act else "NONE",
                    "outcome": ver["outcome"] if ver else h["workflow_status"],
                    "timestamp": h["timestamp"],
                }
            )

        for h in historical_matches[:3]:
            hid = f"HIST-{h['failure_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=hid,
                    node_type="HISTORICAL_INCIDENT",
                    label=f"{h['workflow_id']} -> {h['workflow_status']}",
                    source="FailureMemory",
                    timestamp=h["timestamp"],
                    workflow_id=h["workflow_id"],
                    status="OBSERVED",
                )
            )
            edges.append(EvidenceEdge(hid, fail_node_id, "SIMILAR_TO"))

        if not historical_matches:
            missing_or_conflicting.append("No prior matching historical incidents in failure memory")

        # Recovery attempts, Rollbacks, Verification results, and Root-Cause Inference nodes
        rec_actions = [
            a for a in self.db.list_recovery_actions(include_eval=False) if a["workflow_id"] == workflow_id
        ]
        for a in rec_actions[:2]:
            aid = f"REC-{a['action_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=aid,
                    node_type="RECOVERY_ATTEMPT",
                    label=f"{a['selected_strategy']} [{a['execution_status']}]",
                    source="RecoveryEngine",
                    timestamp=a["timestamp"],
                    workflow_id=workflow_id,
                    status="OBSERVED",
                )
            )
            edges.append(EvidenceEdge(fail_node_id, aid, "TRIGGERED"))

        for rb in rollbacks[:2]:
            rbid = f"RB-{rb['rollback_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=rbid,
                    node_type="ROLLBACK",
                    label=f"Rollback [{rb['status']}]",
                    source="RollbackManager",
                    timestamp=rb["created_at"],
                    workflow_id=workflow_id,
                    status="OBSERVED",
                )
            )
            edges.append(EvidenceEdge(fail_node_id, rbid, "MITIGATED_BY"))

        ver_row = self.db.get_latest_verification(workflow_id)
        if ver_row:
            vid = f"VER-{ver_row['verification_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=vid,
                    node_type="VERIFICATION_RESULT",
                    label=f"Verify: {ver_row['outcome']}",
                    source="RecoveryVerifier",
                    timestamp=ver_row["timestamp"],
                    workflow_id=workflow_id,
                    status="OBSERVED",
                    confidence=1.0,
                )
            )
            edges.append(EvidenceEdge(vid, fail_node_id, "SUPPORTS"))

        inv_row = self.db.get_latest_investigation(workflow_id)
        if inv_row:
            iid = f"INF-{inv_row['investigation_id']}"
            nodes.append(
                EvidenceNode(
                    node_id=iid,
                    node_type="INFERENCE",
                    label=f"{inv_row['recommended_action']} ({inv_row['confidence']:.0%})",
                    source=inv_row["analysis_source"],
                    timestamp=inv_row["timestamp"],
                    workflow_id=workflow_id,
                    status="INFERRED",
                    confidence=float(inv_row["confidence"]),
                )
            )
            edges.append(EvidenceEdge(fail_node_id, iid, "SUPPORTS"))
            for idx_a, assump in enumerate((inv_row.get("assumptions") or [])[:2]):
                assumptions.append(assump)
                asid = f"ASM-{inv_row['investigation_id']}-{idx_a}"
                nodes.append(
                    EvidenceNode(
                        node_id=asid,
                        node_type="ASSUMPTION",
                        label=assump[:28],
                        source=inv_row["analysis_source"],
                        timestamp=inv_row["timestamp"],
                        workflow_id=workflow_id,
                        status="ASSUMPTION",
                        confidence=float(inv_row["confidence"]),
                    )
                )
                edges.append(EvidenceEdge(iid, asid, "SUPPORTS"))

        if persist_evidence:
            ev_rows = [
                {
                    "node_type": "OBSERVED_FACT",
                    "source": "EvidenceGraphEngine",
                    "statement": fact,
                    "is_assumption": False,
                    "confidence": 1.0,
                }
                for fact in confirmed_facts
            ]
            self.db.record_evidence_items(
                workflow_id=workflow_id,
                incident_id=incident_id,
                items=ev_rows,
            )

        reconstructed_state = {
            "workflow_status": wf["status"] if wf else "UNKNOWN",
            "completed_steps": [s["step_name"] for s in steps if s["status"] == "SUCCESS"],
            "failed_step": failure.failed_step,
            "order_status": order["status"] if order else "NOT_CREATED",
            "reservation_count": len(reservations),
            "invoice_count": len(invoices),
            "predicted_risk_count": len(predictions),
            "rollback_count": len(rollbacks),
        }
        event_excerpt = [
            {"event_type": e["event_type"], "actor": e["actor"], "summary": e["summary"]}
            for e in audit_events[-10:]
        ]

        return EvidenceBundle(
            confirmed_facts=confirmed_facts,
            missing_or_conflicting_evidence=missing_or_conflicting,
            conflicting_evidence=conflicting_evidence,
            historical_incident_ids=historical_ids,
            historical_summaries=historical_summaries,
            reconstructed_state=reconstructed_state,
            event_log_excerpt=event_excerpt,
            assumptions=assumptions,
            historical_comparison=historical_comparison,
            nodes=nodes,
            edges=edges,
        )
