"""SQLite persistence layer for FlowShield AI with migrations, indexes, and backup/restore."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from config import DEFAULT_CUSTOMERS, DEFAULT_INVENTORY, get_settings
from database.backup import create_sqlite_backup, list_sqlite_backups, restore_sqlite_backup
from database.migrations import CORE_SCHEMA_SQL, run_migrations


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str) -> str:
    """Generate a short unique identifier with prefix."""
    return f"{prefix}-{uuid.uuid4().hex[:10].upper()}"


def _infer_audit_category(event_type: str) -> str:
    et = (event_type or "").upper()
    if any(tok in et for tok in ("LOGIN", "USER", "UNAUTHORIZED", "API_KEY")):
        return "USER_ACTIVITY"
    if any(tok in et for tok in ("APPROVAL", "HUMAN_DECISION", "HUMAN_ESCALATION")):
        return "APPROVAL"
    if any(tok in et for tok in ("INVESTIGATION", "AI_", "SIMULATION")):
        return "AI"
    if any(tok in et for tok in ("RECOVERY", "RETRY", "FALLBACK", "ROLLBACK", "VERIFICATION", "CIRCUIT")):
        return "RECOVERY"
    if any(tok in et for tok in ("FAILURE", "STEP_FAILED", "INCIDENT", "ANOMALY")):
        return "FAILURE"
    if any(tok in et for tok in ("CONFIG", "INTEGRATION", "BACKUP", "RESTORE", "POLICY")):
        return "CONFIG"
    return "WORKFLOW"


class DatabaseManager:
    """Manages SQLite schema, business state, incidents, evidence, and audit persistence."""

    def __init__(self, db_path: str | None = None) -> None:
        settings = get_settings()
        self.db_path = db_path or settings.db_path
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    @contextmanager
    def connect(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """Yield a SQLite connection with row access and transaction handling."""
        conn = sqlite3.connect(self.db_path, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def connect_with_retry(self, *, max_attempts: int = 3, delay_seconds: float = 0.05) -> dict[str, Any]:
        """Attempt DB connection & health verification with bounded exponential backoff."""
        last_error = ""
        for attempt in range(1, max_attempts + 1):
            try:
                with self.connect() as conn:
                    conn.execute("SELECT 1").fetchone()
                return {"connected": True, "attempts": attempt, "error": None}
            except sqlite3.OperationalError as exc:
                last_error = str(exc)
                if attempt < max_attempts and delay_seconds > 0:
                    time.sleep(delay_seconds * (2 ** (attempt - 1)))
        return {"connected": False, "attempts": max_attempts, "error": last_error}

    def init_db(self) -> None:
        """Create all tables, views, indexes, migrations, and seed reference data."""
        with self.connect() as conn:
            conn.executescript(CORE_SCHEMA_SQL)
            self._ensure_migrations(conn)
            self._seed_reference_data(conn)

    def _ensure_migrations(self, conn: sqlite3.Connection) -> None:
        """Apply safe additive schema migrations for existing SQLite databases."""
        run_migrations(conn)

    def _seed_reference_data(self, conn: sqlite3.Connection) -> None:
        for sku, info in DEFAULT_INVENTORY.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO inventory (sku, product_name, unit_price, currency, primary_stock, backup_stock, reserved_stock)
                VALUES (?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    sku,
                    info["name"],
                    info["unit_price"],
                    info.get("currency", "USD"),
                    info["primary_stock"],
                    info["backup_stock"],
                ),
            )
        for cid, info in DEFAULT_CUSTOMERS.items():
            conn.execute(
                """
                INSERT OR IGNORE INTO customers (customer_id, name, email, tier, status, verified)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (cid, info["name"], info["email"], info["tier"], info["status"], int(info["verified"])),
            )
        now = utc_now_iso()
        for name, provider in (
            ("github_actions", "github"),
            ("slack_notifications", "slack"),
            ("prometheus_metrics", "prometheus"),
            ("olostep_scraper", "olostep"),
            ("n8n_automation", "n8n"),
            ("bitsbee_hooks", "bitsbee"),
        ):
            conn.execute(
                """
                INSERT OR IGNORE INTO integrations (integration_id, name, provider, enabled, config_json, status, updated_at)
                VALUES (?, ?, ?, 0, '{}', 'NOT_CONFIGURED', ?)
                """,
                (new_id("INT"), name, provider, now),
            )

    def reset_business_stock(self) -> None:
        """Reset synthetic inventory and clear operational tables for clean demos/tests."""
        with self.connect() as conn:
            for table in (
                "audit_events",
                "human_approvals",
                "verifications",
                "rollbacks",
                "recovery_actions",
                "evidence",
                "investigations",
                "incidents",
                "failures",
                "predicted_risks",
                "notifications",
                "recovery_simulations",
                "workflow_executions",
                "workflow_steps",
                "reservations",
                "invoices",
                "orders",
                "workflows",
                "evaluation_runs",
                "circuit_breakers",
            ):
                conn.execute(f"DELETE FROM {table}")
            conn.execute("DELETE FROM inventory")
            conn.execute("DELETE FROM customers")
            self._ensure_migrations(conn)
            self._seed_reference_data(conn)

    # --- Backup & Restore ---

    def create_backup(self, backup_dir: str | None = None, *, label: str = "manual") -> dict[str, Any]:
        settings = get_settings()
        return create_sqlite_backup(self.db_path, backup_dir or settings.backup_dir, label=label)

    def list_backups(self, backup_dir: str | None = None) -> list[dict[str, Any]]:
        settings = get_settings()
        return list_sqlite_backups(backup_dir or settings.backup_dir)

    def restore_backup(self, backup_path: str) -> dict[str, Any]:
        result = restore_sqlite_backup(backup_path, self.db_path)
        self.init_db()
        return result

    # --- Workflow, Execution & Step Operations ---

    def create_workflow(
        self,
        workflow_id: str,
        process_name: str,
        order_id: str,
        idempotency_key: str | None,
        status: str,
        payload: dict[str, Any],
        execution_mode: str = "SIMULATED",
        scenario_tag: str | None = None,
        is_eval: bool = False,
        source: str = "ORDER_PIPELINE",
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO workflows (
                    workflow_id, process_name, order_id, idempotency_key, status,
                    recovery_status, failed_step, execution_mode, source, scenario_tag,
                    payload_json, total_duration_ms, recovery_time_ms, is_eval,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'NONE', NULL, ?, ?, ?, ?, 0.0, NULL, ?, ?, ?)
                """,
                (
                    workflow_id,
                    process_name,
                    order_id,
                    idempotency_key,
                    status,
                    execution_mode,
                    source,
                    scenario_tag,
                    json.dumps(payload),
                    int(is_eval),
                    now,
                    now,
                ),
            )

    def update_workflow(
        self,
        workflow_id: str,
        *,
        status: str | None = None,
        recovery_status: str | None = None,
        failed_step: str | None = None,
        clear_failed_step: bool = False,
        total_duration_ms: float | None = None,
        recovery_time_ms: float | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        if status is not None:
            updates.append("status = ?")
            params.append(status)
        if recovery_status is not None:
            updates.append("recovery_status = ?")
            params.append(recovery_status)
        if clear_failed_step:
            updates.append("failed_step = NULL")
        elif failed_step is not None:
            updates.append("failed_step = ?")
            params.append(failed_step)
        if total_duration_ms is not None:
            updates.append("total_duration_ms = ?")
            params.append(total_duration_ms)
        if recovery_time_ms is not None:
            updates.append("recovery_time_ms = ?")
            params.append(recovery_time_ms)
        if payload is not None:
            updates.append("payload_json = ?")
            params.append(json.dumps(payload))
        params.append(workflow_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE workflows SET {', '.join(updates)} WHERE workflow_id = ?", params)

    def get_workflow_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        if not key:
            return None
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM workflows WHERE idempotency_key = ?", (key,)).fetchone()
            return self._row_to_dict(row) if row else None

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM workflows WHERE workflow_id = ?", (workflow_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_workflows(self, include_eval: bool = False, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if include_eval:
                rows = conn.execute(
                    "SELECT * FROM workflows ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM workflows WHERE is_eval = 0 ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_workflow_execution(
        self,
        *,
        workflow_id: str,
        attempt_number: int = 1,
        execution_mode: str = "SIMULATED",
        status: str = "RUNNING",
        triggered_by: str = "system",
    ) -> str:
        exec_id = new_id("EXE")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO workflow_executions (
                    execution_id, workflow_id, attempt_number, execution_mode, status,
                    triggered_by, duration_ms, started_at
                ) VALUES (?, ?, ?, ?, ?, ?, 0.0, ?)
                """,
                (exec_id, workflow_id, attempt_number, execution_mode, status, triggered_by, utc_now_iso()),
            )
        return exec_id

    def complete_workflow_execution(
        self,
        execution_id: str,
        *,
        status: str,
        duration_ms: float,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE workflow_executions
                SET status = ?, duration_ms = ?, error_code = ?, error_message = ?, completed_at = ?
                WHERE execution_id = ?
                """,
                (status, round(duration_ms, 2), error_code, error_message, utc_now_iso(), execution_id),
            )

    def list_workflow_executions(self, workflow_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if workflow_id:
                rows = conn.execute(
                    "SELECT * FROM workflow_executions WHERE workflow_id = ? ORDER BY started_at DESC LIMIT ?",
                    (workflow_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM workflow_executions ORDER BY started_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_step(
        self,
        workflow_id: str,
        step_id: str,
        step_name: str,
        step_label: str,
        status: str,
        input_data: dict[str, Any],
        output_data: dict[str, Any],
        error_message: str | None = None,
        duration_ms: float = 0.0,
        attempt_number: int = 1,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO workflow_steps (
                    workflow_id, step_id, step_name, step_label, timestamp,
                    status, input_json, output_json, error_message, duration_ms, attempt_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    workflow_id,
                    step_id,
                    step_name,
                    step_label,
                    utc_now_iso(),
                    status,
                    json.dumps(input_data),
                    json.dumps(output_data),
                    error_message,
                    round(duration_ms, 2),
                    attempt_number,
                ),
            )

    def get_steps(self, workflow_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM workflow_steps WHERE workflow_id = ? ORDER BY id ASC", (workflow_id,)
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    # --- Failure, Incidents, Evidence, Investigation, Recovery, Verification ---

    def record_failure(
        self,
        failure_id: str,
        workflow_id: str,
        failed_step: str,
        failure_category: str,
        severity: str,
        error_code: str,
        error_details: str,
        signature: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO failures (
                    failure_id, workflow_id, failed_step, failure_category,
                    severity, error_code, error_details, signature, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    failure_id,
                    workflow_id,
                    failed_step,
                    failure_category,
                    severity,
                    error_code,
                    error_details,
                    signature,
                    utc_now_iso(),
                ),
            )

    def list_failures(self, include_eval: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            query = """
                SELECT f.*, w.process_name, w.status AS workflow_status, w.recovery_status, w.scenario_tag
                FROM failures f
                JOIN workflows w ON f.workflow_id = w.workflow_id
            """
            if not include_eval:
                query += " WHERE w.is_eval = 0"
            query += " ORDER BY f.timestamp DESC"
            rows = conn.execute(query).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def get_latest_failure(self, workflow_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM failures WHERE workflow_id = ? ORDER BY timestamp DESC LIMIT 1",
                (workflow_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def create_incident(
        self,
        *,
        workflow_id: str,
        failure_id: str | None,
        title: str,
        severity: str,
        category: str,
        description: str,
        source: str = "ORDER_PIPELINE",
        external_ref: str | None = None,
        status: str = "OPEN",
    ) -> str:
        inc_id = new_id("INC")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO incidents (
                    incident_id, workflow_id, failure_id, source, external_ref,
                    title, severity, category, status, description, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    inc_id,
                    workflow_id,
                    failure_id,
                    source,
                    external_ref,
                    title,
                    severity,
                    category,
                    status,
                    description,
                    utc_now_iso(),
                ),
            )
        return inc_id

    def resolve_incident_for_workflow(self, workflow_id: str, status: str = "RESOLVED") -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE incidents
                SET status = ?, resolved_at = ?
                WHERE workflow_id = ? AND status IN ('OPEN', 'INVESTIGATING', 'AWAITING_HUMAN')
                """,
                (status, now if status == "RESOLVED" else None, workflow_id),
            )

    def get_incident(self, incident_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM incidents WHERE incident_id = ?", (incident_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_incidents(
        self,
        *,
        status: str | None = None,
        include_eval: bool = False,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            conditions = []
            params: list[Any] = []
            if not include_eval:
                conditions.append("w.is_eval = 0")
            if status:
                conditions.append("i.status = ?")
                params.append(status)
            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            params.append(limit)
            rows = conn.execute(
                f"""
                SELECT i.*, w.status AS workflow_status, w.process_name
                FROM incidents i
                JOIN workflows w ON i.workflow_id = w.workflow_id
                {where_clause}
                ORDER BY i.created_at DESC LIMIT ?
                """,
                params,
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_evidence_items(
        self,
        *,
        workflow_id: str,
        incident_id: str | None,
        items: list[dict[str, Any]],
    ) -> None:
        if not items:
            return
        now = utc_now_iso()
        with self.connect() as conn:
            for item in items:
                conn.execute(
                    """
                    INSERT INTO evidence (
                        evidence_id, workflow_id, incident_id, node_type, source,
                        statement, is_assumption, confidence, metadata_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("EVD"),
                        workflow_id,
                        incident_id,
                        item.get("node_type", "OBSERVATION"),
                        item.get("source", "FlowShield"),
                        item.get("statement", ""),
                        int(bool(item.get("is_assumption", False))),
                        float(item.get("confidence", 1.0)),
                        json.dumps(item.get("metadata", {})),
                        now,
                    ),
                )

    def list_evidence(self, workflow_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM evidence WHERE workflow_id = ? ORDER BY is_assumption ASC, created_at ASC",
                (workflow_id,),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_investigation(
        self,
        investigation_id: str,
        workflow_id: str,
        failure_id: str,
        root_cause: str,
        failure_type: str,
        evidence: list[str],
        recommended_action: str,
        reason: str,
        confidence: float,
        requires_human_approval: bool,
        analysis_source: str,
        raw_response: str | None = None,
        confirmed_facts: list[str] | None = None,
        ai_hypotheses: list[str] | None = None,
        missing_or_conflicting_evidence: list[str] | None = None,
        historical_incident_ids: list[str] | None = None,
        ai_failure_category: str | None = None,
        assumptions: list[str] | None = None,
        incident_report: dict[str, Any] | None = None,
        recovery_recommendations: list[dict[str, Any]] | None = None,
        historical_comparison: list[dict[str, Any]] | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO investigations (
                    investigation_id, workflow_id, failure_id, root_cause, failure_type,
                    evidence_json, recommended_action, reason, confidence,
                    requires_human_approval, analysis_source, raw_response,
                    confirmed_facts_json, ai_hypotheses_json,
                    missing_or_conflicting_evidence_json, historical_incident_ids_json,
                    ai_failure_category, assumptions_json, incident_report_json,
                    recovery_recommendations_json, historical_comparison_json, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    investigation_id,
                    workflow_id,
                    failure_id,
                    root_cause,
                    failure_type,
                    json.dumps(evidence),
                    recommended_action,
                    reason,
                    float(confidence),
                    int(requires_human_approval),
                    analysis_source,
                    raw_response,
                    json.dumps(confirmed_facts or []),
                    json.dumps(ai_hypotheses or []),
                    json.dumps(missing_or_conflicting_evidence or []),
                    json.dumps(historical_incident_ids or []),
                    ai_failure_category or failure_type,
                    json.dumps(assumptions or []),
                    json.dumps(incident_report or {}),
                    json.dumps(recovery_recommendations or []),
                    json.dumps(historical_comparison or []),
                    utc_now_iso(),
                ),
            )

    def get_latest_investigation(self, workflow_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM investigations WHERE workflow_id = ? ORDER BY timestamp DESC LIMIT 1",
                (workflow_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def list_investigations(self, include_eval: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            query = """
                SELECT i.*, f.failed_step, f.failure_category, f.severity, f.error_details, f.signature
                FROM investigations i
                JOIN failures f ON i.failure_id = f.failure_id
                JOIN workflows w ON i.workflow_id = w.workflow_id
            """
            if not include_eval:
                query += " WHERE w.is_eval = 0"
            query += " ORDER BY i.timestamp DESC"
            rows = conn.execute(query).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_recovery_action(
        self,
        action_id: str,
        workflow_id: str,
        failure_id: str,
        selected_strategy: str,
        reason: str,
        execution_status: str,
        retry_count: int,
        before_state: dict[str, Any],
        after_state: dict[str, Any],
        idempotency_key: str | None,
        policy_decision: str,
        rollback_status: str = "NONE",
        timeout_ms: float | None = None,
        executed_by: str = "RecoveryEngine",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO recovery_actions (
                    action_id, workflow_id, failure_id, selected_strategy, reason,
                    execution_status, retry_count, before_state_json, after_state_json,
                    idempotency_key, policy_decision, rollback_status, timeout_ms, executed_by, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    action_id,
                    workflow_id,
                    failure_id,
                    selected_strategy,
                    reason,
                    execution_status,
                    retry_count,
                    json.dumps(before_state),
                    json.dumps(after_state),
                    idempotency_key,
                    policy_decision,
                    rollback_status,
                    timeout_ms,
                    executed_by,
                    utc_now_iso(),
                ),
            )

    def update_recovery_action_rollback(self, action_id: str, rollback_status: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE recovery_actions SET rollback_status = ? WHERE action_id = ?",
                (rollback_status, action_id),
            )

    def get_recovery_action_by_failure(self, failure_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM recovery_actions WHERE failure_id = ? ORDER BY timestamp DESC LIMIT 1",
                (failure_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def list_recovery_actions(self, include_eval: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            query = """
                SELECT r.*, w.status AS workflow_status, w.recovery_status
                FROM recovery_actions r
                JOIN workflows w ON r.workflow_id = w.workflow_id
            """
            if not include_eval:
                query += " WHERE w.is_eval = 0"
            query += " ORDER BY r.timestamp DESC"
            rows = conn.execute(query).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def record_rollback(
        self,
        *,
        rollback_id: str,
        workflow_id: str,
        action_id: str | None,
        reason: str,
        status: str,
        restored_entities: dict[str, Any],
        executed_by: str = "RollbackManager",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO rollbacks (
                    rollback_id, workflow_id, action_id, reason, status,
                    restored_entities_json, executed_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rollback_id,
                    workflow_id,
                    action_id,
                    reason,
                    status,
                    json.dumps(restored_entities),
                    executed_by,
                    utc_now_iso(),
                ),
            )

    def list_rollbacks(self, workflow_id: str | None = None, include_eval: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if workflow_id:
                rows = conn.execute(
                    "SELECT * FROM rollbacks WHERE workflow_id = ? ORDER BY created_at DESC",
                    (workflow_id,),
                ).fetchall()
            else:
                query = """
                    SELECT rb.* FROM rollbacks rb
                    JOIN workflows w ON rb.workflow_id = w.workflow_id
                """
                if not include_eval:
                    query += " WHERE w.is_eval = 0"
                query += " ORDER BY rb.created_at DESC"
                rows = conn.execute(query).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def rollback_workflow_state(self, workflow_id: str) -> dict[str, Any]:
        """Atomically release active reservations, void issued invoices, and mark order ROLLED_BACK."""
        restored: dict[str, Any] = {
            "reservations_released": 0,
            "stock_restored_units": 0,
            "invoices_voided": 0,
            "orders_rolled_back": 0,
        }
        with self.connect(immediate=True) as conn:
            reservations = conn.execute(
                "SELECT * FROM reservations WHERE workflow_id = ? AND status = 'RESERVED'",
                (workflow_id,),
            ).fetchall()
            for res in reservations:
                stock_col = "primary_stock" if res["warehouse"] == "PRIMARY" else "backup_stock"
                qty = int(res["quantity"])
                conn.execute(
                    f"""
                    UPDATE inventory
                    SET {stock_col} = {stock_col} + ?,
                        reserved_stock = MAX(0, reserved_stock - ?)
                    WHERE sku = ?
                    """,
                    (qty, qty, res["sku"]),
                )
                conn.execute(
                    "UPDATE reservations SET status = 'RELEASED' WHERE reservation_id = ?",
                    (res["reservation_id"],),
                )
                restored["reservations_released"] += 1
                restored["stock_restored_units"] += qty

            inv_cur = conn.execute(
                "UPDATE invoices SET status = 'VOIDED' WHERE workflow_id = ? AND status = 'ISSUED'",
                (workflow_id,),
            )
            restored["invoices_voided"] = inv_cur.rowcount

            ord_cur = conn.execute(
                "UPDATE orders SET status = 'ROLLED_BACK', updated_at = ? WHERE workflow_id = ? AND status != 'ROLLED_BACK'",
                (utc_now_iso(), workflow_id),
            )
            restored["orders_rolled_back"] = ord_cur.rowcount
        return restored

    def record_verification(
        self,
        verification_id: str,
        workflow_id: str,
        action_id: str | None,
        outcome: str,
        checks: dict[str, Any],
        details: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO verifications (
                    verification_id, workflow_id, action_id, outcome, checks_json, details, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    verification_id,
                    workflow_id,
                    action_id,
                    outcome,
                    json.dumps(checks),
                    details,
                    utc_now_iso(),
                ),
            )

    def get_latest_verification(self, workflow_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM verifications WHERE workflow_id = ? ORDER BY timestamp DESC LIMIT 1",
                (workflow_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def create_human_approval(
        self,
        approval_id: str,
        workflow_id: str,
        action_id: str | None,
        failure_id: str,
        proposed_strategy: str,
        proposed_details: str,
        ttl_seconds: int | None = None,
        approval_type: str = "RECOVERY",
        requested_by: str = "RecoveryEngine",
    ) -> None:
        settings = get_settings()
        ttl = settings.approval_ttl_seconds if ttl_seconds is None else ttl_seconds
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(seconds=ttl)).isoformat()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO human_approvals (
                    approval_id, workflow_id, action_id, failure_id,
                    proposed_strategy, proposed_details, approval_type, requested_by,
                    status, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    approval_id,
                    workflow_id,
                    action_id,
                    failure_id,
                    proposed_strategy,
                    proposed_details,
                    approval_type,
                    requested_by,
                    now.isoformat(),
                    expires_at,
                ),
            )

    def consume_human_approval(
        self,
        approval_id: str,
        status: str,
        reviewer: str,
        reviewer_notes: str,
        corrected_input: dict[str, Any] | None = None,
    ) -> bool:
        """Atomically consume a PENDING approval inside an IMMEDIATE transaction."""
        with self.connect(immediate=True) as conn:
            cur = conn.execute(
                """
                UPDATE human_approvals
                SET status = ?, reviewer = ?, reviewer_notes = ?,
                    corrected_input_json = ?, decided_at = ?
                WHERE approval_id = ? AND status = 'PENDING'
                """,
                (
                    status,
                    reviewer,
                    reviewer_notes,
                    json.dumps(corrected_input) if corrected_input else None,
                    utc_now_iso(),
                    approval_id,
                ),
            )
            return cur.rowcount == 1

    def update_human_approval(
        self,
        approval_id: str,
        status: str,
        reviewer: str,
        reviewer_notes: str,
        corrected_input: dict[str, Any] | None = None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE human_approvals
                SET status = ?, reviewer = ?, reviewer_notes = ?,
                    corrected_input_json = ?, decided_at = ?
                WHERE approval_id = ?
                """,
                (
                    status,
                    reviewer,
                    reviewer_notes,
                    json.dumps(corrected_input) if corrected_input else None,
                    utc_now_iso(),
                    approval_id,
                ),
            )

    def list_human_approvals(self, status: str | None = None, include_eval: bool = False) -> list[dict[str, Any]]:
        with self.connect() as conn:
            conditions = []
            params: list[Any] = []
            if not include_eval:
                conditions.append("w.is_eval = 0")
            if status:
                conditions.append("h.status = ?")
                params.append(status)
            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            rows = conn.execute(
                f"""
                SELECT h.*, w.status AS workflow_status, w.failed_step, w.payload_json,
                       f.failure_category, f.error_details
                FROM human_approvals h
                JOIN workflows w ON h.workflow_id = w.workflow_id
                JOIN failures f ON h.failure_id = f.failure_id
                {where_clause}
                ORDER BY h.created_at DESC
                """,
                params,
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def get_human_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM human_approvals WHERE approval_id = ?", (approval_id,)
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def record_audit_event(
        self,
        workflow_id: str,
        event_type: str,
        actor: str,
        summary: str,
        details: dict[str, Any] | None = None,
        category: str | None = None,
    ) -> None:
        resolved_cat = category or _infer_audit_category(event_type)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (event_id, workflow_id, event_type, category, actor, summary, details_json, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id("AUD"),
                    workflow_id,
                    event_type,
                    resolved_cat,
                    actor,
                    summary,
                    json.dumps(details or {}),
                    utc_now_iso(),
                ),
            )

    def list_audit_events(
        self,
        workflow_id: str | None = None,
        include_eval: bool = False,
        category: str | None = None,
        limit: int = 300,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if workflow_id:
                if category:
                    rows = conn.execute(
                        "SELECT * FROM audit_events WHERE workflow_id = ? AND category = ? ORDER BY timestamp ASC, rowid ASC",
                        (workflow_id, category),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM audit_events WHERE workflow_id = ? ORDER BY timestamp ASC, rowid ASC",
                        (workflow_id,),
                    ).fetchall()
            else:
                conditions = []
                params: list[Any] = []
                if not include_eval:
                    conditions.append("w.is_eval = 0")
                if category:
                    conditions.append("a.category = ?")
                    params.append(category)
                where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
                params.append(limit)
                rows = conn.execute(
                    f"""
                    SELECT a.* FROM audit_events a
                    JOIN workflows w ON a.workflow_id = w.workflow_id
                    {where}
                    ORDER BY a.timestamp DESC, a.rowid DESC LIMIT ?
                    """,
                    params,
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    # --- Business State Helpers ---

    def get_inventory_item(self, sku: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM inventory WHERE sku = ?", (sku,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_inventory(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM inventory ORDER BY sku").fetchall()
            return [self._row_to_dict(r) for r in rows]

    def restock_inventory(self, sku: str, *, primary_add: int = 0, backup_add: int = 0) -> dict[str, Any] | None:
        """Replenish synthetic primary/backup warehouse stock for an existing SKU."""
        sku_clean = sku.strip().upper()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE inventory
                SET primary_stock = primary_stock + ?,
                    backup_stock = backup_stock + ?
                WHERE sku = ?
                """,
                (max(0, int(primary_add)), max(0, int(backup_add)), sku_clean),
            )
            row = conn.execute("SELECT * FROM inventory WHERE sku = ?", (sku_clean,)).fetchone()
            return self._row_to_dict(row) if row else None

    def restore_default_inventory_levels(self) -> None:
        """Top up all catalog SKUs back to at least their default primary/backup stock levels."""
        with self.connect() as conn:
            for sku, info in DEFAULT_INVENTORY.items():
                conn.execute(
                    """
                    UPDATE inventory
                    SET primary_stock = MAX(primary_stock, ?),
                        backup_stock = MAX(backup_stock, ?)
                    WHERE sku = ?
                    """,
                    (info["primary_stock"], info["backup_stock"], sku),
                )

    def get_customer(self, customer_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM customers WHERE customer_id = ?", (customer_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def upsert_order(
        self,
        order_id: str,
        workflow_id: str,
        customer_id: str,
        sku: str,
        quantity: int,
        shipping_address: str,
        status: str,
        total_amount: float,
        idempotency_key: str,
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT order_id FROM orders WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE orders
                    SET customer_id = ?, sku = ?, quantity = ?, shipping_address = ?,
                        status = ?, total_amount = ?, updated_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (customer_id, sku, quantity, shipping_address, status, total_amount, now, idempotency_key),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_id, workflow_id, customer_id, sku, quantity, shipping_address,
                        status, total_amount, idempotency_key, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        workflow_id,
                        customer_id,
                        sku,
                        quantity,
                        shipping_address,
                        status,
                        total_amount,
                        idempotency_key,
                        now,
                        now,
                    ),
                )

    def get_order_by_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM orders WHERE workflow_id = ?", (workflow_id,)).fetchone()
            return self._row_to_dict(row) if row else None

    def reserve_inventory_idempotent(
        self,
        workflow_id: str,
        sku: str,
        quantity: int,
        idempotency_key: str,
        warehouse: str = "PRIMARY",
    ) -> tuple[dict[str, Any], bool]:
        """Reserve inventory idempotently. Returns (reservation_dict, created_new)."""
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM reservations WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                return self._row_to_dict(existing), False

            item = conn.execute("SELECT * FROM inventory WHERE sku = ?", (sku,)).fetchone()
            if not item:
                raise ValueError(f"SKU {sku} not found in inventory")

            stock_col = "primary_stock" if warehouse == "PRIMARY" else "backup_stock"
            available = item[stock_col]
            if available < quantity:
                raise RuntimeError(
                    f"Insufficient {warehouse.lower()} stock for {sku}: requested {quantity}, available {available}"
                )

            res_id = new_id("RES")
            conn.execute(
                f"UPDATE inventory SET {stock_col} = {stock_col} - ?, reserved_stock = reserved_stock + ? WHERE sku = ?",
                (quantity, quantity, sku),
            )
            conn.execute(
                """
                INSERT INTO reservations (reservation_id, workflow_id, sku, quantity, warehouse, status, idempotency_key, created_at)
                VALUES (?, ?, ?, ?, ?, 'RESERVED', ?, ?)
                """,
                (res_id, workflow_id, sku, quantity, warehouse, idempotency_key, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM reservations WHERE reservation_id = ?", (res_id,)).fetchone()
            return self._row_to_dict(row), True

    def get_reservations_for_workflow(self, workflow_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM reservations WHERE workflow_id = ? ORDER BY created_at ASC", (workflow_id,)
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def generate_invoice_idempotent(
        self,
        workflow_id: str,
        customer_id: str,
        sku: str,
        quantity: int,
        total_amount: float,
        idempotency_key: str,
    ) -> tuple[dict[str, Any], bool]:
        """Generate invoice idempotently. Returns (invoice_dict, created_new)."""
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM invoices WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if existing:
                return self._row_to_dict(existing), False

            inv_id = new_id("INV")
            conn.execute(
                """
                INSERT INTO invoices (invoice_id, workflow_id, customer_id, sku, quantity, total_amount, status, idempotency_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'ISSUED', ?, ?)
                """,
                (inv_id, workflow_id, customer_id, sku, quantity, total_amount, idempotency_key, utc_now_iso()),
            )
            row = conn.execute("SELECT * FROM invoices WHERE invoice_id = ?", (inv_id,)).fetchone()
            return self._row_to_dict(row), True

    def get_invoices_for_workflow(self, workflow_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM invoices WHERE workflow_id = ? ORDER BY created_at ASC", (workflow_id,)
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    # --- Metrics & Evaluation Queries ---

    def get_dashboard_metrics(self, include_eval: bool = False) -> dict[str, Any]:
        """Compute Command Center KPIs directly from database records."""
        eval_filter = "" if include_eval else "WHERE is_eval = 0"
        with self.connect() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM workflows {eval_filter}").fetchone()[0]
            successful = conn.execute(
                f"SELECT COUNT(*) FROM workflows {eval_filter} {'AND' if eval_filter else 'WHERE'} status = 'SUCCESS'"
            ).fetchone()[0]
            recovered = conn.execute(
                f"SELECT COUNT(*) FROM workflows {eval_filter} {'AND' if eval_filter else 'WHERE'} status = 'RECOVERED'"
            ).fetchone()[0]
            failed = conn.execute(
                f"SELECT COUNT(*) FROM workflows {eval_filter} {'AND' if eval_filter else 'WHERE'} status IN ('FAILED', 'ESCALATED', 'RECOVERY_FAILED', 'MAX_RETRIES_REACHED', 'ROLLED_BACK')"
            ).fetchone()[0]
            awaiting_human = conn.execute(
                f"SELECT COUNT(*) FROM workflows {eval_filter} {'AND' if eval_filter else 'WHERE'} status = 'AWAITING_HUMAN'"
            ).fetchone()[0]

            active_incidents = conn.execute(
                """
                SELECT COUNT(*) FROM incidents i
                JOIN workflows w ON i.workflow_id = w.workflow_id
                WHERE i.status IN ('OPEN', 'INVESTIGATING', 'AWAITING_HUMAN')
                  AND (? = 1 OR w.is_eval = 0)
                """,
                (int(include_eval),),
            ).fetchone()[0]

            pending_approvals = conn.execute(
                """
                SELECT COUNT(*) FROM human_approvals h
                JOIN workflows w ON h.workflow_id = w.workflow_id
                WHERE h.status = 'PENDING' AND (? = 1 OR w.is_eval = 0)
                """,
                (int(include_eval),),
            ).fetchone()[0]

            failed_ever = conn.execute(
                f"""
                SELECT COUNT(DISTINCT f.workflow_id) FROM failures f
                JOIN workflows w ON f.workflow_id = w.workflow_id
                {'WHERE w.is_eval = 0' if not include_eval else ''}
                """
            ).fetchone()[0]

            avg_rec_row = conn.execute(
                f"SELECT AVG(recovery_time_ms) FROM workflows {eval_filter} {'AND' if eval_filter else 'WHERE'} status = 'RECOVERED' AND recovery_time_ms IS NOT NULL"
            ).fetchone()[0]

            rollback_count = conn.execute(
                """
                SELECT COUNT(*) FROM rollbacks rb
                JOIN workflows w ON rb.workflow_id = w.workflow_id
                WHERE (? = 1 OR w.is_eval = 0)
                """,
                (int(include_eval),),
            ).fetchone()[0]

            recovery_success_rate = (recovered / failed_ever * 100.0) if failed_ever > 0 else 0.0

            return {
                "total_workflows": total,
                "successful_workflows": successful,
                "failed_workflows": failed,
                "recovered_workflows": recovered,
                "active_incidents": active_incidents,
                "awaiting_human_workflows": awaiting_human,
                "pending_human_interventions": pending_approvals,
                "failed_ever": failed_ever,
                "rollback_count": rollback_count,
                "recovery_success_rate": round(recovery_success_rate, 1),
                "avg_recovery_time_ms": round(avg_rec_row, 1) if avg_rec_row is not None else 0.0,
            }

    def save_evaluation_run(self, run_id: str, total_scenarios: int, metrics: dict[str, Any], results: list[dict[str, Any]]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO evaluation_runs (run_id, total_scenarios, metrics_json, results_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, total_scenarios, json.dumps(metrics), json.dumps(results), utc_now_iso()),
            )

    def get_latest_evaluation_run(self) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM evaluation_runs ORDER BY created_at DESC LIMIT 1").fetchone()
            return self._row_to_dict(row) if row else None

    # --- Predictive Risks, Notifications, Visual Workflows, Users, Integrations, Circuit Breakers, API Keys ---

    def record_predicted_risk(
        self,
        *,
        prediction_id: str,
        workflow_id: str,
        affected_step: str,
        predicted_category: str,
        risk_level: str,
        confidence: float,
        supporting_evidence: list[str],
        explanation: str,
        recommended_preventive_action: str,
        intervention_required: bool,
        risk_score: float = 0.0,
        anomaly_score: float = 0.0,
        is_anomaly: bool = False,
        record_kind: str = "PREDICTED_RISK",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO predicted_risks (
                    prediction_id, workflow_id, affected_step, predicted_category,
                    risk_level, confidence, risk_score, anomaly_score, is_anomaly,
                    supporting_evidence_json, explanation,
                    recommended_preventive_action, intervention_required, record_kind, timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    prediction_id,
                    workflow_id,
                    affected_step,
                    predicted_category,
                    risk_level,
                    float(confidence),
                    float(risk_score),
                    float(anomaly_score),
                    int(is_anomaly),
                    json.dumps(supporting_evidence),
                    explanation,
                    recommended_preventive_action,
                    int(intervention_required),
                    record_kind,
                    utc_now_iso(),
                ),
            )

    def list_predicted_risks(
        self,
        *,
        workflow_id: str | None = None,
        include_eval: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if workflow_id:
                rows = conn.execute(
                    "SELECT * FROM predicted_risks WHERE workflow_id = ? ORDER BY timestamp DESC LIMIT ?",
                    (workflow_id, limit),
                ).fetchall()
            else:
                query = """
                    SELECT p.* FROM predicted_risks p
                    JOIN workflows w ON p.workflow_id = w.workflow_id
                """
                if not include_eval:
                    query += " WHERE w.is_eval = 0"
                query += " ORDER BY p.timestamp DESC LIMIT ?"
                rows = conn.execute(query, (limit,)).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def create_notification_idempotent(
        self,
        *,
        workflow_id: str | None,
        dedupe_key: str,
        severity: str,
        category: str,
        title: str,
        message: str,
    ) -> bool:
        """Insert notification once per dedupe_key. Returns True if created, False if deduplicated."""
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO notifications (
                    notification_id, workflow_id, dedupe_key, severity, category,
                    title, message, acknowledged, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (new_id("NTF"), workflow_id, dedupe_key, severity, category, title, message, utc_now_iso()),
            )
            return cur.rowcount == 1

    def list_notifications(self, *, unacknowledged_only: bool = False, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            where = "WHERE acknowledged = 0" if unacknowledged_only else ""
            rows = conn.execute(
                f"SELECT * FROM notifications {where} ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def acknowledge_notification(self, notification_id: str, actor: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                """
                UPDATE notifications
                SET acknowledged = 1, acknowledged_by = ?, acknowledged_at = ?
                WHERE notification_id = ? AND acknowledged = 0
                """,
                (actor, utc_now_iso(), notification_id),
            )
            return cur.rowcount == 1

    def save_workflow_definition(
        self,
        *,
        name: str,
        description: str,
        nodes: list[dict[str, Any]],
        edges: list[dict[str, Any]],
        created_by: str = "system",
    ) -> str:
        now = utc_now_iso()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT definition_id FROM workflow_definitions WHERE name = ?", (name,)
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE workflow_definitions
                    SET description = ?, nodes_json = ?, edges_json = ?, updated_at = ?
                    WHERE name = ?
                    """,
                    (description, json.dumps(nodes), json.dumps(edges), now, name),
                )
                return existing["definition_id"]
            def_id = new_id("WFD")
            conn.execute(
                """
                INSERT INTO workflow_definitions (
                    definition_id, name, description, nodes_json, edges_json, created_by, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (def_id, name, description, json.dumps(nodes), json.dumps(edges), created_by, now, now),
            )
            return def_id

    def list_workflow_definitions(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM workflow_definitions ORDER BY updated_at DESC").fetchall()
            return [self._row_to_dict(r) for r in rows]

    def get_workflow_definition(self, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM workflow_definitions WHERE name = ?", (name,)).fetchone()
            return self._row_to_dict(row) if row else None

    def create_user(self, *, username: str, password_hash: str, role: str) -> str:
        user_id = new_id("USR")
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO users (user_id, username, password_hash, role, active, updated_at, created_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (user_id, username, password_hash, role, now, now),
            )
        return user_id

    def get_user_by_username(self, username: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            return self._row_to_dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT user_id, username, role, active, last_login_at, created_at FROM users ORDER BY created_at ASC"
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def update_user_role(self, username: str, role: str, active: bool = True) -> bool:
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE users SET role = ?, active = ?, updated_at = ? WHERE username = ?",
                (role, int(active), utc_now_iso(), username),
            )
            return cur.rowcount == 1

    def update_user_last_login(self, username: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE users SET last_login_at = ? WHERE username = ?",
                (utc_now_iso(), username),
            )

    def create_api_key(self, *, name: str, key_hash: str, role: str, created_by: str) -> str:
        key_id = new_id("KEY")
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO api_keys (key_id, name, key_hash, role, created_by, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (key_id, name, key_hash, role, created_by, utc_now_iso()),
            )
        return key_id

    def get_api_key_by_hash(self, key_hash: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM api_keys WHERE key_hash = ?", (key_hash,)).fetchone()
            return self._row_to_dict(row) if row else None

    def touch_api_key(self, key_id: str) -> None:
        with self.connect() as conn:
            conn.execute("UPDATE api_keys SET last_used_at = ? WHERE key_id = ?", (utc_now_iso(), key_id))

    def list_api_keys(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT key_id, name, role, created_by, active, last_used_at, created_at FROM api_keys ORDER BY created_at DESC"
            ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    def revoke_api_key(self, key_id: str) -> bool:
        with self.connect() as conn:
            cur = conn.execute("UPDATE api_keys SET active = 0 WHERE key_id = ?", (key_id,))
            return cur.rowcount == 1

    def upsert_integration(
        self,
        *,
        name: str,
        provider: str,
        enabled: bool,
        config: dict[str, Any],
        status: str,
        last_error: str | None = None,
        synced: bool = False,
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            existing = conn.execute("SELECT integration_id FROM integrations WHERE name = ?", (name,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE integrations
                    SET provider = ?, enabled = ?, config_json = ?, status = ?,
                        last_error = ?, last_sync_at = COALESCE(?, last_sync_at), updated_at = ?
                    WHERE name = ?
                    """,
                    (
                        provider,
                        int(enabled),
                        json.dumps(config),
                        status,
                        last_error,
                        now if synced else None,
                        now,
                        name,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO integrations (
                        integration_id, name, provider, enabled, config_json, status,
                        last_sync_at, last_error, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_id("INT"),
                        name,
                        provider,
                        int(enabled),
                        json.dumps(config),
                        status,
                        now if synced else None,
                        last_error,
                        now,
                    ),
                )

    def list_integrations(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM integrations ORDER BY name ASC").fetchall()
            return [self._row_to_dict(r) for r in rows]

    def get_integration(self, name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM integrations WHERE name = ?", (name,)).fetchone()
            return self._row_to_dict(row) if row else None

    def upsert_circuit_breaker_state(
        self,
        *,
        service_name: str,
        state: str,
        failure_count: int,
        success_count: int,
        last_failure_at: str | None = None,
        opened_at: str | None = None,
    ) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO circuit_breakers (
                    service_name, state, failure_count, success_count, last_failure_at, opened_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(service_name) DO UPDATE SET
                    state = excluded.state,
                    failure_count = excluded.failure_count,
                    success_count = excluded.success_count,
                    last_failure_at = COALESCE(excluded.last_failure_at, circuit_breakers.last_failure_at),
                    opened_at = excluded.opened_at,
                    updated_at = excluded.updated_at
                """,
                (service_name, state, failure_count, success_count, last_failure_at, opened_at, now),
            )

    def get_circuit_breaker_state(self, service_name: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM circuit_breakers WHERE service_name = ?",
                (service_name,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def list_circuit_breakers(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM circuit_breakers ORDER BY service_name ASC").fetchall()
            return [self._row_to_dict(r) for r in rows]

    def health_check(self) -> dict[str, Any]:
        """Verify SQLite connectivity and return operational table counts."""
        with self.connect() as conn:
            conn.execute("SELECT 1").fetchone()
            wf_count = conn.execute("SELECT COUNT(*) FROM workflows WHERE is_eval = 0").fetchone()[0]
            pending_apr = conn.execute("SELECT COUNT(*) FROM human_approvals WHERE status = 'PENDING'").fetchone()[0]
            unread_ntf = conn.execute("SELECT COUNT(*) FROM notifications WHERE acknowledged = 0").fetchone()[0]
            open_inc = conn.execute(
                "SELECT COUNT(*) FROM incidents WHERE status IN ('OPEN', 'INVESTIGATING', 'AWAITING_HUMAN')"
            ).fetchone()[0]
            open_cbs = conn.execute("SELECT COUNT(*) FROM circuit_breakers WHERE state = 'OPEN'").fetchone()[0]
        return {
            "database_ok": True,
            "db_path": self.db_path,
            "active_workflows": wf_count,
            "open_incidents": open_inc,
            "open_circuit_breakers": open_cbs,
            "pending_approvals": pending_apr,
            "unacknowledged_notifications": unread_ntf,
        }

    def record_simulation(
        self,
        *,
        simulation_id: str,
        workflow_id: str,
        failure_id: str,
        state_hash: str,
        state_snapshot: dict[str, Any],
        options: list[dict[str, Any]],
        recommended_strategy: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO recovery_simulations (
                    simulation_id, workflow_id, failure_id, state_hash,
                    state_snapshot_json, options_json, recommended_strategy, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    simulation_id,
                    workflow_id,
                    failure_id,
                    state_hash,
                    json.dumps(state_snapshot),
                    json.dumps(options),
                    recommended_strategy,
                    utc_now_iso(),
                ),
            )

    def get_simulation(self, simulation_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM recovery_simulations WHERE simulation_id = ?",
                (simulation_id,),
            ).fetchone()
            return self._row_to_dict(row) if row else None

    def list_simulations(self, workflow_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if workflow_id:
                rows = conn.execute(
                    "SELECT * FROM recovery_simulations WHERE workflow_id = ? ORDER BY created_at DESC LIMIT ?",
                    (workflow_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM recovery_simulations ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [self._row_to_dict(r) for r in rows]

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        for key in list(result.keys()):
            if key.endswith("_json") and isinstance(result[key], str):
                base_key = key[:-5]
                try:
                    result[base_key] = json.loads(result[key])
                except json.JSONDecodeError:
                    result[base_key] = result[key]
        return result
