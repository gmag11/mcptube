"""Minimal OIDC Authorization Code + PKCE client used by the web login flow."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import jwt as pyjwt
from jwt import PyJWK

from mcptube.config import Settings


class OIDCError(Exception):
    """Raised for OIDC discovery, token exchange or ID token validation errors."""


@dataclass(frozen=True)
class OIDCIdentity:
    provider: str
    subject: str
    email: str | None
    username: str | None


@dataclass
class _CacheEntry:
    value: Any
    expires_at: float


class OIDCClient:
    """OIDC client bound to one provider configuration."""

    DISCOVERY_TTL_SECONDS = 300
    JWKS_TTL_SECONDS = 300
    HTTP_TIMEOUT_SECONDS = 10

    def __init__(self, config: Settings) -> None:
        if not (config.oidc_issuer_url and config.oidc_client_id and config.oidc_client_secret):
            raise OIDCError("OIDC is not configured.")
        self.issuer = config.oidc_issuer_url.rstrip("/")
        self.client_id = config.oidc_client_id
        self.client_secret = config.oidc_client_secret
        self.scopes = config.oidc_scopes
        self._discovery: _CacheEntry | None = None
        self._jwks: _CacheEntry | None = None

    @property
    def provider_key(self) -> str:
        """Stable provider identifier used to store linked identities."""
        return self.issuer

    def redirect_uri(self, config: Settings) -> str:
        origin = config.public_origin()
        if not origin:
            raise OIDCError("MCPTUBE_PUBLIC_URL is required for OIDC redirects.")
        return f"{origin}{config.oidc_redirect_path}"

    async def _get_json(self, url: str) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=self.HTTP_TIMEOUT_SECONDS) as client:
                response = await client.get(url, headers={"Accept": "application/json"})
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError(f"Could not reach OIDC provider metadata: {exc}") from exc
        if not isinstance(data, dict):
            raise OIDCError("OIDC provider returned invalid metadata.")
        return data

    async def get_discovery(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._discovery and self._discovery.expires_at > now:
            return self._discovery.value
        discovery_url = f"{self.issuer}/.well-known/openid-configuration"
        data = await self._get_json(discovery_url)
        for key in ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not data.get(key):
                raise OIDCError(f"OIDC discovery document is missing '{key}'.")
        self._discovery = _CacheEntry(data, now + self.DISCOVERY_TTL_SECONDS)
        return data

    async def get_jwks(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._jwks and self._jwks.expires_at > now:
            return self._jwks.value
        discovery = await self.get_discovery()
        data = await self._get_json(str(discovery["jwks_uri"]))
        if not isinstance(data.get("keys"), list):
            raise OIDCError("OIDC JWKS document is missing keys.")
        self._jwks = _CacheEntry(data, now + self.JWKS_TTL_SECONDS)
        return data

    async def build_authorization_url(
        self,
        *,
        config: Settings,
        state: str,
        nonce: str,
        code_verifier: str,
    ) -> str:
        discovery = await self.get_discovery()
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode("ascii")).digest()
        ).decode("ascii").rstrip("=")
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri(config),
            "scope": self.scopes,
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        endpoint = str(discovery["authorization_endpoint"])
        parts = urlsplit(endpoint)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        query.update(params)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))

    async def exchange_code(
        self,
        *,
        config: Settings,
        code: str,
        code_verifier: str,
    ) -> dict[str, Any]:
        discovery = await self.get_discovery()
        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self.redirect_uri(config),
            "code_verifier": code_verifier,
        }
        try:
            async with httpx.AsyncClient(timeout=self.HTTP_TIMEOUT_SECONDS) as client:
                response = await client.post(
                    str(discovery["token_endpoint"]),
                    data=payload,
                    auth=(self.client_id, self.client_secret),
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OIDCError(f"OIDC token exchange failed: {exc}") from exc
        if not isinstance(data, dict) or not data.get("id_token"):
            raise OIDCError("OIDC token response did not include an id_token.")
        return data

    async def verify_id_token(self, id_token: str, *, expected_nonce: str) -> dict[str, Any]:
        discovery = await self.get_discovery()
        jwks = await self.get_jwks()
        try:
            header = pyjwt.get_unverified_header(id_token)
        except pyjwt.PyJWTError as exc:
            raise OIDCError("Invalid ID token header.") from exc
        alg = header.get("alg")
        if not isinstance(alg, str) or alg.lower() == "none" or alg.startswith("HS"):
            raise OIDCError("Unsupported ID token signing algorithm.")
        kid = header.get("kid")
        candidates = jwks.get("keys", [])
        if kid is not None:
            candidates = [key for key in candidates if key.get("kid") == kid]
        if not candidates:
            # Refresh JWKS once on unknown key id.
            self._jwks = None
            jwks = await self.get_jwks()
            candidates = jwks.get("keys", [])
            if kid is not None:
                candidates = [key for key in candidates if key.get("kid") == kid]
        if not candidates:
            raise OIDCError("No matching JWKS key for ID token.")
        last_error: Exception | None = None
        claims: dict[str, Any] | None = None
        for jwk in candidates:
            try:
                key = PyJWK(jwk).key
                claims = pyjwt.decode(
                    id_token,
                    key,
                    algorithms=[alg],
                    audience=self.client_id,
                    issuer=str(discovery["issuer"]),
                    options={"require": ["exp", "iss", "aud", "sub"]},
                    leeway=30,
                )
                break
            except (pyjwt.PyJWTError, ValueError) as exc:
                last_error = exc
        if claims is None:
            raise OIDCError(f"ID token validation failed: {last_error}") from None
        nonce = claims.get("nonce")
        if not isinstance(nonce, str) or not secrets.compare_digest(nonce, expected_nonce):
            raise OIDCError("ID token nonce mismatch.")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise OIDCError("ID token is missing a subject.")
        return claims

    def identity_from_claims(self, claims: dict[str, Any]) -> OIDCIdentity:
        username = claims.get("preferred_username") or claims.get("name")
        email = claims.get("email")
        return OIDCIdentity(
            provider=self.provider_key,
            subject=str(claims["sub"]),
            email=str(email) if isinstance(email, str) and email else None,
            username=str(username) if isinstance(username, str) and username else None,
        )
