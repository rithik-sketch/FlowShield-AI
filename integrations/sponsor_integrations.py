"""Sponsor & automation platform integrations: Olostep, n8n, and Bitsbee Hooks."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

import requests

from config import get_settings, redact_secrets
from database import DatabaseManager, utc_now_iso
from services.security import mask_secret

logger = logging.getLogger("flowshield.sponsors")

OLOSTEP_SCRAPE_ENDPOINT = "https://api.olostep.com/v1/scrapes"


def _validate_http_url(url: str) -> str:
    """Validate an external HTTP(S) URL and reject unsafe scheme or metadata targets."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must be a valid http:// or https:// address.")
    host = (parsed.hostname or "").lower()
    if host in {"169.254.169.254", "metadata.google.internal"}:
        raise ValueError("Cloud metadata endpoints are blocked.")
    return cleaned


class OlostepClient:
    """Client for Olostep Web Scraping & Runbook Enrichment API."""

    def __init__(self, db: DatabaseManager | None = None, api_key: str | None = None) -> None:
        self.db = db
        self._explicit_api_key = api_key

    def _resolve_key(self) -> str:
        if self._explicit_api_key is not None:
            return self._explicit_api_key.strip()
        return get_settings().olostep_api_key

    @property
    def is_configured(self) -> bool:
        key = self._resolve_key()
        return bool(key and "your_" not in key.lower() and len(key) > 8)

    def _record_status(self, *, enabled: bool, status: str, last_error: str | None = None, synced: bool = False) -> None:
        if not self.db:
            return
        self.db.upsert_integration(
            name="olostep_scraper",
            provider="olostep",
            enabled=enabled,
            config={
                "endpoint": OLOSTEP_SCRAPE_ENDPOINT,
                "api_key_masked": mask_secret(self._resolve_key()),
            },
            status=status,
            last_error=last_error,
            synced=synced,
        )

    def get_status(self) -> dict[str, Any]:
        configured = self.is_configured
        return {
            "provider": "olostep",
            "configured": configured,
            "status": "READY" if configured else ("DEMO_READY" if get_settings().demo_mode else "NOT_CONFIGURED"),
            "endpoint": OLOSTEP_SCRAPE_ENDPOINT,
            "api_key_masked": mask_secret(self._resolve_key()),
        }

    def scrape_url(
        self,
        url: str,
        *,
        formats: list[str] | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Scrape a URL via Olostep API v1 and return normalized markdown/text content."""
        try:
            target_url = _validate_http_url(url)
        except ValueError as exc:
            return {
                "ok": False,
                "status": "INVALID_URL",
                "provider": "olostep",
                "url": url,
                "markdown_content": "",
                "error": str(exc),
            }

        key = self._resolve_key()
        if not self.is_configured:
            if get_settings().demo_mode:
                self._record_status(enabled=True, status="DEMO_READY", synced=True)
                return {
                    "ok": True,
                    "status": "DEMO_READY",
                    "provider": "olostep",
                    "url": target_url,
                    "scrape_id": "demo-scrape-001",
                    "markdown_content": (
                        f"# FlowShield Demo Context\n\n"
                        f"Simulated runbook enrichment for [{target_url}]({target_url}).\n\n"
                        "Demo finding: upstream dependency latency is elevated; bounded retry and "
                        "circuit-breaker protection are recommended."
                    ),
                    "error": None,
                }
            self._record_status(enabled=False, status="NOT_CONFIGURED", last_error="OLOSTEP_API_KEY not configured")
            return {
                "ok": False,
                "status": "NOT_CONFIGURED",
                "provider": "olostep",
                "url": target_url,
                "markdown_content": "",
                "error": "Set OLOSTEP_API_KEY in .env to enable live Olostep web scraping.",
            }

        payload = {
            "url_to_scrape": target_url,
            "formats": formats or ["markdown"],
        }
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        try:
            resp = requests.post(OLOSTEP_SCRAPE_ENDPOINT, json=payload, headers=headers, timeout=timeout)
            resp.raise_for_status()
            data = resp.json() if resp.content else {}
            result_obj = data.get("result", data) if isinstance(data, dict) else {}
            markdown = (
                result_obj.get("markdown_content")
                or result_obj.get("text_content")
                or result_obj.get("html_content")
                or ""
            )
            self._record_status(enabled=True, status="CONNECTED", last_error=None, synced=True)
            return {
                "ok": True,
                "status": "CONNECTED",
                "provider": "olostep",
                "url": target_url,
                "scrape_id": data.get("id") if isinstance(data, dict) else None,
                "markdown_content": str(markdown),
                "error": None,
            }
        except Exception as exc:
            err = redact_secrets(str(exc))
            logger.warning("Olostep scrape failed: %s", err)
            self._record_status(enabled=True, status="FAILED", last_error=err)
            return {
                "ok": False,
                "status": "FAILED",
                "provider": "olostep",
                "url": target_url,
                "markdown_content": "",
                "error": err,
            }

    def attach_runbook_evidence(
        self,
        *,
        workflow_id: str,
        url: str,
        incident_id: str | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        """Scrape an external status page or runbook via Olostep and store as workflow evidence."""
        scraped = self.scrape_url(url, formats=["markdown"], timeout=timeout)
        if not scraped.get("ok"):
            return scraped
        content = (scraped.get("markdown_content") or "").strip()
        excerpt = content[:1200] if content else f"Scraped {scraped['url']} with empty body."
        if self.db:
            self.db.record_evidence_items(
                workflow_id=workflow_id,
                incident_id=incident_id,
                items=[
                    {
                        "node_type": "EXTERNAL_RUNBOOK",
                        "source": "Olostep Live Scrape",
                        "statement": f"External context from {scraped['url']}: {excerpt[:400]}",
                        "is_assumption": False,
                        "confidence": 0.9,
                        "metadata": {
                            "provider": "olostep",
                            "url": scraped["url"],
                            "scrape_id": scraped.get("scrape_id"),
                            "char_count": len(content),
                        },
                    }
                ],
            )
        scraped["attached_to_workflow"] = workflow_id
        return scraped


class _BaseWebhookAutomationClient:
    """Shared webhook automation dispatcher with secret redaction and DB status tracking."""

    integration_name: str = ""
    provider_name: str = ""

    def __init__(
        self,
        db: DatabaseManager | None = None,
        webhook_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.db = db
        self._explicit_webhook_url = webhook_url
        self._explicit_api_key = api_key

    def _resolve_credentials(self) -> tuple[str, str]:
        raise NotImplementedError

    @property
    def is_configured(self) -> bool:
        url, _ = self._resolve_credentials()
        return bool(url and url.startswith(("http://", "https://")) and "your_" not in url.lower())

    def get_status(self) -> dict[str, Any]:
        url, key = self._resolve_credentials()
        configured = self.is_configured
        return {
            "provider": self.provider_name,
            "configured": configured,
            "status": "READY" if configured else ("DEMO_READY" if get_settings().demo_mode else "NOT_CONFIGURED"),
            "webhook_masked": mask_secret(url),
            "api_key_masked": mask_secret(key),
        }

    def _record_status(self, *, enabled: bool, status: str, last_error: str | None = None, synced: bool = False) -> None:
        if not self.db:
            return
        url, key = self._resolve_credentials()
        self.db.upsert_integration(
            name=self.integration_name,
            provider=self.provider_name,
            enabled=enabled,
            config={
                "webhook_masked": mask_secret(url),
                "api_key_masked": mask_secret(key),
            },
            status=status,
            last_error=last_error,
            synced=synced,
        )

    def emit_event(
        self,
        event_type: str,
        payload: dict[str, Any],
        *,
        timeout: float = 8.0,
    ) -> dict[str, Any]:
        """Dispatch a structured FlowShield lifecycle event to the configured automation webhook."""
        url, key = self._resolve_credentials()
        if not self.is_configured:
            if get_settings().demo_mode:
                self._record_status(enabled=True, status="DEMO_READY", synced=True)
                return {
                    "ok": True,
                    "status": "DEMO_READY",
                    "provider": self.provider_name,
                    "event_type": event_type,
                    "http_status": 200,
                    "error": None,
                    "demo": True,
                }
            self._record_status(
                enabled=False,
                status="NOT_CONFIGURED",
                last_error=f"{self.provider_name.upper()} webhook URL not configured",
            )
            return {
                "ok": False,
                "status": "NOT_CONFIGURED",
                "provider": self.provider_name,
                "event_type": event_type,
                "error": f"{self.provider_name} webhook URL is not configured.",
            }

        try:
            target_url = _validate_http_url(url)
        except ValueError as exc:
            return {
                "ok": False,
                "status": "INVALID_URL",
                "provider": self.provider_name,
                "event_type": event_type,
                "error": str(exc),
            }

        envelope = {
            "source": "FlowShield AI",
            "provider": self.provider_name,
            "event_type": event_type,
            "timestamp": utc_now_iso(),
            "data": payload,
        }
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if key:
            headers["X-API-Key"] = key
            headers["Authorization"] = f"Bearer {key}"

        try:
            resp = requests.post(target_url, json=envelope, headers=headers, timeout=timeout)
            resp.raise_for_status()
            self._record_status(enabled=True, status="CONNECTED", last_error=None, synced=True)
            return {
                "ok": True,
                "status": "CONNECTED",
                "provider": self.provider_name,
                "event_type": event_type,
                "http_status": resp.status_code,
                "error": None,
            }
        except Exception as exc:
            err = redact_secrets(str(exc))
            logger.warning("%s webhook dispatch failed: %s", self.provider_name, err)
            self._record_status(enabled=True, status="FAILED", last_error=err)
            return {
                "ok": False,
                "status": "FAILED",
                "provider": self.provider_name,
                "event_type": event_type,
                "error": err,
            }


class N8nWebhookClient(_BaseWebhookAutomationClient):
    """Outbound automation client for n8n Webhook triggers."""

    integration_name = "n8n_automation"
    provider_name = "n8n"

    def _resolve_credentials(self) -> tuple[str, str]:
        settings = get_settings()
        url = self._explicit_webhook_url if self._explicit_webhook_url is not None else settings.n8n_webhook_url
        key = self._explicit_api_key if self._explicit_api_key is not None else settings.n8n_api_key
        return url.strip(), key.strip()


class BitsbeeHooksClient(_BaseWebhookAutomationClient):
    """Outbound automation client for Bitsbee webhook / workflow hooks."""

    integration_name = "bitsbee_hooks"
    provider_name = "bitsbee"

    def _resolve_credentials(self) -> tuple[str, str]:
        settings = get_settings()
        url = self._explicit_webhook_url if self._explicit_webhook_url is not None else settings.bitsbee_webhook_url
        key = self._explicit_api_key if self._explicit_api_key is not None else settings.bitsbee_api_key
        return url.strip(), key.strip()
