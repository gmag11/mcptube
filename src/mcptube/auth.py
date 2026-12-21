"""Authentication service: local accounts, sessions, bearer tokens and OIDC state.

The web dashboard, JSON API and MCP endpoint share one local-user identity model.
OIDC identities are resolved strictly through explicit links stored in ``auth.db``.
"""

from __future__ import annotations

import hmac
import logging
import sqlite3
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, Literal

from starlette.requests import Request

from mcptube.auth_store import (
    SESSION_COOKIE_NAME,
    ApiToken,
    AuthError,
    AuthStore,
    IdentityAlreadyLinkedError,
    IdentityLinkConflictError,
    InvalidPasswordError,
    OidcIdentity,
    Session,
    User,
    UserExistsError,
    UserNotFoundError,
    normalize_username,
    user_public,
    validate_password,
)
from mcptube.config import Settings, settings
from mcptube.oidc import OIDCClient, OIDCError

logger = logging.getLogger(__name__)

LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 60.0
LOGIN_BLOCK_SECONDS = 60.0

_login_failures: dict[str, list[float]] = {}


class TooManyAttemptsError(Exception):
    """Raised when local login attempts are temporarily throttled."""


class RegistrationDisabledError(Exception):
    """Raised when local self-registration is disabled."""


@dataclass(frozen=True)
class AuthContext:
    user: User
    kind: Literal["session", "token"]
    session: Session | None = None

    @property
    def csrf_token(self) -> str | None:
        return self.session.csrf_token if self.session else None

    @property
    def session_hash(self) -> str | None:
        return self.session.token_hash if self.session else None


def get_auth_status(config: Settings | None = None) -> dict[str, Any]:
    """Return a secret-free summary of the authentication configuration."""
    cfg = config or settings
    enabled = bool(cfg.auth_enabled)
    oidc_configured = bool(cfg.oidc_configured)
    oidc_enabled = enabled and oidc_configured
    local_enabled = effective_local_login_enabled(cfg)
    if enabled and oidc_configured:
        provider = "local+oidc"
    elif enabled:
        provider = "local"
    else:
        provider = "none"
    configured = enabled and not cfg.oidc_partially_configured and (
        not oidc_configured or bool(cfg.public_origin())
    )
    return {
        "enabled": enabled,
        "implemented": True,
        "provider": provider,
        "configured": configured,
        "local_enabled": local_enabled,
        "registration_enabled": effective_registration_enabled(cfg),
        "oidc_configured": oidc_configured,
        "oidc_enabled": oidc_enabled,
        "oidc_display_name": cfg.oidc_display_name,
    }


def validate_auth_config(config: Settings | None = None) -> None:
    """Raise a clear error when auth settings are unsafe or incomplete."""
    cfg = config or settings
    cfg.validate_auth()


@lru_cache(maxsize=32)
def _store_for_path(db_path: str) -> AuthStore:
    return AuthStore(db_path)


def get_auth_store(config: Settings | None = None) -> AuthStore:
    """Return the auth store for the configured data directory."""
    cfg = config or settings
    return _store_for_path(str(cfg.data_dir / "auth.db"))


def _effective_bool_setting(config: Settings, key: str, default: bool) -> bool:
    if not config.auth_enabled:
        return False
    try:
        value = get_auth_store(config).get_setting(key)
    except (sqlite3.Error, OSError):
        logger.warning("Could not read auth setting %s; using config default", key)
        return bool(default)
    if value is None:
        return bool(default)
    return value in {"1", "true", "yes", "on"}


def effective_local_login_enabled(config: Settings | None = None) -> bool:
    """Return the effective local username/password sign-in state."""
    cfg = config or settings
    return _effective_bool_setting(cfg, "local_login_enabled", cfg.auth_local_enabled)


def effective_registration_enabled(config: Settings | None = None) -> bool:
    """Return the effective local self-registration state."""
    cfg = config or settings
    if not effective_local_login_enabled(cfg):
        return False
    return _effective_bool_setting(cfg, "registration_enabled", cfg.auth_allow_registration)


def reset_login_throttle() -> None:
    """Clear in-process login failure tracking (used by tests)."""
    _login_failures.clear()


def _throttle_key(config: Settings, username: str, client_key: str) -> str:
    return f"{config.data_dir}|{normalize_username(username)}|{client_key}"


def check_login_allowed(config: Settings, username: str, client_key: str) -> None:
    """Reject login attempts during a temporary lockout window."""
    key = _throttle_key(config, username, client_key)
    now = time.monotonic()
    failures = [stamp for stamp in _login_failures.get(key, []) if now - stamp < LOGIN_WINDOW_SECONDS]
    _login_failures[key] = failures
    if len(failures) >= LOGIN_MAX_FAILURES:
        latest = failures[-1]
        if now - latest < LOGIN_BLOCK_SECONDS:
            raise TooManyAttemptsError("Too many login attempts. Try again later.")
        _login_failures[key] = []


def record_login_failure(config: Settings, username: str, client_key: str) -> None:
    key = _throttle_key(config, username, client_key)
    now = time.monotonic()
    failures = [stamp for stamp in _login_failures.get(key, []) if now - stamp < LOGIN_WINDOW_SECONDS]
    failures.append(now)
    _login_failures[key] = failures


def clear_login_failures(config: Settings, username: str, client_key: str) -> None:
    _login_failures.pop(_throttle_key(config, username, client_key), None)


def sanitize_next_path(value: str | None) -> str:
    """Only allow same-origin absolute paths as post-login destinations."""
    if not value:
        return "/"
    if not isinstance(value, str):
        return "/"
    if not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    if any(char in value for char in ("\r", "\n", "\x00")):
        return "/"
    return value


def cookie_secure(config: Settings, request: Request | None = None) -> bool:
    """Resolve the Secure flag for session cookies."""
    if config.auth_cookie_secure is not None:
        return bool(config.auth_cookie_secure)
    origin = config.public_origin()
    if origin:
        return origin.startswith("https://")
    if request is not None:
        forwarded = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
        if forwarded:
            return forwarded == "https"
        return request.url.scheme == "https"
    return False


def session_cookie_settings(config: Settings, request: Request | None = None) -> dict[str, Any]:
    """Return common attributes for setting/clearing the session cookie."""
    return {
        "key": SESSION_COOKIE_NAME,
        "httponly": True,
        "samesite": "lax",
        "secure": cookie_secure(config, request),
        "path": "/",
    }


def apply_session_cookie(
    response: Any,
    config: Settings,
    raw_token: str,
    *,
    request: Request | None = None,
) -> None:
    response.set_cookie(
        value=raw_token,
        max_age=int(config.auth_session_ttl_hours * 3600),
        **session_cookie_settings(config, request),
    )


def clear_session_cookie(response: Any, config: Settings, request: Request | None = None) -> None:
    response.delete_cookie(**session_cookie_settings(config, request))


class AuthService:
    """High-level auth operations bound to a Settings object."""

    def __init__(self, config: Settings | None = None) -> None:
        self.config = config or settings
        self.store = get_auth_store(self.config)

    # --- Local accounts ---

    def create_user(
        self,
        username: str,
        password: str,
        *,
        display_name: str | None = None,
        email: str | None = None,
    ) -> User:
        return self.store.create_user(
            username, password, display_name=display_name, email=email
        )

    def set_password(self, username: str, password: str) -> User:
        user = self.store.get_user_by_username(username)
        if user is None:
            raise UserNotFoundError(f"User not found: {username}")
        validate_password(password)
        self.store.set_password(user.id, password)
        return user

    def set_active(self, username: str, active: bool) -> User:
        user = self.store.get_user_by_username(username)
        if user is None:
            raise UserNotFoundError(f"User not found: {username}")
        return self.store.set_active(user.id, active)

    def local_login_enabled(self) -> bool:
        if not self.config.auth_enabled:
            return False
        value = self.store.get_setting("local_login_enabled")
        if value is None:
            return bool(self.config.auth_local_enabled)
        return value in {"1", "true", "yes", "on"}

    def registration_enabled(self) -> bool:
        if not self.local_login_enabled():
            return False
        return self.store.get_registration_enabled(self.config.auth_allow_registration)

    def register_user(
        self,
        username: str,
        password: str,
        *,
        display_name: str | None = None,
        email: str | None = None,
    ) -> User:
        if not self.local_login_enabled():
            raise RegistrationDisabledError("Local username and password sign-in is disabled.")
        if not self.registration_enabled():
            raise RegistrationDisabledError("Registration of new users is disabled.")
        return self.store.create_user(
            username, password, display_name=display_name, email=email
        )

    def set_registration_enabled(self, ctx: AuthContext, enabled: bool) -> bool:
        if not ctx.user.is_admin:
            raise PermissionError("Administrator privileges are required.")
        self.store.set_registration_enabled(bool(enabled))
        return bool(enabled)

    def set_local_login_enabled(self, ctx: AuthContext, enabled: bool) -> bool:
        if not ctx.user.is_admin:
            raise PermissionError("Administrator privileges are required.")
        self.store.set_setting("local_login_enabled", "1" if enabled else "0")
        return bool(enabled)

    def authenticate_local(
        self,
        username: str,
        password: str,
        *,
        client_key: str = "local",
    ) -> User | None:
        if not self.local_login_enabled():
            return None
        check_login_allowed(self.config, username, client_key)
        user = self.store.authenticate_local(username, password)
        if user is None:
            record_login_failure(self.config, username, client_key)
            return None
        clear_login_failures(self.config, username, client_key)
        return user

    def create_session(self, user: User) -> str:
        raw_token, _ = self.store.create_session(user.id, self.config.auth_session_ttl_hours)
        return raw_token

    def logout(self, raw_token: str | None) -> None:
        if raw_token:
            self.store.delete_session(raw_token)

    def change_password(
        self,
        ctx: AuthContext,
        current_password: str,
        new_password: str,
    ) -> None:
        record = self.store.get_user_auth_row(ctx.user.username)
        if record is None:
            raise UserNotFoundError("User not found.")
        _, password_hash = record
        from mcptube.auth_store import verify_password

        if not verify_password(current_password, password_hash):
            raise InvalidPasswordError("Current password is incorrect.")
        validate_password(new_password)
        self.store.set_password(
            ctx.user.id,
            new_password,
            keep_session_hash=ctx.session_hash,
        )

    # --- Request resolution ---

    def session_from_token(self, raw_token: str) -> AuthContext | None:
        record = self.store.get_session_user(raw_token)
        if record is None:
            return None
        session, user = record
        return AuthContext(user=user, kind="session", session=session)

    def resolve_request(self, request: Request) -> AuthContext | None:
        if not self.config.auth_enabled:
            return None
        authorization = request.headers.get("authorization") or ""
        if authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
            user = self.store.verify_api_token(token)
            if user is not None:
                return AuthContext(user=user, kind="token")
            return None
        raw_token = request.cookies.get(SESSION_COOKIE_NAME)
        if not raw_token:
            return None
        return self.session_from_token(raw_token)

    def verify_csrf(self, request: Request, ctx: AuthContext) -> bool:
        if ctx.kind != "session" or ctx.session is None:
            return True
        header = request.headers.get("x-csrf-token") or ""
        return bool(header) and hmac.compare_digest(header, ctx.session.csrf_token)

    def user_payload(self, ctx: AuthContext) -> dict[str, Any]:
        identity = None
        if self.config.oidc_configured:
            try:
                provider = OIDCClient(self.config).provider_key
                identity = self.store.get_user_identity(ctx.user.id, provider)
            except (OIDCError, ValueError):  # pragma: no cover - configuration guard
                identity = None
        payload = user_public(ctx.user, identity=identity)
        payload["auth_methods"] = ["password"] + (["oidc"] if identity else [])
        return payload

    # --- Tokens ---

    def create_token(
        self,
        user_id: int,
        name: str,
        *,
        expires_in_days: int | None = None,
    ) -> tuple[str, ApiToken]:
        expires_at = None
        if expires_in_days is not None:
            if expires_in_days <= 0 or expires_in_days > 3650:
                raise ValueError("Token expiry must be between 1 and 3650 days.")
            expires_at = datetime.now(UTC) + timedelta(days=expires_in_days)
        return self.store.create_api_token(user_id, name, expires_at=expires_at)

    def list_tokens(self, user_id: int) -> list[ApiToken]:
        return self.store.list_api_tokens(user_id)

    def revoke_token(self, user_id: int, token_id: int) -> bool:
        return self.store.revoke_api_token(user_id, token_id)

    def unlink_oidc(self, ctx: AuthContext, provider: str) -> dict[str, bool]:
        unlinked = self.store.unlink_oidc_identity(ctx.user.id, provider)
        auto_enabled_local_login = False
        if unlinked and ctx.user.is_admin and not self.local_login_enabled():
            self.store.set_setting("local_login_enabled", "1")
            auto_enabled_local_login = True
        return {
            "unlinked": unlinked,
            "auto_enabled_local_login": auto_enabled_local_login,
        }

    def client_key(self, request: Request) -> str:
        forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        if forwarded:
            return forwarded
        if request.client:
            return request.client.host
        return "unknown"


__all__ = [
    "AuthContext",
    "AuthError",
    "AuthService",
    "IdentityAlreadyLinkedError",
    "IdentityLinkConflictError",
    "InvalidPasswordError",
    "OidcIdentity",
    "RegistrationDisabledError",
    "Session",
    "TooManyAttemptsError",
    "User",
    "UserExistsError",
    "UserNotFoundError",
    "apply_session_cookie",
    "check_login_allowed",
    "clear_login_failures",
    "clear_session_cookie",
    "cookie_secure",
    "effective_local_login_enabled",
    "effective_registration_enabled",
    "get_auth_status",
    "get_auth_store",
    "record_login_failure",
    "reset_login_throttle",
    "sanitize_next_path",
    "validate_auth_config",
    "validate_password",
]
