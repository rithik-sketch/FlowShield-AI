"""Interactive Plotly visualization builders for the FlowShield AI dashboard."""

from __future__ import annotations

from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

PLOTLY_CONFIG = {"displaylogo": False, "scrollZoom": False}

STATUS_PALETTE = {
    "SUCCESS": "#10b981",
    "RECOVERED": "#06b6d4",
    "AWAITING_HUMAN": "#f59e0b",
    "FAILED": "#ef4444",
    "RECOVERY_FAILED": "#dc2626",
    "MAX_RETRIES_REACHED": "#f97316",
    "ROLLED_BACK": "#fb923c",
    "DUPLICATE_BLOCKED": "#a855f7",
    "RUNNING": "#38bdf8",
}


def _apply_enterprise_layout(fig: go.Figure, *, height: int = 310, title: str | None = None) -> go.Figure:
    fig.update_layout(
        template="plotly_dark",
        title=title,
        height=height,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(10, 22, 46, 0.55)",
        font={"family": "Inter, Segoe UI, sans-serif", "color": "#e2e8f0", "size": 12},
        margin={"l": 20, "r": 20, "t": 44 if title else 24, "b": 24},
        legend={"orientation": "h", "yanchor": "bottom", "y": 1.02, "x": 0},
    )
    fig.update_xaxes(gridcolor="rgba(148, 163, 184, 0.12)", zeroline=False)
    fig.update_yaxes(gridcolor="rgba(148, 163, 184, 0.12)", zeroline=False)
    return fig


def workflow_status_donut(workflows: list[dict[str, Any]]) -> go.Figure:
    """Donut chart of workflow execution statuses."""
    df = pd.DataFrame(workflows)
    counts = df["status"].value_counts().reset_index()
    counts.columns = ["Status", "Count"]
    fig = px.pie(
        counts,
        names="Status",
        values="Count",
        hole=0.55,
        color="Status",
        color_discrete_map=STATUS_PALETTE,
    )
    fig.update_traces(textposition="inside", textinfo="percent+value")
    return _apply_enterprise_layout(fig, height=300)


def failures_by_category_bar(failures: list[dict[str, Any]]) -> go.Figure:
    """Horizontal bar chart of detected failures by category and severity."""
    df = pd.DataFrame(failures)
    grouped = df.groupby(["failure_category", "severity"]).size().reset_index(name="Count")
    fig = px.bar(
        grouped,
        x="Count",
        y="failure_category",
        color="severity",
        orientation="h",
        color_discrete_map={
            "CRITICAL": "#ef4444",
            "HIGH": "#f97316",
            "MEDIUM": "#f59e0b",
            "LOW": "#38bdf8",
        },
        labels={"failure_category": "Category", "Count": "Incidents"},
    )
    fig.update_layout(yaxis={"categoryorder": "total ascending"})
    return _apply_enterprise_layout(fig, height=300)


def workflow_duration_timeline(workflows: list[dict[str, Any]]) -> go.Figure:
    """Scatter/bar timeline of workflow execution duration over recent runs."""
    df = pd.DataFrame(workflows[:40])
    df = df.iloc[::-1].reset_index(drop=True)
    fig = px.bar(
        df,
        x="workflow_id",
        y="total_duration_ms",
        color="status",
        color_discrete_map=STATUS_PALETTE,
        hover_data=["order_id", "process_name", "recovery_status"],
        labels={"workflow_id": "Workflow", "total_duration_ms": "Duration (ms)"},
    )
    fig.update_xaxes(showticklabels=False)
    return _apply_enterprise_layout(fig, height=280)


def risk_vs_anomaly_scatter(ranked_workflows: list[dict[str, Any]]) -> go.Figure:
    """Interactive scatter plot comparing ML Risk Score vs Isolation Forest Anomaly Score."""
    df = pd.DataFrame(ranked_workflows)
    df["Anomaly Flag"] = df["is_anomaly"].map({True: "Anomaly", False: "Normal"})
    fig = px.scatter(
        df,
        x="anomaly_score",
        y="risk_score",
        color="Anomaly Flag",
        size="quantity",
        hover_data=["workflow_id", "sku", "status", "top_risk_factor"],
        color_discrete_map={"Anomaly": "#ef4444", "Normal": "#06b6d4"},
        labels={"anomaly_score": "Isolation Forest Anomaly Score", "risk_score": "ML Risk Score (0-100)"},
    )
    fig.add_hline(y=75, line_dash="dash", line_color="#ef4444", annotation_text="Critical Risk (75)")
    return _apply_enterprise_layout(fig, height=320)


def failure_trends_bar(failures: list[dict[str, Any]]) -> go.Figure:
    """Trend chart of failures over time grouped by category."""
    df = pd.DataFrame(failures)
    df["ts_bucket"] = pd.to_datetime(df["timestamp"]).dt.strftime("%Y-%m-%d %H:%M")
    grouped = df.groupby(["ts_bucket", "failure_category"]).size().reset_index(name="Count")
    fig = px.bar(
        grouped,
        x="ts_bucket",
        y="Count",
        color="failure_category",
        labels={"ts_bucket": "Time Window (UTC)", "Count": "Failures"},
    )
    return _apply_enterprise_layout(fig, height=300)


def counterfactual_comparison_bar(options: list[Any]) -> go.Figure:
    """Grouped bar chart comparing counterfactual recovery strategy success probabilities."""
    df = pd.DataFrame(
        [
            {
                "Strategy": o.strategy,
                "Success Probability (%)": round(o.estimated_recovery_probability * 100.0, 1),
                "Outcome": o.estimated_outcome,
                "Risk": o.risk_level,
            }
            for o in options
        ]
    )
    fig = px.bar(
        df,
        x="Strategy",
        y="Success Probability (%)",
        color="Outcome",
        text="Success Probability (%)",
        color_discrete_map={
            "LIKELY_RECOVERED": "#10b981",
            "REQUIRES_HUMAN_APPROVAL": "#f59e0b",
            "BLOCKED_BY_POLICY": "#ef4444",
        },
    )
    fig.update_traces(texttemplate="%{text}%", textposition="outside")
    fig.update_yaxes(range=[0, 115])
    return _apply_enterprise_layout(fig, height=280)


def evaluation_outcomes_bar(results: list[dict[str, Any]]) -> go.Figure:
    """Horizontal stacked bar chart of evaluation scenario outcomes by category."""
    df = pd.DataFrame(results)
    summary = df.groupby(["category", "actual_status"]).size().reset_index(name="Count")
    fig = px.bar(
        summary,
        x="Count",
        y="category",
        color="actual_status",
        orientation="h",
        color_discrete_map=STATUS_PALETTE,
        labels={"category": "Scenario Category", "Count": "Scenarios"},
    )
    return _apply_enterprise_layout(fig, height=340)
