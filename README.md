# FlowShield AI

**Autonomous AI-Powered Workflow Monitoring, Predictive Intelligence & Verified Self-Healing Platform.**

FlowShield AI executes business and CI/CD workflows, predicts pre-execution risks using Machine Learning (RandomForest + Isolation Forest), detects failures deterministically, investigates root causes via Google Gemini AI (with Pydantic validation, timeout/rate-limit resilience, and deterministic fallback), enforces safety policies and circuit breakers, executes bounded retries with exponential backoff and jitter, rolls back unsafe partial mutations, and independently verifies real database invariants before marking any workflow `RECOVERED`.

![FlowShield AI Architecture](assets/architecture.svg)

---

## Key Capabilities

1. **AI Intelligence & ML (`ai/`)**:
   - **Gemini AI Root-Cause Analysis** (`ai/analyzer.py`, `ai/schemas.py`) with Pydantic v2 validation, lexical evidence grounding, API timeout handling, rate-limit retry, secret redaction, and `DeterministicFallbackAnalyzer`.
   - **Clearly Separated Evidence vs. Assumptions**: Distinguishes observed telemetry (`confirmed_facts`, `evidence` table) from non-factual AI `assumptions` and `hypotheses`.
   - **Evidence Graph Engine** (`ai/evidence_graph.py`): Interactive Plotly network graph + SVG diagram linking steps, DB state, historical incidents, recoveries, rollbacks, and inferences.
   - **ML Risk Scoring & Isolation Forest Anomaly Detection** (`ai/ml_predictor.py`): Real-time 0–100 workflow risk score and anomaly detection.
   - **Counterfactual Simulator** (`engine/counterfactual.py`): Read-only comparison of recovery strategies with state-hash freshness validation.
2. **Autonomous Self-Healing (`engine/`)**:
   - **Failure Detector** (`engine/failure_detector.py`): Classifies 11 failure categories (`API_TIMEOUT`, `DB_CONNECTION_FAILURE`, `NETWORK_FAILURE`, `INVENTORY_SHORTAGE`, `DUPLICATE_PAYMENT_RISK`, `TEMPORARY_SERVICE_FAILURE`, etc.).
   - **Retry Manager** (`engine/retry_manager.py`): Exponential backoff + randomized jitter + configurable limits + infinite retry loop guard.
   - **Circuit Breaker** (`engine/circuit_breaker.py`): Persistent `CLOSED`, `OPEN`, and `HALF_OPEN` service protection.
   - **Rollback Manager** (`engine/rollback_manager.py`): Atomically releases reserved stock, voids issued invoices, and restores inventory on failed/aborted recoveries.
   - **Recovery Verifier** (`engine/verifier.py`): Never marks `RECOVERED` without verifying actual SQLite business invariants.
3. **Real-World Integrations & REST API (`integrations/`, `services/`)**:
   - **GitHub Actions**: REST API run polling + HMAC-SHA256 verified webhook ingestion creating incidents and AI investigations.
   - **Slack**: Real-time failure, investigation, approval, and recovery notifications.
   - **Prometheus**: `/metrics` exposition tracking workflows, failures, recoveries, durations, active incidents, and circuit breakers.
   - **Olostep, n8n & Bitsbee Hooks** (`integrations/sponsor_integrations.py`): Live runbook/status-page scraping (`OlostepClient`), bidirectional **n8n** workflow webhooks (`N8nWebhookClient` + `POST /api/v1/webhooks/n8n`), and **Bitsbee** lifecycle automation hooks (`BitsbeeHooksClient`).
   - **FastAPI REST API** (`services/api.py`): Authenticated endpoints for workflows, incidents, investigations, recovery, rollback, approvals, ML scoring, sponsor webhooks, and audit logs.
4. **8-Page Enterprise Streamlit Dashboard (`app.py`, `dashboard/`)**:
   - Interactive Plotly visualizations, searchable/filterable tables, RBAC (`Admin`, `Operator`, `Approver`), live auto-refresh, and database backup/restore.

---

## Project Structure

```text
FlowShield-AI/
├── app.py                        # Streamlit multipage entrypoint (st.navigation)
├── auth.py                       # Salted PBKDF2 auth, session TTL, rate limiting, RBAC
├── config.py                     # Settings, secret redaction filter, business rules
├── ui_components.py              # Compatibility wrapper for dashboard.components
├── requirements.txt
├── .env.example
├── ai/
│   ├── analyzer.py               # Gemini AI + timeout/rate-limit handling + fallback
│   ├── evidence_graph.py         # Evidence Graph (Plotly + SVG + DB persistence)
│   ├── ml_predictor.py           # RandomForest risk scorer & Isolation Forest
│   ├── prompts.py                # Evidence-grounded investigation prompt builder
│   └── schemas.py                # Pydantic v2 contracts & grounding validator
├── engine/
│   ├── circuit_breaker.py        # CLOSED / OPEN / HALF_OPEN state machine
│   ├── counterfactual.py         # Read-only strategy simulator + state hash check
│   ├── evaluation.py             # 42-scenario synthetic benchmark
│   ├── failure_detector.py       # 11-category deterministic failure classifier
│   ├── failure_memory.py         # Historical incident similarity & strategy stats
│   ├── fingerprint.py            # Error signature clustering
│   ├── orchestrator.py           # End-to-end lifecycle coordinator
│   ├── predictive_engine.py      # Rules + ML + Isolation Forest pre-flight engine
│   ├── recovery_engine.py        # Policy validator, DB reconnect, recovery & approvals
│   ├── retry_manager.py          # Exponential backoff, jitter & loop prevention
│   ├── rollback_manager.py       # Compensating DB rollback manager
│   ├── verifier.py               # Independent SQLite business-state verifier
│   ├── visual_builder.py         # Drag-and-drop visual workflow graph compiler
│   └── workflow.py               # 6-step sequential workflow engine
├── database/
│   ├── __init__.py
│   ├── backup.py                 # Hot SQLite backup & integrity-checked restore
│   ├── manager.py                # SQLite persistence layer
│   ├── migrations.py             # Versioned schema, foreign keys & indexes
│   └── postgres_compat.py        # PostgreSQL DDL translation & inspection
├── dashboard/
│   ├── charts.py                 # Interactive Plotly chart builders
│   ├── components.py             # Badges, headers, lifecycle timeline
│   ├── context.py                # Cached orchestrator, session state & RBAC sidebar
│   └── pages/                    # 8 multipage Streamlit views
├── integrations/
│   ├── adapters.py               # CommonWorkflowEvent & platform adapter interfaces
│   ├── github_integration.py     # GitHub Actions polling & HMAC webhook handler
│   ├── prometheus_metrics.py     # Prometheus metrics registry & exporter
│   ├── slack_integration.py      # Slack webhook & Bot API notifications
│   └── sponsor_integrations.py   # Olostep scraper, n8n webhook & Bitsbee hooks
├── services/
│   ├── api.py                    # FastAPI REST API + /metrics + webhooks
│   └── security.py               # Secret masking, API keys & HMAC verification
├── datasets/
│   └── sample_failure_scenarios.json
├── docs/
│   ├── ARCHITECTURE.md
│   ├── WINDOWS_SETUP.md
│   └── DEMO_GUIDE.md
└── tests/                        # Automated Pytest & Streamlit AppTest suite
```

---

## Quick Start on Windows

See [docs/WINDOWS_SETUP.md](docs/WINDOWS_SETUP.md) for full details and [docs/DEMO_GUIDE.md](docs/DEMO_GUIDE.md) for the live demonstration script.

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
.\venv\Scripts\python.exe -m pytest -v
.\venv\Scripts\python.exe -m streamlit run app.py
```

Optional FastAPI + Prometheus server:

```powershell
.\venv\Scripts\python.exe -m uvicorn services.api:app --host 127.0.0.1 --port 8000
```
