"""Page 2: Workflow Monitor — searchable executions, logs, retry history, dependency health, and visual builder."""

from __future__ import annotations

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from auth import AuthorizationError
from config import DEFAULT_CUSTOMERS, DEFAULT_INVENTORY
from dashboard.components import render_page_header
from dashboard.context import get_current_user, get_db, get_orchestrator
from database import new_id
from engine.visual_builder import (
    VALID_STEP_TYPES,
    VisualWorkflowService,
    WorkflowEdge,
    WorkflowNode,
    apply_node_positions,
    render_draggable_canvas_html,
    validate_visual_workflow,
)
from engine.workflow import FailureInjection

orch = get_orchestrator()
db = get_db()
current_user = get_current_user()
visual_service = VisualWorkflowService(db)

render_page_header(
    "Workflow Monitor",
    "Inspect executions, step logs, retry history, dependency health, fault injection, and visual pipelines.",
    icon=":material/monitoring:",
    tag="PIPELINE TELEMETRY",
)

tab_monitor, tab_sim, tab_visual = st.tabs(
    ["Execution monitor & dependencies", "Fault simulator", "Visual workflow builder"],
    on_change="rerun",
)

# --- TAB 1: Execution Monitor & Dependency Status ---
with tab_monitor:
    st.subheader("Dependency & circuit breaker status", icon=":material/hub:", anchor=False)
    db_health = db.health_check()
    inventory_items = db.list_inventory()
    low_stock_skus = [i["sku"] for i in inventory_items if i["primary_stock"] <= 2]
    breakers = {b["service_name"]: b for b in orch.recovery_engine.circuit_breaker.list_all()}

    with st.grid(4, gap="medium"):
        st.metric("SQLite persistence", "Connected" if db_health["database_ok"] else "Error", border=True, height="stretch")
        st.metric("Primary stock health", f"{len(inventory_items) - len(low_stock_skus)}/{len(inventory_items)} OK", border=True, height="stretch")
        open_cb = sum(1 for b in breakers.values() if b["state"] == "OPEN")
        st.metric("Circuit breakers", f"{open_cb} OPEN" if open_cb else "All CLOSED", border=True, height="stretch")
        st.metric("Tracked workflows", db_health["active_workflows"], border=True, height="stretch")

    if breakers:
        cb_df = pd.DataFrame(
            [
                {
                    "Service / Step": name,
                    "State": b["state"],
                    "Failures": b["failure_count"],
                    "Successes": b["success_count"],
                    "Last Failure": b.get("last_failure_at") or "-",
                }
                for name, b in breakers.items()
            ]
        )
        st.dataframe(cb_df, hide_index=True, alt="Service dependency circuit breaker states")

    st.subheader("Workflow executions", icon=":material/list_alt:", anchor=False)
    workflows = db.list_workflows(include_eval=False, limit=250)
    if not workflows:
        st.info("No workflows executed yet. Launch a scenario in the Fault simulator tab or Command Center.")
    else:
        f1, f2, f3 = st.columns([2, 1, 1])
        search_q = f1.text_input("Search workflows", placeholder="Search workflow ID, order ID, or SKU...", key="wm_search")
        all_statuses = sorted({w["status"] for w in workflows})
        sel_statuses = f2.multiselect("Filter status", all_statuses, default=[], key="wm_status_filter")
        all_modes = sorted({w["execution_mode"] for w in workflows})
        sel_modes = f3.multiselect("Execution mode", all_modes, default=[], key="wm_mode_filter")

        filtered = workflows
        if search_q.strip():
            q = search_q.strip().lower()
            filtered = [
                w for w in filtered
                if q in w["workflow_id"].lower()
                or q in w["order_id"].lower()
                or q in str(w.get("payload", {}).get("sku", "")).lower()
            ]
        if sel_statuses:
            filtered = [w for w in filtered if w["status"] in sel_statuses]
        if sel_modes:
            filtered = [w for w in filtered if w["execution_mode"] in sel_modes]

        wf_df = pd.DataFrame(
            [
                {
                    "Workflow ID": w["workflow_id"],
                    "Order / Ref": w["order_id"],
                    "Process": w["process_name"],
                    "Status": w["status"],
                    "Recovery": w["recovery_status"],
                    "Failed Step": w["failed_step"] or "-",
                    "Duration (ms)": w["total_duration_ms"],
                    "Mode": w["execution_mode"],
                    "Created At": w["created_at"],
                }
                for w in filtered
            ]
        )
        st.dataframe(wf_df, hide_index=True, alt="Filtered list of workflow executions")

        if filtered:
            selected_wf = st.selectbox(
                "Inspect workflow logs, error details & retry history",
                [w["workflow_id"] for w in filtered],
                key="wm_selected_wf",
            )
            wf_detail = db.get_workflow(selected_wf)
            steps = db.get_steps(selected_wf)
            executions = db.list_workflow_executions(selected_wf)
            rec_actions = [a for a in db.list_recovery_actions(include_eval=False) if a["workflow_id"] == selected_wf]
            latest_fail = db.get_latest_failure(selected_wf)

            if latest_fail:
                st.error(
                    f"[{latest_fail['error_code']}] {latest_fail['error_details']} (Category: {latest_fail['failure_category']}, Severity: {latest_fail['severity']})",
                    title=f"Error at step '{latest_fail['failed_step']}'",
                    icon=":material/error:",
                )

            d_left, d_right = st.columns(2)
            with d_left:
                st.markdown("**Step execution logs**")
                if steps:
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {
                                    "Attempt": s["attempt_number"],
                                    "Step": s["step_label"],
                                    "Status": s["status"],
                                    "Duration (ms)": s["duration_ms"],
                                    "Error": s["error_message"] or "-",
                                    "Timestamp": s["timestamp"],
                                }
                                for s in steps
                            ]
                        ),
                        hide_index=True,
                        alt="Workflow step execution logs",
                    )
                else:
                    st.caption("No step logs recorded.")

            with d_right:
                st.markdown("**Execution & retry history**")
                if executions:
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {
                                    "Execution ID": ex["execution_id"],
                                    "Attempt": ex["attempt_number"],
                                    "Mode": ex["execution_mode"],
                                    "Status": ex["status"],
                                    "Duration (ms)": ex["duration_ms"],
                                    "Triggered By": ex["triggered_by"],
                                }
                                for ex in executions
                            ]
                        ),
                        hide_index=True,
                        alt="Workflow execution attempts",
                    )
                if rec_actions:
                    st.dataframe(
                        pd.DataFrame(
                            [
                                {
                                    "Action ID": a["action_id"],
                                    "Strategy": a["selected_strategy"],
                                    "Retries": a["retry_count"],
                                    "Status": a["execution_status"],
                                    "Timestamp": a["timestamp"],
                                }
                                for a in rec_actions
                            ]
                        ),
                        hide_index=True,
                        alt="Workflow retry and recovery history",
                    )
                elif wf_detail:
                    st.caption(f"Payload snapshot: SKU={wf_detail['payload'].get('sku')}, Qty={wf_detail['payload'].get('quantity')}")

# --- TAB 2: Fault Simulator ---
if tab_sim.open:
    with tab_sim:
        st.subheader("Launch workflow / simulate controlled failure scenario", icon=":material/bug_report:", anchor=False)
        scenario_choice = st.selectbox(
            "Select execution scenario",
            [
                "Healthy Order (All 6 Steps Succeed)",
                "API Timeout (Recoverable via Backoff Retry)",
                "Database Connection Failure (Auto-Reconnect & Retry)",
                "Network Failure (Transient Socket Reset)",
                "Transient Inventory Service Outage (Recoverable via Retry)",
                "Repeated Service Failures (Circuit Breaker Demo)",
                "Persistent Inventory Outage (Exhausts Max Retries -> Escalate)",
                "Missing Customer Email (Requires Human Input)",
                "Safe Input Formatting Normalization (Whitespace / Lowercase)",
                "Backup Warehouse Fallback (Primary Depleted)",
                "Permanent Inventory Shortage (Requires Escalation)",
                "Duplicate Payment / Execution Risk (Idempotency Block)",
                "Suspended Customer Account (Permanent Business Rule)",
            ],
            key="wm_scenario_choice",
        )
        c1, c2, c3, c4 = st.columns(4)
        customer_id = c1.selectbox("Customer ID", list(DEFAULT_CUSTOMERS.keys()), index=0, key="wm_cust")
        sku = c2.selectbox("Product SKU", list(DEFAULT_INVENTORY.keys()), index=0, key="wm_sku")
        quantity = c3.number_input("Quantity", min_value=-5, max_value=100, value=2, step=1, key="wm_qty")
        custom_order_id = c4.text_input("Order ID (auto if blank)", value="", key="wm_ord_id")

        if st.button("Execute workflow", type="primary", icon=":material/play_arrow:", key="wm_exec_btn"):
            oid = custom_order_id.strip() or new_id("ORD")
            cust = DEFAULT_CUSTOMERS[customer_id]
            payload = {
                "order_id": oid,
                "idempotency_key": f"KEY-{oid}",
                "customer_id": customer_id,
                "customer_email": cust["email"],
                "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
                "sku": sku,
                "quantity": int(quantity),
                "currency": "USD",
            }
            injection = None

            if scenario_choice.startswith("API Timeout"):
                injection = FailureInjection(
                    target_step="verify_customer",
                    error_code="API_TIMEOUT",
                    error_message="Customer verification API timed out after 5000ms",
                    fail_until_attempt=1,
                )
            elif scenario_choice.startswith("Database Connection Failure"):
                injection = FailureInjection(
                    target_step="reserve_inventory",
                    error_code="DB_CONNECTION_ERROR",
                    error_message="Database connection pool exhausted during reservation",
                    fail_until_attempt=1,
                )
            elif scenario_choice.startswith("Network Failure"):
                injection = FailureInjection(
                    target_step="generate_invoice",
                    error_code="NETWORK_ERROR",
                    error_message="Network connection reset by upstream billing gateway",
                    fail_until_attempt=1,
                )
            elif scenario_choice.startswith("Transient Inventory"):
                injection = FailureInjection(
                    target_step="reserve_inventory",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Inventory reservation microservice returned HTTP 503 Service Unavailable",
                    fail_until_attempt=1,
                )
            elif scenario_choice.startswith("Repeated Service Failures"):
                injection = FailureInjection(
                    target_step="reserve_inventory",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Repeated upstream 503 failure",
                    fail_until_attempt=99,
                )
            elif scenario_choice.startswith("Persistent Inventory"):
                injection = FailureInjection(
                    target_step="reserve_inventory",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Inventory reservation microservice returned HTTP 503 Service Unavailable",
                    fail_until_attempt=99,
                )
            elif scenario_choice.startswith("Missing Customer Email"):
                payload["customer_email"] = ""
            elif scenario_choice.startswith("Safe Input Formatting"):
                payload["customer_email"] = f"  {cust['email'].upper()}  "
                payload["sku"] = f" {sku.lower()} "
            elif scenario_choice.startswith("Backup Warehouse Fallback"):
                with db.connect() as conn:
                    conn.execute("UPDATE inventory SET primary_stock = 0 WHERE sku = ?", (sku,))
            elif scenario_choice.startswith("Permanent Inventory Shortage"):
                payload["quantity"] = 50
            elif scenario_choice.startswith("Suspended Customer Account"):
                payload["customer_id"] = "CUST-9999"
                payload["customer_email"] = DEFAULT_CUSTOMERS["CUST-9999"]["email"]
            elif scenario_choice.startswith("Duplicate Payment"):
                orch.run_order_workflow(payload, scenario_tag="duplicate_original", actor=current_user)

            try:
                with st.spinner("Executing workflow pipeline..."):
                    report = orch.run_order_workflow(
                        payload,
                        execution_mode="SIMULATED",
                        scenario_tag=scenario_choice,
                        injection=injection,
                        actor=current_user,
                    )
                if report.final_status in ("SUCCESS", "RECOVERED"):
                    st.success(f"Workflow `{report.workflow_id}` completed with status `{report.final_status}`.")
                elif report.final_status == "AWAITING_HUMAN":
                    st.warning(f"Workflow `{report.workflow_id}` paused: `{report.final_status}`.")
                else:
                    st.error(f"Workflow `{report.workflow_id}` ended with status `{report.final_status}`.")
            except AuthorizationError as exc:
                st.error(str(exc))

# --- TAB 3: Visual Workflow Builder ---
if tab_visual.open:
    with tab_visual:
        v_defn = st.session_state["visual_defn"]
        saved_defs = db.list_workflow_definitions()
        saved_names = [d["name"] for d in saved_defs] or [v_defn.name]
        if v_defn.name not in saved_names:
            saved_names.insert(0, v_defn.name)

        sel_col, name_col, load_col = st.columns([2, 2, 1], vertical_alignment="bottom")
        chosen_def_name = sel_col.selectbox("Saved workflows", saved_names, index=saved_names.index(v_defn.name), key="vis_saved")
        new_def_name = name_col.text_input("Active workflow name", value=v_defn.name, key="vis_name")
        if new_def_name.strip():
            v_defn.name = new_def_name.strip()
        if load_col.button("Load selected", width="stretch", key="vis_load"):
            loaded_def = visual_service.load(chosen_def_name)
            if loaded_def:
                st.session_state["visual_defn"] = loaded_def
                st.session_state.pop("last_drag_synced", None)
                st.rerun()

        synced_raw = st.text_input("Dragged Layout Sync", key="drag_sync_input", label_visibility="collapsed")
        if synced_raw and synced_raw != st.session_state.get("last_drag_synced"):
            try:
                apply_node_positions(v_defn, synced_raw)
                st.session_state["last_drag_synced"] = synced_raw
                if current_user and orch.auth.has_permission(current_user, "workflow:configure"):
                    visual_service.save(v_defn, created_by=current_user.username)
            except Exception:
                pass

        last_v_report = st.session_state.get("last_visual_report")
        node_statuses: dict[str, str] = {}
        if last_v_report:
            steps_v = db.get_steps(last_v_report.workflow_id)
            executed_names = {s["step_name"] for s in steps_v}
            for s in steps_v:
                node_statuses[s["step_name"]] = s["status"]
            for n in v_defn.nodes:
                if n.step_name not in executed_names and n.step_name != "escalate_human":
                    node_statuses[n.step_name] = "SKIPPED"
        components.html(render_draggable_canvas_html(v_defn, node_statuses), height=340)

        vc1, vc2, vc3 = st.columns(3)
        with vc1:
            with st.form("add_node_form"):
                st.markdown("**Add / move node**")
                n_id = st.text_input("Node ID", value=f"N{len(v_defn.nodes)+1}")
                n_step = st.selectbox("Step type", list(VALID_STEP_TYPES.keys()))
                nx = st.number_input("X", 0, 1200, 100, step=20)
                ny = st.number_input("Y", 0, 400, 180, step=20)
                if st.form_submit_button("Add / update node"):
                    v_defn.nodes = [n for n in v_defn.nodes if n.node_id != n_id]
                    v_defn.nodes.append(WorkflowNode(n_id, n_step, VALID_STEP_TYPES[n_step], int(nx), int(ny)))
                    st.rerun()
        with vc2:
            with st.form("connect_edge_form"):
                st.markdown("**Connect / remove edge**")
                node_ids = [n.node_id for n in v_defn.nodes]
                src_n = st.selectbox("Source", node_ids, key="edge_src")
                tgt_n = st.selectbox("Target", node_ids, key="edge_tgt")
                cond = st.selectbox("Condition", ["ON_SUCCESS", "ON_FAILURE"])
                if st.form_submit_button("Add edge"):
                    v_defn.edges.append(WorkflowEdge(src_n, tgt_n, cond))
                    st.rerun()
        with vc3:
            st.markdown("**Validate, save & execute**")
            ok_v, errs_v = validate_visual_workflow(v_defn)
            if ok_v:
                st.success("Visual workflow structure is valid.")
            else:
                st.error("; ".join(errs_v))
            if st.button("Save definition", width="stretch", key="vis_save"):
                try:
                    orch.auth.authorize(current_user, "workflow:configure")
                    visual_service.save(v_defn, created_by=current_user.username if current_user else "system")
                    st.success(f"Saved `{v_defn.name}`.")
                except Exception as exc:
                    st.error(str(exc))
            if st.button("Execute visual workflow", type="primary", width="stretch", key="vis_exec"):
                try:
                    oid = new_id("ORD-VIS")
                    rep = orch.run_visual_workflow(
                        v_defn,
                        {
                            "order_id": oid,
                            "idempotency_key": f"VIS-{oid}",
                            "customer_id": "CUST-1001",
                            "customer_email": "alice.johnson@acme-corp.com",
                            "shipping_address": "500 Tech Park Blvd, Austin, TX 78701",
                            "sku": "DOCK-USBC-PRO",
                            "quantity": 2,
                            "currency": "USD",
                        },
                        actor=current_user,
                    )
                    st.session_state["last_visual_report"] = rep
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
