# College Project Demonstration Guide

Follow this 5-minute walkthrough to demonstrate every FlowShield AI capability cleanly:

## 1. Sign In (RBAC)
1. Open `http://localhost:8501`.
2. In the sidebar, sign in with `admin` and your configured `FLOWSHIELD_ADMIN_PASSWORD` from `.env`.
3. Point out the live sidebar health indicators (`DB Health`, `AI Engine`, `Open Incidents`, `Pending Approvals`).

## 2. Command Center — Live Self-Healing Demo
1. Click **Run recoverable demo** (3 ProBook 15 laptops, HTTP 503 outage at `reserve_inventory`).
2. Show the step-by-step timeline: step 4 fails -> AI investigates -> Policy validates `RETRY` -> Retry succeeds -> Verification Engine checks SQLite reservations, invoices, and order state -> `RECOVERED`.
3. Click **Seed multi-scenario suite** to populate healthy, recoverable, normalized input, missing email, and shortage workflows, then inspect the interactive **Plotly** charts.

## 3. Workflow Monitor & Dependency Health
1. Open **Workflow Monitor** to show searchable execution tables, step logs, retry history, and circuit breaker states.
2. Switch to **Fault simulator** tab and run **API Timeout** or **Database Connection Failure** to demonstrate automatic reconnection and backoff+jitter retry.

## 4. AI Investigation Center
1. Open **AI Investigation Center**.
2. Highlight the **Incident Investigation Report**, **Actual Observed Evidence** vs **AI Assumptions & Hypotheses**, **Historical Incident Comparison**, and the interactive **Plotly Evidence Graph**.

## 5. Recovery Center — Human Approval & Rollback
1. Open **Recovery Center**.
2. Approve a pending escalation (e.g., missing `customer_email`) by entering a valid email and clicking **Approve & execute recovery** — show it immediately verifies and marks `RECOVERED`.
3. Show the **Counterfactual Recovery Simulator** Plotly comparison and **Rollback history** (demonstrate **Execute rollback** releasing reserved stock).

## 6. Failure Intelligence & Evaluation Center
1. Open **Failure Intelligence** to show ML Risk Scoring (0-100), **Isolation Forest Anomaly Detection**, and clustered failure signatures.
2. Open **Evaluation Center** and run the **42-Scenario Fast Benchmark** to show Precision, Recall, F1, MTTR, and 0% False Recovery Rate.

## 7. Integrations & Security
1. Open **Integrations & Security**.
2. Click **Ingest sample failed CI/CD event (Demo)** in the **GitHub Actions** tab to demonstrate CI/CD incident ingestion + AI root-cause analysis.
3. Show **Prometheus `/metrics`**, **API Key creation**, and **Database Backup & Restore**.
