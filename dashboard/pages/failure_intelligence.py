"""Page 5: Failure Intelligence Center — ML risk scoring, Isolation Forest anomalies, trends, and patterns."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from config import DEFAULT_CUSTOMERS, DEFAULT_INVENTORY
from dashboard.charts import PLOTLY_CONFIG, failure_trends_bar, risk_vs_anomaly_scatter
from dashboard.components import render_page_header
from dashboard.context import get_db, get_orchestrator
from engine.fingerprint import FailureFingerprinter

orch = get_orchestrator()
db = get_db()

render_page_header(
    "Failure Intelligence Center",
    "Predictive failure alerts, RandomForest risk scoring, Isolation Forest anomaly detection, and historical patterns.",
    icon=":material/insights:",
    tag="PREDICTIVE ML & ANOMALIES",
)

ml_metrics = orch.predictive_engine.get_ml_model_metrics()
preds = db.list_predicted_risks(include_eval=False, limit=100)
ranked = orch.predictive_engine.rank_workflows_by_risk(include_eval=False, limit=50)
anomalies = [r for r in ranked if r["is_anomaly"]]

with st.grid(4, gap="medium"):
    st.metric("Predictive alerts", len(preds), border=True, height="stretch")
    st.metric("Flagged ML anomalies", len(anomalies), border=True, height="stretch")
    st.metric("ML classifier accuracy", f"{ml_metrics['classifier_accuracy']}%", border=True, height="stretch")
    st.metric("Isolation Forest recall", f"{ml_metrics['isolation_forest_anomaly_recall']}%", border=True, height="stretch")

# --- Live ML Risk & Anomaly Simulator ---
with st.expander("Live ML risk scorer & Isolation Forest anomaly probe", expanded=False, icon=":material/model_training:"):
    c1, c2, c3, c4 = st.columns(4)
    p_cust = c1.selectbox("Customer", list(DEFAULT_CUSTOMERS.keys()), key="fi_ml_cust")
    p_sku = c2.selectbox("SKU", list(DEFAULT_INVENTORY.keys()), key="fi_ml_sku")
    p_qty = c3.number_input("Quantity", min_value=-5, max_value=200, value=3, key="fi_ml_qty")
    p_dur = c4.number_input("Latency (ms)", min_value=1.0, max_value=5000.0, value=25.0, key="fi_ml_dur")
    p_email = st.text_input("Customer email", value=DEFAULT_CUSTOMERS[p_cust]["email"], key="fi_ml_email")

    if st.button("Compute ML risk & anomaly score", type="primary", icon=":material/analytics:", key="fi_ml_btn"):
        res = orch.predictive_engine.score_workflow_ml(
            {
                "customer_id": p_cust,
                "customer_email": p_email,
                "shipping_address": "500 Tech Park Blvd",
                "sku": p_sku,
                "quantity": int(p_qty),
            },
            duration_ms=float(p_dur),
        )
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Risk score", f"{res.risk_score}/100", border=True)
        m2.metric("Risk level", res.risk_level, border=True)
        m3.metric("Failure probability", f"{res.failure_probability:.1%}", border=True)
        m4.metric("Isolation Forest", "ANOMALY" if res.is_anomaly else "NORMAL", border=True)
        st.caption("Top risk factors: " + " | ".join(res.top_risk_factors))

# --- Risk Ranking & Anomaly Scatter ---
c_rank, c_scat = st.columns(2)
with c_rank:
    with st.container(border=True):
        st.subheader("Workflow risk ranking", icon=":material/leaderboard:", anchor=False)
        if ranked:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Workflow ID": r["workflow_id"],
                            "SKU": r["sku"],
                            "Qty": r["quantity"],
                            "Risk Score": r["risk_score"],
                            "Level": r["risk_level"],
                            "Anomaly": "YES" if r["is_anomaly"] else "NO",
                            "Status": r["status"],
                        }
                        for r in ranked
                    ]
                ),
                hide_index=True,
                height=320,
                alt="Workflows ranked by ML failure risk score",
            )
        else:
            st.caption("No workflows recorded yet.")

with c_scat:
    with st.container(border=True):
        st.subheader("Isolation Forest anomaly detection", icon=":material/scatter_plot:", anchor=False)
        if ranked:
            st.plotly_chart(
                risk_vs_anomaly_scatter(ranked),
                config=PLOTLY_CONFIG,
                alt="ML risk score versus Isolation Forest anomaly score across workflows",
            )
        else:
            st.caption("Run workflows to visualize Isolation Forest anomaly separation.")

# --- Predictive Alerts & Failure Trends ---
c_alerts, c_trends = st.columns(2)
with c_alerts:
    with st.container(border=True):
        st.subheader("Predictive failure alerts", icon=":material/warning:", anchor=False)
        if preds:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Kind": p["record_kind"],
                            "Workflow": p["workflow_id"],
                            "Step": p["affected_step"],
                            "Category": p["predicted_category"],
                            "Risk": p["risk_level"],
                            "ML Score": p.get("risk_score", 0.0),
                        }
                        for p in preds
                    ]
                ),
                hide_index=True,
                height=300,
                alt="Pre-execution predictive failure alerts",
            )
        else:
            st.caption("No predictive alerts recorded yet.")

with c_trends:
    with st.container(border=True):
        st.subheader("Failure trends", icon=":material/trending_up:", anchor=False)
        failures = db.list_failures(include_eval=False)
        if failures:
            st.plotly_chart(
                failure_trends_bar(failures),
                config=PLOTLY_CONFIG,
                alt="Failure frequency over time grouped by category",
            )
        else:
            st.caption("No failures recorded yet.")

# --- Historical Failure Patterns & Signatures ---
with st.container(border=True):
    st.subheader("Historical failure patterns & signatures", icon=":material/fingerprint:", anchor=False)
    patterns = FailureFingerprinter(db).get_failure_patterns(include_eval=False)
    if not patterns:
        st.info("No recurring failure patterns detected yet.")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Signature": p["signature"],
                        "Category": p["failure_category"],
                        "Step": p["failed_step"],
                        "Occurrences": p["occurrence_count"],
                        "Workflows": p["affected_workflow_count"],
                        "Common Error": p["common_error_message"],
                        "Root Cause": p["most_frequent_root_cause"],
                        "Preventive Action": p["suggested_preventive_action"],
                    }
                    for p in patterns
                ]
            ),
            hide_index=True,
            alt="Clustered historical failure signatures and preventive actions",
        )
