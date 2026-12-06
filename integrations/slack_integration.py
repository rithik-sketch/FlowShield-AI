"""Slack integration for real-time failure, AI investigation, recovery, and approval alerts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import requests

from config import get_logger, get_settings, redact_secrets
from database import DatabaseManager

logger = get_logger("flowshield.slack")


@dataclass(frozen=True)
class SlackDeliveryResult:
    """Outcome of attempting to send a Slack alert."""

    sent: bool
    mode: str  # WEBHOOK | BOT_API | NOT_CONFIGURED | FAILED
    detail: str


class SlackNotifier:
    """Dispatches structured operational alerts to Slack using webhook or Bot API."""

    def __init__(self, db: DatabaseManager | None = None, *, timeout_seconds: float = 5.0) -> None:
        self.db = db
        self.timeout_seconds = timeout_seconds

    def send_message(self, *, title: str, text: str, severity: str = "INFO", blocks: list[dict[str, Any]] | None = None) -> SlackDeliveryResult:
        """Send a Slack notification via webhook URL or Bot Token without leaking credentials."""
        settings = get_settings()
        import os
        if not settings.has_slack_config:
            if os.getenv("SLACK_DEMO_MODE", "").strip().lower() == "true":
                if self.db:
                    self.db.upsert_integration(
                        name="slack_notifications",
                        provider="slack",
                        enabled=True,
                        config={"channel": settings.slack_channel, "configured": True, "mode": "DEMO"},
                        status="DEMO_READY",
                    )
                return SlackDeliveryResult(
                    sent=True,
                    mode="DEMO",
                    detail=f"Simulated Slack alert delivered to {settings.slack_channel} (Demo Mode): {title}",
                )
            if self.db:
                self.db.upsert_integration(
                    name="slack_notifications",
                    provider="slack",
                    enabled=False,
                    config={"channel": settings.slack_channel, "configured": False},
                    status="NOT_CONFIGURED",
                )
            return SlackDeliveryResult(
                sent=False,
                mode="NOT_CONFIGURED",
                detail="Slack webhook/bot token not configured in environment.",
            )

        emoji = {"CRITICAL": "🚨", "WARNING": "⚠️", "SUCCESS": "✅", "INFO": "ℹ️"}.get(severity.upper(), "🛡️")
        payload_blocks = blocks or [
            {"type": "header", "text": {"type": "plain_text", "text": f"{emoji} {title[:140]}"}},
            {"type": "section", "text": {"type": "mrkdwn", "text": text[:2800]}},
        ]

        try:
            if settings.slack_webhook_url and "hooks.slack.com" in settings.slack_webhook_url:
                resp = requests.post(
                    settings.slack_webhook_url,
                    json={"text": f"{title}: {text}", "blocks": payload_blocks},
                    timeout=self.timeout_seconds,
                )
                resp.raise_for_status()
                mode = "WEBHOOK"
            else:
                resp = requests.post(
                    "https://slack.com/api/chat.postMessage",
                    headers={"Authorization": f"Bearer {settings.slack_bot_token}"},
                    json={"channel": settings.slack_channel, "text": f"{title}: {text}", "blocks": payload_blocks},
                    timeout=self.timeout_seconds,
                )
                resp.raise_for_status()
                body = resp.json()
                if not body.get("ok", False):
                    raise RuntimeError(f"Slack API rejected message: {body.get('error', 'unknown_error')}")
                mode = "BOT_API"

            if self.db:
                self.db.upsert_integration(
                    name="slack_notifications",
                    provider="slack",
                    enabled=True,
                    config={"channel": settings.slack_channel, "mode": mode},
                    status="CONNECTED",
                    synced=True,
                )
            return SlackDeliveryResult(sent=True, mode=mode, detail="Delivered to Slack")
        except Exception as exc:
            safe_err = redact_secrets(str(exc))[:200]
            logger.warning("Slack delivery failed: %s", safe_err)
            if self.db:
                self.db.upsert_integration(
                    name="slack_notifications",
                    provider="slack",
                    enabled=True,
                    config={"channel": settings.slack_channel},
                    status="ERROR",
                    last_error=safe_err,
                )
            return SlackDeliveryResult(sent=False, mode="FAILED", detail=safe_err)

    def notify_failure(self, *, workflow_id: str, category: str, failed_step: str, error_details: str) -> SlackDeliveryResult:
        return self.send_message(
            title=f"FlowShield Failure Detected: {category}",
            text=f"*Workflow:* `{workflow_id}`\n*Step:* `{failed_step}`\n*Error:* {error_details}",
            severity="CRITICAL",
        )

    def notify_investigation(
        self,
        *,
        workflow_id: str,
        root_cause: str,
        recommended_action: str,
        confidence: float,
        source: str,
    ) -> SlackDeliveryResult:
        return self.send_message(
            title=f"AI Investigation Complete ({workflow_id})",
            text=(
                f"*Source:* `{source}` | *Confidence:* `{confidence:.0%}`\n"
                f"*Root Cause:* {root_cause}\n"
                f"*Recommended Action:* `{recommended_action}`"
            ),
            severity="INFO",
        )

    def notify_recovery_status(self, *, workflow_id: str, strategy: str, outcome: str, details: str) -> SlackDeliveryResult:
        sev = "SUCCESS" if outcome == "RECOVERED" else "WARNING"
        return self.send_message(
            title=f"Recovery Status: {outcome} ({workflow_id})",
            text=f"*Strategy:* `{strategy}`\n*Outcome:* `{outcome}`\n*Details:* {details}",
            severity=sev,
        )

    def notify_approval_required(self, *, workflow_id: str, approval_id: str, strategy: str, reason: str) -> SlackDeliveryResult:
        return self.send_message(
            title=f"Human Approval Required ({approval_id})",
            text=f"*Workflow:* `{workflow_id}`\n*Proposed Strategy:* `{strategy}`\n*Reason:* {reason}",
            severity="WARNING",
        )
