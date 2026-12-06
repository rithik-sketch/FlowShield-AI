"""Security utilities: secret masking, API key verification, webhook HMAC validation, and safe errors."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

from auth import AuthenticatedUser, ROLE_PERMISSIONS
from config import get_settings, redact_secrets


def mask_secret(value: str | None, *, show_last: int = 4) -> str:
    """Return a masked representation of a secret suitable for UI/logs."""
    if not value or not value.strip():
        return "[NOT CONFIGURED]"
    cleaned = value.strip()
    if len(cleaned) <= show_last + 4:
        return "****"
    return f"{cleaned[:3]}****{cleaned[-show_last:]}"


def hash_api_key(raw_key: str) -> str:
    """Compute SHA-256 hex digest for an API key (never store plaintext keys)."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def generate_api_key(prefix: str = "fs_live") -> tuple[str, str]:
    """Generate a new (raw_key, key_hash) pair."""
    raw = f"{prefix}_{secrets.token_urlsafe(24)}"
    return raw, hash_api_key(raw)


def verify_github_webhook_signature(
    payload_bytes: bytes,
    signature_header: str | None,
    secret: str,
) -> bool:
    """Verify GitHub X-Hub-Signature-256 HMAC-SHA256 webhook signature."""
    if not secret or not signature_header:
        return False
    header = signature_header.strip()
    if not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        payload_bytes,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, header)


def sanitize_error_message(exc: Exception) -> str:
    """Return a user-safe error string with secrets redacted."""
    return redact_secrets(str(exc))[:300]


def authenticate_api_key(raw_key: str | None, db: Any) -> AuthenticatedUser | None:
    """Validate an API key against environment or hashed database records."""
    if not raw_key or not raw_key.strip():
        return None
    candidate = raw_key.strip()
    settings = get_settings()
    if settings.api_key and hmac.compare_digest(candidate, settings.api_key):
        return AuthenticatedUser(
            user_id="API-ENV-ADMIN",
            username="api-admin",
            role="Admin",
        )
    key_hash = hash_api_key(candidate)
    row = db.get_api_key_by_hash(key_hash)
    if not row or not row.get("active"):
        return None
    role = row.get("role", "Operator")
    if role not in ROLE_PERMISSIONS:
        return None
    db.touch_api_key(row["key_id"])
    return AuthenticatedUser(
        user_id=row["key_id"],
        username=f"apikey:{row['name']}",
        role=role,
    )
