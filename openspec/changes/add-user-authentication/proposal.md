# Proposal

## Why

MCPTube is currently served without authentication, so exposing the dashboard, `/api/*`, or `/mcp` beyond localhost leaves the library and ingestion tools open to anyone who can reach the port. The codebase only contains an auth scaffold (`MCPTUBE_AUTH_*` / `MCPTUBE_OIDC_*`, `AuthProvider`, and `/api/auth/status`) and fail-closed startup when auth is enabled.

The deployment already has an Authentik identity provider and needs a practical mixed model: local username/password accounts must work on their own, an existing local account must be able to link and unlink an Authentik (OIDC) identity, and MCP clients must authenticate using either OAuth or bearer tokens. TLS termination and the public domain are provided externally by the operator's reverse proxy.

## What Changes

- Implement real local user accounts with securely hashed passwords, server-side sessions, login/logout, CSRF protection for cookie-authenticated mutations, and CLI user administration (create user, reset password, list/disable users).
- Make the first created local user an administrator, expose optional local self-registration (configurable and toggleable by an administrator), and allow administrators to disable/enable registration of new users at runtime.
- Allow administrators to disable and re-enable local username/password sign-in at runtime (and via configuration default); OIDC login remains available when configured.
- Implement OIDC Authorization Code + PKCE login against Authentik (or any standards-compliant OIDC provider), with ID token validation, nonce/state checks, and no auto-provisioning of unknown identities.
- Add account linking/unlinking: a signed-in local user can link their account to an OIDC identity; subsequent OIDC logins resolve to that local user. Unlinking revokes that login path while keeping password login. Conflicts (identity already linked elsewhere, or a local user already linked to a different identity) are rejected.
- Enforce authentication on the web dashboard API (`/api/*`) when enabled, keep only minimal public endpoints (`/api/health`, `/api/auth/status`, login/OIDC start/callback), and add a login screen plus an Account view in the dashboard for profile, password change, OIDC link/unlink, active sessions and personal access tokens.
- Add personal access tokens (created/revoked from the dashboard, shown once, stored hashed) usable as `Authorization: Bearer` credentials.
- Protect `/mcp` with FastMCP authentication supporting both OAuth (OIDC-backed, restricted to linked/authorized local users) and bearer personal access tokens, both resolving to the same local user identity and permissions as the dashboard.
- Replace the auth scaffold configuration with a coherent model: master `MCPTUBE_AUTH_ENABLED` switch (default `false`), local auth always available when enabled, OIDC enabled when configured, plus `MCPTUBE_PUBLIC_URL` for externally terminated TLS/proxy deployments. Misconfigured or partially configured auth fails closed at startup.
- Preserve current unauthenticated behavior when `MCPTUBE_AUTH_ENABLED=false` so existing local and LAN usage keeps working until the operator opts in.
- Document Authentik setup (redirect URI, scopes), reverse-proxy expectations (TLS, headers), CLI bootstrap and account linking workflow; add comprehensive tests.

## Capabilities

### New Capabilities

- `local-authentication`: local accounts, password handling, web sessions, CSRF, dashboard/API access enforcement, account self-service, personal access tokens, and CLI user administration.
- `oidc-identity-linking`: OIDC login with Authentik/generic OIDC, identity validation, and explicit link/unlink lifecycle between local users and OIDC identities.
- `mcp-authentication`: OAuth and bearer-token authentication for the MCP endpoint, identity resolution to local accounts, and behavior when auth is disabled, enabled, or misconfigured.

### Modified Capabilities

(None; the previous auth scaffold is not covered by an archived OpenSpec capability.)

## Impact

- **Code**: `src/mcptube/auth.py` (replace scaffold with account/session/OIDC/token subsystem), new auth storage module(s) under `src/mcptube/`, `src/mcptube/config.py`, `src/mcptube/server.py` (FastMCP auth wiring), `src/mcptube/web/routes.py` (auth middleware/endpoints and protection), `src/mcptube/web/static/*` (login screen, account view, logout, token management), `src/mcptube/cli.py` (auth commands), `.env.example`, `README.md`, `pyproject.toml` (explicit HTTP/JWT dependencies if not already declared), and tests.
- **Storage**: new `auth.db` (or equivalent SQLite database) under `MCPTUBE_DATA_DIR` storing users, password hashes, linked OIDC identities, hashed session tokens, hashed personal access tokens, and short-lived OIDC flow state. No plaintext passwords or tokens are persisted.
- **APIs/routes**: new `/api/auth/*`, `/auth/oidc/*` (start/callback), account/linking endpoints, password change, session and token management; existing `/api/*` routes become authenticated when auth is enabled. `/mcp` gains FastMCP OAuth metadata endpoints and bearer token validation.
- **Configuration**: rework scaffold fields into working settings; add `MCPTUBE_PUBLIC_URL`, session lifetime, OIDC display name/redirect path, and token settings. Authentik client credentials live only in `.env`/environment, never in git.
- **Operations**: operator provides DNS and reverse proxy with TLS; MCPTube remains HTTP internally. Auth disabled remains the default until configured and bootstrapped with at least one local user.
