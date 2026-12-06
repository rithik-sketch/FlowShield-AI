# FlowShield AI

**Autonomous AI-Powered Workflow Monitoring, Predictive Risk Intelligence & Verified Self-Healing.**

![FlowShield AI Architecture](assets/architecture.svg)

---

## Judge / Demo Login

Use these credentials to sign in to the Streamlit dashboard:

- **Username:** `admin`
- **Password:** `Admin@FlowShield1!`
- **Role:** `Admin` (full access to all 8 dashboard pages, approvals, recovery, and integrations)

---

## The Problem

Modern business and CI/CD workflows fail silently or cascade into costly outages:
- **Blind Retries:** Naive retry loops amplify downstream outages, trigger duplicate payments, or corrupt partial database state.
- **Unverified Recoveries:** Systems often mark a job "recovered" without verifying whether real business invariants (inventory, invoices, ledger state) are actually consistent.
- **Unstructured AI:** Raw LLM root-cause analysis can hallucinate facts, leak sensitive credentials, or break when APIs are rate-limited.

---

## How FlowShield AI Solves It

FlowShield AI wraps every workflow execution in a **Predict → Detect → Investigate → Heal → Verify** closed loop:

1. **Predict Before Failure (`ai/ml_predictor.py`, `engine/predictive_engine.py`)**  
   Scores pre-execution workflow risk (0–100) using **RandomForest** + **Isolation Forest** anomaly detection before a run starts.
2. **Deterministic Failure Detection (`engine/failure_detector.py`, `engine/fingerprint.py`)**  
   Classifies failures across **11 categories** (`API_TIMEOUT`, `DB_CONNECTION_FAILURE`, `INVENTORY_SHORTAGE`, `DUPLICATE_PAYMENT_RISK`, etc.) and clusters recurring error fingerprints.
3. **Grounded AI Investigation (`ai/analyzer.py`, `ai/evidence_graph.py`)**  
   Uses **Google Gemini** with **Pydantic v2** schema validation, lexical evidence grounding (strictly separating `confirmed_facts` from `assumptions`), automatic secret redaction, and a `DeterministicFallbackAnalyzer` when offline or rate-limited.
4. **Safe Self-Healing & Rollback (`engine/recovery_engine.py`, `engine/circuit_breaker.py`, `engine/rollback_manager.py`)**  
   Enforces persistent circuit breakers (`CLOSED` / `OPEN` / `HALF_OPEN`), bounded exponential backoff with jitter, and atomic compensating rollbacks for partial mutations.
5. **Independent State Verification (`engine/verifier.py`)**  
   Never marks a workflow `RECOVERED` until real SQLite business invariants are independently verified.

---

## What Makes FlowShield AI Stand Out

| Capability | Implementation | Why It Matters |
|---|---|---|
| **Zero-Hallucination AI** | Pydantic v2 contracts + lexical grounding + `DeterministicFallbackAnalyzer` | Separates observed telemetry from AI hypotheses and never crashes offline |
| **Evidence Graph Engine** | Interactive Plotly network + SVG diagram (`ai/evidence_graph.py`) | Visually links workflow steps, DB state, historical incidents, and rollbacks |
| **Counterfactual Simulator** | Read-only strategy comparison with state-hash freshness (`engine/counterfactual.py`) | Lets operators preview recovery outcomes before mutating state |
| **Verified Self-Healing** | Circuit breakers + compensating rollbacks + SQLite invariant verifier | Prevents duplicate payments and partial-state corruption |
| **Built-in Benchmark** | 42-scenario synthetic evaluation suite (`engine/evaluation.py`) + `pytest` suite | Quantifies recovery accuracy, safety, and latency |
| **Real-World Integrations** | GitHub Actions (HMAC webhooks), Slack, Prometheus `/metrics`, n8n, Olostep, Bitsbee | Production-ready observability and automation hooks |

---

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure environment (optional for offline/fallback mode)
cp .env.example .env

# 3. Launch the Streamlit dashboard
python -m streamlit run app.py
```

Open **http://localhost:8501** (or the port shown in your terminal) and sign in with `admin` / `Admin@FlowShield1!`.

---

## Architecture & Tech Stack

- **8-Page Enterprise Dashboard (`app.py`, `dashboard/`):** Command Center, Workflow Monitor, AI Investigation, Recovery Center, Failure Intelligence, Evaluation Center, Audit History, and Integrations Admin with RBAC (`auth.py`).
- **AI & ML (`ai/`):** Google Gemini, scikit-learn (RandomForest & Isolation Forest), Pydantic v2, Plotly Evidence Graphs.
- **Engine & Persistence (`engine/`, `database/`):** Custom workflow orchestrator, SQLite with versioned migrations & hot backups, FastAPI REST API (`services/api.py`).
- **Integrations (`integrations/`):** GitHub Actions, Slack, Prometheus `/metrics`, n8n, Olostep, and Bitsbee hooks.
