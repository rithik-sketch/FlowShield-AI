# FlowShield AI

**Autonomous AI-Powered Workflow Monitoring, Predictive Risk Intelligence & Verified Self-Healing.**

![FlowShield AI Architecture](assets/architecture.svg)

---

## Judge / Demo Login

Use the following credentials to sign in to the Streamlit dashboard:

- **Username:** `admin`
- **Password:** `Admin@FlowShield1!`
- **Role:** `Admin` (full access to all 8 dashboard pages, approvals, recovery, and integrations)

---

## The Problem

Modern business and CI/CD workflows fail silently or cascade into costly outages:
- **Blind Retries:** Naive retry loops worsen downstream outages, trigger duplicate payments, or corrupt partial database state.
- **Unverified Recoveries:** Systems often mark a job "recovered" without checking whether actual business invariants (inventory, invoices, ledger state) are consistent.
- **Unstructured AI:** Raw LLM root-cause analysis can hallucinate facts, leak secrets, or fail when APIs are rate-limited.

---

## How FlowShield AI Solves It

FlowShield AI wraps workflow execution in a **predict -> detect -> investigate -> heal -> verify** closed loop:

1. **Predict Before Failure (`ai/ml_predictor.py`, `engine/predictive_engine.py`)**  
   Scores pre-execution workflow risk (0–100) using RandomForest + Isolation Forest anomaly detection before a run starts.
2. **Deterministic Failure Detection (`engine/failure_detector.py`)**  
   Classifies failures across 11 categories (`API_TIMEOUT`, `DB_CONNECTION_FAILURE`, `INVENTORY_SHORTAGE`, `DUPLICATE_PAYMENT_RISK`, etc.) and tracks error fingerprints.
3. **Grounded AI Investigation (`ai/analyzer.py`, `ai/evidence_graph.py`)**  
   Uses Google Gemini with Pydantic v2 schema validation, lexical evidence grounding (separating `confirmed_facts` from `assumptions`), secret redaction, and a `DeterministicFallbackAnalyzer` when offline or rate-limited.
4. **Safe Self-Healing & Rollback (`engine/recovery_engine.py`, `engine/circuit_breaker.py`, `engine/rollback_manager.py`)**  
   Enforces circuit breakers (`CLOSED` / `OPEN` / `HALF_OPEN`), bounded exponential backoff with jitter, and atomic compensating rollbacks for partial mutations.
5. **Independent State Verification (`engine/verifier.py`)**  
   Never marks a workflow `RECOVERED` until real SQLite business invariants are verified.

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

### Streamlit Community Cloud

In the deployed app, open **Manage app → Settings → Secrets** and add:

```toml
FLOWSHIELD_DEMO_MODE = true
FLOWSHIELD_ADMIN_PASSWORD = "Admin@FlowShield1!"
GEMINI_API_KEY = "your Gemini API key"
```

Save the secrets and reboot the app. Demo mode preconfigures simulated GitHub, Slack, Olostep, n8n, and Bitsbee actions without external credentials. Streamlit secrets are used for the demo login and Gemini; never commit real API keys to GitHub.

---

## Architecture & Stack

- **Dashboard:** 8-page Streamlit app (`app.py`, `dashboard/`) with Plotly charts, RBAC (`auth.py`), and live telemetry.
- **AI & ML:** Google Gemini, scikit-learn (RandomForest & Isolation Forest), Pydantic v2, Plotly Evidence Graphs.
- **Engine & Persistence:** Custom workflow orchestrator (`engine/`), SQLite with versioned migrations & hot backups (`database/`), FastAPI REST API (`services/api.py`).
- **Integrations:** GitHub Actions, Slack, Prometheus `/metrics`, n8n, Olostep, and Bitsbee hooks (`integrations/`).
