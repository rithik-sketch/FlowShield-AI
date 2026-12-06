"""FastAPI REST API & Webhook Gateway for FlowShield AI."""

from __future__ import annotations

from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from auth import AuthenticatedUser, AuthorizationError
from database import DatabaseManager
from engine.orchestrator import FlowShieldOrchestrator
from engine.workflow import FailureInjection
from integrations.github_integration import GitHubActionsMonitor
from integrations.prometheus_metrics import get_prometheus_telemetry
from integrations.sponsor_integrations import BitsbeeHooksClient, N8nWebhookClient, OlostepClient
from services.security import authenticate_api_key, sanitize_error_message


class WorkflowExecuteRequest(BaseModel):
    order_id: str | None = None
    idempotency_key: str | None = None
    customer_id: str = Field(..., min_length=1)
    customer_email: str = ""
    shipping_address: str = ""
    sku: str = Field(..., min_length=1)
    quantity: int
    currency: str = "USD"
    auto_recover: bool = True
    scenario_tag: str | None = None
    inject_target_step: str | None = None
    inject_error_code: str = "SERVICE_UNAVAILABLE"
    inject_error_message: str = "Simulated failure"
    inject_fail_until_attempt: int = 1


class ApprovalDecisionRequest(BaseModel):
    approved: bool
    reviewer_notes: str = Field(default="Reviewed via REST API", max_length=500)
    corrected_input: dict[str, Any] | None = None


class RollbackRequest(BaseModel):
    reason: str = Field(..., min_length=3, max_length=400)


class OlostepScrapeRequest(BaseModel):
    url: str = Field(..., min_length=8, max_length=1000)
    workflow_id: str | None = None
    incident_id: str | None = None


class N8nInboundTriggerRequest(BaseModel):
    action: str = Field(default="run_workflow", pattern="^(run_workflow|manual_recover)$")
    workflow_id: str | None = None
    strategy: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class SponsorDispatchRequest(BaseModel):
    target: str = Field(default="all", pattern="^(all|n8n|bitsbee)$")
    event_type: str = Field(default="flowshield_automation_test", min_length=2, max_length=100)
    payload: dict[str, Any] = Field(default_factory=dict)


class PredictRiskRequest(BaseModel):
    customer_id: str = ""
    customer_email: str = ""
    shipping_address: str = ""
    sku: str = ""
    quantity: int = 1
    currency: str = "USD"


def create_app(db_path: str | None = None, *, force_disable_ai: bool = False) -> FastAPI:
    """Factory creating a configured FastAPI application bound to DatabaseManager."""
    app = FastAPI(
        title="FlowShield AI API",
        version="2.0.0",
        description="Autonomous Workflow Monitoring, AI Root-Cause Investigation, Self-Healing & Integration REST API.",
    )
    db = DatabaseManager(db_path=db_path)
    orch = FlowShieldOrchestrator(db, force_disable_ai=force_disable_ai)
    gh_monitor = GitHubActionsMonitor(db, force_disable_ai=force_disable_ai)
    prom = get_prometheus_telemetry()

    def get_api_user(
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> AuthenticatedUser:
        token = x_api_key
        if not token and authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
        user = authenticate_api_key(token, db)
        if not user:
            raise HTTPException(status_code=401, detail="Invalid or missing API key.")
        return user

    def _check_perm(user: AuthenticatedUser, permission: str, workflow_id: str | None = None) -> None:
        try:
            orch.auth.authorize(user, permission, workflow_id=workflow_id)
        except AuthorizationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/health")
    def health() -> dict[str, Any]:
        db_health = db.health_check()
        breakers = orch.recovery_engine.circuit_breaker.list_all()
        return {
            "status": "ok" if db_health["database_ok"] else "degraded",
            "database": db_health,
            "circuit_breakers": breakers,
            "integrations": [
                {
                    "name": i["name"],
                    "provider": i["provider"],
                    "enabled": bool(i["enabled"]),
                    "status": i["status"],
                    "last_sync_at": i.get("last_sync_at"),
                }
                for i in db.list_integrations()
            ],
        }

    @app.get("/metrics")
    def prometheus_metrics() -> Response:
        return Response(content=prom.render_metrics(db), media_type="text/plain; version=0.0.4")

    @app.get("/api/v1/workflows")
    def list_workflows(
        limit: int = 100,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        return {"workflows": db.list_workflows(include_eval=False, limit=limit)}

    @app.get("/api/v1/workflows/{workflow_id}")
    def get_workflow(
        workflow_id: str,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        wf = db.get_workflow(workflow_id)
        if not wf:
            raise HTTPException(status_code=404, detail="Workflow not found")
        return {
            "workflow": wf,
            "steps": db.get_steps(workflow_id),
            "executions": db.list_workflow_executions(workflow_id),
            "failure": db.get_latest_failure(workflow_id),
            "investigation": db.get_latest_investigation(workflow_id),
            "verification": db.get_latest_verification(workflow_id),
            "rollbacks": db.list_rollbacks(workflow_id),
        }

    @app.post("/api/v1/workflows/execute")
    def execute_workflow(
        req: WorkflowExecuteRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "workflow:run")
        injection = (
            FailureInjection(
                target_step=req.inject_target_step,
                error_code=req.inject_error_code,
                error_message=req.inject_error_message,
                fail_until_attempt=req.inject_fail_until_attempt,
            )
            if req.inject_target_step
            else None
        )
        payload = req.model_dump(
            exclude={
                "auto_recover",
                "scenario_tag",
                "inject_target_step",
                "inject_error_code",
                "inject_error_message",
                "inject_fail_until_attempt",
            },
            exclude_none=True,
        )
        payload["triggered_by"] = user.username
        report = orch.run_order_workflow(
            payload,
            execution_mode="REST_API",
            scenario_tag=req.scenario_tag,
            injection=injection,
            auto_recover=req.auto_recover,
            actor=user,
        )
        return {
            "workflow_id": report.workflow_id,
            "final_status": report.final_status,
            "duplicate_blocked": report.duplicate_blocked,
            "incident_id": report.incident_id,
            "investigation_id": report.investigation.investigation_id if report.investigation else None,
            "recovery_strategy": report.recovery.selected_strategy if report.recovery else None,
            "verification_outcome": report.verification.outcome if report.verification else None,
        }

    @app.get("/api/v1/incidents")
    def list_incidents(
        status: str | None = None,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        return {"incidents": db.list_incidents(status=status, include_eval=False)}

    @app.post("/api/v1/investigations/{workflow_id}")
    def investigate_workflow(
        workflow_id: str,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        wf = db.get_workflow(workflow_id)
        if not wf:
            raise HTTPException(status_code=404, detail="Workflow not found")
        failure_row = db.get_latest_failure(workflow_id)
        if not failure_row:
            raise HTTPException(status_code=400, detail="Workflow has no recorded failure to investigate")
        from engine.failure_detector import FailureRecord

        failure = FailureRecord(
            failure_id=failure_row["failure_id"],
            workflow_id=failure_row["workflow_id"],
            failed_step=failure_row["failed_step"],
            failure_category=failure_row["failure_category"],
            severity=failure_row["severity"],
            error_code=failure_row["error_code"],
            error_details=failure_row["error_details"],
            signature=failure_row["signature"],
            timestamp=failure_row["timestamp"],
        )
        outcome = orch.analyzer.investigate(
            failure=failure,
            payload=wf["payload"],
            step_history=db.get_steps(workflow_id),
        )
        return {
            "investigation_id": outcome.investigation_id,
            "analysis_source": outcome.analysis_source,
            "result": outcome.result.model_dump(),
        }

    @app.post("/api/v1/recovery/{workflow_id}/trigger")
    def trigger_recovery(
        workflow_id: str,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "recovery:execute", workflow_id=workflow_id)
        try:
            ver = orch.manual_recover(workflow_id=workflow_id, actor=user)
            return {"verification_id": ver.verification_id, "outcome": ver.outcome, "checks": ver.checks, "details": ver.details}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=sanitize_error_message(exc)) from exc

    @app.post("/api/v1/recovery/{workflow_id}/rollback")
    def trigger_rollback(
        workflow_id: str,
        req: RollbackRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "rollback:execute", workflow_id=workflow_id)
        try:
            rb = orch.rollback_workflow(workflow_id=workflow_id, reason=req.reason, actor=user)
            return {
                "rollback_id": rb.rollback_id,
                "status": rb.status,
                "restored_entities": rb.restored_entities,
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=sanitize_error_message(exc)) from exc

    @app.get("/api/v1/approvals")
    def list_approvals(
        status: str | None = None,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        return {"approvals": db.list_human_approvals(status=status, include_eval=False)}

    @app.post("/api/v1/approvals/{approval_id}/decide")
    def decide_approval(
        approval_id: str,
        req: ApprovalDecisionRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "recovery:approve")
        try:
            ver = orch.submit_human_decision(
                approval_id=approval_id,
                approved=req.approved,
                reviewer=user.username,
                reviewer_notes=req.reviewer_notes,
                corrected_input=req.corrected_input,
                actor=user,
            )
            return {"outcome": ver.outcome, "details": ver.details, "checks": ver.checks}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=sanitize_error_message(exc)) from exc

    @app.post("/api/v1/predictions/score")
    def score_prediction(
        req: PredictRiskRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        ml = orch.predictive_engine.score_workflow_ml(req.model_dump())
        return {
            "risk_score": ml.risk_score,
            "failure_probability": ml.failure_probability,
            "risk_level": ml.risk_level,
            "is_anomaly": ml.is_anomaly,
            "anomaly_score": ml.anomaly_score,
            "top_risk_factors": ml.top_risk_factors,
            "model_source": ml.model_source,
        }

    @app.get("/api/v1/audit")
    def list_audit(
        workflow_id: str | None = None,
        category: str | None = None,
        limit: int = 200,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "audit:view")
        return {
            "events": db.list_audit_events(
                workflow_id=workflow_id,
                category=category,
                include_eval=False,
                limit=limit,
            )
        }

    @app.post("/api/v1/webhooks/github")
    async def github_webhook(
        request: Request,
        x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
        x_github_event: str | None = Header(default="workflow_run", alias="X-GitHub-Event"),
    ) -> dict[str, Any]:
        raw_body = await request.body()
        if not gh_monitor.verify_webhook(raw_body, x_hub_signature_256):
            raise HTTPException(status_code=401, detail="Invalid GitHub webhook signature.")
        body = await request.json()
        if x_github_event == "workflow_run" or "workflow_run" in body:
            res = gh_monitor.ingest_workflow_run(body)
            return {
                "status": "processed",
                "workflow_id": res.workflow_id,
                "incident_id": res.incident_id,
                "conclusion": res.conclusion,
                "duplicate_ignored": res.duplicate_ignored,
            }
        return {"status": "ignored", "event": x_github_event}

    @app.get("/api/v1/integrations/sponsors/status")
    def sponsor_integrations_status(
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "incident:view")
        return {
            "olostep": OlostepClient(db).get_status(),
            "n8n": N8nWebhookClient(db).get_status(),
            "bitsbee": BitsbeeHooksClient(db).get_status(),
        }

    @app.post("/api/v1/integrations/olostep/scrape")
    def olostep_scrape(
        req: OlostepScrapeRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "workflow:run")
        client = OlostepClient(db)
        if req.workflow_id:
            return client.attach_runbook_evidence(
                workflow_id=req.workflow_id,
                url=req.url,
                incident_id=req.incident_id,
            )
        return client.scrape_url(req.url)

    @app.post("/api/v1/integrations/sponsors/dispatch")
    def dispatch_sponsor_webhook(
        req: SponsorDispatchRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "workflow:run")
        results: dict[str, Any] = {}
        enriched_payload = {**req.payload, "triggered_by": user.username}
        if req.target in {"all", "n8n"}:
            results["n8n"] = N8nWebhookClient(db).emit_event(req.event_type, enriched_payload)
        if req.target in {"all", "bitsbee"}:
            results["bitsbee"] = BitsbeeHooksClient(db).emit_event(req.event_type, enriched_payload)
        return {"results": results}

    @app.post("/api/v1/webhooks/n8n")
    def n8n_inbound_trigger(
        req: N8nInboundTriggerRequest,
        user: AuthenticatedUser = Depends(get_api_user),
    ) -> dict[str, Any]:
        _check_perm(user, "workflow:run")
        try:
            if req.action == "manual_recover":
                if not req.workflow_id:
                    raise HTTPException(status_code=400, detail="workflow_id is required for manual_recover.")
                _check_perm(user, "recovery:execute", workflow_id=req.workflow_id)
                ver = orch.manual_recover(
                    workflow_id=req.workflow_id,
                    strategy=req.strategy,
                    actor=user,
                )
                return {
                    "action": "manual_recover",
                    "workflow_id": req.workflow_id,
                    "outcome": ver.outcome,
                    "details": ver.details,
                }
            report = orch.run_order_workflow(
                req.payload,
                execution_mode="API_N8N",
                scenario_tag=str(req.payload.get("scenario_tag") or "N8N_WEBHOOK"),
                auto_recover=bool(req.payload.get("auto_recover", True)),
                actor=user,
            )
            return {
                "action": "run_workflow",
                "workflow_id": report.workflow_id,
                "final_status": report.final_status,
                "incident_id": report.incident_id,
                "verification": report.verification.outcome if report.verification else None,
            }
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=sanitize_error_message(exc)) from exc

    return app


app = create_app()
