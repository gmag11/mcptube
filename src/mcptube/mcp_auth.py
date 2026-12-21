"""FastMCP authentication providers: OIDC-backed OAuth and personal access tokens."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from fastmcp.server.auth import AccessToken, MultiAuth, TokenVerifier
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from starlette.concurrency import run_in_threadpool

from mcptube.auth import get_auth_store, validate_auth_config
from mcptube.auth_store import API_TOKEN_PREFIX, AuthStore
from mcptube.config import Settings, settings

logger = logging.getLogger(__name__)


def _scopes(config: Settings) -> list[str]:
    return [scope for scope in config.oidc_scopes.split() if scope]


class PersonalAccessTokenVerifier(TokenVerifier):
    """Validate MCPTube personal access tokens for the MCP endpoint."""

    def __init__(
        self,
        store: AuthStore,
        config: Settings,
        *,
        required_scopes: list[str] | None = None,
    ) -> None:
        super().__init__(
            base_url=config.public_origin(),
            resource_base_url=config.public_origin(),
            required_scopes=required_scopes or [],
        )
        self.store = store
        self.config = config

    async def verify_token(self, token: str) -> AccessToken | None:
        if not token or not token.startswith(API_TOKEN_PREFIX):
            return None
        user = await run_in_threadpool(self.store.verify_api_token, token)
        if user is None or not user.is_active:
            return None
        return AccessToken(
            token=token,
            client_id=f"user:{user.id}",
            scopes=self.required_scopes or [],
            claims={
                "local_user_id": user.id,
                "local_username": user.username,
                "auth_type": "token",
            },
        )


class LinkedOIDCProxy(OIDCProxy):
    """OIDC proxy that only authorizes OIDC identities linked to active local users."""

    def __init__(
        self,
        *,
        store: AuthStore,
        provider_key: str,
        **kwargs: Any,
    ) -> None:
        self.store = store
        self.provider_key = provider_key
        super().__init__(**kwargs)

    async def verify_token(self, token: str) -> AccessToken | None:
        result = await super().verify_token(token)
        if result is None:
            return None
        claims = result.claims or {}
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            return None
        user = await run_in_threadpool(
            self.store.get_linked_user, self.provider_key, subject
        )
        if user is None or not user.is_active:
            return None
        enriched = dict(claims)
        enriched["local_user_id"] = user.id
        enriched["local_username"] = user.username
        enriched["auth_type"] = "oidc"
        return result.model_copy(update={"claims": enriched})


def build_auth_provider(
    config: Settings | None = None,
    *,
    client_storage: Any | None = None,
) -> Any | None:
    """Build the FastMCP auth provider, or None when auth is disabled."""
    cfg = config or settings
    validate_auth_config(cfg)
    if not cfg.auth_enabled:
        return None

    store = get_auth_store(cfg)
    scopes = _scopes(cfg) if cfg.oidc_configured else []
    token_verifier = PersonalAccessTokenVerifier(
        store,
        cfg,
        required_scopes=scopes,
    )

    if not cfg.oidc_configured:
        return MultiAuth(
            verifiers=[token_verifier],
            base_url=cfg.public_origin(),
            resource_base_url=cfg.public_origin(),
        )

    assert cfg.oidc_issuer_url and cfg.oidc_client_id and cfg.oidc_client_secret
    assert cfg.public_origin()
    issuer = cfg.oidc_issuer_url.rstrip("/")
    try:
        oidc_proxy = LinkedOIDCProxy(
            store=store,
            provider_key=issuer,
            config_url=f"{issuer}/.well-known/openid-configuration",
            client_id=cfg.oidc_client_id,
            client_secret=cfg.oidc_client_secret,
            base_url=cfg.public_origin(),
            resource_base_url=cfg.public_origin(),
            redirect_path=cfg.oidc_mcp_redirect_path,
            verify_id_token=True,
            required_scopes=scopes,
            jwt_signing_key=cfg.auth_session_secret or None,
            client_storage=client_storage,
        )
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(
            f"Could not initialize OIDC provider for MCP: {exc}"
        ) from exc
    return MultiAuth(
        server=oidc_proxy,
        verifiers=[token_verifier],
        base_url=cfg.public_origin(),
        resource_base_url=cfg.public_origin(),
        required_scopes=scopes,
    )


def configure_server_auth(server: Any, config: Settings | None = None) -> Any | None:
    """Attach the configured FastMCP auth provider to a server instance."""
    provider = build_auth_provider(config)
    server.auth = provider
    return provider
