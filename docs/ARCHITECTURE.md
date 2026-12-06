# FlowShield AI Architecture

FlowShield AI is an autonomous workflow observability, predictive failure intelligence, AI root-cause investigation, and verified self-healing platform.

## End-to-End Lifecycle

```mermaid
flowchart LR
    A["1. Pre-Flight ML Risk & Isolation Forest"] --> B["2. Workflow Execution Engine"]
    B -->|Step Failure| C["3. Deterministic Failure Detector & Incident"]
    C --> D["4. Evidence Graph Engine"]
    D --> E["5. Gemini AI Investigator + Pydantic + Fallback"]
    E --> F["6. Counterfactual Simulator (Read-Only)"]
    F --> G["7. Safety Policy & Circuit Breaker"]
    G -->|Auto Permitted| H["8. Retry / Input Norm / Backup Fallback / DB Reconnect"]
    G -->|High-Risk / Missing Info| I["Human-in-the-Loop Approval Gate"]
    I -->|Approved + Revalidated| H
    H --> J["9. Independent DB Verification Engine"]
    J -->|Checks Pass| K["RECOVERED + Incident Resolved + Slack/Prometheus"]
    J -->|Checks Fail / Timeout| L["Rollback Manager + Escalation"]
```

## Module Structure

- `ai/`:
  - `analyzer.py`: Gemini API integration (`google-genai`) with configurable timeout, rate-limit backoff, secret redaction, Pydantic validation, lexical grounding, and `DeterministicFallbackAnalyzer`.
  - `schemas.py`: Strict Pydantic v2 contracts (`InvestigationResult`, `IncidentReport`, `RecoveryRecommendationItem`).
  - `prompts.py`: Grounded investigation prompts separating `confirmed_facts` from `assumptions`.
  - `evidence_graph.py`: Node-and-edge graph builder with SVG and interactive Plotly rendering.
  - `ml_predictor.py`: Scikit-Learn `RandomForestClassifier` risk scorer and `IsolationForest` anomaly detector.
- `engine/`:
  - `workflow.py`: 6-step sequential order workflow engine with fault injection and `workflow_executions` logging.
  - `failure_detector.py`: Deterministic classifier covering 11 failure categories (`API_TIMEOUT`, `DB_CONNECTION_FAILURE`, `NETWORK_FAILURE`, `INVENTORY_SHORTAGE`, `DUPLICATE_PAYMENT_RISK`, `TEMPORARY_SERVICE_FAILURE`, etc.).
  - `retry_manager.py`: Exponential backoff + randomized jitter + infinite retry loop guard.
  - `circuit_breaker.py`: DB-backed `CLOSED` / `OPEN` / `HALF_OPEN` state machine.
  - `rollback_manager.py`: Compensating rollback releasing reservations, restoring stock, and voiding invoices.
  - `recovery_engine.py`: Policy-enforced recovery execution, DB reconnection, timeout guard, and single-use atomic human approval resolution.
  - `verifier.py`: Independent business-invariant verifier in SQLite.
  - `predictive_engine.py`, `counterfactual.py`, `fingerprint.py`, `failure_memory.py`, `visual_builder.py`, `evaluation.py`, `orchestrator.py`.
- `database/`:
  - `manager.py`: SQLite persistence layer with foreign keys, indexes, and transaction safety.
  - `migrations.py`: Versioned schema definitions (`users`, `workflows`, `workflow_executions`, `incidents`, `investigations`, `evidence`, `recovery_actions`, `rollbacks`, `human_approvals`, `audit_events`, `integrations`, `circuit_breakers`, `api_keys`).
  - `backup.py`: Hot SQLite backup via `sqlite3.Connection.backup()` and integrity-checked restore.
  - `postgres_compat.py`: PostgreSQL DDL translation & DSN inspector.
- `integrations/`:
  - `github_integration.py`: GitHub Actions polling + HMAC-SHA256 webhook ingestion.
  - `slack_integration.py`: Slack webhook & Bot API alerting.
  - `prometheus_metrics.py`: Prometheus `/metrics` exposition.
  - `adapters.py`: Platform-agnostic adapter contracts.
- `services/`:
  - `api.py`: FastAPI REST API + Prometheus + GitHub webhook endpoints.
  - `security.py`: Secret masking, SHA-256 API key hashing, HMAC verification, error sanitization.
- `dashboard/`:
  - `context.py`, `components.py`, `charts.py`, and 8 multipage Streamlit views under `dashboard/pages/`.
