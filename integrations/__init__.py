"""Modular external platform adapter interfaces."""

from integrations.github_integration import GitHubActionsMonitor
from integrations.prometheus_metrics import PrometheusTelemetry, get_prometheus_telemetry
from integrations.slack_integration import SlackNotifier
from integrations.sponsor_integrations import BitsbeeHooksClient, N8nWebhookClient, OlostepClient

__all__ = [
    "GitHubActionsMonitor",
    "PrometheusTelemetry",
    "get_prometheus_telemetry",
    "SlackNotifier",
    "OlostepClient",
    "N8nWebhookClient",
    "BitsbeeHooksClient",
]
