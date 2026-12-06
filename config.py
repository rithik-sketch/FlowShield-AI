"""Central configuration, business rules, secret redaction, and safety policies for FlowShield AI."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def get_config_value(name: str, default: str = "") -> str:
    """Read a setting from the environment, falling back to Streamlit secrets."""
    value = os.getenv(name)
    if value is not None:
        return value.strip()
    try:
        import streamlit as st

        secret = st.secrets.get(name)
    except (FileNotFoundError, KeyError):
        secret = None
    return str(secret).strip() if secret is not None else default


_SENSITIVE_ENV_VARS = (
    "GEMINI_API_KEY",
    "GITHUB_TOKEN",
    "GITHUB_WEBHOOK_SECRET",
    "SLACK_WEBHOOK_URL",
    "SLACK_BOT_TOKEN",
    "OLOSTEP_API_KEY",
    "N8N_WEBHOOK_URL",
    "N8N_API_KEY",
    "BITSBEE_WEBHOOK_URL",
    "BITSBEE_API_KEY",
    "FLOWSHIELD_API_KEY",
    "FLOWSHIELD_ADMIN_PASSWORD",
    "FLOWSHIELD_OPERATOR_PASSWORD",
    "FLOWSHIELD_APPROVER_PASSWORD",
)


def redact_secrets(text: str) -> str:
    """Redact any configured secret values from logs, errors, and UI strings."""
    if not text:
        return text
    cleaned = str(text)
    for var in _SENSITIVE_ENV_VARS:
        val = os.getenv(var, "").strip()
        if val and len(val) >= 6 and val in cleaned:
            cleaned = cleaned.replace(val, "[REDACTED]")
    return cleaned


class _SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs known secret strings before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(redact_secrets(a) if isinstance(a, str) else a for a in record.args)
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def get_logger(name: str) -> logging.Logger:
    """Return a structured operational logger that avoids exposing secrets."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            '{"ts":"%(asctime)s","level":"%(levelname)s","module":"%(name)s","msg":"%(message)s"}'
        )
        handler.setFormatter(formatter)
        handler.addFilter(_SecretRedactingFilter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def _env_bool(name: str, default: bool) -> bool:
    raw = get_config_value(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Settings:
    """Application runtime settings loaded from environment variables."""

    db_path: str = os.getenv("FLOWSHIELD_DB_PATH", str(BASE_DIR / "data" / "flowshield.db"))
    database_url: str = os.getenv("DATABASE_URL", "").strip()
    backup_dir: str = os.getenv("FLOWSHIELD_BACKUP_DIR", str(BASE_DIR / "data" / "backups"))
    gemini_api_key: str = get_config_value("GEMINI_API_KEY")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    gemini_timeout_seconds: float = float(os.getenv("GEMINI_TIMEOUT_SECONDS", "15.0"))
    gemini_max_retries: int = int(os.getenv("GEMINI_MAX_RETRIES", "1"))
    max_retries: int = int(os.getenv("FLOWSHIELD_MAX_RETRIES", "3"))
    retry_delay_seconds: float = float(os.getenv("FLOWSHIELD_RETRY_DELAY_SECONDS", "0.5"))
    max_backoff_seconds: float = float(os.getenv("FLOWSHIELD_MAX_BACKOFF_SECONDS", "4.0"))
    retry_jitter_ratio: float = float(os.getenv("FLOWSHIELD_RETRY_JITTER_RATIO", "0.25"))
    recovery_timeout_seconds: float = float(os.getenv("FLOWSHIELD_RECOVERY_TIMEOUT_SECONDS", "30.0"))
    circuit_breaker_threshold: int = int(os.getenv("FLOWSHIELD_CB_THRESHOLD", "3"))
    circuit_breaker_reset_seconds: float = float(os.getenv("FLOWSHIELD_CB_RESET_SECONDS", "30.0"))
    auto_recover_enabled: bool = _env_bool("FLOWSHIELD_AUTO_RECOVER", True)
    demo_mode: bool = _env_bool("FLOWSHIELD_DEMO_MODE", True)
    approval_ttl_seconds: int = int(os.getenv("FLOWSHIELD_APPROVAL_TTL_SECONDS", "3600"))
    high_value_threshold: float = float(os.getenv("FLOWSHIELD_HIGH_VALUE_THRESHOLD", "5000.0"))
    high_value_threshold_currency: str = os.getenv("FLOWSHIELD_CURRENCY", "USD").strip().upper()
    min_ai_confidence: float = 0.60
    # Security & API
    api_key: str = get_config_value("FLOWSHIELD_API_KEY")
    # External integrations
    github_token: str = get_config_value("GITHUB_TOKEN")
    github_repo: str = get_config_value("GITHUB_REPO")
    github_webhook_secret: str = get_config_value("GITHUB_WEBHOOK_SECRET")
    slack_webhook_url: str = get_config_value("SLACK_WEBHOOK_URL")
    slack_bot_token: str = get_config_value("SLACK_BOT_TOKEN")
    slack_channel: str = os.getenv("SLACK_CHANNEL", "#flowshield-alerts").strip()
    prometheus_enabled: bool = _env_bool("FLOWSHIELD_PROMETHEUS_ENABLED", True)
    # Hackathon / Sponsor Integrations
    olostep_api_key: str = get_config_value("OLOSTEP_API_KEY")
    n8n_webhook_url: str = get_config_value("N8N_WEBHOOK_URL")
    n8n_api_key: str = get_config_value("N8N_API_KEY")
    bitsbee_webhook_url: str = get_config_value("BITSBEE_WEBHOOK_URL")
    bitsbee_api_key: str = get_config_value("BITSBEE_API_KEY")

    @property
    def has_valid_gemini_key(self) -> bool:
        """Return True when a non-placeholder Gemini API key is configured."""
        return bool(
            self.gemini_api_key
            and "your_" not in self.gemini_api_key.lower()
            and "placeholder" not in self.gemini_api_key.lower()
            and len(self.gemini_api_key) > 10
        )

    @property
    def has_github_config(self) -> bool:
        return bool(self.github_token and self.github_repo and "your_" not in self.github_token.lower())

    @property
    def has_slack_config(self) -> bool:
        return bool(
            (self.slack_webhook_url and "hooks.slack.com" in self.slack_webhook_url)
            or (self.slack_bot_token and len(self.slack_bot_token) > 10)
        )

    @property
    def has_olostep_config(self) -> bool:
        return bool(self.olostep_api_key and "your_" not in self.olostep_api_key.lower() and len(self.olostep_api_key) > 8)

    @property
    def has_n8n_config(self) -> bool:
        return bool(self.n8n_webhook_url and self.n8n_webhook_url.startswith(("http://", "https://")) and "your_" not in self.n8n_webhook_url.lower())

    @property
    def has_bitsbee_config(self) -> bool:
        return bool(self.bitsbee_webhook_url and self.bitsbee_webhook_url.startswith(("http://", "https://")) and "your_" not in self.bitsbee_webhook_url.lower())


def get_settings() -> Settings:
    """Return fresh settings reflecting current environment variables."""
    return Settings(
        db_path=os.getenv("FLOWSHIELD_DB_PATH", str(BASE_DIR / "data" / "flowshield.db")),
        database_url=os.getenv("DATABASE_URL", "").strip(),
        backup_dir=os.getenv("FLOWSHIELD_BACKUP_DIR", str(BASE_DIR / "data" / "backups")),
        gemini_api_key=get_config_value("GEMINI_API_KEY"),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip(),
        gemini_timeout_seconds=float(os.getenv("GEMINI_TIMEOUT_SECONDS", "15.0")),
        gemini_max_retries=int(os.getenv("GEMINI_MAX_RETRIES", "1")),
        max_retries=int(os.getenv("FLOWSHIELD_MAX_RETRIES", "3")),
        retry_delay_seconds=float(os.getenv("FLOWSHIELD_RETRY_DELAY_SECONDS", "0.5")),
        max_backoff_seconds=float(os.getenv("FLOWSHIELD_MAX_BACKOFF_SECONDS", "4.0")),
        retry_jitter_ratio=float(os.getenv("FLOWSHIELD_RETRY_JITTER_RATIO", "0.25")),
        recovery_timeout_seconds=float(os.getenv("FLOWSHIELD_RECOVERY_TIMEOUT_SECONDS", "30.0")),
        circuit_breaker_threshold=int(os.getenv("FLOWSHIELD_CB_THRESHOLD", "3")),
        circuit_breaker_reset_seconds=float(os.getenv("FLOWSHIELD_CB_RESET_SECONDS", "30.0")),
        auto_recover_enabled=_env_bool("FLOWSHIELD_AUTO_RECOVER", True),
        demo_mode=_env_bool("FLOWSHIELD_DEMO_MODE", True),
        approval_ttl_seconds=int(os.getenv("FLOWSHIELD_APPROVAL_TTL_SECONDS", "3600")),
        high_value_threshold=float(os.getenv("FLOWSHIELD_HIGH_VALUE_THRESHOLD", "5000.0")),
        high_value_threshold_currency=os.getenv("FLOWSHIELD_CURRENCY", "USD").strip().upper(),
        api_key=get_config_value("FLOWSHIELD_API_KEY"),
        github_token=get_config_value("GITHUB_TOKEN"),
        github_repo=get_config_value("GITHUB_REPO"),
        github_webhook_secret=get_config_value("GITHUB_WEBHOOK_SECRET"),
        slack_webhook_url=get_config_value("SLACK_WEBHOOK_URL"),
        slack_bot_token=get_config_value("SLACK_BOT_TOKEN"),
        slack_channel=os.getenv("SLACK_CHANNEL", "#flowshield-alerts").strip(),
        prometheus_enabled=_env_bool("FLOWSHIELD_PROMETHEUS_ENABLED", True),
        olostep_api_key=get_config_value("OLOSTEP_API_KEY"),
        n8n_webhook_url=get_config_value("N8N_WEBHOOK_URL"),
        n8n_api_key=get_config_value("N8N_API_KEY"),
        bitsbee_webhook_url=get_config_value("BITSBEE_WEBHOOK_URL"),
        bitsbee_api_key=get_config_value("BITSBEE_API_KEY"),
    )


SUPPORTED_CURRENCIES = {"USD", "EUR", "GBP", "INR"}


BUSINESS_RULES = [
    "Orders require valid customer_id, customer_email, shipping_address, product_sku, and positive integer quantity.",
    "Order quantity cannot exceed available inventory across primary and authorized backup warehouses.",
    "Temporary service outages and API timeouts may be retried up to MAX_RETRIES using idempotency keys.",
    "Inventory shortages and permanent business-rule violations (e.g., banned customer, invalid product SKU, negative quantity) must NEVER be auto-retried.",
    "Missing critical customer information (email or shipping address) requires human input before proceeding.",
    "Safe input normalization (whitespace trimming, case normalization, SKU formatting) may be applied automatically.",
    "High-value orders above the configured threshold or low-confidence AI recommendations require human approval.",
    "Duplicate workflow execution attempts must be blocked using idempotency keys to prevent double-reservation or double-invoicing.",
]

WORKFLOW_STEPS = [
    ("STEP_01", "receive_order", "Receive Customer Order"),
    ("STEP_02", "check_inventory", "Check Product Inventory"),
    ("STEP_03", "verify_customer", "Verify Customer Details"),
    ("STEP_04", "reserve_inventory", "Reserve Inventory"),
    ("STEP_05", "generate_invoice", "Generate Invoice"),
    ("STEP_06", "confirm_order", "Confirm Order"),
]

# Predefined synthetic product catalog & initial stock
DEFAULT_INVENTORY = {
    "LAPTOP-PRO-15": {"name": "ProBook 15 Laptop", "unit_price": 1299.00, "currency": "USD", "primary_stock": 25, "backup_stock": 10},
    "LAPTOP-AIR-13": {"name": "AeroBook 13 Laptop", "unit_price": 999.00, "currency": "USD", "primary_stock": 18, "backup_stock": 8},
    "MONITOR-4K-27": {"name": "UltraView 27\" 4K Monitor", "unit_price": 499.00, "currency": "USD", "primary_stock": 30, "backup_stock": 12},
    "DOCK-USBC-PRO": {"name": "ThunderDock Pro Hub", "unit_price": 199.00, "currency": "USD", "primary_stock": 40, "backup_stock": 15},
    "HEADSET-ANC-X": {"name": "QuietWave ANC Headset", "unit_price": 249.00, "currency": "USD", "primary_stock": 12, "backup_stock": 5},
    "SERVER-RACK-G4": {"name": "Enterprise Rack Server G4", "unit_price": 4500.00, "currency": "USD", "primary_stock": 3, "backup_stock": 1},
}

DEFAULT_CUSTOMERS = {
    "CUST-1001": {"name": "Alice Johnson", "email": "alice.johnson@acme-corp.com", "tier": "ENTERPRISE", "status": "ACTIVE", "verified": True},
    "CUST-1002": {"name": "Bob Martinez", "email": "bob.martinez@northstar.io", "tier": "STANDARD", "status": "ACTIVE", "verified": True},
    "CUST-1003": {"name": "Clara Chen", "email": "clara.chen@vertexlabs.ai", "tier": "ENTERPRISE", "status": "ACTIVE", "verified": True},
    "CUST-1004": {"name": "David Patel", "email": "david.patel@nimbus.co", "tier": "STANDARD", "status": "ACTIVE", "verified": True},
    "CUST-9999": {"name": "Blocked Test Account", "email": "blocked@fraud-test.invalid", "tier": "BLOCKED", "status": "SUSPENDED", "verified": False},
}
