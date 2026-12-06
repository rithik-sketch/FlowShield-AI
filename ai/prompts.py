"""Prompt templates for grounded AI root-cause investigation and incident reporting."""

from __future__ import annotations

import json
from typing import Any

from config import BUSINESS_RULES


def build_investigation_prompt(
    *,
    workflow_id: str,
    failed_step: str,
    failure_category: str,
    error_code: str,
    error_details: str,
    step_history: list[dict[str, Any]],
    payload: dict[str, Any],
    evidence_bundle: dict[str, Any] | None = None,
) -> str:
    """Build a deterministic, evidence-grounded prompt for LLM root-cause analysis."""
    compact_history = [
        {
            "step_id": s["step_id"],
            "step_name": s["step_name"],
            "status": s["status"],
            "attempt": s.get("attempt_number", 1),
            "input": s.get("input", {}),
            "output": s.get("output", {}),
            "error_message": s.get("error_message"),
            "duration_ms": s.get("duration_ms"),
        }
        for s in step_history
    ]

    return f"""You are FlowShield AI's Root-Cause Investigation Engine.
Analyze the workflow failure strictly using ONLY the observed evidence provided below.

CRITICAL RULES:
1. Do NOT invent logs, error codes, timestamps, stock counts, or facts not present below.
2. Every item in "evidence" MUST directly quote or reference actual fields, error messages, or step records below.
3. Clearly separate verified facts ("confirmed_facts") from inferred reasoning ("assumptions" and "hypotheses").
4. Never suggest executing code or shell commands.
5. Output ONLY valid JSON matching the required schema.

REQUIRED JSON SCHEMA:
{{
  "root_cause": "Clear explanation grounded in observed evidence",
  "failure_type": "TEMPORARY | PERMANENT | INPUT_ERROR | UNKNOWN",
  "ai_failure_category": "Specific failure classification label",
  "evidence": ["Direct reference to observed error/log/input 1", "..."],
  "assumptions": ["Explicit AI assumption or inference clearly labeled as non-factual"],
  "hypotheses": ["Probable causal chain hypothesis"],
  "recommended_action": "RETRY | CORRECT_INPUT | FALLBACK | ESCALATE",
  "reason": "Why this recovery strategy is safest and appropriate",
  "confidence": 0.0,
  "requires_human_approval": true,
  "incident_report": {{
    "executive_summary": "Concise summary of what failed and why",
    "impact_assessment": "Business and downstream impact",
    "timeline_summary": "Step execution sequence leading to failure",
    "preventive_recommendations": ["Concrete preventive action 1"]
  }},
  "recovery_recommendations": [
    {{
      "strategy": "RETRY | CORRECT_INPUT | FALLBACK | ESCALATE",
      "priority": 1,
      "rationale": "Why this option ranks here",
      "estimated_success_probability": 0.9,
      "requires_human_approval": false
    }}
  ]
}}

OBSERVED WORKFLOW TELEMETRY:
- Workflow ID: {workflow_id}
- Failed Step: {failed_step}
- Deterministic Failure Category: {failure_category}
- Error Code: {error_code}
- Error Details: {error_details}
- Workflow Payload: {json.dumps(payload, default=str)}
- Step Execution History: {json.dumps(compact_history, default=str)}
- Evidence Graph & Historical Incidents: {json.dumps(evidence_bundle or {}, default=str)}
- Business Rules: {json.dumps(BUSINESS_RULES)}
"""
