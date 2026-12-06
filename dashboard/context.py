"""Shared Streamlit session, RBAC sidebar, and cached backend resource helpers."""

from __future__ import annotations

import streamlit as st

from auth import AuthenticatedUser, RateLimitError
from config import get_settings
from database import DatabaseManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.visual_builder import VisualWorkflowService, default_order_visual_workflow


@st.cache_resource
def get_orchestrator() -> FlowShieldOrchestrator:
    """Return a shared FlowShieldOrchestrator bound to the configured database."""
    db = DatabaseManager()
    return FlowShieldOrchestrator(db)


def get_db() -> DatabaseManager:
    return get_orchestrator().db


def init_session_state() -> None:
    """Initialize per-session state keys once."""
    orch = get_orchestrator()
    if "visual_defn" not in st.session_state:
        loaded = VisualWorkflowService(orch.db).load("Standard Order Processing")
        st.session_state["visual_defn"] = loaded or default_order_visual_workflow()

    user: AuthenticatedUser | None = st.session_state.get("auth_user")
    if user is not None and user.is_expired():
        st.session_state.pop("auth_user", None)


def get_current_user() -> AuthenticatedUser | None:
    user: AuthenticatedUser | None = st.session_state.get("auth_user")
    if user is not None and user.is_expired():
        st.session_state.pop("auth_user", None)
        return None
    return user


def render_sidebar() -> None:
    """Render sidebar authentication, system health summary, and admin actions."""
    orch = get_orchestrator()
    db = orch.db
    settings = get_settings()
    current_user = get_current_user()

    with st.sidebar:
        st.html(
            """
            <div style="background:linear-gradient(135deg,#0d2246 0%,#08142b 100%);
                        border:1px solid rgba(56,189,248,0.28);border-radius:12px;
                        padding:0.85rem 1rem;margin-bottom:0.85rem;">
                <div style="font-size:1.15rem;font-weight:700;color:#f8fafc;">🛡️ FlowShield AI</div>
                <div style="font-size:0.78rem;color:#38bdf8;margin-top:0.15rem;">
                    Predictive &amp; Self-Healing Platform
                </div>
            </div>
            """
        )

        if current_user is None:
            with st.form("sidebar_login_form", border=True):
                st.markdown("**Sign in (RBAC)**")
                u_name = st.text_input("Username", placeholder="admin / operator / approver", key="login_user")
                u_pass = st.text_input("Password", type="password", key="login_pass")
                if st.form_submit_button("Sign in", type="primary", width="stretch", icon=":material/login:"):
                    try:
                        user = orch.auth.authenticate(u_name, u_pass)
                        if user:
                            st.session_state["auth_user"] = user
                            db.record_audit_event(
                                workflow_id=db.list_workflows(include_eval=False, limit=1)[0]["workflow_id"]
                                if db.list_workflows(include_eval=False, limit=1)
                                else None
                                or "",
                                event_type="USER_LOGIN_SUCCESS",
                                category="USER_ACTIVITY",
                                actor=user.username,
                                summary=f"User '{user.username}' signed in ({user.role})",
                            ) if db.list_workflows(include_eval=False, limit=1) else None
                            st.rerun()
                        else:
                            st.error("Invalid username or password.")
                    except RateLimitError as exc:
                        st.error(str(exc))
            st.caption("Set bootstrap passwords in `.env` (`FLOWSHIELD_*_PASSWORD`).")
        else:
            with st.container(border=True):
                st.markdown(f"**{current_user.username}** &nbsp; :blue-badge[{current_user.role}]")
                if st.button("Sign out", width="stretch", icon=":material/logout:", key="sidebar_logout"):
                    st.session_state.pop("auth_user", None)
                    st.rerun()

        st.space("small")
        health = db.health_check()
        ai_badge = (
            f":green-badge[Gemini ({settings.gemini_model})]"
            if settings.has_valid_gemini_key
            else ":orange-badge[Deterministic Fallback]"
        )
        st.markdown(f"**AI Engine:** {ai_badge}")
        st.markdown(
            f"**DB Health:** :green-badge[OK] &nbsp;|&nbsp; "
            f"**Open Incidents:** `{health['open_incidents']}`"
        )
        st.markdown(
            f"**Max Retries:** `{settings.max_retries}` &nbsp;|&nbsp; "
            f"**Threshold:** `{settings.high_value_threshold_currency} {settings.high_value_threshold:,.0f}`"
        )
        st.caption(
            f"Unread alerts: {health['unacknowledged_notifications']} | "
            f"Pending approvals: {health['pending_approvals']} | "
            f"Open CBs: {health['open_circuit_breakers']}"
        )
