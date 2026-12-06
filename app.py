"""FlowShield AI — Enterprise Self-Healing Workflow Platform Entrypoint."""

from __future__ import annotations

import streamlit as st

from dashboard.context import init_session_state, render_sidebar

st.set_page_config(
    page_title="FlowShield AI — Self-Healing Workflow Platform",
    page_icon=":material/shield:",
    layout="wide",
    initial_sidebar_state="expanded",
)

init_session_state()

page = st.navigation(
    {
        "Operations": [
            st.Page(
                "dashboard/pages/command_center.py",
                title="Command Center",
                icon=":material/dashboard:",
                default=True,
                help="Live KPIs, system health, incident notifications, Plotly charts, and live self-healing demos.",
            ),
            st.Page(
                "dashboard/pages/workflow_monitor.py",
                title="Workflow Monitor",
                icon=":material/monitoring:",
                help="Searchable workflows, execution history, logs, dependency circuit breakers, fault simulator, and visual builder.",
            ),
            st.Page(
                "dashboard/pages/ai_investigation.py",
                title="AI Investigation Center",
                icon=":material/psychology:",
                help="Gemini/fallback root-cause reports, evidence vs assumptions separation, evidence graph, and historical comparison.",
            ),
            st.Page(
                "dashboard/pages/recovery_center.py",
                title="Recovery Center",
                icon=":material/healing:",
                help="Human approvals, manual recovery & rollback triggers, circuit breakers, counterfactual simulation, and verification.",
            ),
        ],
        "Intelligence & Governance": [
            st.Page(
                "dashboard/pages/failure_intelligence.py",
                title="Failure Intelligence",
                icon=":material/insights:",
                help="ML risk scoring, Isolation Forest anomaly detection, failure trends, and signature clustering.",
            ),
            st.Page(
                "dashboard/pages/audit_history.py",
                title="Audit History",
                icon=":material/history:",
                help="Immutable audit log filterable by category, workflow, and actor with raw payload inspection.",
            ),
            st.Page(
                "dashboard/pages/evaluation_center.py",
                title="Evaluation Center",
                icon=":material/fact_check:",
                help="42-scenario synthetic benchmark and ML model precision/recall/F1 validation.",
            ),
            st.Page(
                "dashboard/pages/integrations_admin.py",
                title="Integrations & Security",
                icon=":material/extension:",
                help="GitHub Actions monitoring, Slack alerts, Prometheus metrics, API keys, users, and DB backup/restore.",
            ),
        ],
    },
    position="sidebar",
)

render_sidebar()
page.run()
