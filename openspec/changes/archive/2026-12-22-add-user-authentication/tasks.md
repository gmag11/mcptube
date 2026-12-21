# Tasks

## 1. Configuration and dependencies

- [x] 1.1 Update `src/mcptube/config.py` settings for the combined auth model (`auth_enabled`, `public_url`, session TTL/cookie settings, OIDC display name/redirect path, removal/replacement of scaffold `auth_provider`) and implement fail-closed validation for partial OIDC config or missing public URL
- [x] 1.2 Declare explicit runtime dependencies for auth in `pyproject.toml` (HTTP client and JWT/JWKS verification) and verify install/tests work in the project venv and wheel build includes new modules
- [x] 1.3 Update `.env.example` with commented examples for local+OIDC behind a reverse proxy and verify no secrets or real domain values are committed
- [x] 1.4 Add configuration validation tests covering disabled default, complete OIDC config, partial OIDC failure, and missing public URL failure

## 2. Auth persistence and credential primitives

- [x] 2.1 Create the `auth.db` storage layer under `MCPTUBE_DATA_DIR` with tables for users, OIDC identities, sessions, API tokens and OIDC login states plus schema initialization/migration
- [x] 2.2 Implement password hashing/verification with per-user salts, versioned parameters, constant-time comparison and rehash-on-login; add unit tests for verification, wrong password and format/parameter handling
- [x] 2.3 Implement random session and personal access token generation, SHA-256 hashed storage, prefix display, expiry/revocation and last-used updates; add tests that raw tokens are never stored
- [x] 2.4 Implement atomic identity link operations (link, idempotent relink, conflict detection, unlink) with uniqueness constraints and tests for race/conflict cases

## 3. Local accounts, sessions and CLI

- [x] 3.1 Implement local user management commands under `mcptube auth` (`create-user`, `set-password`, `list-users`, `disable-user`, `enable-user`, `create-token`) using interactive password prompts without password CLI flags
- [x] 3.2 Implement login/me/logout/change-password endpoints with generic credential errors, disabled-user rejection, login throttling/backoff, session expiry, and session invalidation on password change/reset
- [x] 3.3 Implement session cookie handling with `HttpOnly`, `SameSite=Lax`, Secure derived from public URL (or override), and include CSRF token in authenticated session/me responses
- [x] 3.4 Implement authentication middleware for `/api/*` protecting all routes except health/auth-status/login and OIDC routes, including CSRF checks for cookie-authenticated mutations and bearer token authentication
- [x] 3.5 Add tests for protected vs public routes, CSRF rejection/acceptance, session expiry/logout, disabled users, password change session behavior, and auth-disabled backward compatibility

## 4. OIDC and identity linking

- [x] 4.1 Implement OIDC discovery/JWKS client with Authorization Code + PKCE (S256), single-use state/nonce storage, redirect URI construction from `MCPTUBE_PUBLIC_URL` and callback validation
- [x] 4.2 Implement ID token verification (signature via JWKS, issuer, audience, expiry, nonce, required subject) and map claims safely to provider/sub/display metadata
- [x] 4.3 Implement OIDC login start/callback flow resolving linked identities to enabled local users and rejecting unlinked identities with clear guidance (no auto-provisioning)
- [x] 4.4 Implement authenticated link flow (start requires session, callback binds provider/sub to current local user) and unlink endpoint with CSRF, conflict handling and idempotent relinking
- [x] 4.5 Add unit/integration tests using a fake OIDC issuer for successful login, invalid state/nonce/signature/audience/expiry, unlinked denial, provider outage, link success/conflict/regression, unlink behavior and email-claim non-matching

## 5. Personal access tokens and account UI

- [x] 5.1 Implement token list/create/revoke API endpoints scoped to the authenticated user with show-once raw secret, optional expiry, safe metadata and CSRF enforcement
- [x] 5.2 Add login view to the dashboard SPA (username/password form, OIDC button when configured, error/guidance states) gated by `/api/auth/status` and `/api/auth/me`, keeping auth-disabled UI unchanged
- [x] 5.3 Add Account view route with profile, password change, OIDC linked identity with link/unlink actions, logout, and personal access token create/list/revoke dialogs backed by real APIs
- [x] 5.4 Update the SPA API client to send CSRF tokens on mutations, handle 401 by returning to login, and update sidebar/account menu identity labels and logout action
- [x] 5.5 Verify login, account linking, token creation/revocation and logout flows in a browser smoke test (desktop and mobile viewport) and run `node --check` on `app.js`

## 6. MCP authentication (OAuth + bearer)

- [x] 6.1 Build auth provider wiring at server startup so `FastMCP` receives OAuth (OIDC-backed) and personal-token verifier providers when auth is enabled, without changing the auth-disabled behavior
- [x] 6.2 Enforce linked-local-user authorization for MCP OAuth identities, including rejection of unlinked identities and users disabled/unlinked after authorization, with tests against a fake OIDC issuer
- [x] 6.3 Implement custom FastMCP token verifier for personal access tokens returning local-user identity and rejecting revoked/expired/disabled cases with tests
- [x] 6.4 Configure OAuth metadata and protected-resource URLs from `MCPTUBE_PUBLIC_URL` and test metadata endpoints plus unauthenticated 401 behavior (through a simulated reverse-proxy/public URL setup)
- [x] 6.5 Add integration tests that an OAuth-authenticated MCP client and a bearer-token MCP client can call existing tools with existing result shapes (list videos/wiki/pages) under the authenticated user

## 7. Documentation, validation and operations

- [x] 7.1 Update `README.md` with authentication model, Authentik configuration (redirect URI, scopes, client settings), local account/link workflow, PAT usage for MCP, CLI commands, and reverse-proxy/public URL requirements (TLS, forwarded routes/headers)
- [x] 7.2 Verify `MCPTUBE_AUTH_ENABLED=false` leaves existing tests passing and document rollback/backup steps for `auth.db`
- [x] 7.3 Run full pytest suite, `ruff check`, `node --check`, wheel build, and `openspec validate add-user-authentication --strict`; fix all failures
- [x] 7.4 Perform a manual/scripted end-to-end smoke test with a local dummy OIDC issuer (not real Authentik secrets): create local user via CLI, log in, link identity, sign out, sign in via OIDC, create and use PAT against `/mcp`, unlink and verify OIDC denial


## 8. First-user admin and registration toggle

- [x] 8.1 Add `is_admin` to local users with migration for existing auth databases, automatically promote the first created user to administrator, and expose admin status in safe user payloads and CLI listing
- [x] 8.2 Add persistent registration setting defaulted from `MCPTUBE_AUTH_ALLOW_REGISTRATION`, expose effective `registration_enabled` in auth status, and add an admin-only endpoint to toggle it with CSRF protection and tests for admin/non-admin/unauthorized access
- [x] 8.3 Implement public local registration endpoint and login-view registration form when enabled, auto-login newly registered users, reject registration when disabled, and add web/UI tests for first-admin, enabled/disabled and toggle flows
- [x] 8.4 Document registration configuration, admin bootstrap and disable workflow in `.env.example` and `README.md`, and verify all auth tests plus browser smoke tests pass


## 9. Disableable local password sign-in

- [x] 9.1 Add persistent `local_login_enabled` setting defaulted from `MCPTUBE_AUTH_LOCAL_ENABLED` (default true), include effective state in auth status, and add an admin-only endpoint to toggle it with CSRF checks and tests for admin/non-admin/unauthorized access
- [x] 9.2 Reject local login and registration when local password sign-in is disabled, keep OIDC login working, add CLI `mcptube auth set-local-login on|off`, and add tests for rejection/restoration/OIDC continuity
- [x] 9.3 Update login and account UI to hide local login/password-change controls when disabled, add admin toggle with warning, and verify browser smoke tests
- [x] 9.4 Document `MCPTUBE_AUTH_LOCAL_ENABLED`, admin toggles and recovery workflow in `.env.example` and `README.md`


## 10. Administrator unlink lockout protection

- [x] 10.1 Automatically re-enable local username/password sign-in when an administrator unlinks their OIDC identity, without changing the setting for non-admin unlinks, and return the effective state to the account UI
- [x] 10.2 Update the account unlink confirmation/toast for the auto-re-enable behavior and add backend/UI tests plus documentation
