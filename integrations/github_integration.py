"""GitHub Actions integration: monitor CI/CD runs, detect failures, verify webhooks, and create incidents."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests

from ai.analyzer import AIAnalyzer
from config import get_logger, get_settings, redact_secrets
from database import DatabaseManager, new_id
from engine.failure_detector import FailureDetector
from integrations.slack_integration import SlackNotifier
from services.security import verify_github_webhook_signature

logger = get_logger("flowshield.github")


@dataclass(frozen=True)
class GitHubIncidentResult:
    """Result of ingesting a GitHub Actions workflow run into FlowShield."""

    workflow_id: str
    incident_id: str | None
    run_id: int
    conclusion: str
    investigation_id: str | None = None
    duplicate_ignored: bool = False


class GitHubActionsMonitor:
    """Monitors GitHub Actions CI/CD workflows via REST API or HMAC-verified webhooks."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        timeout_seconds: float = 8.0,
        force_disable_ai: bool = False,
    ) -> None:
        self.db = db
        self.timeout_seconds = timeout_seconds
        self.detector = FailureDetector(db)
        self.analyzer = AIAnalyzer(db, force_disable_ai=force_disable_ai)
        self.slack = SlackNotifier(db)

    def verify_webhook(self, payload_bytes: bytes, signature_header: str | None) -> bool:
        """Verify GitHub webhook signature using GITHUB_WEBHOOK_SECRET."""
        secret = get_settings().github_webhook_secret
        return verify_github_webhook_signature(payload_bytes, signature_header, secret)

    def fetch_recent_workflow_runs(
        self,
        *,
        repo: str | None = None,
        token: str | None = None,
        per_page: int = 10,
    ) -> list[dict[str, Any]]:
        """Retrieve recent GitHub Actions workflow runs from GitHub REST API."""
        settings = get_settings()
        import os
        target_repo = (repo or settings.github_repo).strip()
        auth_token = (token or settings.github_token).strip()
        if not target_repo or not auth_token:
            if os.getenv("GITHUB_DEMO_MODE", "").strip().lower() == "true":
                self.db.upsert_integration(
                    name="github_actions",
                    provider="github",
                    enabled=True,
                    config={"repo": "flowshield-ai/demo-repo", "per_page": per_page, "mode": "DEMO"},
                    status="DEMO_READY",
                    synced=True,
                )
                return [
                    {
                        "id": 900101,
                        "name": "CI/CD Pipeline & Security Scan",
                        "head_branch": "main",
                        "status": "completed",
                        "conclusion": "success",
                        "html_url": "https://github.com/flowshield-ai/demo-repo/actions/runs/900101",
                        "created_at": "2026-12-06T14:20:00Z",
                    },
                    {
                        "id": 900100,
                        "name": "Deploy & Self-Healing Smoke Test",
                        "head_branch": "main",
                        "status": "completed",
                        "conclusion": "failure",
                        "html_url": "https://github.com/flowshield-ai/demo-repo/actions/runs/900100",
                        "created_at": "2026-12-06T13:45:00Z",
                    },
                ][:per_page]
            raise ValueError("GITHUB_REPO and GITHUB_TOKEN must be configured to fetch GitHub Actions runs.")

        url = f"https://api.github.com/repos/{target_repo}/actions/runs"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {auth_token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        try:
            resp = requests.get(
                url,
                headers=headers,
                params={"per_page": per_page},
                timeout=self.timeout_seconds,
            )
            resp.raise_for_status()
            runs = resp.json().get("workflow_runs", [])
            self.db.upsert_integration(
                name="github_actions",
                provider="github",
                enabled=True,
                config={"repo": target_repo, "per_page": per_page},
                status="CONNECTED",
                synced=True,
            )
            return runs
        except Exception as exc:
            safe_err = redact_secrets(str(exc))[:200]
            self.db.upsert_integration(
                name="github_actions",
                provider="github",
                enabled=True,
                config={"repo": target_repo},
                status="ERROR",
                last_error=safe_err,
            )
            raise RuntimeError(f"GitHub API request failed: {safe_err}") from exc

    def sync_and_detect_failures(
        self,
        *,
        repo: str | None = None,
        token: str | None = None,
        per_page: int = 10,
    ) -> list[GitHubIncidentResult]:
        """Poll GitHub Actions runs and create FlowShield workflows/incidents for failed runs."""
        runs = self.fetch_recent_workflow_runs(repo=repo, token=token, per_page=per_page)
        results: list[GitHubIncidentResult] = []
        for run in runs:
            conclusion = str(run.get("conclusion") or run.get("status") or "unknown").lower()
            if conclusion in ("failure", "timed_out", "cancelled", "action_required"):
                results.append(self.ingest_workflow_run(run))
        return results

    def ingest_workflow_run(self, run_payload: dict[str, Any]) -> GitHubIncidentResult:
        """
        Convert a GitHub Actions workflow_run object (from API or webhook) into
        a FlowShield workflow, failure, incident, AI investigation, and notification.
        """
        run_data = run_payload.get("workflow_run", run_payload)
        run_id = int(run_data.get("id", 0))
        wf_name = str(run_data.get("name") or "GitHub Actions CI/CD")
        conclusion = str(run_data.get("conclusion") or run_data.get("status") or "failure").lower()
        repo_name = str(
            (run_payload.get("repository") or {}).get("full_name")
            or run_data.get("repository", {}).get("full_name")
            or get_settings().github_repo
            or "unknown/repo"
        )
        html_url = str(run_data.get("html_url") or "")
        head_branch = str(run_data.get("head_branch") or "main")
        head_sha = str(run_data.get("head_sha") or "")[:10]
        idem_key = f"GH-RUN-{repo_name}-{run_id}-{conclusion}"

        existing = self.db.get_workflow_by_idempotency_key(idem_key)
        if existing:
            return GitHubIncidentResult(
                workflow_id=existing["workflow_id"],
                incident_id=None,
                run_id=run_id,
                conclusion=conclusion,
                duplicate_ignored=True,
            )

        is_failed = conclusion in ("failure", "timed_out", "startup_failure", "cancelled")
        wf_id = new_id("WF-GH")
        payload = {
            "order_id": f"GH-{run_id}",
            "idempotency_key": idem_key,
            "repo": repo_name,
            "run_id": run_id,
            "workflow_name": wf_name,
            "branch": head_branch,
            "commit": head_sha,
            "conclusion": conclusion,
            "html_url": html_url,
            "error_summary": run_data.get("error_summary") or f"GitHub Actions run #{run_id} concluded with '{conclusion}'",
        }
        self.db.create_workflow(
            workflow_id=wf_id,
            process_name=f"GitHub Actions: {wf_name}",
            order_id=f"GH-{run_id}",
            idempotency_key=idem_key,
            status="FAILED" if is_failed else "SUCCESS",
            payload=payload,
            execution_mode="GITHUB_ACTIONS",
            source="GITHUB_ACTIONS",
            scenario_tag=f"github:{repo_name}",
        )
        self.db.record_step(
            workflow_id=wf_id,
            step_id="GH_01",
            step_name="ci_pipeline_run",
            step_label=f"CI Run: {wf_name} ({head_branch})",
            status="FAILED" if is_failed else "SUCCESS",
            input_data={"repo": repo_name, "branch": head_branch, "sha": head_sha},
            output_data={"html_url": html_url, "conclusion": conclusion},
            error_message=None if not is_failed else f"[GITHUB_{conclusion.upper()}] {payload['error_summary']}",
            duration_ms=float(run_data.get("run_duration_ms") or 1200.0),
            attempt_number=int(run_data.get("run_attempt") or 1),
        )

        if not is_failed:
            self.db.record_audit_event(
                workflow_id=wf_id,
                event_type="GITHUB_RUN_SUCCEEDED",
                category="WORKFLOW",
                actor="GitHubActionsMonitor",
                summary=f"GitHub Actions run #{run_id} ({wf_name}) succeeded on {repo_name}@{head_branch}",
                details={"run_id": run_id, "repo": repo_name},
            )
            return GitHubIncidentResult(
                workflow_id=wf_id,
                incident_id=None,
                run_id=run_id,
                conclusion=conclusion,
            )

        error_code = "API_TIMEOUT" if conclusion == "timed_out" else "SERVICE_UNAVAILABLE"
        failure = self.detector.detect_and_record(
            workflow_id=wf_id,
            failed_step="ci_pipeline_run",
            error_code=error_code,
            error_details=str(payload["error_summary"]),
        )
        inc_id = self.db.create_incident(
            workflow_id=wf_id,
            failure_id=failure.failure_id,
            title=f"GitHub Actions failure: {wf_name} (#{run_id})",
            severity=failure.severity,
            category=failure.failure_category,
            description=str(payload["error_summary"]),
            source="GITHUB_ACTIONS",
            external_ref=html_url or f"{repo_name}#run-{run_id}",
            status="OPEN",
        )
        self.db.update_workflow(wf_id, failed_step="ci_pipeline_run", status="FAILED")
        inv_outcome = self.analyzer.investigate(
            failure=failure,
            payload=payload,
            step_history=self.db.get_steps(wf_id),
            incident_id=inc_id,
        )
        self.db.create_notification_idempotent(
            workflow_id=wf_id,
            dedupe_key=f"GH-FAIL-{repo_name}-{run_id}",
            severity="CRITICAL",
            category="GITHUB_CI_FAILURE",
            title=f"GitHub CI Failed: {wf_name} (#{run_id})",
            message=f"{repo_name}@{head_branch} concluded with {conclusion}. Root cause: {inv_outcome.result.root_cause}",
        )
        self.slack.notify_failure(
            workflow_id=wf_id,
            category=failure.failure_category,
            failed_step=f"GitHub Actions ({wf_name})",
            error_details=str(payload["error_summary"]),
        )
        return GitHubIncidentResult(
            workflow_id=wf_id,
            incident_id=inc_id,
            run_id=run_id,
            conclusion=conclusion,
            investigation_id=inv_outcome.investigation_id,
        )
