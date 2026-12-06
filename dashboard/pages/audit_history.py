"""Page 6: Audit History — immutable ledger filterable by category, workflow, and search query."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard.components import render_page_header
from dashboard.context import get_db

db = get_db()

render_page_header(
    "Audit History",
    "Chronological audit trail of user activity, workflow events, failures, AI investigations, recoveries, approvals, and config changes.",
    icon=":material/history:",
    tag="GOVERNANCE & AUDIT LEDGER",
)

all_audit_summary = db.list_audit_events(include_eval=False, limit=1000)
with st.grid(4, gap="medium"):
    st.metric("Total audit events", len(all_audit_summary), border=True, height="stretch")
    st.metric("Failure events", sum(1 for e in all_audit_summary if e.get("category") == "FAILURE"), border=True, height="stretch")
    st.metric("Recovery events", sum(1 for e in all_audit_summary if e.get("category") == "RECOVERY"), border=True, height="stretch")
    st.metric("Approvals & security", sum(1 for e in all_audit_summary if e.get("category") in ("APPROVAL", "USER_ACTIVITY")), border=True, height="stretch")

workflows = db.list_workflows(include_eval=False, limit=300)
f1, f2, f3 = st.columns([1, 1, 2])
cat_filter = f1.selectbox(
    "Audit category",
    ["ALL", "USER_ACTIVITY", "WORKFLOW", "FAILURE", "AI", "RECOVERY", "APPROVAL", "CONFIG"],
    key="aud_cat",
)
wf_filter = f2.selectbox(
    "Workflow ID",
    ["ALL"] + [w["workflow_id"] for w in workflows],
    key="aud_wf",
)
search_txt = f3.text_input("Search audit summary or actor", placeholder="Filter by actor, event, or keyword...", key="aud_search")

events = db.list_audit_events(
    workflow_id=None if wf_filter == "ALL" else wf_filter,
    category=None if cat_filter == "ALL" else cat_filter,
    include_eval=False,
    limit=400,
)

if search_txt.strip():
    q = search_txt.strip().lower()
    events = [
        e for e in events
        if q in e["summary"].lower() or q in e["actor"].lower() or q in e["event_type"].lower()
    ]

if not events:
    st.info("No audit events match the active filters.")
else:
    ev_df = pd.DataFrame(
        [
            {
                "Timestamp": e["timestamp"],
                "Category": e.get("category", "WORKFLOW"),
                "Workflow ID": e["workflow_id"],
                "Event Type": e["event_type"],
                "Actor": e["actor"],
                "Summary": e["summary"],
            }
            for e in events
        ]
    )
    st.dataframe(ev_df, hide_index=True, alt="Filtered chronological audit events")

    with st.expander("Inspect raw audit event payload", expanded=False, icon=":material/data_object:"):
        labels = [f"{e['event_id']} | {e.get('category', 'WORKFLOW')} | {e['event_type']}" for e in events]
        selected_ev = st.selectbox("Select event", labels, key="aud_raw_sel")
        st.json(events[labels.index(selected_ev)].get("details", {}))
