"""Authentication scaffolding.

Authentication and authorization are not enforced yet. The settings in
``mcptube.config`` and the provider interface below prepare the ground for
OIDC (and other providers) without exposing an unauthenticated deployment
when someone enables the feature too early: enabling auth fails closed until
a real provider is implemented.
"""

from __future__ import annotations

from typing import Any, Protocol

from mcptube.config import Settings, settings


class AuthProvider(Protocol):
    """Contract every future authentication backend must implement."""

    name: str

    def is_configured(self) -> bool:
        """Return whether the provider has all settings needed to run."""

    async def authenticate(self, request: Any) -> Any | None:
        """Return an authenticated identity for a request, or None."""

    async def challenge(self, request: Any) -> Any:
        """Return an auth challenge response (for example a login redirect)."""


def get_auth_status(config: Settings | None = None) -> dict[str, Any]:
    """Return a secret-free summary of the authentication configuration."""
    cfg = config or settings
    oidc_configured = all(
        (
            cfg.oidc_issuer_url,
            cfg.oidc_client_id,
            cfg.oidc_client_secret,
        )
    )
    provider = (cfg.auth_provider or "none").lower()
    return {
        "enabled": cfg.auth_enabled,
        "implemented": False,
        "provider": provider,
        "configured": oidc_configured if provider == "oidc" else False,
        "oidc_configured": oidc_configured,
    }


def build_auth_provider(config: Settings | None = None) -> AuthProvider | None:
    """Resolve the configured auth provider.

    Returns ``None`` while authentication is disabled. Enabling it before a
    provider exists raises a clear error instead of silently serving
    unprotected requests. Future OIDC integration should plug into FastMCP's
    ``auth`` parameter (``OIDCProxy`` or a token verifier) and the web API.
    """
    cfg = config or settings
    if not cfg.auth_enabled:
        return None

    provider = (cfg.auth_provider or "none").lower()
    if provider == "oidc":
        if not get_auth_status(cfg)["oidc_configured"]:
            raise RuntimeError(
                "OIDC authentication is enabled but MCPTUBE_OIDC_ISSUER_URL, "
                "MCPTUBE_OIDC_CLIENT_ID and MCPTUBE_OIDC_CLIENT_SECRET are required."
            )
        raise NotImplementedError(
            "OIDC authentication is configured but not implemented yet. "
            "Keep MCPTUBE_AUTH_ENABLED=false until the provider is wired in."
        )

    raise ValueError(f"Unsupported authentication provider: {cfg.auth_provider}")
