# mcp-authentication Specification

## Purpose

Protects the MCP endpoint with OAuth or personal access token authentication while resolving both credential types to the same local user identity used by the dashboard.

## Requirements

### Requirement: MCP requires authentication when enabled
When authentication is enabled, the system SHALL reject unauthenticated requests to `/mcp` with HTTP 401 and SHALL advertise the supported OAuth/bearer authentication metadata required by MCP clients.

#### Scenario: Unauthenticated MCP request rejected
- **WHEN** a client calls `/mcp` without an OAuth access token or personal access token while auth is enabled
- **THEN** the server responds with HTTP 401 and does not execute any MCP tool

#### Scenario: Auth disabled keeps MCP open
- **WHEN** authentication is disabled
- **THEN** `/mcp` accepts requests without credentials as before

### Requirement: MCP OAuth using OIDC identities
When OIDC is configured and authentication is enabled, the system SHALL support OAuth authentication for MCP clients using the configured OIDC provider and SHALL only authorize identities linked to an enabled local user.

#### Scenario: MCP OAuth login succeeds for linked identity
- **WHEN** an MCP client completes the OAuth flow with the OIDC provider using an identity linked to an enabled local user
- **THEN** the client receives a token accepted by `/mcp` and tool calls execute under that local user's identity

#### Scenario: MCP OAuth rejects unlinked identity
- **WHEN** an OIDC identity that is not linked to an enabled local user attempts MCP OAuth access
- **THEN** the server denies MCP access and does not issue usable access to tools

#### Scenario: Revoked identity link blocks future authorization
- **WHEN** a local user unlinks their OIDC identity
- **THEN** future MCP OAuth authorization for that identity is denied

#### Scenario: Short-lived upstream token is renewed
- **WHEN** the OIDC provider supports `offline_access` and its access token expires during an MCP OAuth session
- **THEN** the client holds a refresh token and the server renews the upstream token without a new interactive sign-in, while still rejecting unlinked or disabled users

### Requirement: MCP bearer personal access token
The system SHALL accept a valid personal access token as an `Authorization: Bearer` credential for `/mcp`, resolving it to the token's owning enabled local user.

#### Scenario: Valid personal access token authorizes MCP
- **WHEN** an MCP client sends a valid, unrevoked, unexpired personal access token in the Authorization header
- **THEN** the server accepts `/mcp` requests and executes tools as the owning local user

#### Scenario: Invalid or revoked personal access token rejected
- **WHEN** an MCP client sends an unknown, revoked, or expired personal access token
- **THEN** the server responds with HTTP 401 and executes no tools

#### Scenario: Disabled user tokens stop working
- **WHEN** a user is disabled after creating personal access tokens
- **THEN** those tokens are rejected for MCP requests

### Requirement: Unified identity and MCP OAuth compatibility
The system SHALL resolve web sessions, personal access tokens, and OAuth-authenticated MCP requests to the same local user accounts and SHALL preserve existing MCP tool contracts when authentication is enabled.

#### Scenario: Same user across dashboard and MCP
- **WHEN** a user authenticates to the dashboard and also authenticates an MCP client with a linked OIDC identity or personal access token
- **THEN** both map to the same enabled local user record and tool behavior is unchanged apart from requiring authentication

#### Scenario: Existing MCP tools remain callable after auth
- **WHEN** an authenticated MCP client calls existing library, wiki, frame, report, or discovery tools
- **THEN** the tools respond with their existing result shapes under the authenticated user's identity

#### Scenario: Public URL drives MCP OAuth metadata
- **WHEN** authentication and OIDC are enabled behind an external TLS reverse proxy
- **THEN** advertised OAuth metadata, issuer resource URLs, and redirects use the configured `MCPTUBE_PUBLIC_URL` origin rather than the internal HTTP address
