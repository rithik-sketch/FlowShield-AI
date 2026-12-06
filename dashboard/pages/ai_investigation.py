"""Page 3: AI Investigation Center — root cause, incident report, evidence vs assumptions, and graph."""

from __future__ import annotations

import html as _html
import pandas as pd
import streamlit as st

from ai.evidence_graph import EvidenceGraphEngine
from dashboard.charts import PLOTLY_CONFIG
from dashboard.components import render_page_header, status_badge
from dashboard.context import get_db
from engine.failure_detector import FailureRecord

db = get_db()

render_page_header(
    "AI Investigation Center",
    "Evidence-grounded root-cause analysis separating verified facts from AI assumptions, plus incident reports.",
    icon=":material/psychology:",
    tag="ROOT-CAUSE INTELLIGENCE",
)

investigations = db.list_investigations(include_eval=False)
if not investigations:
    st.info("No failure investigations recorded yet. Trigger a failure scenario in Command Center or Workflow Monitor.")
else:
    wf_options = [
        f"{inv['workflow_id']} — {inv['failure_category']} ({inv['failed_step']})"
        for inv in investigations
    ]
    chosen_idx = st.selectbox(
        "Select investigated incident",
        range(len(wf_options)),
        format_func=lambda i: wf_options[i],
        key="ai_inv_select",
    )
    inv = investigations[chosen_idx]

    with st.grid(4, gap="medium"):
        st.metric("Deterministic category", inv["failure_category"], border=True, height="stretch")
        st.metric("AI classification", inv.get("ai_failure_category") or inv["failure_type"], border=True, height="stretch")
        st.metric("Recommended action", inv["recommended_action"], border=True, height="stretch")
        st.metric("Confidence score", f"{inv['confidence']:.0%}", border=True, height="stretch")

    st.markdown(
        f"**Analysis source:** `{inv['analysis_source']}` &nbsp;|&nbsp; "
        f"**Severity:** `{inv['severity']}` &nbsp;|&nbsp; "
        f"**Human approval required:** `{bool(inv['requires_human_approval'])}`"
    )

    # Detailed AI Incident Investigation Report
    report = inv.get("incident_report") or {}
    if report:
        with st.container(border=True):
            st.subheader("Incident investigation report", icon=":material/assignment:", anchor=False)
            r1, r2 = st.columns(2)
            r1.markdown(f"**Executive summary:** {report.get('executive_summary', '-')}")
            r2.markdown(f"**Impact assessment:** {report.get('impact_assessment', '-')}")
            st.markdown(f"**Execution timeline:** `{report.get('timeline_summary', '-')}`")
            prev_recs = report.get("preventive_recommendations") or []
            if prev_recs:
                st.markdown("**Preventive recommendations:** " + " | ".join(prev_recs))

    # Root Cause vs Evidence vs Assumptions
    col_l, col_r = st.columns(2)
    with col_l:
        with st.container(border=True):
            st.subheader("Root-cause analysis", icon=":material/troubleshoot:", anchor=False)
            st.warning(inv["root_cause"], title="Probable root cause")
            st.info(inv["reason"], title="Recovery rationale")
            st.markdown("**Observed error details**")
            st.code(inv["error_details"], language="text")

    with col_r:
        with st.container(border=True):
            st.subheader("Evidence vs AI assumptions", icon=":material/fact_check:", anchor=False)
            facts_list = inv.get("confirmed_facts") or inv.get("evidence") or []
            facts_html = "".join(f"<li>{_html.escape(str(f))}</li>" for f in facts_list)
            st.html(
                f"""
                <div class="fs-panel-fact">
                    <div style="font-size:0.75rem;font-weight:700;color:#10b981;letter-spacing:0.05em;margin-bottom:0.35rem;">
                        ACTUAL OBSERVED EVIDENCE (VERIFIED TELEMETRY)
                    </div>
                    <ul style="margin:0;padding-left:1.15rem;color:#e2e8f0;font-size:0.86rem;">{facts_html}</ul>
                </div>
                """
            )

            assumptions = inv.get("assumptions") or inv.get("ai_hypotheses") or []
            if assumptions:
                asm_html = "".join(f"<li>{_html.escape(str(a))}</li>" for a in assumptions)
                st.html(
                    f"""
                    <div class="fs-panel-assumption">
                        <div style="font-size:0.75rem;font-weight:700;color:#f59e0b;letter-spacing:0.05em;margin-bottom:0.35rem;">
                            AI ASSUMPTIONS &amp; HYPOTHESES (NON-FACTUAL)
                        </div>
                        <ul style="margin:0;padding-left:1.15rem;color:#fde68a;font-size:0.86rem;">{asm_html}</ul>
                    </div>
                    """
                )

            gaps = inv.get("missing_or_conflicting_evidence") or []
            if gaps:
                st.markdown(":red-badge[MISSING OR CONFLICTING EVIDENCE]")
                for g in gaps:
                    st.markdown(f"- :material/warning: {g}")

    # Ranked AI Recovery Recommendations & Historical Comparison
    rec_recs = inv.get("recovery_recommendations") or []
    hist_cmp = inv.get("historical_comparison") or []
    rc1, rc2 = st.columns(2)
    with rc1:
        with st.container(border=True):
            st.subheader("AI recovery recommendations", icon=":material/recommend:", anchor=False)
            if rec_recs:
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Priority": r.get("priority", 1),
                                "Strategy": r.get("strategy", "-"),
                                "Est. Success": f"{float(r.get('estimated_success_probability', 0.0)):.0%}",
                                "Needs Approval": bool(r.get("requires_human_approval", False)),
                                "Rationale": r.get("rationale", "-"),
                            }
                            for r in rec_recs
                        ]
                    ),
                    hide_index=True,
                    alt="Ranked AI recovery strategy recommendations",
                )
            else:
                st.caption(f"Primary recommendation: `{inv['recommended_action']}` — {inv['reason']}")

    with rc2:
        with st.container(border=True):
            st.subheader("Historical incident comparison", icon=":material/compare_arrows:", anchor=False)
            if hist_cmp:
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Workflow ID": h.get("workflow_id", "-"),
                                "Category": h.get("failure_category", "-"),
                                "Similarity": f"{float(h.get('similarity', 0.0)):.0%}",
                                "Strategy": h.get("strategy_used", "-"),
                                "Outcome": h.get("outcome", "-"),
                            }
                            for h in hist_cmp
                        ]
                    ),
                    hide_index=True,
                    alt="Comparison against similar historical incidents",
                )
            else:
                st.caption("No prior similar incidents recorded in failure memory.")

    # Evidence Graph Visualization (Plotly Interactive + SVG)
    f_row = db.get_latest_failure(inv["workflow_id"])
    if f_row:
        with st.container(border=True):
            st.subheader("Evidence graph visualization", icon=":material/account_tree:", anchor=False)
            ev_bundle = EvidenceGraphEngine(db).build_bundle(
                workflow_id=inv["workflow_id"],
                failure=FailureRecord(
                    failure_id=f_row["failure_id"],
                    workflow_id=f_row["workflow_id"],
                    failed_step=f_row["failed_step"],
                    failure_category=f_row["failure_category"],
                    severity=f_row["severity"],
                    error_code=f_row["error_code"],
                    error_details=f_row["error_details"],
                    signature=f_row["signature"],
                    timestamp=f_row["timestamp"],
                ),
            )
            all_node_types = sorted({n.node_type for n in ev_bundle.nodes})
            selected_types = st.multiselect(
                "Filter evidence node types",
                all_node_types,
                default=all_node_types,
                key=f"ai_ev_filter_{inv['workflow_id']}",
            )
            view_mode = st.segmented_control(
                "Graph view mode",
                ["Interactive Plotly Graph", "Structured SVG Diagram"],
                default="Interactive Plotly Graph",
                key=f"ai_ev_mode_{inv['workflow_id']}",
            )
            if view_mode == "Interactive Plotly Graph":
                fig = ev_bundle.to_plotly_figure(node_type_filter=selected_types or None)
                st.plotly_chart(
                    fig,
                    config=PLOTLY_CONFIG,
                    alt="Interactive evidence graph showing observed telemetry and AI inferences",
                )
            else:
                svg_graph = ev_bundle.to_svg(node_type_filter=selected_types or None)
                if svg_graph:
                    st.markdown(svg_graph, unsafe_allow_html=True)
