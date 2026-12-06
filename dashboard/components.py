"""Reusable enterprise styling and UI helper components for the FlowShield AI dashboard."""

from __future__ import annotations

import html
import pandas as pd
import streamlit as st

from dashboard.context import get_db
from engine.orchestrator import LifecycleReport

STATUS_BADGE_COLORS = {
    "SUCCESS": "green",
    "RECOVERED": "blue",
    "AWAITING_HUMAN": "orange",
    "PENDING": "orange",
    "FAILED": "red",
    "RECOVERY_FAILED": "red",
    "MAX_RETRIES_REACHED": "orange",
    "ROLLED_BACK": "orange",
    "REJECTED": "red",
    "APPROVED": "green",
    "EXECUTED_SUCCESS": "blue",
    "DUPLICATE_BLOCKED": "violet",
    "RUNNING": "blue",
    "CLOSED": "green",
    "OPEN": "red",
    "HALF_OPEN": "orange",
}

STATUS_COLORS = {
    "SUCCESS": ("#10b981", "rgba(16, 185, 129, 0.16)"),
    "RECOVERED": ("#22d3ee", "rgba(34, 211, 238, 0.16)"),
    "AWAITING_HUMAN": ("#f59e0b", "rgba(245, 158, 11, 0.16)"),
    "PENDING": ("#f59e0b", "rgba(245, 158, 11, 0.16)"),
    "FAILED": ("#ef4444", "rgba(239, 68, 68, 0.16)"),
    "RECOVERY_FAILED": ("#ef4444", "rgba(239, 68, 68, 0.16)"),
    "MAX_RETRIES_REACHED": ("#f97316", "rgba(249, 115, 22, 0.16)"),
    "ROLLED_BACK": ("#f97316", "rgba(249, 115, 22, 0.16)"),
    "REJECTED": ("#ef4444", "rgba(239, 68, 68, 0.16)"),
    "APPROVED": ("#10b981", "rgba(16, 185, 129, 0.16)"),
    "EXECUTED_SUCCESS": ("#22d3ee", "rgba(34, 211, 238, 0.16)"),
    "DUPLICATE_BLOCKED": ("#a855f7", "rgba(168, 85, 247, 0.16)"),
    "RUNNING": ("#38bdf8", "rgba(56, 189, 248, 0.16)"),
}


def inject_custom_css() -> None:
    """Apply FlowShield AI deep obsidian-navy enterprise styling across every page."""
    st.html(
        """
        <style>
        html, body, [data-testid="stAppViewContainer"], .stApp {
            background: radial-gradient(circle at 14% 0%, #0e2246 0%, #060d1f 52%, #030712 100%);
            color: #e2e8f0;
        }
        header[data-testid="stHeader"] {
            background: rgba(5, 11, 24, 0.78);
            backdrop-filter: blur(10px);
            border-bottom: 1px solid rgba(56, 189, 248, 0.14);
        }
        [data-testid="stSidebar"] {
            background: linear-gradient(180deg, #040917 0%, #08132b 100%);
            border-right: 1px solid rgba(56, 189, 248, 0.18);
        }
        /* Hero header card */
        .fs-hero {
            background: linear-gradient(135deg, rgba(14, 32, 66, 0.94) 0%, rgba(8, 19, 42, 0.97) 100%);
            border: 1px solid rgba(56, 189, 248, 0.28);
            border-left: 4px solid #06b6d4;
            border-radius: 14px;
            padding: 1.15rem 1.45rem;
            margin-bottom: 1.15rem;
            box-shadow: 0 10px 28px rgba(0, 0, 0, 0.36);
        }
        .fs-hero-top {
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 0.75rem;
            margin-bottom: 0.25rem;
        }
        .fs-hero-tag {
            display: inline-block;
            padding: 0.16rem 0.62rem;
            border-radius: 999px;
            font-size: 0.72rem;
            font-weight: 700;
            letter-spacing: 0.06em;
            text-transform: uppercase;
            color: #22d3ee;
            background: rgba(6, 182, 212, 0.14);
            border: 1px solid rgba(34, 211, 238, 0.35);
        }
        .fs-hero-title {
            font-size: 1.55rem;
            font-weight: 700;
            color: #f8fafc;
            margin: 0;
            letter-spacing: -0.015em;
        }
        .fs-hero-sub {
            color: #94a3b8;
            font-size: 0.92rem;
            margin: 0.25rem 0 0 0;
        }
        /* Metric cards */
        div[data-testid="stMetric"] {
            background: linear-gradient(180deg, rgba(13, 27, 56, 0.92) 0%, rgba(8, 18, 38, 0.96) 100%);
            border: 1px solid rgba(56, 189, 248, 0.22);
            border-top: 2px solid #06b6d4;
            border-radius: 12px;
            padding: 0.85rem 1.05rem;
            box-shadow: 0 6px 16px rgba(0, 0, 0, 0.26);
        }
        div[data-testid="stMetricLabel"] p {
            color: #94a3b8 !important;
            font-size: 0.76rem !important;
            font-weight: 600 !important;
            text-transform: uppercase;
            letter-spacing: 0.045em;
        }
        div[data-testid="stMetricValue"] {
            color: #f8fafc !important;
            font-weight: 700 !important;
        }
        /* Bordered containers */
        div[data-testid="stVerticalBlockBorderWrapper"] > div {
            border-radius: 12px !important;
        }
        /* Primary gradient buttons */
        .stButton > button[kind="primary"], .stFormSubmitButton > button[kind="primary"] {
            background: linear-gradient(90deg, #0284c7 0%, #06b6d4 100%) !important;
            color: #f8fafc !important;
            border: none !important;
            font-weight: 600 !important;
            box-shadow: 0 4px 14px rgba(6, 182, 212, 0.28);
        }
        .stButton > button[kind="secondary"], .stFormSubmitButton > button[kind="secondary"] {
            background: rgba(15, 31, 61, 0.92) !important;
            color: #e2e8f0 !important;
            border: 1px solid rgba(56, 189, 248, 0.28) !important;
        }
        /* Tabs */
        .stTabs [data-baseweb="tab-list"] {
            gap: 0.45rem;
            border-bottom: 1px solid rgba(56, 189, 248, 0.18);
        }
        .stTabs [data-baseweb="tab"] {
            background: rgba(12, 25, 51, 0.72);
            border-radius: 8px 8px 0 0;
            color: #94a3b8;
            padding: 0.45rem 1rem;
        }
        .stTabs [aria-selected="true"] {
            background: rgba(6, 182, 212, 0.16) !important;
            color: #38bdf8 !important;
            border-bottom: 2px solid #38bdf8 !important;
        }
        /* Badges & callout panels */
        .fs-badge {
            display: inline-block;
            padding: 0.18rem 0.65rem;
            border-radius: 999px;
            font-size: 0.74rem;
            font-weight: 700;
            letter-spacing: 0.03em;
        }
        .fs-panel-fact {
            background: rgba(16, 185, 129, 0.08);
            border: 1px solid rgba(16, 185, 129, 0.32);
            border-left: 3px solid #10b981;
            border-radius: 10px;
            padding: 0.85rem 1rem;
            margin-bottom: 0.75rem;
        }
        .fs-panel-assumption {
            background: rgba(245, 158, 11, 0.08);
            border: 1px solid rgba(245, 158, 11, 0.32);
            border-left: 3px solid #f59e0b;
            border-radius: 10px;
            padding: 0.85rem 1rem;
            margin-bottom: 0.75rem;
        }
        </style>
        """
    )


def status_badge(status: str) -> str:
    """Return an HTML status pill badge with consistent semantics."""
    fg, bg = STATUS_COLORS.get(status, ("#cbd5e1", "rgba(148, 163, 184, 0.14)"))
    safe_status = html.escape(status)
    return (
        f'<span class="fs-badge" style="color:{fg};background:{bg};'
        f'border:1px solid {fg}44;">{safe_status}</span>'
    )


def render_status_badge(status: str) -> None:
    """Render a native Streamlit status badge."""
    color = STATUS_BADGE_COLORS.get(status, "gray")
    st.badge(status, color=color)


def render_page_header(
    title: str,
    subtitle: str,
    *,
    icon: str = ":material/shield:",
    tag: str = "FLOWSHIELD AI",
) -> None:
    """Render a polished enterprise hero header banner."""
    inject_custom_css()
    safe_title = html.escape(title)
    safe_sub = html.escape(subtitle)
    safe_tag = html.escape(tag)
    st.html(
        f"""
        <div class="fs-hero">
            <div class="fs-hero-top">
                <span class="fs-hero-tag">{safe_tag}</span>
            </div>
            <div class="fs-hero-title">{safe_title}</div>
            <p class="fs-hero-sub">{safe_sub}</p>
        </div>
        """
    )


def render_lifecycle_timeline(report: LifecycleReport) -> None:
    """Display step-by-step live timeline for a workflow lifecycle execution."""
    db = get_db()
    wf = db.get_workflow(report.workflow_id)
    steps = db.get_steps(report.workflow_id)
    audit = db.list_audit_events(workflow_id=report.workflow_id)

    with st.container(horizontal=True, vertical_alignment="center"):
        st.markdown(f"**Workflow:** `{report.workflow_id}`")
        st.markdown(f"**Order:** `{wf['order_id'] if wf else '-'}`")
        render_status_badge(report.final_status)

    if steps:
        step_df = pd.DataFrame(
            [
                {
                    "Attempt": s["attempt_number"],
                    "Step ID": s["step_id"],
                    "Step": s["step_label"],
                    "Status": s["status"],
                    "Duration (ms)": s["duration_ms"],
                    "Error": s["error_message"] or "-",
                }
                for s in steps
            ]
        )
        st.dataframe(
            step_df,
            hide_index=True,
            alt="Step-by-step workflow execution timeline",
        )

    c1, c2 = st.columns(2)
    with c1:
        if report.investigation:
            inv = report.investigation.result
            with st.container(border=True):
                st.markdown("**AI investigation summary**")
                st.info(
                    f"**Source:** `{report.investigation.analysis_source}` | "
                    f"**Type:** `{inv.failure_type}` | **Confidence:** `{inv.confidence:.0%}`\n\n"
                    f"**Root cause:** {inv.root_cause}\n\n"
                    f"**Recommended action:** `{inv.recommended_action}` — {inv.reason}",
                    title="Root cause & recommendation",
                    icon=":material/psychology:",
                )
    with c2:
        if report.verification:
            ver = report.verification
            with st.container(border=True):
                st.markdown("**Verification outcome**")
                if ver.outcome == "RECOVERED":
                    st.success(ver.details, title=f"Verified: {ver.outcome}", icon=":material/verified:")
                else:
                    st.warning(ver.details, title=f"Outcome: {ver.outcome}", icon=":material/gpp_maybe:")
                st.json(ver.checks)

    if audit:
        with st.expander("Complete chronological audit timeline", expanded=False, icon=":material/history:"):
            audit_df = pd.DataFrame(
                [
                    {
                        "Timestamp": a["timestamp"],
                        "Category": a.get("category", "WORKFLOW"),
                        "Event": a["event_type"],
                        "Actor": a["actor"],
                        "Summary": a["summary"],
                    }
                    for a in audit
                ]
            )
            st.dataframe(audit_df, hide_index=True, alt="Chronological workflow audit events")
