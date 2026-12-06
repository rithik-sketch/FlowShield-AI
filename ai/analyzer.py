"""AI Root-Cause Investigation service with Gemini API timeout/rate-limit handling and deterministic fallback."""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ai.evidence_graph import EvidenceGraphEngine
from ai.prompts import build_investigation_prompt
from ai.schemas import (
    IncidentReport,
    InvestigationResult,
    RecoveryRecommendationItem,
    validate_evidence_grounding,
)
from config import get_logger, get_settings, redact_secrets
from database import DatabaseManager, new_id
from engine.failure_detector import FailureRecord

logger = get_logger("flowshield.ai")


@dataclass
class InvestigationOutcome:
    """Result returned by AIAnalyzer including provenance and validation status."""

    investigation_id: str
    result: InvestigationResult
    analysis_source: str  # GEMINI_API or DETERMINISTIC_FALLBACK
    raw_response: str | None = None
    validation_note: str = "Validated"


class DeterministicFallbackAnalyzer:
    """Safe rule-based investigator used when LLM is unavailable or returns invalid output."""

    def investigate(
        self,
        *,
        failure: FailureRecord,
        payload: dict[str, Any],
        step_history: list[dict[str, Any]],
        inventory_snapshot: dict[str, Any] | None = None,
        historical_comparison: list[dict[str, Any]] | None = None,
    ) -> InvestigationResult:
        cat = failure.failure_category
        step = failure.failed_step
        err = failure.error_details
        code = failure.error_code
        qty = payload.get("quantity")
        sku = payload.get("sku")

        evidence = [
            f"Step '{step}' failed with error code [{code}]: {err}",
            f"Deterministic failure classification: {cat} (severity={failure.severity})",
        ]
        if step_history:
            last = step_history[-1]
            evidence.append(
                f"Last recorded step '{last['step_name']}' attempt={last.get('attempt_number', 1)} status={last['status']}"
            )
        timeline = " -> ".join(f"{s['step_name']}[{s['status']}]" for s in step_history[-6:]) or f"{step}[FAILED]"
        hist_cmp = historical_comparison or []

        if cat in ("TEMPORARY_SERVICE_FAILURE", "API_TIMEOUT", "NETWORK_FAILURE", "DB_CONNECTION_FAILURE"):
            assumptions = [
                f"Assumes the {cat} fault at '{step}' is transient rather than a permanent outage.",
                "Assumes downstream services respect idempotency keys on bounded retries.",
            ]
            recs = [
                RecoveryRecommendationItem(
                    strategy="RETRY",
                    priority=1,
                    rationale="Bounded exponential backoff retry with jitter and idempotency protection.",
                    estimated_success_probability=0.90,
                    requires_human_approval=False,
                ),
                RecoveryRecommendationItem(
                    strategy="FALLBACK",
                    priority=2,
                    rationale="Route execution to backup endpoint/warehouse if primary retries exhaust.",
                    estimated_success_probability=0.80,
                    requires_human_approval=False,
                ),
            ]
            report = IncidentReport(
                executive_summary=f"Transient infrastructure fault ({cat}) interrupted workflow at '{step}'.",
                impact_assessment=f"Downstream steps halted after '{step}'; no duplicate financial or stock side effects recorded.",
                timeline_summary=timeline,
                preventive_recommendations=[
                    "Enable circuit breaker protection and monitor upstream latency.",
                    "Maintain idempotency keys across retry attempts.",
                ],
            )
            return InvestigationResult(
                root_cause=f"Transient infrastructure fault during '{step}': {err}",
                failure_type="TEMPORARY",
                ai_failure_category=cat,
                evidence=evidence,
                assumptions=assumptions,
                hypotheses=[f"Upstream dependency for '{step}' experienced transient connectivity/timeout degradation."],
                recommended_action="RETRY",
                reason="Transient service/timeout/network/DB faults are safe to retry with idempotency protection up to MAX_RETRIES.",
                confidence=0.92,
                requires_human_approval=False,
                incident_report=report,
                recovery_recommendations=recs,
                historical_comparison=hist_cmp,
            )

        if cat == "INVALID_INPUT":
            if code in ("INVALID_SKU_FORMAT", "INVALID_EMAIL_FORMAT") and "malformed" not in err.lower():
                report = IncidentReport(
                    executive_summary=f"Formatting issue detected on input payload at '{step}'.",
                    impact_assessment="Order halted cleanly prior to reservation or invoicing.",
                    timeline_summary=timeline,
                    preventive_recommendations=["Normalize SKU and email formatting at API gateway."],
                )
                return InvestigationResult(
                    root_cause=f"Safe input formatting issue detected at '{step}': {err}",
                    failure_type="INPUT_ERROR",
                    ai_failure_category=cat,
                    evidence=evidence,
                    assumptions=["Assumes whitespace/casing differences do not alter intended customer or SKU identity."],
                    hypotheses=[f"Upstream caller submitted unnormalized payload fields to '{step}'."],
                    recommended_action="CORRECT_INPUT",
                    reason="Whitespace/case normalization is a deterministic, predefined safe correction.",
                    confidence=0.95,
                    requires_human_approval=False,
                    incident_report=report,
                    recovery_recommendations=[
                        RecoveryRecommendationItem(
                            strategy="CORRECT_INPUT",
                            priority=1,
                            rationale="Apply deterministic trim/case normalization and resume.",
                            estimated_success_probability=0.95,
                            requires_human_approval=False,
                        )
                    ],
                    historical_comparison=hist_cmp,
                )
            report = IncidentReport(
                executive_summary=f"Non-normalizable invalid input rejected at '{step}'.",
                impact_assessment="Execution blocked to protect data integrity; awaiting human correction.",
                timeline_summary=timeline,
                preventive_recommendations=["Enforce strict Pydantic/schema validation at order intake."],
            )
            return InvestigationResult(
                root_cause=f"Invalid order input rejected at '{step}': {err}",
                failure_type="INPUT_ERROR",
                ai_failure_category=cat,
                evidence=evidence,
                assumptions=["Assumes caller intended a different valid value that cannot be inferred safely."],
                hypotheses=["Payload contains malformed syntax or out-of-range numeric quantity."],
                recommended_action="ESCALATE",
                reason="Invalid quantity or malformed email cannot be safely guessed and requires human correction.",
                confidence=0.91,
                requires_human_approval=True,
                incident_report=report,
                recovery_recommendations=[
                    RecoveryRecommendationItem(
                        strategy="ESCALATE",
                        priority=1,
                        rationale="Pause for operator review and verified correction.",
                        estimated_success_probability=1.0,
                        requires_human_approval=True,
                    )
                ],
                historical_comparison=hist_cmp,
            )

        if cat == "MISSING_INFORMATION":
            report = IncidentReport(
                executive_summary=f"Required business field missing at '{step}'.",
                impact_assessment="Order paused safely before customer verification/reservation.",
                timeline_summary=timeline,
                preventive_recommendations=["Require non-empty customer_email and shipping_address before dispatch."],
            )
            return InvestigationResult(
                root_cause=f"Required customer or order data is missing at '{step}': {err}",
                failure_type="INPUT_ERROR",
                ai_failure_category=cat,
                evidence=evidence,
                assumptions=["Assumes customer record exists but checkout omitted mandatory contact/delivery data."],
                hypotheses=["Incomplete upstream payload omitted mandatory verification fields."],
                recommended_action="ESCALATE",
                reason="Missing critical business fields must be supplied by a human operator rather than fabricated.",
                confidence=0.96,
                requires_human_approval=True,
                incident_report=report,
                recovery_recommendations=[
                    RecoveryRecommendationItem(
                        strategy="ESCALATE",
                        priority=1,
                        rationale="Request missing field(s) from human approver.",
                        estimated_success_probability=1.0,
                        requires_human_approval=True,
                    )
                ],
                historical_comparison=hist_cmp,
            )

        if cat == "INVENTORY_SHORTAGE":
            backup_ok = False
            if inventory_snapshot and isinstance(qty, int):
                backup_ok = inventory_snapshot.get("backup_stock", 0) >= qty
                evidence.append(
                    f"Inventory snapshot for {sku}: primary={inventory_snapshot.get('primary_stock')}, backup={inventory_snapshot.get('backup_stock')}, requested={qty}"
                )
            if backup_ok:
                report = IncidentReport(
                    executive_summary=f"Primary warehouse stock depleted for {sku}; backup warehouse has sufficient units.",
                    impact_assessment="Fulfillment paused at check_inventory; recoverable via backup warehouse.",
                    timeline_summary=timeline,
                    preventive_recommendations=["Trigger automatic replenishment alert for primary warehouse."],
                )
                return InvestigationResult(
                    root_cause=f"Primary warehouse lacks sufficient stock for {sku}, but backup warehouse can fulfill {qty} units.",
                    failure_type="TEMPORARY",
                    ai_failure_category=cat,
                    evidence=evidence,
                    assumptions=["Assumes backup warehouse fulfillment SLA is acceptable for this order."],
                    hypotheses=["Primary warehouse stock exhausted by prior orders while backup stock remains available."],
                    recommended_action="FALLBACK",
                    reason="Authorized backup warehouse has sufficient stock to fulfill the order without substituting product data.",
                    confidence=0.90,
                    requires_human_approval=False,
                    incident_report=report,
                    recovery_recommendations=[
                        RecoveryRecommendationItem(
                            strategy="FALLBACK",
                            priority=1,
                            rationale="Reserve identical SKU from authorized BACKUP warehouse.",
                            estimated_success_probability=0.90,
                            requires_human_approval=False,
                        )
                    ],
                    historical_comparison=hist_cmp,
                )
            report = IncidentReport(
                executive_summary=f"Total stock across primary and backup warehouses is insufficient for {sku}.",
                impact_assessment="Order cannot be fulfilled automatically; requires restock or backorder decision.",
                timeline_summary=timeline,
                preventive_recommendations=["Enable low-stock threshold alerts and safety stock buffers."],
            )
            return InvestigationResult(
                root_cause=f"Permanent inventory shortage for SKU '{sku}' (requested {qty}): {err}",
                failure_type="PERMANENT",
                ai_failure_category=cat,
                evidence=evidence,
                assumptions=["Assumes no unrecorded external stock is available without procurement."],
                hypotheses=["Order quantity exceeds combined primary and backup warehouse inventory."],
                recommended_action="ESCALATE",
                reason="Total inventory across warehouses is insufficient; requires restock or customer backorder approval.",
                confidence=0.95,
                requires_human_approval=True,
                incident_report=report,
                recovery_recommendations=[
                    RecoveryRecommendationItem(
                        strategy="ESCALATE",
                        priority=1,
                        rationale="Escalate inventory shortage to operations approver.",
                        estimated_success_probability=1.0,
                        requires_human_approval=True,
                    )
                ],
                historical_comparison=hist_cmp,
            )

        if cat in ("DUPLICATE_EXECUTION", "DUPLICATE_PAYMENT_RISK"):
            report = IncidentReport(
                executive_summary=f"Duplicate execution or payment risk blocked at '{step}'.",
                impact_assessment="Financial double-charge / double-reservation prevented by idempotency guard.",
                timeline_summary=timeline,
                preventive_recommendations=["Enforce client-side request deduplication and idempotency keys."],
            )
            return InvestigationResult(
                root_cause=f"Duplicate workflow/payment execution prevented by idempotency guard: {err}",
                failure_type="PERMANENT",
                ai_failure_category=cat,
                evidence=evidence,
                assumptions=["Assumes duplicate request originated from client retry or webhook replay."],
                hypotheses=["Idempotency key collision indicates an already-processed or concurrent transaction."],
                recommended_action="ESCALATE",
                reason="Duplicate attempts must not be re-executed to avoid double-charging or double-reserving.",
                confidence=0.98,
                requires_human_approval=True,
                incident_report=report,
                recovery_recommendations=[
                    RecoveryRecommendationItem(
                        strategy="ESCALATE",
                        priority=1,
                        rationale="Block automatic retry and escalate duplicate risk to reviewer.",
                        estimated_success_probability=1.0,
                        requires_human_approval=True,
                    )
                ],
                historical_comparison=hist_cmp,
            )

        report = IncidentReport(
            executive_summary=f"Permanent business rule violation at '{step}' ({code}).",
            impact_assessment="Workflow halted to enforce compliance/business policies.",
            timeline_summary=timeline,
            preventive_recommendations=["Validate customer status and SKU catalog membership before launch."],
        )
        return InvestigationResult(
            root_cause=f"Permanent business-rule failure at '{step}': {err}",
            failure_type="PERMANENT",
            ai_failure_category=cat,
            evidence=evidence,
            assumptions=["Assumes customer/catalog state in database reflects current compliance policy."],
            hypotheses=["Suspended customer account or unknown SKU violated business rules."],
            recommended_action="ESCALATE",
            reason="Permanent rule violations (e.g., suspended account or unknown SKU) require human review.",
            confidence=0.94,
            requires_human_approval=True,
            incident_report=report,
            recovery_recommendations=[
                RecoveryRecommendationItem(
                    strategy="ESCALATE",
                    priority=1,
                    rationale="Escalate permanent rule violation for compliance review.",
                    estimated_success_probability=1.0,
                    requires_human_approval=True,
                )
            ],
            historical_comparison=hist_cmp,
        )


class AIAnalyzer:
    """Investigates workflow failures using Gemini API with timeout/rate-limit handling & deterministic fallback."""

    def __init__(self, db: DatabaseManager, *, force_disable_ai: bool = False) -> None:
        self.db = db
        self.force_disable_ai = force_disable_ai
        self.fallback = DeterministicFallbackAnalyzer()
        self.evidence_graph = EvidenceGraphEngine(db)

    def investigate(
        self,
        *,
        failure: FailureRecord,
        payload: dict[str, Any],
        step_history: list[dict[str, Any]],
        incident_id: str | None = None,
    ) -> InvestigationOutcome:
        """Investigate failure root cause, validate output with Pydantic, and persist investigation."""
        settings = get_settings()
        sku = str(payload.get("sku", "")).strip().upper()
        inventory_snapshot = self.db.get_inventory_item(sku) if sku else None
        bundle = self.evidence_graph.build_bundle(
            workflow_id=failure.workflow_id,
            failure=failure,
            persist_evidence=True,
            incident_id=incident_id,
        )

        prompt = build_investigation_prompt(
            workflow_id=failure.workflow_id,
            failed_step=failure.failed_step,
            failure_category=failure.failure_category,
            error_code=failure.error_code,
            error_details=failure.error_details,
            step_history=step_history,
            payload=payload,
            evidence_bundle={
                "confirmed_facts": bundle.confirmed_facts,
                "missing_or_conflicting_evidence": bundle.missing_or_conflicting_evidence,
                "historical_incidents": bundle.historical_summaries,
                "historical_comparison": bundle.historical_comparison,
                "reconstructed_state": bundle.reconstructed_state,
            },
        )
        corpus = (
            f"{failure.failed_step} {failure.failure_category} {failure.error_code} "
            f"{failure.error_details} {json.dumps(payload, default=str)} {json.dumps(step_history, default=str)}"
        )

        raw_response: str | None = None
        analysis_source = "DETERMINISTIC_FALLBACK"
        validation_note = "AI disabled or no GEMINI_API_KEY configured; used deterministic fallback."
        result: InvestigationResult | None = None

        if not self.force_disable_ai and settings.has_valid_gemini_key:
            try:
                raw_response = self._call_gemini_with_resilience(
                    prompt=prompt,
                    api_key=settings.gemini_api_key,
                    model=settings.gemini_model,
                    timeout_seconds=settings.gemini_timeout_seconds,
                    max_retries=settings.gemini_max_retries,
                )
                parsed = self._parse_and_validate(raw_response, corpus)
                result = parsed
                analysis_source = "GEMINI_API"
                validation_note = (
                    f"Gemini ({settings.gemini_model}) response validated via Pydantic & grounding check."
                )
            except Exception as exc:
                err_str = redact_secrets(str(exc))
                validation_note = (
                    f"AI response unavailable/rejected ({err_str[:220]}); used deterministic fallback."
                )
                logger.warning("Gemini investigation fallback for %s: %s", failure.workflow_id, err_str[:180])
                result = None

        if result is None:
            result = self.fallback.investigate(
                failure=failure,
                payload=payload,
                step_history=step_history,
                inventory_snapshot=inventory_snapshot,
                historical_comparison=bundle.historical_comparison,
            )

        confirmed_facts = list(dict.fromkeys(bundle.confirmed_facts + result.confirmed_facts))
        assumptions = list(dict.fromkeys(bundle.assumptions + result.assumptions))
        hypotheses = result.hypotheses or [result.root_cause]
        missing_evidence = list(
            dict.fromkeys(bundle.missing_or_conflicting_evidence + result.missing_or_conflicting_evidence)
        )
        historical_refs = list(dict.fromkeys(bundle.historical_incident_ids + result.historical_incident_refs))
        hist_cmp = result.historical_comparison or bundle.historical_comparison

        result = result.model_copy(
            update={
                "confirmed_facts": confirmed_facts,
                "assumptions": assumptions,
                "hypotheses": hypotheses,
                "missing_or_conflicting_evidence": missing_evidence,
                "historical_incident_refs": historical_refs,
                "historical_comparison": hist_cmp,
                "ai_failure_category": result.ai_failure_category or failure.failure_category,
            }
        )

        # Persist AI assumptions explicitly marked is_assumption=True
        if assumptions:
            self.db.record_evidence_items(
                workflow_id=failure.workflow_id,
                incident_id=incident_id,
                items=[
                    {
                        "node_type": "AI_ASSUMPTION",
                        "source": analysis_source,
                        "statement": a,
                        "is_assumption": True,
                        "confidence": result.confidence,
                    }
                    for a in assumptions
                ],
            )

        inv_id = new_id("INVG")
        self.db.record_investigation(
            investigation_id=inv_id,
            workflow_id=failure.workflow_id,
            failure_id=failure.failure_id,
            root_cause=result.root_cause,
            failure_type=result.failure_type,
            evidence=result.evidence,
            recommended_action=result.recommended_action,
            reason=result.reason,
            confidence=result.confidence,
            requires_human_approval=result.requires_human_approval,
            analysis_source=analysis_source,
            raw_response=raw_response,
            confirmed_facts=confirmed_facts,
            ai_hypotheses=hypotheses,
            missing_or_conflicting_evidence=missing_evidence,
            historical_incident_ids=historical_refs,
            ai_failure_category=result.ai_failure_category,
            assumptions=assumptions,
            incident_report=result.incident_report.model_dump() if result.incident_report else {},
            recovery_recommendations=[r.model_dump() for r in result.recovery_recommendations],
            historical_comparison=hist_cmp,
        )
        self.db.record_audit_event(
            workflow_id=failure.workflow_id,
            event_type="INVESTIGATION_COMPLETED",
            actor=analysis_source,
            summary=f"Root cause ({result.failure_type}, conf={result.confidence:.2f}): recommended {result.recommended_action}",
            details={
                "investigation_id": inv_id,
                "ai_failure_category": result.ai_failure_category,
                "root_cause": result.root_cause,
                "recommended_action": result.recommended_action,
                "requires_human_approval": result.requires_human_approval,
                "validation_note": validation_note,
            },
        )
        return InvestigationOutcome(
            investigation_id=inv_id,
            result=result,
            analysis_source=analysis_source,
            raw_response=raw_response,
            validation_note=validation_note,
        )

    def _call_gemini_with_resilience(
        self,
        *,
        prompt: str,
        api_key: str,
        model: str,
        timeout_seconds: float,
        max_retries: int,
    ) -> str:
        """Invoke Gemini with non-blocking timeout guard and bounded rate-limit retry."""
        attempts = max(1, max_retries + 1)
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            pool = ThreadPoolExecutor(max_workers=1)
            try:
                fut = pool.submit(self._call_gemini, prompt, api_key, model)
                return fut.result(timeout=max(0.1, timeout_seconds))
            except FutureTimeoutError as exc:
                raise TimeoutError(f"Gemini API timed out after {timeout_seconds}s") from exc
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                is_rate_limit = any(tok in msg for tok in ("429", "resource_exhausted", "rate limit", "quota"))
                if is_rate_limit and attempt < attempts:
                    time.sleep(min(2.0, 0.5 * attempt))
                    continue
                raise
            finally:
                pool.shutdown(wait=False, cancel_futures=True)
        assert last_exc is not None
        raise last_exc

    def _call_gemini(self, prompt: str, api_key: str, model: str) -> str:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        return response.text or ""

    @staticmethod
    def _parse_and_validate(raw_text: str, corpus: str) -> InvestigationResult:
        """Extract JSON, validate against Pydantic schema, and verify evidence grounding."""
        cleaned = raw_text.strip()
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            raise ValueError("No JSON object found in AI output")
        data = json.loads(match.group(0))
        try:
            validated = InvestigationResult.model_validate(data)
        except ValidationError as exc:
            raise ValueError(f"Pydantic schema validation failed: {exc.errors()[0]['msg']}") from exc

        grounded, reason = validate_evidence_grounding(validated, corpus)
        if not grounded:
            raise ValueError(reason)
        return validated
