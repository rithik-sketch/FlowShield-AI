"""Page 1: Command Center — real-time platform KPIs, system health, live alerts, Plotly analytics, and live demos."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from auth import AuthorizationError
from config import get_settings
from dashboard.charts import (
    PLOTLY_CONFIG,
    failures_by_category_bar,
    workflow_duration_timeline,
    workflow_status_donut,
)
from dashboard.components import render_lifecycle_timeline, render_page_header
from dashboard.context import get_current_user, get_db, get_orchestrator

orch = get_orchestrator()
db = get_db()
settings = get_settings()
current_user = get_current_user()

render_page_header(
    "Command Center",
    "Real-time workflow observability, autonomous self-healing metrics, and system health.",
    icon=":material/dashboard:",
    tag="OPERATIONS CONTROL",
)

with st.container(horizontal=True, vertical_alignment="center"):
    auto_refresh = st.toggle("Live auto-refresh (10s)", value=False, key="cc_auto_refresh")
    st.caption(f"Database: `{db.db_path}` | Environment: `{settings.high_value_threshold_currency}` threshold `{settings.high_value_threshold:,.0f}`")


def _render_live_command_center() -> None:
    metrics = db.get_dashboard_metrics(include_eval=False)
    health = db.health_check()
    breakers = orch.recovery_engine.circuit_breaker.list_all()
    open_cbs = sum(1 for b in breakers if b["state"] == "OPEN")

    # Primary KPI grid
    with st.grid(4, gap="medium"):
        st.metric("Total workflows", metrics["total_workflows"], border=True, height="stretch")
        st.metric("Successful workflows", metrics["successful_workflows"], border=True, height="stretch")
        st.metric("Failed workflows", metrics["failed_workflows"], border=True, height="stretch")
        st.metric("Active incidents", metrics["active_incidents"], border=True, height="stretch")

    with st.grid(4, gap="medium"):
        st.metric("Auto-recovered", metrics["recovered_workflows"], border=True, height="stretch")
        st.metric("Recovery success rate", f"{metrics['recovery_success_rate']:.1f}%", border=True, height="stretch")
        st.metric("Avg recovery time", f"{metrics['avg_recovery_time_ms']:.1f} ms", border=True, height="stretch")
        health_label = "Healthy" if health["database_ok"] and open_cbs == 0 else f"Degraded ({open_cbs} CB open)"
        st.metric("System health", health_label, border=True, height="stretch")

    # Live Incident Notifications & Recent Activity
    n_col, a_col = st.columns(2)
    with n_col:
        with st.container(border=True):
            unread = db.list_notifications(unacknowledged_only=True, limit=10)
            st.subheader(f"Live incident notifications ({len(unread)})", icon=":material/notifications_active:", anchor=False)
            if not unread:
                st.success("All alerts acknowledged. No active critical alerts.", icon=":material/check_circle:")
            else:
                for ntf in unread[:5]:
                    msg_fn = st.error if ntf["severity"] == "CRITICAL" else st.warning
                    msg_fn(ntf["message"], title=f"[{ntf['category']}] {ntf['title']}")
                    if st.button("Acknowledge", key=f"cc_ack_{ntf['notification_id']}", icon=":material/done:"):
                        try:
                            orch.auth.authorize(current_user, "notifications:ack")
                            db.acknowledge_notification(
                                ntf["notification_id"],
                                current_user.username if current_user else "operator",
                            )
                            st.rerun()
                        except AuthorizationError as exc:
                            st.error(str(exc))

    with a_col:
        with st.container(border=True):
            st.subheader("Recent activity", icon=":material/timeline:", anchor=False)
            recent_events = db.list_audit_events(include_eval=False, limit=12)
            if not recent_events:
                st.caption("No activity recorded yet. Run a live workflow or demo below.")
            else:
                act_df = pd.DataFrame(
                    [
                        {
                            "Time": e["timestamp"][11:19],
                            "Category": e.get("category", "WORKFLOW"),
                            "Event": e["event_type"],
                            "Workflow": e["workflow_id"],
                            "Summary": e["summary"][:75],
                        }
                        for e in recent_events
                    ]
                )
                st.dataframe(act_df, hide_index=True, height=260, alt="Recent workflow and recovery activity")


if auto_refresh:
    st.fragment(run_every=10)(_render_live_command_center)()
else:
    _render_live_command_center()

# Interactive Live Demonstration Launcher
with st.container(border=True):
    st.subheader("Live self-healing demonstration", icon=":material/play_circle:", anchor=False)
    st.caption(
        "Execute real end-to-end workflows (3 ProBook 15 laptops, USD 3,897) to observe detection, "
        "AI investigation, counterfactual simulation, policy-guarded recovery, and DB verification."
    )
    d1, d2, d3 = st.columns(3)
    with d1:
        if st.button("Run recoverable demo", type="primary", width="stretch", icon=":material/healing:", key="cc_demo_rec"):
            try:
                orch.auth.authorize(current_user, "workflow:run")
                with st.spinner("Executing recoverable workflow lifecycle..."):
                    st.session_state["last_demo_report"] = orch.run_signature_demo(recoverable=True)
                st.rerun()
            except AuthorizationError as exc:
                st.error(str(exc))
    with d2:
        if st.button("Run unrecoverable demo", width="stretch", icon=":material/report_problem:", key="cc_demo_unrec"):
            try:
                orch.auth.authorize(current_user, "workflow:run")
                with st.spinner("Executing persistent outage scenario..."):
                    st.session_state["last_demo_report"] = orch.run_signature_demo(recoverable=False)
                st.rerun()
            except AuthorizationError as exc:
                st.error(str(exc))
    with d3:
        if st.button("Seed multi-scenario suite", width="stretch", icon=":material/bolt:", key="cc_demo_suite"):
            try:
                orch.auth.authorize(current_user, "workflow:run")
                with st.spinner("Executing 6 multi-scenario workflows..."):
                    reports = orch.run_demo_suite()
                st.session_state["last_demo_report"] = reports[1]
                st.success(f"Executed {len(reports)} demo workflows into SQLite.")
                st.rerun()
            except AuthorizationError as exc:
                st.error(str(exc))

    if "last_demo_report" in st.session_state:
        st.markdown("**Latest demonstration timeline**")
        render_lifecycle_timeline(st.session_state["last_demo_report"])

# Interactive Plotly Analytics Row
workflows = db.list_workflows(include_eval=False, limit=200)
failures = db.list_failures(include_eval=False)

ch1, ch2 = st.columns(2)
with ch1:
    with st.container(border=True):
        st.subheader("Workflow execution outcomes", icon=":material/donut_large:", anchor=False)
        if workflows:
            st.plotly_chart(
                workflow_status_donut(workflows),
                config=PLOTLY_CONFIG,
                alt="Workflow execution outcome distribution from live database",
            )
        else:
            st.caption("No workflows executed yet.")

with ch2:
    with st.container(border=True):
        st.subheader("Failures by category & severity", icon=":material/bar_chart:", anchor=False)
        if failures:
            st.plotly_chart(
                failures_by_category_bar(failures),
                config=PLOTLY_CONFIG,
                alt="Failure counts grouped by category and severity",
            )
        else:
            st.caption("No failures recorded yet.")

if workflows:
    with st.container(border=True):
        st.subheader("Recent workflow execution durations (ms)", icon=":material/speed:", anchor=False)
        st.plotly_chart(
            workflow_duration_timeline(workflows),
            config=PLOTLY_CONFIG,
            alt="Execution duration in milliseconds across recent workflows",
        )
