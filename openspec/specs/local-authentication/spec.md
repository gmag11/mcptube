# local-authentication Specification

## Purpose

Provides local username/password accounts, authenticated dashboard sessions, CSRF-protected state changes, account self-service and personal access tokens for MCPTube.

## Requirements

### Requirement: Local account administration
The system SHALL maintain local user accounts with unique usernames (case-insensitive) and securely hashed passwords, managed through CLI commands for creating users, resetting passwords, listing users, and disabling or enabling users.

#### Scenario: Create local user
- **WHEN** an operator runs the create-user command and enters a valid username and confirmed password of sufficient length
- **THEN** the system stores the user with a salted password hash and never stores or prints the plaintext password

#### Scenario: Duplicate username rejected
- **WHEN** an operator tries to create a user whose username matches an existing account ignoring case
- **THEN** the command fails with a clear error and no user is created

#### Scenario: Password reset revokes existing sessions
- **WHEN** an operator resets a user's password
- **THEN** existing sessions for that user are invalidated and only the new password can be used for future local logins

### Requirement: Local login and sessions
The system SHALL authenticate local users with username and password and establish a server-side session delivered as an HttpOnly, SameSite=Lax cookie that is Secure when the configured public URL uses HTTPS.

#### Scenario: Successful local login
- **WHEN** an enabled user submits a valid username and password to the login endpoint
- **THEN** the system creates a session, sets the session cookie, and returns the authenticated user's safe profile including a CSRF token

#### Scenario: Invalid credentials do not reveal account existence
- **WHEN** a login is attempted with a wrong password or a non-existent username
- **THEN** the system returns the same generic invalid-credentials response and does not create a session

#### Scenario: Disabled user cannot log in or use sessions
- **WHEN** a disabled user attempts local login or reuses an existing session
- **THEN** the system rejects the request and denies access

#### Scenario: Logout invalidates session
- **WHEN** an authenticated user logs out
- **THEN** the session is deleted server-side, the cookie is cleared, and the previous cookie value no longer grants access

### Requirement: API access enforcement and CSRF
When authentication is enabled, the system SHALL require a valid session or personal access token for all dashboard API routes except explicitly public health, auth-status, login, and OIDC start/callback routes, and SHALL require a valid CSRF token for cookie-authenticated mutating requests.

#### Scenario: Unauthenticated API request denied
- **WHEN** a client without a valid session or bearer token requests a protected `/api/*` route while auth is enabled
- **THEN** the system responds with HTTP 401 and does not execute the requested operation

#### Scenario: Public endpoints remain reachable
- **WHEN** an unauthenticated client requests `/api/health` or `/api/auth/status` while auth is enabled
- **THEN** the system responds successfully with non-secret status information

#### Scenario: Mutating request without CSRF token rejected
- **WHEN** a cookie-authenticated user sends a POST, PUT, PATCH, or DELETE request to a protected API route without a matching CSRF token
- **THEN** the system rejects the request with HTTP 403 and does not apply the change

#### Scenario: Valid session and CSRF permit mutation
- **WHEN** a cookie-authenticated user sends a mutating request with the session's valid CSRF token
- **THEN** the system authorizes and processes the request normally

#### Scenario: Auth disabled preserves open access
- **WHEN** authentication is disabled and a client requests dashboard API routes
- **THEN** the system serves them without requiring a session, preserving existing behavior

### Requirement: Account self-service views
When authentication is enabled, the dashboard SHALL present a login view with available login methods before showing app data, and SHALL provide an account view with user profile, password change, linked OIDC status, logout, and personal access token management.

#### Scenario: Unauthenticated dashboard shows login
- **WHEN** an unauthenticated browser loads the dashboard while auth is enabled
- **THEN** it shows the login view instead of library data and offers the local login form plus the OIDC login action when OIDC is configured

#### Scenario: Account view shows real auth state
- **WHEN** an authenticated user opens the account view
- **THEN** the view shows their username, password-change form, OIDC link status with link/unlink actions, logout action, and token list/create/revoke controls backed by the API

#### Scenario: Change password requires current password
- **WHEN** an authenticated user changes their password
- **THEN** the system requires the current password, validates the new password, updates the hash, and keeps the current session usable while invalidating other sessions

### Requirement: Personal access tokens
The system SHALL let an authenticated user create, list, and revoke personal access tokens, showing the raw token value only once and storing only a hash plus a display prefix and metadata.

#### Scenario: Create token shows secret once
- **WHEN** an authenticated user creates a named personal access token
- **THEN** the system returns the raw token once, stores only its hash and prefix, and subsequent listings never include the raw token

#### Scenario: Use token as bearer credential
- **WHEN** a client sends a valid, unrevoked, unexpired token in an `Authorization: Bearer` header to a protected endpoint
- **THEN** the system authenticates the request as the owning user and updates the token's last-used timestamp

#### Scenario: Revoked or expired token rejected
- **WHEN** a client uses a revoked, expired, or unknown bearer token
- **THEN** the system rejects the request with HTTP 401

### Requirement: First user administrator and registration toggle
The system SHALL mark the first local user created as an administrator and SHALL allow self-registration of new local users only when registration is enabled, with administrators able to disable or enable registration at runtime.

#### Scenario: First created user becomes administrator
- **WHEN** the first local account is created (via CLI or registration)
- **THEN** that user is stored and reported with administrator privileges and subsequent users are created without administrator privileges

#### Scenario: Self-registration when enabled
- **WHEN** registration is enabled and an unauthenticated visitor submits a valid new username and password to the registration endpoint
- **THEN** the system creates a non-admin user (or admin for the first user), starts a session for them, and returns the authenticated safe profile

#### Scenario: Registration disabled rejects new users
- **WHEN** registration is disabled and a visitor submits the registration endpoint
- **THEN** the system rejects the request with HTTP 403 and creates no user or session

#### Scenario: Administrator disables registration
- **WHEN** an authenticated administrator toggles registration off through the admin endpoint or account view
- **THEN** the setting is persisted, auth status reports registration disabled, and further registration attempts are rejected

#### Scenario: Non-admin cannot toggle registration
- **WHEN** a non-administrator authenticated user attempts to change the registration setting
- **THEN** the system rejects the request with HTTP 403 and leaves the setting unchanged

#### Scenario: Login view reflects registration state
- **WHEN** the login view is rendered and registration is disabled
- **THEN** no registration form is offered; when enabled, a local account creation form is available

### Requirement: Local password sign-in can be disabled
The system SHALL allow administrators to disable and re-enable local username/password sign-in at runtime, with a configurable default, while preserving OIDC login and CLI recovery.

#### Scenario: Administrator disables local password sign-in
- **WHEN** an authenticated administrator toggles local password sign-in off through the admin endpoint or account view
- **THEN** the setting is persisted, auth status reports local sign-in disabled, and subsequent local login attempts are rejected with HTTP 403

#### Scenario: Disabled local login still allows OIDC
- **WHEN** local password sign-in is disabled and a user with a linked OIDC identity logs in through OIDC
- **THEN** OIDC login succeeds and creates a session for that user

#### Scenario: Registration blocked while local login disabled
- **WHEN** local password sign-in is disabled and a visitor submits the registration endpoint
- **THEN** the system rejects registration and creates no user

#### Scenario: Account view reflects local login state
- **WHEN** an authenticated user opens the account view while local password sign-in is disabled
- **THEN** the password-change form is not offered and a notice explains that local sign-in is disabled

#### Scenario: Non-admin cannot toggle local sign-in
- **WHEN** a non-administrator authenticated user attempts to change the local sign-in setting
- **THEN** the system rejects the request with HTTP 403 and leaves the setting unchanged

#### Scenario: Local sign-in can be restored
- **WHEN** local password sign-in has been disabled
- **THEN** an administrator or operator can re-enable it through the CLI command or an authenticated admin session, and local login works again

### Requirement: Authentication configuration fails closed
The system SHALL keep authentication disabled by default and MUST refuse to start in an unprotected state when authentication is enabled with invalid or incomplete configuration.

#### Scenario: Auth disabled by default
- **WHEN** configuration leaves authentication disabled
- **THEN** the service starts without requiring auth and reports disabled auth status

#### Scenario: Partial OIDC configuration rejected
- **WHEN** authentication is enabled and only some required OIDC settings are provided
- **THEN** startup fails with an explicit configuration error instead of serving unprotected traffic

#### Scenario: OIDC requires public URL
- **WHEN** OIDC is configured and enabled but `MCPTUBE_PUBLIC_URL` is missing
- **THEN** startup fails with an explicit configuration error describing the required public URL
