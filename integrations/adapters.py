"""Future integration adapter interfaces (Shopify, Salesforce) using a common internal event format."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CommonWorkflowEvent:
    """Platform-agnostic internal event contract for external workflow triggers."""

    event_id: str
    source_platform: str
    event_type: str
    order_id: str
    customer_id: str
    sku: str
    quantity: int
    currency: str
    total_amount: float
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = ""


class ExternalPlatformAdapter(ABC):
    """Abstract adapter contract for future external platform integrations."""

    platform_name: str = "generic"

    @abstractmethod
    def normalize_inbound_event(self, raw_payload: dict[str, Any]) -> CommonWorkflowEvent:
        """Translate a platform-specific webhook/event into CommonWorkflowEvent."""

    @abstractmethod
    def push_workflow_outcome(self, workflow_id: str, outcome: dict[str, Any]) -> None:
        """Publish verified FlowShield outcome back to the external platform."""


class ShopifyAdapterInterface(ExternalPlatformAdapter):
    """Reserved interface for future Shopify order/inventory integration (not implemented in this phase)."""

    platform_name = "shopify"

    def normalize_inbound_event(self, raw_payload: dict[str, Any]) -> CommonWorkflowEvent:
        raise NotImplementedError("Shopify integration is intentionally deferred to a future phase.")

    def push_workflow_outcome(self, workflow_id: str, outcome: dict[str, Any]) -> None:
        raise NotImplementedError("Shopify integration is intentionally deferred to a future phase.")


class SalesforceAdapterInterface(ExternalPlatformAdapter):
    """Reserved interface for future Salesforce CRM/case integration (not implemented in this phase)."""

    platform_name = "salesforce"

    def normalize_inbound_event(self, raw_payload: dict[str, Any]) -> CommonWorkflowEvent:
        raise NotImplementedError("Salesforce integration is intentionally deferred to a future phase.")

    def push_workflow_outcome(self, workflow_id: str, outcome: dict[str, Any]) -> None:
        raise NotImplementedError("Salesforce integration is intentionally deferred to a future phase.")
