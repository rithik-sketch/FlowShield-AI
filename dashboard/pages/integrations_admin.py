"""Page 8: Integrations, REST API & Admin Security Console."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from auth import AuthorizationError
from config import get_settings
from dashboard.components import render_page_header
from dashboard.context import get_current_user, get_db, get_orchestrator
from integrations.github_integration import GitHubActionsMonitor
from integrations.prometheus_metrics import get_prometheus_telemetry
from integrations.slack_integration import SlackNotifier
from integrations.sponsor_integrations import OlostepClient
from services.security import generate_api_key, mask_secret

orch = get_orchestrator()
db = get_db()
settings = get_settings()
current_user = get_current_user()

render_page_header(
    "Integrations & Security",
    "GitHub Actions CI/CD monitoring, Slack alerting, Prometheus metrics, FastAPI REST API keys, and database backups.",
    icon=":material/extension:",
    tag="INTEGRATIONS & SECURITY",
)

with st.grid(4, gap="medium"):
    st.metric("GitHub Actions", "Configured" if settings.has_github_config else "Webhook / Demo Ready", border=True, height="stretch")
    st.metric("Slack Alerting", "Configured" if settings.has_slack_config else "Standby", border=True, height="stretch")
    st.metric("Prometheus /metrics", "Enabled" if settings.prometheus_enabled else "Disabled", border=True, height="stretch")
    st.metric("Registered Users", len(db.list_users()), border=True, height="stretch")

tab_gh, tab_slack, tab_sponsors, tab_prom, tab_sec = st.tabs(
    [
        "GitHub Actions",
        "Slack alerts",
        "Olostep",
        "Prometheus & REST API",
        "Security, users & DB backup",
    ],
    on_change="rerun",
)

# --- TAB 1: GitHub Actions ---
with tab_gh:
    st.subheader("GitHub Actions workflow monitor", icon=":material/code:", anchor=False)
    import os
    gh_demo = os.getenv("GITHUB_DEMO_MODE", "").strip().lower() == "true"
    st.markdown(
        f"**Repository:** `{settings.github_repo or ('flowshield-ai/demo-repo (Demo)' if gh_demo else 'Not configured')}` &nbsp;|&nbsp; "
        f"**Token:** `{'DEMO MODE' if (gh_demo and not settings.github_token) else mask_secret(settings.github_token)}` &nbsp;|&nbsp; "
        f"**Webhook HMAC Secret:** `{'DEMO MODE' if (gh_demo and not settings.github_webhook_secret) else mask_secret(settings.github_webhook_secret)}`"
    )
    gh_monitor = GitHubActionsMonitor(db)
    c1, c2 = st.columns(2)
    with c1:
        if st.button("Sync recent GitHub Actions runs", type="primary", width="stretch", icon=":material/sync:", key="int_gh_sync"):
            try:
                orch.auth.authorize(current_user, "integrations:sync")
                with st.spinner("Polling GitHub Actions API..."):
                    res = gh_monitor.sync_and_detect_failures()
                st.success(f"Synced GitHub Actions; processed {len(res)} failed CI run(s).")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    with c2:
        if st.button("Ingest sample failed CI/CD event (Demo)", width="stretch", icon=":material/bug_report:", key="int_gh_demo"):
            try:
                orch.auth.authorize(current_user, "workflow:run")
                import time as _t

                sample_run = {
                    "workflow_run": {
                        "id": int(_t.time() * 1000) % 10_000_000,
                        "name": "CI Build & Pytest Pipeline",
                        "conclusion": "failure",
                        "head_branch": "main",
                        "head_sha": "a1b2c3d4e5f6",
                        "html_url": "https://github.com/flowshield/demo-repo/actions/runs/101",
                        "error_summary": "Integration test suite failed with upstream gateway 503 timeout",
                    },
                    "repository": {"full_name": settings.github_repo or "flowshield/demo-repo"},
                }
                res = gh_monitor.ingest_workflow_run(sample_run)
                st.success(f"Created workflow `{res.workflow_id}` & incident `{res.incident_id}` with AI investigation `{res.investigation_id}`.")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))

    gh_incidents = [i for i in db.list_incidents(include_eval=False) if i["source"] == "GITHUB_ACTIONS"]
    if gh_incidents:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Incident ID": i["incident_id"],
                        "Workflow ID": i["workflow_id"],
                        "Title": i["title"],
                        "Severity": i["severity"],
                        "Status": i["status"],
                        "Ref": i.get("external_ref") or "-",
                        "Created At": i["created_at"],
                    }
                    for i in gh_incidents
                ]
            ),
            hide_index=True,
            alt="Incidents ingested from GitHub Actions",
        )

# --- TAB 2: Slack ---
if tab_slack.open:
    with tab_slack:
        st.subheader("Slack real-time notifications", icon=":material/forum:", anchor=False)
        import os
        slack_demo = os.getenv("SLACK_DEMO_MODE", "").strip().lower() == "true"
        st.markdown(
            f"**Channel:** `{settings.slack_channel}` &nbsp;|&nbsp; "
            f"**Webhook URL:** `{'DEMO MODE' if (slack_demo and not settings.slack_webhook_url) else mask_secret(settings.slack_webhook_url)}` &nbsp;|&nbsp; "
            f"**Bot Token:** `{'DEMO MODE' if (slack_demo and not settings.slack_bot_token) else mask_secret(settings.slack_bot_token)}`"
        )
        if st.button("Send test Slack alert", type="primary", icon=":material/send:", key="int_slack_test"):
            try:
                orch.auth.authorize(current_user, "integrations:sync")
                notifier = SlackNotifier(db)
                res = notifier.send_message(
                    title="FlowShield AI Connection Test",
                    text="Test alert triggered from FlowShield AI Integrations Console.",
                    severity="INFO",
                )
                if res.sent:
                    st.success(f"Delivered via `{res.mode}`.")
                else:
                    st.warning(f"Slack status `{res.mode}`: {res.detail}")
            except Exception as exc:
                st.error(str(exc))

# --- TAB 3: Sponsor Ecosystem (Olostep) ---
if tab_sponsors.open:
    with tab_sponsors:
        st.subheader("Olostep web intelligence", icon=":material/hub:", anchor=False)
        olostep_client = OlostepClient(db)
        ol_status = olostep_client.get_status()

        st.metric(
            "Olostep Scraper",
            ol_status["status"],
            delta=f"Key: {ol_status['api_key_masked']}",
            border=True,
        )

        st.markdown("#### Olostep live runbook & status-page enrichment")
        recent_runs = db.list_workflows(include_eval=False, limit=25)
        wf_options = ["(Preview only — do not attach)"] + [r["workflow_id"] for r in recent_runs]
        oc1, oc2 = st.columns([2, 1])
        scrape_url = oc1.text_input(
            "Target runbook or status page URL",
            value="https://status.github.com/",
            key="olostep_target_url",
        )
        attach_wf = oc2.selectbox(
            "Attach evidence to workflow",
            wf_options,
            key="olostep_attach_wf",
        )
        if st.button("Scrape live context via Olostep", type="primary", icon=":material/travel_explore:", key="olostep_scrape_btn"):
            try:
                orch.auth.authorize(current_user, "workflow:run")
                with st.spinner("Querying Olostep v1/scrapes API..."):
                    if attach_wf != "(Preview only — do not attach)":
                        res = olostep_client.attach_runbook_evidence(workflow_id=attach_wf, url=scrape_url)
                    else:
                        res = olostep_client.scrape_url(scrape_url)
                if res.get("ok"):
                    st.success(f"Scraped `{res['url']}` via Olostep ({len(res.get('markdown_content', ''))} chars).")
                    if res.get("attached_to_workflow"):
                        st.info(f"Stored `EXTERNAL_RUNBOOK` evidence on workflow `{res['attached_to_workflow']}`.")
                    with st.expander("Scraped markdown preview", expanded=True):
                        st.markdown((res.get("markdown_content") or "")[:2000] or "_Empty content returned._")
                else:
                    st.warning(f"Olostep `{res.get('status')}`: {res.get('error')}")
            except Exception as exc:
                st.error(str(exc))

# --- TAB 4: Prometheus & REST API ---
if tab_prom.open:
    with tab_prom:
        st.subheader("Prometheus metrics & FastAPI REST endpoints", icon=":material/api:", anchor=False)
        st.code(
            "uvicorn services.api:app --host 127.0.0.1 --port 8000",
            language="bash",
        )
        st.markdown(
            "**Endpoints:** `GET /health`, `GET /metrics`, `GET /api/v1/workflows`, "
            "`POST /api/v1/workflows/execute`, `GET /api/v1/incidents`, "
            "`POST /api/v1/investigations/{id}`, `POST /api/v1/recovery/{id}/trigger`, "
            "`POST /api/v1/recovery/{id}/rollback`, `POST /api/v1/webhooks/github`, "
            "`POST /api/v1/webhooks/n8n`, `POST /api/v1/integrations/olostep/scrape`, "
            "`POST /api/v1/integrations/sponsors/dispatch`"
        )
        prom_bytes = get_prometheus_telemetry().render_metrics(db)
        st.code(prom_bytes.decode("utf-8"), language="text")

# --- TAB 4: Security, Users, API Keys & Backups ---
if tab_sec.open:
    with tab_sec:
        s1, s2 = st.columns(2)
        with s1:
            st.subheader("Users & RBAC", icon=":material/group:", anchor=False)
            users = db.list_users()
            if users:
                st.dataframe(pd.DataFrame(users), hide_index=True, alt="Registered FlowShield users")
            if current_user and current_user.role == "Admin":
                with st.form("admin_create_user_form"):
                    st.markdown("**Create user**")
                    nu = st.text_input("Username")
                    npwd = st.text_input("Password (min 6 chars)", type="password")
                    nrole = st.selectbox("Role", ["Operator", "Approver", "Admin"])
                    if st.form_submit_button("Create user", type="primary"):
                        try:
                            orch.auth.create_user(actor=current_user, username=nu, password=npwd, role=nrole)
                            st.success(f"Created user `{nu}` ({nrole}).")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))

        with s2:
            st.subheader("API keys & database backup", icon=":material/vpn_key:", anchor=False)
            keys = db.list_api_keys()
            if keys:
                st.dataframe(pd.DataFrame(keys), hide_index=True, alt="Hashed API keys inventory")

            if current_user and current_user.role == "Admin":
                with st.form("create_api_key_form"):
                    k_name = st.text_input("New API key name", value="ci-automation")
                    k_role = st.selectbox("API key role", ["Operator", "Approver", "Admin"])
                    if st.form_submit_button("Generate API key"):
                        raw_key, key_hash = generate_api_key()
                        db.create_api_key(
                            name=k_name.strip() or "api-client",
                            key_hash=key_hash,
                            role=k_role,
                            created_by=current_user.username,
                        )
                        st.warning(f"Copy this API key now (never stored in plaintext): `{raw_key}`")

                b1, b2 = st.columns(2)
                if b1.button("Create DB backup", width="stretch", icon=":material/backup:", key="sec_bk_btn"):
                    try:
                        orch.auth.authorize(current_user, "backup:manage")
                        bk = db.create_backup(label="admin")
                        st.success(f"Backup created: `{bk['backup_file']}` ({bk['size_bytes']} bytes)")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
                if b2.button("Reset demo database", width="stretch", icon=":material/delete_sweep:", key="sec_reset_btn"):
                    try:
                        orch.auth.authorize(current_user, "workflow:configure")
                        db.reset_business_stock()
                        st.session_state.pop("last_demo_report", None)
                        st.success("Database & synthetic inventory reset.")
                        st.rerun()
                    except AuthorizationError as exc:
                        st.error(str(exc))

                backups = db.list_backups()
                if backups:
                    sel_bk = st.selectbox("Available backups", [b["backup_path"] for b in backups], key="sec_bk_list")
                    if st.button("Restore selected backup", icon=":material/restore:", key="sec_restore_btn"):
                        try:
                            orch.auth.authorize(current_user, "backup:manage")
                            res = db.restore_backup(sel_bk)
                            st.success(f"Restored database from `{res['restored_from']}`.")
                            st.rerun()
                        except Exception as exc:
                            st.error(str(exc))
            else:
                st.caption("Sign in as `Admin` to create users, generate API keys, or manage database backups.")
