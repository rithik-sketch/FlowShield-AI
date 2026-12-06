# Windows Installation & Run Guide

## Prerequisites

- Windows 10 / 11
- Python 3.11+ (tested on Python 3.13)
- Git (optional)

## Step 1: Create & Activate Virtual Environment

Open PowerShell inside the project folder (`FlowShield-AI`):

```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
```

## Step 2: Install Dependencies

```powershell
python -m pip install --upgrade pip
pip install -r requirements.txt
```

## Step 3: Configure Environment Variables

```powershell
Copy-Item .env.example .env
```

Edit `.env` to set:
- `FLOWSHIELD_ADMIN_PASSWORD`, `FLOWSHIELD_OPERATOR_PASSWORD`, `FLOWSHIELD_APPROVER_PASSWORD`
- `FLOWSHIELD_API_KEY` (for FastAPI REST endpoints)
- Optional: `GEMINI_API_KEY`, `GITHUB_TOKEN`, `GITHUB_REPO`, `GITHUB_WEBHOOK_SECRET`, `SLACK_WEBHOOK_URL`

> If `GEMINI_API_KEY` is omitted, FlowShield AI automatically operates in deterministic fallback mode without errors.

## Step 4: Initialize Database & Run Tests

```powershell
python -c "from database import DatabaseManager; DatabaseManager().init_db(); print('DB Ready')"
python -m pytest -v
```

## Step 5: Launch Dashboard & REST API

Terminal 1 — Streamlit Dashboard:

```powershell
.\venv\Scripts\python.exe -m streamlit run app.py --server.port 8501
```

Terminal 2 — FastAPI Backend & Prometheus `/metrics` (optional):

```powershell
.\venv\Scripts\python.exe -m uvicorn services.api:app --host 127.0.0.1 --port 8000
```

Access:
- Dashboard: `http://localhost:8501`
- FastAPI Docs (Swagger): `http://localhost:8000/docs`
- Prometheus Metrics: `http://localhost:8000/metrics`
