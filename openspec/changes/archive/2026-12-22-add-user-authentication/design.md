# Design

## Context

- MCPTube is a FastMCP 3.4.16 app serving MCP at `/mcp` and the dashboard/API at `/`, `/static/*`, `/api/*` through `mcp.custom_route(...)` (`src/mcptube/web/routes.py`, `src/mcptube/server.py`).
- Current auth is only a scaffold: `src/mcptube/auth.py` exposes `AuthProvider`, `get_auth_status()` and `build_auth_provider()`, with `MCPTUBE_AUTH_*` / `MCPTUBE_OIDC_*` settings. Enabling auth raises instead of serving unprotected traffic.
- Deployment target: single-user/small-team self-hosted instance; Authentik provides OIDC; an operator-managed reverse proxy terminates TLS and publishes the domain. The application still listens on plain HTTP inside the LAN.
- Existing data lives in `mcptube.db`, `wiki.db`, `embeddings.db` under `MCPTUBE_DATA_DIR`. Auth data is security-sensitive and best kept in a separate `auth.db` so backups/rotation are independent and wiki/embedding maintenance never touches credentials.
- The dashboard is vanilla HTML/CSS/JS with hash routing and JSON API calls (`src/mcptube/web/static/app.js`); the account UI must fit that stack without a build step.

## Goals / Non-Goals

**Goals:**

- Provide working local username/password authentication and server-side sessions for dashboard and API.
- Integrate Authentik via standard OIDC (Authorization Code + PKCE, nonce/state, ID token validation via JWKS).
- Support explicit linking and unlinking of a local account to an OIDC identity, with clear conflict rules and safe failure modes.
- Authenticate `/mcp` with both OAuth (OIDC-backed) and personal access tokens (bearer), resolving to the same local user used by the dashboard.
- Work correctly behind an external TLS-terminating reverse proxy using explicit public URL configuration.
- Keep `MCPTUBE_AUTH_ENABLED=false` fully backward compatible and fail closed on incomplete/unsafe auth configuration.

**Non-Goals:**

- No OIDC auto-provisioning or open OIDC sign-up; OIDC identities must be explicitly linked. Local self-registration is available through a configurable/administrator-toggleable switch (first created user becomes administrator).
- No full RBAC/permission matrix or multi-tenant isolation; authenticated local users share the existing workspace capabilities. Admin-only distinctions are limited to user administration via CLI/self account management unless a concrete need appears.
- No built-in TLS termination, DNS, reverse-proxy configuration, or authentik blueprint automation.
- No SAML/LDAP/passkey/2FA implementation; OIDC and local passwords only.
- No storing Authentik client secrets in `auth.db`, logs, or frontend.

## Decisions

### Configuration model

Replace the scaffold with an explicit, combined model:

- `MCPTUBE_AUTH_ENABLED` (default `false`): master switch; when false the current unauthenticated behavior and UI remain unchanged.
- `MCPTUBE_PUBLIC_URL` (e.g. `https://mcptube.example.com`): externally reachable origin used to build OIDC redirect URIs, MCP OAuth metadata/`base_url`, and cookie `Secure` decisions. Required when auth is enabled and OIDC is configured; recommended for all authenticated deployments behind a proxy.
- Local password authentication is available when auth is enabled unless disabled. Password management and user creation happen through CLI, admin UI tools, and optional local self-registration. The first local user created (via CLI or registration) is flagged `is_admin`. Effective registration and local-sign-in state are stored in `auth.db` settings with `MCPTUBE_AUTH_ALLOW_REGISTRATION` and `MCPTUBE_AUTH_LOCAL_ENABLED` as initial/default values (both default true); authenticated admins can toggle them at runtime from the Account/Admin view. When registration is disabled (or local sign-in is disabled), the public registration endpoint rejects requests and the login UI hides the registration form. When local sign-in is disabled, the password login endpoint rejects attempts, the login UI hides the local form and relies on OIDC, and password change UI is hidden; existing sessions keep working until expiry/logout, and CLI commands remain available to re-enable local sign-in as break-glass.
- OIDC is considered enabled when issuer URL, client ID and client secret are all present; partial configuration is a startup error. Optional settings: `MCPTUBE_OIDC_DISPLAY_NAME` (default `Authentik`/`OIDC` label in UI), `MCPTUBE_OIDC_SCOPES` (`openid profile email`), `MCPTUBE_OIDC_REDIRECT_PATH` (`/auth/callback`).
- Session/token settings: `MCPTUBE_AUTH_SESSION_TTL_HOURS` (default e.g. 168), `MCPTUBE_AUTH_COOKIE_SECURE` optional override (default derived from `MCPTUBE_PUBLIC_URL` scheme, `https` → Secure).
- Remove/replace `MCPTUBE_AUTH_PROVIDER` scaffold semantics since local + OIDC coexist; update `.env.example` and docs accordingly.

Enabling auth with no usable login path (e.g. OIDC partially configured, or no local users exist and OIDC disabled) fails closed with an actionable startup error or clear warning/first-admin guidance. At minimum, partially configured OIDC or missing `MCPTUBE_PUBLIC_URL` when OIDC is used never starts in an unprotected state.

### Credential and token storage

New `auth.db` SQLite database under `MCPTUBE_DATA_DIR` with tables:

- `users`: id, normalized unique username, display name, optional email, password hash + parameters, disabled flag, `is_admin` flag, timestamps. The first user created is automatically an administrator.
- `auth_settings`: key/value settings (including persistent `registration_enabled` and `local_login_enabled` overrides) with timestamps.
- `oidc_identities`: user_id, issuer/provider key, subject, email/username snapshot, linked_at; unique `(provider, subject)` and unique `(user_id, provider)` (one OIDC identity per provider per local user; allows future providers).
- `sessions`: hashed session token (primary key), user_id, CSRF token/secret material, created_at, expires_at, last_seen_at, user agent/IP optional; logout/expiry deletes rows.
- `api_tokens`: id, user_id, name, public token prefix, hashed token, created_at, last_used_at, expires_at optional, revoked_at optional.
- `oidc_login_states`: hashed state, nonce, PKCE verifier (encrypted or short-lived), mode (`login` or `link`), link_user_id for link flow, safe post-login path, created_at/expires_at; single-use and cleaned up regularly.

Security choices:

- Passwords hashed with a memory-hard KDF. Prefer stdlib `hashlib.scrypt` with per-user random salt and calibrated parameters (avoids adding a native dependency), stored in a versioned format so parameters can be upgraded. Verify with constant-time comparison; rehash on successful login when parameters change.
- Session and PAT secrets are high-entropy random tokens delivered once; only SHA-256 hashes are stored. Cookie carries the raw session token; PAT shows the raw value once and stores a recognizable prefix for display/revocation.
- No secrets in logs, API responses, or GET URLs.

### Web sessions and CSRF

- Cookie name e.g. `mcptube_session`; flags `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` when public URL is HTTPS (or explicit override); no `Domain` attribute. Sessions use idle/absolute expiry and are revocable (logout, password change revokes other sessions, user disable revokes all).
- Auth middleware sits in front of existing dashboard API routes when auth is enabled (rather than relying on each route to check):
  - Public: `/api/health`, `/api/auth/status`, `/api/auth/login`, `/api/auth/logout` (logout still requires CSRF/session if present), `/api/auth/oidc/*` (or `/auth/oidc/*` start/callback), static assets and app shell HTML needed to render login.
  - Protected: all other `/api/*` routes (including frames/images and reports) require a valid session cookie or valid bearer PAT when bearer is accepted for API routes.
- Cookie-authenticated mutations (`POST`, `PUT`, `PATCH`, `DELETE`) require a CSRF token (custom header `X-CSRF-Token` validated against the session); JSON-only requests plus `SameSite=Lax` further reduce risk. Bearer-authenticated requests are exempt from CSRF because browsers do not automatically attach the header.
- Login attempts get basic in-process throttling/backoff per username/IP to slow brute force; failures return generic invalid-credentials errors without account enumeration. Disabled users are denied.

### OIDC login and identity linking

- Use Authorization Code + PKCE (S256) even for a confidential client. Discover endpoints/JWKS from `MCPTUBE_OIDC_ISSUER_URL/.well-known/openid-configuration`; validate ID token signature (JWKS), `iss`, `aud`, `exp`/`iat`, and `nonce`; require `sub`. Use `httpx` (already a transitive dependency, declare explicitly) and an explicit JWT/JWKS library (e.g. `PyJWT[crypto]`/existing `joserfc`, declared in `pyproject.toml`).
- Redirect URI registered in Authentik: `<MCPTUBE_PUBLIC_URL><MCPTUBE_OIDC_REDIRECT_PATH>` (default `/auth/callback`). Authentik provider: confidential OAuth2/OIDC client, authorization code grant, scopes `openid profile email`.
- Flow modes:
  - **Login**: start stores state/nonce/PKCE, redirects to IdP; callback resolves `(provider, sub)` in `oidc_identities`. If linked to an enabled user, create session and redirect to safe local `next` path (default `/`). If unlinked, deny login with a clear "identity not linked" message and instructions to sign in locally and link it from Account; do not auto-create users.
  - **Link**: must be started from an authenticated local session (`GET/POST` start endpoint with CSRF when applicable, or a link endpoint that requires session). State records `mode=link` and the local user id. Callback exchanges code and validates identity, then inserts `oidc_identities` for that user. Reject if the same `(provider, sub)` is already linked to another user, or if the local user already has a different linked identity for that provider (user must unlink first). Linking the same identity again is idempotent.
  - **Unlink**: authenticated account endpoint (CSRF-protected) deletes the user's OIDC identity row. Password remains available, so the local account is never locked out by unlinking. When the unlinking user is an administrator and local password sign-in is disabled, unlinking automatically re-enables local password sign-in (persisted `local_login_enabled=1`) to avoid administrator lockout; non-admin unlinks do not change the global setting, and the UI warns when local sign-in is disabled. Show confirmation in UI.
- Identity links are keyed by `issuer`/provider identity + immutable `sub`, not email; email is display metadata only.
- On logout, delete session; optionally also clear IdP session? Not required; local session logout is enough and IdP logout can remain out of scope.

### Personal access tokens

- Created from Account UI with a required label and optional expiry; raw token returned once. Stored hashed with prefix, last-used timestamp updated on validation; list shows metadata only; revoke deletes/marks revoked.
- Accepted as `Authorization: Bearer <token>` for `/mcp` and optionally API routes (same identity/permissions as the owning user; disabled/revoked user invalidates tokens).
- Token format includes a recognizable prefix (e.g. `mcpt_pat_<random>`) for secret scanning; constant-time hash lookup.
- No scope granularity in this change (documented non-goal); read-only tokens could be added later if needed. Keep token required to belong to enabled user.

### MCP authentication (OAuth + bearer token)

FastMCP 3.4.16 supports auth providers (`OIDCProxy` for proxying upstream OIDC, `TokenVerifier`, `MultiAuth`) passed to `FastMCP(..., auth=...)` / run configuration. Server construction currently creates `mcp = FastMCP(...)` at import time; auth must be assembled from settings once per server start and custom routes must still register.

- **OAuth**: configure FastMCP OIDC proxy/provider against Authentik (public `base_url` = `MCPTUBE_PUBLIC_URL`, upstream issuer/credentials from settings) so MCP clients discover OAuth metadata, perform browser login, and obtain tokens. Authorization must require the OIDC subject to resolve to an enabled local user via a linked `oidc_identities` row (no unlinked/unknown Authentik users allowed). Implementation may wrap/customize the FastMCP auth provider or validate issued token claims/sub against the local link table; exact API wired in code. If wiring `OIDCProxy` cannot enforce linked-user mapping cleanly, use a custom provider/token verifier that delegates upstream token validation and applies the local link check.
- **Bearer token**: register a custom `TokenVerifier` for PATs returning a FastMCP `AccessToken` (client_id/subject = local user id/username, scopes sufficient for existing tools) and reject revoked/expired tokens/disabled users. Combine with OIDC provider via `MultiAuth` or equivalent so clients can use either.
- When auth is enabled, all `/mcp` requests require authentication (401 + `WWW-Authenticate`/metadata as FastMCP expects). When disabled, `/mcp` remains open as today.
- Same identity source for both: dashboard sessions and MCP tokens map to local user records; disabling a user blocks future requests and revokes sessions/tokens.

### Reverse proxy and public URL

- The operator provides TLS/domain proxy; MCPTube does not terminate TLS. Configure `MCPTUBE_PUBLIC_URL` so OIDC redirect URIs, cookie `Secure`, and MCP OAuth resource metadata advertise the external HTTPS origin regardless of internal HTTP request scheme.
- Proxy must forward `/`, `/api/*`, `/static/*`, `/auth/*`, and `/mcp` (plus FastMCP OAuth metadata paths) to the backend without stripping `Authorization`, `Cookie`, `Set-Cookie`, `Location`, or `Host` incorrectly; document example requirements. Rely on explicit `MCPTUBE_PUBLIC_URL` rather than trusting arbitrary `X-Forwarded-*` headers for security decisions.
- If OIDC is used, `MCPTUBE_PUBLIC_URL` must be `https://...` or explicitly configured; avoid insecure cookie flags in production.

### UI integration

- On load, the SPA queries `/api/auth/status` (already present) and `/api/auth/me`. The status includes effective `registration_enabled`; login view offers a local account creation form when enabled, and the Account view shows an administrator section to toggle registration for admins.
- If auth is enabled and unauthenticated: render a login view (not app data) with username/password form and (when OIDC configured) an "Continue with Authentik" button; show generic errors and OIDC link-required guidance. No mock content behind the gate.
- Account view (accessible from sidebar/user menu, route `#/account`): profile info, linked OIDC identity + Link/Unlink actions, change password form, active session/logout, personal access tokens list/create (show-once dialog)/revoke.
- Update sidebar/menu labels from "No authentication" to actual user info; logout control. When auth is disabled keep current "Local workspace / No authentication" display.
- All mutations send `X-CSRF-Token`; API client handles 401 by switching to login view.

### CLI administration

Add `mcptube auth` subgroup:

- `create-user <username>` (interactive password prompt with confirmation; no password flag to avoid shell history), `set-password <username>`, `list-users`, `disable-user <username>` / `enable-user <username>` (optional delete with confirmation).
- `create-token <username> [--name ...]` for automation/bootstrap (raw token printed once).
- Commands open `auth.db` under `MCPTUBE_DATA_DIR`; no auth required locally; refuse duplicate usernames case-insensitively. Password minimum length validated. The first created user is shown as admin; `list-users` displays admin status.
- Account bootstrap documented: create first user via CLI before enabling auth (or OIDC linking flow requires a local account anyway).

### Failure modes and compatibility

- Auth disabled: no middleware gating, `/api/auth/status` reports disabled/unimplemented false and current behavior/tests unchanged; `/mcp` open.
- Auth enabled but invalid config (partial OIDC, missing public URL for OIDC, unknown provider settings): startup error rather than unprotected startup.
- OIDC provider unavailable: local password login still works; OIDC start/callback returns a clear temporary error and logs details without secrets.
- Database errors: authentication fails closed (401/503) rather than allowing access.

## Risks / Trade-offs

- [Account lockout after enabling auth] → Document creating first local user and OIDC link before enabling; local passwords remain as break-glass; CLI password reset.
- [OAuth MCP integration complexity / FastMCP API mismatch] → Prototype OIDCProxy + custom PAT verifier early; fallback to controlled custom TokenVerifier/auth provider while keeping standard MCP OAuth metadata. Add integration tests against a fake OIDC issuer.
- [Reverse proxy TLS/scheme mistakes] → Explicit `MCPTUBE_PUBLIC_URL`, documented proxy requirements, startup validation, tests for `Secure` cookie and OAuth URLs.
- [CSRF/session leakage] → HttpOnly/SameSite cookies, CSRF header checks, hashed server-side tokens, short-lived OIDC state, no tokens in URLs/logs.
- [OIDC account takeover via email matching] → Link strictly by explicit authenticated flow and immutable `sub`; never auto-link by email.
- [PAT leakage] → Show once, store hash, prefix identification, expiry/revoke, last-used metadata; advise HTTPS-only proxy.
- [Dependency additions] → Declare `httpx` and JWT verification library explicitly; avoid native password-hashing dependencies by using stdlib scrypt.
- [Migration from scaffold env vars] → Scaffold was not functional; remove/replace `MCPTUBE_AUTH_PROVIDER` docs and update `.env.example`; default disabled prevents breaking existing deployments.

## Migration Plan

1. Ship code with `MCPTUBE_AUTH_ENABLED=false` default; existing deployments behave unchanged.
2. Operator creates first local account with `mcptube auth create-user`, optionally creates PATs.
3. Operator configures Authentik client (redirect URI `<public_url>/auth/callback`, scopes `openid profile email`), sets OIDC env vars and `MCPTUBE_PUBLIC_URL`, then sets `MCPTUBE_AUTH_ENABLED=true` and restarts.
4. Before/after enablement, sign in locally and link the OIDC identity from Account; then OIDC login and MCP OAuth resolve to that local user.
5. Rollback: set `MCPTUBE_AUTH_ENABLED=false` and restart; `auth.db` can remain for re-enable, or be backed up/removed to reset accounts and tokens.
