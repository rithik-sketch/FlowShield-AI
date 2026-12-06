"""Tests for GitHub Actions, Slack, Prometheus, FastAPI REST API, and SQLite backup/restore."""

from __future__ import annotations

import hashlib
import hmac
import json
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from database import DatabaseManager
from integrations.github_integration import GitHubActionsMonitor
from integrations.prometheus_metrics import get_prometheus_telemetry
from integrations.slack_integration import SlackNotifier
from services.api import create_app
from services.security import generate_api_key


def test_github_webhook_hmac_and_incident_creation(tmp_path, monkeypatch):
    secret = "super_secret_webhook_123"
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("FLOWSHIELD_API_KEY", "fs_test_admin_key_999")
    db_path = str(tmp_path / "gh_api.db")
    app = create_app(db_path=db_path, force_disable_ai=True)
    client = TestClient(app)

    payload = {
        "workflow_run": {
            "id": 998877,
            "name": "CI Build",
            "conclusion": "failure",
            "head_branch": "main",
            "head_sha": "abc1234567",
            "html_url": "https://github.com/org/repo/actions/runs/998877",
            "error_summary": "Pytest failed with HTTP 503 upstream timeout",
        },
        "repository": {"full_name": "org/repo"},
    }
    raw_bytes = json.dumps(payload).encode("utf-8")
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw_bytes, hashlib.sha256).hexdigest()

    # Bad signature rejected
    bad = client.post(
        "/api/v1/webhooks/github",
        content=raw_bytes,
        headers={"X-Hub-Signature-256": "sha256=deadbeef", "X-GitHub-Event": "workflow_run"},
    )
    assert bad.status_code == 401

    # Valid signature ingested into workflow + incident + investigation
    ok = client.post(
        "/api/v1/webhooks/github",
        content=raw_bytes,
        headers={"X-Hub-Signature-256": sig, "X-GitHub-Event": "workflow_run"},
    )
    assert ok.status_code == 200
    body = ok.json()
    assert body["status"] == "processed"
    assert body["incident_id"] is not None

    db = DatabaseManager(db_path)
    incidents = db.list_incidents(include_eval=False)
    assert len(incidents) == 1
    assert incidents[0]["source"] == "GITHUB_ACTIONS"


def test_github_api_sync_mocked(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_mocktoken123456")
    monkeypatch.setenv("GITHUB_REPO", "acme/flowshield-demo")
    db = DatabaseManager(str(tmp_path / "gh_sync.db"))
    monitor = GitHubActionsMonitor(db, force_disable_ai=True)

    fake_resp = MagicMock()
    fake_resp.raise_for_status.return_value = None
    fake_resp.json.return_value = {
        "workflow_runs": [
            {
                "id": 5511,
                "name": "Deploy Staging",
                "conclusion": "timed_out",
                "head_branch": "release",
                "head_sha": "ff001122",
                "html_url": "https://github.com/acme/flowshield-demo/actions/runs/5511",
            }
        ]
    }
    with patch("integrations.github_integration.requests.get", return_value=fake_resp):
        results = monitor.sync_and_detect_failures()
    assert len(results) == 1
    assert results[0].conclusion == "timed_out"
    assert results[0].incident_id is not None


def test_slack_integration_mock_and_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_DEMO_MODE", "false")
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
    db = DatabaseManager(str(tmp_path / "slack.db"))
    notifier = SlackNotifier(db)
    res_unconf = notifier.notify_failure(
        workflow_id="WF-1",
        category="API_TIMEOUT",
        failed_step="verify_customer",
        error_details="Timeout",
    )
    assert res_unconf.sent is False
    assert res_unconf.mode == "NOT_CONFIGURED"

    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/T000/B000/XXX")
    fake_post = MagicMock()
    fake_post.raise_for_status.return_value = None
    with patch("integrations.slack_integration.requests.post", return_value=fake_post):
        res_ok = notifier.notify_recovery_status(
            workflow_id="WF-1",
            strategy="RETRY",
            outcome="RECOVERED",
            details="Verified",
        )
    assert res_ok.sent is True
    assert res_ok.mode == "WEBHOOK"


def test_fastapi_endpoints_rbac_and_prometheus_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_API_KEY", "fs_admin_key_12345")
    db_path = str(tmp_path / "api_all.db")
    app = create_app(db_path=db_path, force_disable_ai=True)
    client = TestClient(app)

    # Unauthenticated blocked
    assert client.get("/api/v1/workflows").status_code == 401

    # Health & Prometheus metrics accessible
    h = client.get("/health")
    assert h.status_code == 200 and h.json()["status"] == "ok"
    m = client.get("/metrics")
    assert m.status_code == 200
    assert "flowshield_system_health" in m.text

    # Create Operator & Approver API keys in DB
    db = DatabaseManager(db_path)
    op_raw, op_hash = generate_api_key("fs_op")
    db.create_api_key(name="op-key", key_hash=op_hash, role="Operator", created_by="admin")
    apr_raw, apr_hash = generate_api_key("fs_apr")
    db.create_api_key(name="apr-key", key_hash=apr_hash, role="Approver", created_by="admin")

    # Approver cannot execute workflow
    r_forbidden = client.post(
        "/api/v1/workflows/execute",
        headers={"X-API-Key": apr_raw},
        json={
            "customer_id": "CUST-1001",
            "customer_email": "alice.johnson@acme-corp.com",
            "shipping_address": "500 Tech Park Blvd",
            "sku": "DOCK-USBC-PRO",
            "quantity": 1,
        },
    )
    assert r_forbidden.status_code == 403

    # Operator executes workflow with missing email -> AWAITING_HUMAN
    r_exec = client.post(
        "/api/v1/workflows/execute",
        headers={"X-API-Key": op_raw},
        json={
            "customer_id": "CUST-1003",
            "customer_email": "",
            "shipping_address": "88 Innovation Dr",
            "sku": "MONITOR-4K-27",
            "quantity": 1,
        },
    )
    assert r_exec.status_code == 200
    wf_id = r_exec.json()["workflow_id"]
    assert r_exec.json()["final_status"] == "AWAITING_HUMAN"

    # Approver approves with missing email supplied
    aprs = client.get("/api/v1/approvals?status=PENDING", headers={"X-API-Key": apr_raw}).json()["approvals"]
    assert len(aprs) == 1
    dec = client.post(
        f"/api/v1/approvals/{aprs[0]['approval_id']}/decide",
        headers={"X-API-Key": apr_raw},
        json={
            "approved": True,
            "reviewer_notes": "Approved via API",
            "corrected_input": {"customer_email": "clara.chen@vertexlabs.ai"},
        },
    )
    assert dec.status_code == 200
    assert dec.json()["outcome"] == "RECOVERED"

    # Score prediction endpoint
    pred = client.post(
        "/api/v1/predictions/score",
        headers={"X-API-Key": op_raw},
        json={"customer_id": "CUST-1001", "sku": "DOCK-USBC-PRO", "quantity": 2},
    )
    assert pred.status_code == 200 and "risk_score" in pred.json()

    # Audit endpoint
    aud = client.get(f"/api/v1/audit?workflow_id={wf_id}", headers={"X-API-Key": op_raw})
    assert aud.status_code == 200 and len(aud.json()["events"]) >= 3


def test_sqlite_backup_and_restore(tmp_path):
    db_path = str(tmp_path / "live.db")
    bk_dir = str(tmp_path / "backups")
    db = DatabaseManager(db_path)
    db.create_workflow("WF-BK-1", "Order Processing", "ORD-BK", "KEY-BK", "SUCCESS", {"sku": "DOCK-USBC-PRO"})

    bk = db.create_backup(backup_dir=bk_dir, label="unit")
    assert bk["integrity"] == "ok"
    assert len(db.list_backups(backup_dir=bk_dir)) == 1

    # Delete workflow from live DB then restore backup
    with db.connect() as conn:
        conn.execute("DELETE FROM workflows WHERE workflow_id = 'WF-BK-1'")
    assert db.get_workflow("WF-BK-1") is None

    db.restore_backup(bk["backup_path"])
    assert db.get_workflow("WF-BK-1") is not None


def test_sponsor_integrations_unconfigured_and_mocked(tmp_path, monkeypatch):
    from config import redact_secrets
    monkeypatch.setenv("FLOWSHIELD_DEMO_MODE", "false")
    from integrations.sponsor_integrations import BitsbeeHooksClient, N8nWebhookClient, OlostepClient

    for env_key in (
        "OLOSTEP_API_KEY",
        "N8N_WEBHOOK_URL",
        "N8N_API_KEY",
        "BITSBEE_WEBHOOK_URL",
        "BITSBEE_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)

    db = DatabaseManager(str(tmp_path / "sponsor.db"))
    db.create_workflow("WF-SP-1", "Order Processing", "ORD-SP", "KEY-SP", "FAILED", {"sku": "DOCK-USBC-PRO"})

    ol_unconf = OlostepClient(db)
    res_unconf = ol_unconf.scrape_url("https://status.github.com/")
    assert res_unconf["ok"] is False and res_unconf["status"] == "NOT_CONFIGURED"

    bad_url = ol_unconf.scrape_url("http://169.254.169.254/latest/meta-data/")
    assert bad_url["ok"] is False and bad_url["status"] == "INVALID_URL"

    n8n_unconf = N8nWebhookClient(db)
    assert n8n_unconf.emit_event("test_event", {"k": "v"})["status"] == "NOT_CONFIGURED"

    bb_unconf = BitsbeeHooksClient(db)
    assert bb_unconf.emit_event("test_event", {"k": "v"})["status"] == "NOT_CONFIGURED"

    monkeypatch.setenv("OLOSTEP_API_KEY", "olo_secret_token_998877")
    monkeypatch.setenv("N8N_WEBHOOK_URL", "https://n8n.example.org/webhook/flowshield")
    monkeypatch.setenv("N8N_API_KEY", "n8n_key_abc123")
    monkeypatch.setenv("BITSBEE_WEBHOOK_URL", "https://hooks.bitsbee.example.org/ingest")
    monkeypatch.setenv("BITSBEE_API_KEY", "bitsbee_key_xyz789")

    assert "olo_secret_token_998877" not in redact_secrets("Error using olo_secret_token_998877")
    assert "bitsbee_key_xyz789" not in redact_secrets("Error using bitsbee_key_xyz789")

    calls: list[dict] = []

    class _MockResp:
        def __init__(self, status_code: int, payload: dict) -> None:
            self.status_code = status_code
            self._payload = payload
            self.content = b"{}"

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError("HTTP error")

        def json(self) -> dict:
            return self._payload

    def _fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        if "olostep.com" in url:
            return _MockResp(
                200,
                {
                    "id": "scr_123",
                    "result": {"markdown_content": "# Gateway Incident\nAll systems degraded on EU edge."},
                },
            )
        return _MockResp(202, {"accepted": True})

    monkeypatch.setattr("integrations.sponsor_integrations.requests.post", _fake_post)

    ol = OlostepClient(db)
    attached = ol.attach_runbook_evidence(workflow_id="WF-SP-1", url="https://status.example.org/")
    assert attached["ok"] is True
    assert attached["attached_to_workflow"] == "WF-SP-1"
    ev = db.list_evidence("WF-SP-1")
    assert len(ev) == 1
    assert ev[0]["node_type"] == "EXTERNAL_RUNBOOK" and ev[0]["is_assumption"] == 0

    n8n_res = N8nWebhookClient(db).emit_event("workflow_incident_lifecycle", {"workflow_id": "WF-SP-1"})
    assert n8n_res["ok"] is True and n8n_res["http_status"] == 202

    bb_res = BitsbeeHooksClient(db).emit_event("workflow_incident_lifecycle", {"workflow_id": "WF-SP-1"})
    assert bb_res["ok"] is True and bb_res["http_status"] == 202
    assert len(calls) == 3
    assert calls[1]["headers"]["X-API-Key"] == "n8n_key_abc123"
    assert calls[2]["headers"]["X-API-Key"] == "bitsbee_key_xyz789"


def test_fastapi_sponsor_endpoints_and_n8n_inbound(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOWSHIELD_API_KEY", "test-master-api-key")
    monkeypatch.setenv("OLOSTEP_API_KEY", "olo_live_test_12345")
    monkeypatch.setenv("N8N_WEBHOOK_URL", "https://n8n.example.org/webhook/test")
    monkeypatch.setenv("BITSBEE_WEBHOOK_URL", "https://hooks.bitsbee.example.org/test")

    class _MockResp:
        status_code = 200
        content = b"{}"

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"id": "scr_api", "result": {"markdown_content": "Runbook step 1: Restart worker"}}

    monkeypatch.setattr("integrations.sponsor_integrations.requests.post", lambda *a, **kw: _MockResp())

    app = create_app(db_path=str(tmp_path / "api_sponsors.db"), force_disable_ai=True)
    client = TestClient(app)

    headers = {"X-API-Key": "test-master-api-key"}
    st_resp = client.get("/api/v1/integrations/sponsors/status", headers=headers)
    assert st_resp.status_code == 200
    assert st_resp.json()["olostep"]["configured"] is True
    assert st_resp.json()["n8n"]["configured"] is True
    assert st_resp.json()["bitsbee"]["configured"] is True

    scrape_resp = client.post(
        "/api/v1/integrations/olostep/scrape",
        headers=headers,
        json={"url": "https://docs.example.org/runbook"},
    )
    assert scrape_resp.status_code == 200 and scrape_resp.json()["ok"] is True

    disp_resp = client.post(
        "/api/v1/integrations/sponsors/dispatch",
        headers=headers,
        json={"target": "all", "event_type": "flowshield_test", "payload": {"env": "ci"}},
    )
    assert disp_resp.status_code == 200
    assert disp_resp.json()["results"]["n8n"]["ok"] is True
    assert disp_resp.json()["results"]["bitsbee"]["ok"] is True

    n8n_in = client.post(
        "/api/v1/webhooks/n8n",
        headers=headers,
        json={
            "action": "run_workflow",
            "payload": {
                "customer_id": "CUST-1001",
                "customer_email": "alice.johnson@acme-corp.com",
                "shipping_address": "500 Tech Park Blvd",
                "sku": "DOCK-USBC-PRO",
                "quantity": 1,
            },
        },
    )
    assert n8n_in.status_code == 200
    assert n8n_in.json()["final_status"] == "SUCCESS"
