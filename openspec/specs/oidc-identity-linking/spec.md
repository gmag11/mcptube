# oidc-identity-linking Specification

## Purpose

Enables OIDC login against Authentik or another standards-compliant provider and explicit linking/unlinking between a local account and an OIDC identity.

## Requirements

### Requirement: OIDC authorization code login
When OIDC is configured, the system SHALL authenticate users through an OIDC Authorization Code flow with PKCE, state and nonce validation, and ID token verification against the provider's JWKS.

#### Scenario: Start OIDC login
- **WHEN** an unauthenticated visitor chooses OIDC login while OIDC is configured
- **THEN** the system creates single-use state, nonce and PKCE verifier data, redirects to the provider authorization endpoint with the configured client ID, scopes and redirect URI, and stores no sensitive verifier in the URL

#### Scenario: Valid OIDC callback for linked identity
- **WHEN** the provider redirects back with a valid authorization code and state and the returned identity's subject is linked to an enabled local user
- **THEN** the system validates the ID token and nonce, creates a local session for that user, and redirects to a safe local destination

#### Scenario: Rejected callback
- **WHEN** a callback has an unknown or expired state, token exchange fails, ID token signature/issuer/audience/expiry/nonce validation fails, or the identity is not linked to an enabled local user
- **THEN** the system denies login, creates no session, and shows a safe error message without exposing tokens or client secrets

#### Scenario: OIDC login requires linked local account
- **WHEN** a valid OIDC identity authenticates successfully at the provider but is not linked to any local user
- **THEN** the system denies access and instructs the user to sign in with a local account and link the identity from the account view, without auto-creating a user

### Requirement: Link OIDC identity to local account
The system SHALL allow an authenticated local user to explicitly link an OIDC identity to their own account through the provider flow.

#### Scenario: Successful link
- **WHEN** an authenticated local user starts the link flow, authenticates at the provider, and the callback verifies an identity not linked to another user
- **THEN** the system records the link between that local user and the provider identity subject and shows it in the account view

#### Scenario: Link flow requires authenticated session
- **WHEN** a visitor without an authenticated local session attempts to complete or start an identity link for a user
- **THEN** the system rejects the request and does not create or modify any identity link

#### Scenario: Linked identity already owned by another user
- **WHEN** the verified OIDC identity is already linked to a different local user
- **THEN** the system rejects the link with a conflict error and leaves existing links unchanged

#### Scenario: User already has a different identity for the provider
- **WHEN** the local user already has a different OIDC identity linked for the same provider and attempts to link another identity
- **THEN** the system rejects the request and requires unlinking the existing identity first

#### Scenario: Linking same identity again is idempotent
- **WHEN** the verified OIDC identity is already linked to the same local user
- **THEN** the system succeeds without creating duplicate link records

### Requirement: Unlink OIDC identity
The system SHALL allow an authenticated local user to unlink their linked OIDC identity while retaining local password login.

#### Scenario: Successful unlink
- **WHEN** an authenticated user confirms unlinking their OIDC identity with a valid CSRF token
- **THEN** the system removes the identity link and shows the account as having no linked OIDC identity

#### Scenario: Unlinked identity cannot log in via OIDC
- **WHEN** a previously linked OIDC identity attempts OIDC login after being unlinked
- **THEN** the system denies OIDC login because the identity is no longer linked to a local user

#### Scenario: Local login remains available after unlink
- **WHEN** a user has unlinked their OIDC identity
- **THEN** their local username and password still authenticate them and their sessions remain under their control

#### Scenario: Administrator unlink re-enables local password sign-in
- **WHEN** an administrator unlinks their OIDC identity while local username/password sign-in is disabled
- **THEN** the system automatically re-enables local password sign-in and reports it in auth status so the administrator cannot be locked out of local access

#### Scenario: Non-administrator unlink does not change global local sign-in
- **WHEN** a non-administrator unlinks their OIDC identity while local password sign-in is disabled
- **THEN** the global local sign-in setting remains disabled

### Requirement: Identity resolution by immutable subject
The system SHALL key OIDC identity links by provider issuer and immutable subject claim, and MUST NOT automatically link or match accounts by email address or username claims.

#### Scenario: Email claim does not grant access
- **WHEN** an OIDC identity returns an email matching a local user's email but its subject is not linked to that user
- **THEN** the system does not link or log in to that local user automatically

#### Scenario: Provider unavailable does not break local login
- **WHEN** the OIDC provider is unreachable or OIDC endpoints fail during login or link start
- **THEN** the system returns a clear temporary error for the OIDC operation while local username/password login continues to work
