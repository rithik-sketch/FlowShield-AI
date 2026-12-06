"""Page 4: Recovery Center — human-in-the-loop approvals, manual recovery, rollbacks, and circuit breakers."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from dashboard.charts import PLOTLY_CONFIG, counterfactual_comparison_bar
from dashboard.components import render_page_header, status_badge
from dashboard.context import get_current_user, get_db, get_orchestrator
from engine.counterfactual import CounterfactualSimulator
from engine.failure_detector import FailureRecord
from engine.failure_memory import FailureMemoryEngine

orch = get_orchestrator()
db = get_db()
current_user = get_current_user()

render_page_header(
    "Recovery Center",
    "Human-in-the-loop recovery approvals, manual recovery & rollback triggers, circuit breakers, and invariant verification.",
    icon=":material/healing:",
    tag="SELF-HEALING CONTROL",
)

# Persistent feedback banner across st.rerun()
if "rc_feedback" in st.session_state:
    lvl, msg = st.session_state.pop("rc_feedback")
    if lvl == "success":
        st.success(msg, icon=":material/verified:")
    elif lvl == "warning":
        st.warning(msg, icon=":material/warning:")
    else:
        st.error(msg, icon=":material/error:")

# Summary KPIs
pending_approvals = db.list_human_approvals(status="PENDING", include_eval=False)
all_actions = db.list_recovery_actions(include_eval=False)
all_rollbacks = db.list_rollbacks(include_eval=False)
metrics = db.get_dashboard_metrics(include_eval=False)
breakers = orch.recovery_engine.circuit_breaker.list_all()
open_cbs = sum(1 for b in breakers if b["state"] == "OPEN")

with st.grid(4, gap="medium"):
    st.metric("Pending approvals", len(pending_approvals), border=True, height="stretch")
    st.metric("Auto-recovered workflows", metrics["recovered_workflows"], border=True, height="stretch")
    st.metric("Recovery actions logged", len(all_actions), border=True, height="stretch")
    st.metric("Rollbacks executed", len(all_rollbacks), border=True, height="stretch")

# --- Pending Human Approvals ---
with st.container(horizontal=True, vertical_alignment="center"):
    st.subheader(f"Pending human approvals ({len(pending_approvals)})", icon=":material/approval:", anchor=False)
    if st.button("Replenish catalog stock to defaults", icon=":material/inventory_2:", key="rc_restock_all"):
        try:
            orch.auth.authorize(current_user, "recovery:execute")
            db.restore_default_inventory_levels()
            st.session_state["rc_feedback"] = ("success", "Restored all product SKUs to at least default primary & backup stock levels.")
            st.rerun()
        except Exception as exc:
            st.error(str(exc))

can_approve = current_user is not None and orch.auth.has_permission(current_user, "recovery:approve")
if current_user is None:
    st.info("Sign in via the sidebar as **admin** or **approver** to approve or reject pending recoveries.", icon=":material/lock:")
elif not can_approve:
    st.warning(f"Signed in as `{current_user.username}` (`{current_user.role}`). Only `Approver` or `Admin` can approve/reject human escalations.", icon=":material/shield_person:")

if not pending_approvals:
    st.success("No workflows currently awaiting human approval.", icon=":material/check_circle:")
else:
    for apr in pending_approvals:
        payload = apr.get("payload", {})
        sku = str(payload.get("sku") or "").strip().upper()
        qty = payload.get("quantity")
        cid = str(payload.get("customer_id") or "").strip()
        item = db.get_inventory_item(sku) if sku else None
        cust = db.get_customer(cid) if cid else None
        cat = apr.get("failure_category", "")

        with st.container(border=True):
            # Card Header
            h1, h2 = st.columns([3, 1])
            with h1:
                st.markdown(
                    f"### `{apr['approval_id']}` — Workflow `{apr['workflow_id']}`",
                )
                st.markdown(
                    f"**Category:** {status_badge(cat)} &nbsp;|&nbsp; "
                    f"**Workflow Status:** {status_badge(apr.get('workflow_status', 'AWAITING_HUMAN'))} &nbsp;|&nbsp; "
                    f"**Proposed Strategy:** `{apr['proposed_strategy']}`",
                    unsafe_allow_html=True,
                )
            with h2:
                st.caption(f"Expires: {str(apr.get('expires_at') or '-')[:19]}")
                if item:
                    st.caption(
                        f"**{sku}** (Req: `{qty}`) | Primary: `{item['primary_stock']}` | Backup: `{item['backup_stock']}`"
                    )

            st.caption(f"**Details:** {apr['proposed_details']}")
            st.caption(f"**Error:** {apr['error_details']}")

            # Context-aware operator hints
            if cat == "MISSING_INFORMATION" and cust and cust.get("email"):
                st.info(
                    f"CRM lookup for `{cid}` ({cust['name']}): verified email is `{cust['email']}`. Enter missing fields below before approving.",
                    icon=":material/contact_mail:",
                )
            if item and isinstance(qty, int) and (item["primary_stock"] < qty):
                if item["backup_stock"] >= qty:
                    st.info(
                        f"Primary stock for `{sku}` is low (`{item['primary_stock']} < {qty}`), but **BACKUP warehouse** has `{item['backup_stock']}` units available.",
                        icon=":material/warehouse:",
                    )
                else:
                    st.warning(
                        f"Both Primary (`{item['primary_stock']}`) and Backup (`{item['backup_stock']}`) stock for `{sku}` are below requested `{qty}`. "
                        "Tick **Auto-restock primary stock** below before approving, or Reject.",
                        icon=":material/inventory:",
                    )

            with st.form(key=f"rc_apr_form_{apr['approval_id']}"):
                f1, f2, f3 = st.columns(3)
                reviewer = f1.text_input("Reviewer", value=current_user.username if current_user else "approver")
                new_email = f2.text_input(
                    "Customer email (correction / fill)",
                    value=str(payload.get("customer_email") or (cust["email"] if cat == "MISSING_INFORMATION" and cust and not payload.get("customer_email") else "")),
                )
                new_addr = f3.text_input(
                    "Shipping address (correction / fill)",
                    value=str(payload.get("shipping_address") or ""),
                )

                o1, o2 = st.columns(2)
                wh_default_idx = 1 if (item and isinstance(qty, int) and item["primary_stock"] < qty and item["backup_stock"] >= qty) else 0
                wh_choice = o1.selectbox(
                    "Fulfillment warehouse",
                    ["PRIMARY", "BACKUP"],
                    index=wh_default_idx,
                    key=f"rc_wh_{apr['approval_id']}",
                )
                auto_restock = o2.checkbox(
                    "Restock SKU if warehouse stock is below requested qty",
                    value=False,
                    key=f"rc_restock_{apr['approval_id']}",
                )

                notes = st.text_input("Decision notes", value="Verified and approved by operator")
                b1, b2 = st.columns(2)
                approve_btn = b1.form_submit_button(
                    "Approve & execute recovery",
                    type="primary",
                    width="stretch",
                    icon=":material/check:",
                    disabled=not can_approve,
                )
                reject_btn = b2.form_submit_button(
                    "Reject & close escalation",
                    width="stretch",
                    icon=":material/close:",
                    disabled=not can_approve,
                )

                if approve_btn:
                    # Pre-validate missing fields BEFORE consuming the single-use approval
                    if cat == "MISSING_INFORMATION" and (not new_email.strip() or not new_addr.strip()):
                        st.error("Both customer email and shipping address must be provided before approving a MISSING_INFORMATION escalation.")
                    else:
                        try:
                            if auto_restock and item and isinstance(qty, int) and qty > 0:
                                needed = qty - item["primary_stock" if wh_choice == "PRIMARY" else "backup_stock"]
                                if needed > 0:
                                    if wh_choice == "PRIMARY":
                                        db.restock_inventory(sku, primary_add=needed)
                                    else:
                                        db.restock_inventory(sku, backup_add=needed)

                            corrected = {}
                            if new_email.strip():
                                corrected["customer_email"] = new_email.strip().lower()
                            if new_addr.strip():
                                corrected["shipping_address"] = new_addr.strip()

                            ver = orch.submit_human_decision(
                                approval_id=apr["approval_id"],
                                approved=True,
                                reviewer=current_user.username if current_user else reviewer,
                                reviewer_notes=notes,
                                corrected_input=corrected or None,
                                warehouse_override=wh_choice,
                                actor=current_user,
                            )
                            if ver.outcome == "RECOVERED":
                                st.session_state["rc_feedback"] = ("success", f"Approval {apr['approval_id']} verified: {ver.outcome} — {ver.details}")
                            else:
                                st.session_state["rc_feedback"] = ("warning", f"Approval {apr['approval_id']} processed with outcome {ver.outcome}: {ver.details}")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))

                if reject_btn:
                    try:
                        ver = orch.submit_human_decision(
                            approval_id=apr["approval_id"],
                            approved=False,
                            reviewer=current_user.username if current_user else reviewer,
                            reviewer_notes=notes,
                            actor=current_user,
                        )
                        st.session_state["rc_feedback"] = ("warning", f"Approval {apr['approval_id']} rejected cleanly. Workflow marked FAILED.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

# --- Manual Recovery, Rollback & Circuit Breaker Controls ---
c_ctrl1, c_ctrl2 = st.columns(2)
with c_ctrl1:
    with st.container(border=True):
        st.subheader("Manual recovery & rollback controls", icon=":material/build:", anchor=False)
        recoverable_wfs = [
            w for w in db.list_workflows(include_eval=False, limit=100)
            if w["status"] in ("FAILED", "MAX_RETRIES_REACHED", "RECOVERY_FAILED", "AWAITING_HUMAN", "RECOVERED")
        ]
        if not recoverable_wfs:
            st.caption("No workflows eligible for manual recovery or rollback.")
        else:
            target_wf = st.selectbox("Target workflow", [w["workflow_id"] for w in recoverable_wfs], key="rc_manual_wf")
            rb_reason = st.text_input("Rollback reason", value="Operator-initiated compensating rollback", key="rc_rb_reason")
            m1, m2 = st.columns(2)
            if m1.button("Trigger manual recovery", type="primary", width="stretch", icon=":material/replay:", key="rc_manual_btn"):
                try:
                    ver = orch.manual_recover(workflow_id=target_wf, actor=current_user)
                    st.session_state["rc_feedback"] = (
                        "success" if ver.outcome == "RECOVERED" else "warning",
                        f"Manual recovery for {target_wf}: {ver.outcome} — {ver.details}",
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
            if m2.button("Execute rollback", width="stretch", icon=":material/undo:", key="rc_rb_btn"):
                try:
                    rb = orch.rollback_workflow(workflow_id=target_wf, reason=rb_reason, actor=current_user)
                    st.session_state["rc_feedback"] = (
                        "success",
                        f"Rollback {rb.rollback_id} ({rb.status}): {rb.restored_entities}",
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

with c_ctrl2:
    with st.container(border=True):
        st.subheader("Circuit breakers (CLOSED / OPEN / HALF_OPEN)", icon=":material/electrical_services:", anchor=False)
        if not breakers:
            st.caption("No circuit breaker state recorded yet (all services nominal).")
        else:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Service": b["service_name"],
                            "State": b["state"],
                            "Failures": b["failure_count"],
                            "Successes": b["success_count"],
                        }
                        for b in breakers
                    ]
                ),
                hide_index=True,
                alt="Circuit breaker state table",
            )
            reset_svc = st.selectbox("Select circuit breaker to reset", [b["service_name"] for b in breakers], key="rc_cb_sel")
            if st.button("Reset circuit breaker to CLOSED", width="stretch", icon=":material/restart_alt:", key="rc_cb_reset"):
                try:
                    orch.auth.authorize(current_user, "recovery:execute")
                    orch.recovery_engine.circuit_breaker.reset(reset_svc)
                    st.session_state["rc_feedback"] = ("success", f"Circuit breaker '{reset_svc}' reset to CLOSED.")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

# --- Counterfactual Recovery Simulator ---
with st.container(border=True):
    st.subheader("Counterfactual recovery simulator (read-only)", icon=":material/science:", anchor=False)
    failures_for_sim = db.list_failures(include_eval=False)
    if not failures_for_sim:
        st.caption("No failures available to simulate.")
    else:
        sim_wf = st.selectbox("Simulate recovery options for failed workflow", [f["workflow_id"] for f in failures_for_sim], key="rc_cf_wf")
        f_sim = next(f for f in failures_for_sim if f["workflow_id"] == sim_wf)
        wf_sim = db.get_workflow(sim_wf)
        f_rec = FailureRecord(
            failure_id=f_sim["failure_id"],
            workflow_id=f_sim["workflow_id"],
            failed_step=f_sim["failed_step"],
            failure_category=f_sim["failure_category"],
            severity=f_sim["severity"],
            error_code=f_sim["error_code"],
            error_details=f_sim["error_details"],
            signature=f_sim["signature"],
            timestamp=f_sim["timestamp"],
        )
        cf_report = CounterfactualSimulator(db).simulate_and_record(
            workflow_id=sim_wf,
            failure=f_rec,
            payload=wf_sim["payload"] if wf_sim else {},
            persist=False,
        )
        st.caption(f"State Hash: `{cf_report.state_hash}` | Recommended: `{cf_report.recommended_strategy}` — {cf_report.recommendation_reason}")
        sim_c1, sim_c2 = st.columns([3, 2])
        with sim_c1:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Strategy": o.strategy,
                            "Permitted": o.permitted_by_policy,
                            "Needs Approval": o.requires_human_approval,
                            "Est. Outcome": o.estimated_outcome,
                            "Prob": f"{o.estimated_recovery_probability:.0%}",
                            "Risk": o.risk_level,
                            "Policy Note": o.policy_note,
                        }
                        for o in cf_report.options
                    ]
                ),
                hide_index=True,
                alt="Counterfactual simulation comparison of recovery strategies",
            )
        with sim_c2:
            st.plotly_chart(
                counterfactual_comparison_bar(cf_report.options),
                config=PLOTLY_CONFIG,
                alt="Counterfactual recovery success probability comparison",
            )
        mem_cmp = FailureMemoryEngine(db).compare_strategies(
            signature=f_sim["signature"],
            failure_category=f_sim["failure_category"],
            exclude_workflow_id=sim_wf,
        )
        st.caption(f"Failure Memory: {mem_cmp['matching_incident_count']} matching historical incident(s). {mem_cmp['safety_note']}")

# --- Recovery & Rollback History ---
tab_hist, tab_rb, tab_apr_hist = st.tabs(
    ["Recovery & verification ledger", "Rollback history", "Approval history"],
    on_change="rerun",
)

with tab_hist:
    if not all_actions:
        st.info("No recovery actions executed yet.")
    else:
        rows = []
        for act in all_actions:
            ver = db.get_latest_verification(act["workflow_id"])
            rows.append(
                {
                    "Action ID": act["action_id"],
                    "Workflow ID": act["workflow_id"],
                    "Strategy": act["selected_strategy"],
                    "Retries": act["retry_count"],
                    "Execution": act["execution_status"],
                    "Verification": ver["outcome"] if ver else "PENDING",
                    "Rollback": act.get("rollback_status", "NONE"),
                    "Executed By": act.get("executed_by", "RecoveryEngine"),
                    "Timestamp": act["timestamp"],
                }
            )
        st.dataframe(pd.DataFrame(rows), hide_index=True, alt="Recovery execution and verification ledger")

        selected_act_wf = st.selectbox("Inspect before/after state & verification checks", [a["workflow_id"] for a in all_actions], key="rc_inspect_wf")
        matched = next((a for a in all_actions if a["workflow_id"] == selected_act_wf), None)
        if matched:
            c1, c2, c3 = st.columns(3)
            with c1:
                st.markdown("**Before state**")
                st.json(matched.get("before_state", {}))
            with c2:
                st.markdown("**After state**")
                st.json(matched.get("after_state", {}))
            with c3:
                ver = db.get_latest_verification(selected_act_wf)
                st.markdown("**Verification checks**")
                st.json(ver.get("checks", {}) if ver else {})

if tab_rb.open:
    with tab_rb:
        if not all_rollbacks:
            st.info("No rollbacks executed yet.")
        else:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Rollback ID": rb["rollback_id"],
                            "Workflow ID": rb["workflow_id"],
                            "Status": rb["status"],
                            "Reason": rb["reason"],
                            "Executed By": rb["executed_by"],
                            "Restored": str(rb.get("restored_entities", {})),
                            "Created At": rb["created_at"],
                        }
                        for rb in all_rollbacks
                    ]
                ),
                hide_index=True,
                alt="Rollback execution history",
            )

if tab_apr_hist.open:
    with tab_apr_hist:
        all_approvals = db.list_human_approvals(include_eval=False)
        if not all_approvals:
            st.info("No human approval requests recorded yet.")
        else:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Approval ID": a["approval_id"],
                            "Workflow ID": a["workflow_id"],
                            "Strategy": a["proposed_strategy"],
                            "Decision": a["status"],
                            "Reviewer": a["reviewer"] or "-",
                            "Notes": a["reviewer_notes"] or "-",
                            "Decided At": a["decided_at"] or "-",
                        }
                        for a in all_approvals
                    ]
                ),
                hide_index=True,
                alt="Approval decisions history",
            )
