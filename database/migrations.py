"""Versioned SQLite schema definitions, foreign keys, indexes, and additive migrations."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


CORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workflows (
    workflow_id TEXT PRIMARY KEY,
    process_name TEXT NOT NULL,
    order_id TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    status TEXT NOT NULL,
    recovery_status TEXT NOT NULL DEFAULT 'NONE',
    failed_step TEXT,
    execution_mode TEXT NOT NULL DEFAULT 'SIMULATED',
    source TEXT NOT NULL DEFAULT 'ORDER_PIPELINE',
    scenario_tag TEXT,
    payload_json TEXT NOT NULL,
    total_duration_ms REAL NOT NULL DEFAULT 0.0,
    recovery_time_ms REAL,
    is_eval INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_executions (
    execution_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    execution_mode TEXT NOT NULL DEFAULT 'SIMULATED',
    status TEXT NOT NULL,
    triggered_by TEXT NOT NULL DEFAULT 'system',
    duration_ms REAL NOT NULL DEFAULT 0.0,
    error_code TEXT,
    error_message TEXT,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS workflow_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    workflow_id TEXT NOT NULL,
    step_id TEXT NOT NULL,
    step_name TEXT NOT NULL,
    step_label TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    status TEXT NOT NULL,
    input_json TEXT NOT NULL,
    output_json TEXT NOT NULL,
    error_message TEXT,
    duration_ms REAL NOT NULL DEFAULT 0.0,
    attempt_number INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS failures (
    failure_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    failed_step TEXT NOT NULL,
    failure_category TEXT NOT NULL,
    severity TEXT NOT NULL,
    error_code TEXT NOT NULL,
    error_details TEXT NOT NULL,
    signature TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    failure_id TEXT,
    source TEXT NOT NULL DEFAULT 'ORDER_PIPELINE',
    external_ref TEXT,
    title TEXT NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN',
    description TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved_at TEXT,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE,
    FOREIGN KEY (failure_id) REFERENCES failures(failure_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS investigations (
    investigation_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    failure_id TEXT NOT NULL,
    root_cause TEXT NOT NULL,
    failure_type TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    recommended_action TEXT NOT NULL,
    reason TEXT NOT NULL,
    confidence REAL NOT NULL,
    requires_human_approval INTEGER NOT NULL,
    analysis_source TEXT NOT NULL,
    raw_response TEXT,
    confirmed_facts_json TEXT,
    ai_hypotheses_json TEXT,
    missing_or_conflicting_evidence_json TEXT,
    historical_incident_ids_json TEXT,
    ai_failure_category TEXT,
    assumptions_json TEXT,
    incident_report_json TEXT,
    recovery_recommendations_json TEXT,
    historical_comparison_json TEXT,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    incident_id TEXT,
    node_type TEXT NOT NULL,
    source TEXT NOT NULL,
    statement TEXT NOT NULL,
    is_assumption INTEGER NOT NULL DEFAULT 0,
    confidence REAL NOT NULL DEFAULT 1.0,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE,
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS recovery_actions (
    action_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    failure_id TEXT NOT NULL,
    selected_strategy TEXT NOT NULL,
    reason TEXT NOT NULL,
    execution_status TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    before_state_json TEXT NOT NULL,
    after_state_json TEXT NOT NULL,
    idempotency_key TEXT UNIQUE,
    policy_decision TEXT NOT NULL,
    rollback_status TEXT NOT NULL DEFAULT 'NONE',
    timeout_ms REAL,
    executed_by TEXT NOT NULL DEFAULT 'RecoveryEngine',
    timestamp TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE,
    FOREIGN KEY (failure_id) REFERENCES failures(failure_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS rollbacks (
    rollback_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    action_id TEXT,
    reason TEXT NOT NULL,
    status TEXT NOT NULL,
    restored_entities_json TEXT NOT NULL,
    executed_by TEXT NOT NULL DEFAULT 'RollbackManager',
    created_at TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE,
    FOREIGN KEY (action_id) REFERENCES recovery_actions(action_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS verifications (
    verification_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    action_id TEXT,
    outcome TEXT NOT NULL,
    checks_json TEXT NOT NULL,
    details TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS human_approvals (
    approval_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    action_id TEXT,
    failure_id TEXT NOT NULL,
    proposed_strategy TEXT NOT NULL,
    proposed_details TEXT NOT NULL,
    approval_type TEXT NOT NULL DEFAULT 'RECOVERY',
    requested_by TEXT NOT NULL DEFAULT 'RecoveryEngine',
    status TEXT NOT NULL DEFAULT 'PENDING',
    reviewer TEXT,
    reviewer_notes TEXT,
    corrected_input_json TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    decided_at TEXT,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE,
    FOREIGN KEY (failure_id) REFERENCES failures(failure_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'WORKFLOW',
    actor TEXT NOT NULL,
    summary TEXT NOT NULL,
    details_json TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS inventory (
    sku TEXT PRIMARY KEY,
    product_name TEXT NOT NULL,
    unit_price REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    primary_stock INTEGER NOT NULL,
    backup_stock INTEGER NOT NULL,
    reserved_stock INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS customers (
    customer_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    tier TEXT NOT NULL,
    status TEXT NOT NULL,
    verified INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS reservations (
    reservation_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    warehouse TEXT NOT NULL DEFAULT 'PRIMARY',
    status TEXT NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS invoices (
    invoice_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    total_amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    status TEXT NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    customer_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    shipping_address TEXT NOT NULL,
    status TEXT NOT NULL,
    total_amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'USD',
    idempotency_key TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evaluation_runs (
    run_id TEXT PRIMARY KEY,
    total_scenarios INTEGER NOT NULL,
    metrics_json TEXT NOT NULL,
    results_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS predicted_risks (
    prediction_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    affected_step TEXT NOT NULL,
    predicted_category TEXT NOT NULL,
    risk_level TEXT NOT NULL,
    confidence REAL NOT NULL,
    risk_score REAL NOT NULL DEFAULT 0.0,
    anomaly_score REAL NOT NULL DEFAULT 0.0,
    is_anomaly INTEGER NOT NULL DEFAULT 0,
    supporting_evidence_json TEXT NOT NULL,
    explanation TEXT NOT NULL,
    recommended_preventive_action TEXT NOT NULL,
    intervention_required INTEGER NOT NULL DEFAULT 0,
    record_kind TEXT NOT NULL DEFAULT 'PREDICTED_RISK',
    timestamp TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notifications (
    notification_id TEXT PRIMARY KEY,
    workflow_id TEXT,
    dedupe_key TEXT UNIQUE NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    acknowledged INTEGER NOT NULL DEFAULT 0,
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_definitions (
    definition_id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT NOT NULL,
    nodes_json TEXT NOT NULL,
    edges_json TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id TEXT PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    last_login_at TEXT,
    updated_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_keys (
    key_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    key_hash TEXT UNIQUE NOT NULL,
    role TEXT NOT NULL,
    created_by TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    last_used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS integrations (
    integration_id TEXT PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    provider TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'NOT_CONFIGURED',
    last_sync_at TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS circuit_breakers (
    service_name TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'CLOSED',
    failure_count INTEGER NOT NULL DEFAULT 0,
    success_count INTEGER NOT NULL DEFAULT 0,
    last_failure_at TEXT,
    opened_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recovery_simulations (
    simulation_id TEXT PRIMARY KEY,
    workflow_id TEXT NOT NULL,
    failure_id TEXT NOT NULL,
    state_hash TEXT NOT NULL,
    state_snapshot_json TEXT NOT NULL,
    options_json TEXT NOT NULL,
    recommended_strategy TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (workflow_id) REFERENCES workflows(workflow_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
"""

VIEWS_AND_INDEXES_SQL = """
CREATE VIEW IF NOT EXISTS ai_investigations AS SELECT * FROM investigations;
CREATE VIEW IF NOT EXISTS approvals AS SELECT * FROM human_approvals;
CREATE VIEW IF NOT EXISTS audit_logs AS SELECT * FROM audit_events;

CREATE INDEX IF NOT EXISTS idx_workflows_status ON workflows(status);
CREATE INDEX IF NOT EXISTS idx_workflows_created ON workflows(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_workflows_eval ON workflows(is_eval, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_wf_exec_wf ON workflow_executions(workflow_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_wf_steps_wf ON workflow_steps(workflow_id, id ASC);
CREATE INDEX IF NOT EXISTS idx_failures_wf ON failures(workflow_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_failures_sig ON failures(signature);
CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_incidents_wf ON incidents(workflow_id);
CREATE INDEX IF NOT EXISTS idx_investigations_wf ON investigations(workflow_id);
CREATE INDEX IF NOT EXISTS idx_evidence_wf ON evidence(workflow_id, is_assumption);
CREATE INDEX IF NOT EXISTS idx_recovery_wf ON recovery_actions(workflow_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_rollbacks_wf ON rollbacks(workflow_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_approvals_status ON human_approvals(status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_wf ON audit_events(workflow_id, timestamp ASC);
CREATE INDEX IF NOT EXISTS idx_audit_cat ON audit_events(category, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_pred_wf ON predicted_risks(workflow_id, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_ntf_ack ON notifications(acknowledged, created_at DESC);
"""


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def _add_column_if_missing(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
    if column not in _table_columns(conn, table):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def run_migrations(conn: sqlite3.Connection) -> None:
    """Apply idempotent, version-tracked schema migrations for existing SQLite databases."""
    # Legacy additive checks (safe on pre-existing DBs)
    _add_column_if_missing(conn, "human_approvals", "expires_at", "TEXT")
    _add_column_if_missing(conn, "human_approvals", "approval_type", "TEXT NOT NULL DEFAULT 'RECOVERY'")
    _add_column_if_missing(conn, "human_approvals", "requested_by", "TEXT NOT NULL DEFAULT 'RecoveryEngine'")

    for table in ("inventory", "invoices", "orders"):
        _add_column_if_missing(conn, table, "currency", "TEXT NOT NULL DEFAULT 'USD'")

    for col_name, col_def in (
        ("confirmed_facts_json", "TEXT"),
        ("ai_hypotheses_json", "TEXT"),
        ("missing_or_conflicting_evidence_json", "TEXT"),
        ("historical_incident_ids_json", "TEXT"),
        ("ai_failure_category", "TEXT"),
        ("assumptions_json", "TEXT"),
        ("incident_report_json", "TEXT"),
        ("recovery_recommendations_json", "TEXT"),
        ("historical_comparison_json", "TEXT"),
    ):
        _add_column_if_missing(conn, "investigations", col_name, col_def)

    _add_column_if_missing(conn, "workflows", "source", "TEXT NOT NULL DEFAULT 'ORDER_PIPELINE'")
    _add_column_if_missing(conn, "recovery_actions", "rollback_status", "TEXT NOT NULL DEFAULT 'NONE'")
    _add_column_if_missing(conn, "recovery_actions", "timeout_ms", "REAL")
    _add_column_if_missing(conn, "recovery_actions", "executed_by", "TEXT NOT NULL DEFAULT 'RecoveryEngine'")
    _add_column_if_missing(conn, "audit_events", "category", "TEXT NOT NULL DEFAULT 'WORKFLOW'")
    _add_column_if_missing(conn, "users", "last_login_at", "TEXT")
    _add_column_if_missing(conn, "users", "updated_at", "TEXT")
    _add_column_if_missing(conn, "predicted_risks", "risk_score", "REAL NOT NULL DEFAULT 0.0")
    _add_column_if_missing(conn, "predicted_risks", "anomaly_score", "REAL NOT NULL DEFAULT 0.0")
    _add_column_if_missing(conn, "predicted_risks", "is_anomaly", "INTEGER NOT NULL DEFAULT 0")

    conn.executescript(VIEWS_AND_INDEXES_SQL)

    applied = {
        row["version"]
        for row in conn.execute("SELECT version FROM schema_migrations").fetchall()
    }
    migrations = [
        (1, "initial_core_schema"),
        (2, "enterprise_incidents_evidence_rollbacks_integrations"),
        (3, "ml_risk_scoring_and_circuit_breakers"),
    ]
    for ver, name in migrations:
        if ver not in applied:
            conn.execute(
                "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                (ver, name, _utc_now()),
            )
