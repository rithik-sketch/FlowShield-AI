"""Authentication, session expiration, rate limiting, and backend RBAC for FlowShield AI."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from config import get_config_value, get_logger
from database import DatabaseManager

logger = get_logger("flowshield.auth")

ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "Admin": frozenset(
        {
            "users:manage",
            "workflow:run",
            "workflow:configure",
            "incident:view",
            "recovery:execute",
            "recovery:approve",
            "rollback:execute",
            "audit:view",
            "policy:configure",
            "evaluation:run",
            "notifications:ack",
            "integrations:configure",
            "integrations:sync",
            "backup:manage",
            "api_keys:manage",
        }
    ),
    "Operator": frozenset(
        {
            "workflow:run",
            "incident:view",
            "recovery:execute",
            "rollback:execute",
            "audit:view",
            "evaluation:run",
            "notifications:ack",
            "integrations:sync",
        }
    ),
    "Approver": frozenset(
        {
            "incident:view",
            "recovery:approve",
            "audit:view",
            "notifications:ack",
        }
    ),
}


def hash_password(password: str, salt: str | None = None) -> str:
    """Hash a password using PBKDF2-HMAC-SHA256 with a random salt."""
    if not password or len(password) < 6:
        raise ValueError("Password must be at least 6 characters")
    used_salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), used_salt.encode("utf-8"), 100_000
    ).hex()
    return f"pbkdf2_sha256${used_salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a plaintext password against a stored PBKDF2-HMAC-SHA256 hash."""
    try:
        scheme, salt, expected = stored_hash.split("$", 2)
        if scheme != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000
        ).hex()
        return hmac.compare_digest(candidate, expected)
    except ValueError:
        return False


@dataclass(frozen=True)
class AuthenticatedUser:
    """Authenticated session principal with explicit expiration."""

    user_id: str
    username: str
    role: str
    expires_at: str = ""

    def is_expired(self) -> bool:
        if not self.expires_at:
            return False
        return datetime.now(timezone.utc) > datetime.fromisoformat(self.expires_at)


class AuthorizationError(PermissionError):
    """Raised when a user lacks backend permission or session is expired."""


class RateLimitError(RuntimeError):
    """Raised when login attempts exceed the configured rate limit."""


class AuthService:
    """Manages salted password authentication, session TTL, rate limiting, and backend RBAC."""

    def __init__(
        self,
        db: DatabaseManager,
        *,
        session_ttl_seconds: int = 1800,
        max_login_attempts: int = 5,
        lockout_seconds: int = 60,
    ) -> None:
        self.db = db
        self.session_ttl_seconds = session_ttl_seconds
        self.max_login_attempts = max_login_attempts
        self.lockout_seconds = lockout_seconds
        self._failed_attempts: dict[str, list[float]] = defaultdict(list)
        self._bootstrap_from_env()

    def _bootstrap_from_env(self) -> None:
        """Optionally bootstrap initial users from environment variables (never hardcoded)."""
        if self.db.list_users():
            return
        env_mappings = (
            ("FLOWSHIELD_ADMIN_PASSWORD", "admin", "Admin"),
            ("FLOWSHIELD_OPERATOR_PASSWORD", "operator", "Operator"),
            ("FLOWSHIELD_APPROVER_PASSWORD", "approver", "Approver"),
        )
        for env_key, username, role in env_mappings:
            pwd = get_config_value(env_key)
            if pwd:
                self.db.create_user(username=username, password_hash=hash_password(pwd), role=role)
                logger.info("Bootstrapped user '%s' with role '%s' from environment", username, role)

    def create_user(
        self,
        *,
        actor: AuthenticatedUser,
        username: str,
        password: str,
        role: str,
    ) -> str:
        self.authorize(actor, "users:manage")
        if role not in ROLE_PERMISSIONS:
            raise ValueError(f"Unsupported role '{role}'. Must be one of {sorted(ROLE_PERMISSIONS)}")
        uid = self.db.create_user(
            username=username.strip(), password_hash=hash_password(password), role=role
        )
        logger.info("User '%s' (%s) created by '%s'", username.strip(), role, actor.username)
        return uid

    def update_user_role(
        self,
        *,
        actor: AuthenticatedUser,
        username: str,
        new_role: str,
        active: bool = True,
    ) -> bool:
        """Update a user's role; strictly restricted to Admin to prevent role escalation."""
        self.authorize(actor, "users:manage")
        if new_role not in ROLE_PERMISSIONS:
            raise ValueError(f"Unsupported role '{new_role}'")
        updated = self.db.update_user_role(username.strip(), new_role, active=active)
        if updated:
            logger.info("User '%s' role updated to '%s' by '%s'", username.strip(), new_role, actor.username)
        return updated

    def authenticate(self, username: str, password: str) -> AuthenticatedUser | None:
        uname = username.strip()
        now_mono = time.monotonic()
        recent_failures = [
            t for t in self._failed_attempts[uname] if now_mono - t < self.lockout_seconds
        ]
        self._failed_attempts[uname] = recent_failures
        if len(recent_failures) >= self.max_login_attempts:
            logger.warning("Login rate limit exceeded for user '%s'", uname)
            raise RateLimitError(
                f"Too many failed login attempts for '{uname}'. Try again in {self.lockout_seconds}s."
            )

        user_row = self.db.get_user_by_username(uname)
        if not user_row or not user_row["active"] or not verify_password(password, user_row["password_hash"]):
            self._failed_attempts[uname].append(now_mono)
            return None

        self._failed_attempts[uname].clear()
        self.db.update_user_last_login(uname)
        expires_at = (datetime.now(timezone.utc) + timedelta(seconds=self.session_ttl_seconds)).isoformat()
        return AuthenticatedUser(
            user_id=user_row["user_id"],
            username=user_row["username"],
            role=user_row["role"],
            expires_at=expires_at,
        )

    @staticmethod
    def has_permission(user: AuthenticatedUser | None, permission: str) -> bool:
        if user is None or user.is_expired():
            return False
        return permission in ROLE_PERMISSIONS.get(user.role, frozenset())

    def authorize(
        self,
        user: AuthenticatedUser | None,
        permission: str,
        *,
        workflow_id: str | None = None,
    ) -> None:
        if user is not None and user.is_expired():
            raise AuthorizationError("Session has expired. Please sign in again.")
        if not self.has_permission(user, permission):
            actor_name = user.username if user else "anonymous"
            role_name = user.role if user else "NONE"
            if workflow_id and self.db.get_workflow(workflow_id):
                self.db.record_audit_event(
                    workflow_id=workflow_id,
                    event_type="UNAUTHORIZED_ACCESS_BLOCKED",
                    actor=actor_name,
                    summary=f"Blocked unauthorized action '{permission}' for role '{role_name}'",
                    details={"permission": permission, "role": role_name},
                )
            raise AuthorizationError(
                f"Role '{role_name}' is not authorized to perform '{permission}'."
            )
