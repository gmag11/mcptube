"""Fake OIDC provider used by authentication tests."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import jwt as pyjwt
from cryptography.hazmat.primitives.asymmetric import rsa


class FakeOIDCServer:
    """Small HTTP OIDC provider for exercising discovery, token and JWKS flows."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: dict[str, dict] = {}
        self.refresh_count = 0
        self.scopes_supported = ["openid", "profile", "email", "offline_access"]
        self.token_ttl = 3600
        self.client_id = "client-id"
        self.client_secret = "client-secret"
        self.default_subject = "oidc-user-1"
        self.default_email = "oidc-user@example.test"
        self.default_username = "oidc-user"
        provider = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "FakeOIDC/1.0"

            def log_message(self, format, *args):
                return

            def _send_json(self, payload, status=200):
                body = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlparse(self.path).path
                issuer = provider.issuer
                if path == "/.well-known/openid-configuration":
                    self._send_json({
                        "issuer": issuer,
                        "authorization_endpoint": f"{issuer}/authorize",
                        "token_endpoint": f"{issuer}/token",
                        "jwks_uri": f"{issuer}/jwks",
                        "response_types_supported": ["code"],
                        "scopes_supported": provider.scopes_supported,
                        "subject_types_supported": ["public"],
                        "id_token_signing_alg_values_supported": ["RS256"],
                        "code_challenge_methods_supported": ["S256"],
                    })
                elif path == "/jwks":
                    public_jwk = json.loads(
                        pyjwt.algorithms.RSAAlgorithm.to_jwk(provider.key.public_key())
                    )
                    public_jwk.update({"kid": "test-key", "alg": "RS256", "use": "sig"})
                    self._send_json({"keys": [public_jwk]})
                elif path == "/authorize":
                    query = parse_qs(urlparse(self.path).query)
                    redirect_uri = (query.get("redirect_uri") or [""])[0]
                    state = (query.get("state") or [""])[0]
                    if not redirect_uri or not state:
                        self._send_json({"error": "invalid_request"}, 400)
                        return
                    code = provider.issue_code(
                        self.path,
                        sub=provider.default_subject,
                        email=provider.default_email,
                        username=provider.default_username,
                    )
                    location = f"{redirect_uri}?{urlencode({'code': code, 'state': state})}"
                    self.send_response(302)
                    self.send_header("Location", location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._send_json({"error": "not_found"}, 404)

            def do_POST(self):
                path = urlparse(self.path).path
                if path != "/token":
                    self._send_json({"error": "not_found"}, 404)
                    return
                expected = base64.b64encode(
                    f"{provider.client_id}:{provider.client_secret}".encode()
                ).decode()
                if self.headers.get("Authorization") != f"Basic {expected}":
                    self._send_json({"error": "invalid_client"}, 401)
                    return
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode())
                if form.get("grant_type") == ["refresh_token"]:
                    refresh = (form.get("refresh_token") or [""])[0]
                    record = provider.refresh_tokens.pop(refresh, None)
                    if record is None:
                        self._send_json({"error": "invalid_grant"}, 400)
                        return
                    provider.refresh_count += 1
                    if "scope" in form:
                        record = {**record, "scope": form["scope"][0]}
                else:
                    code = (form.get("code") or [""])[0]
                    verifier = (form.get("code_verifier") or [""])[0]
                    record = provider.codes.pop(code, None)
                    if record is None or form.get("grant_type") != ["authorization_code"]:
                        self._send_json({"error": "invalid_grant"}, 400)
                        return
                    challenge = base64.urlsafe_b64encode(
                        hashlib.sha256(verifier.encode("ascii")).digest()
                    ).decode("ascii").rstrip("=")
                    if challenge != record["code_challenge"]:
                        self._send_json(
                            {"error": "invalid_grant", "error_description": "PKCE"}, 400
                        )
                        return
                now = datetime.now(UTC)
                claims = {
                    "iss": record.get("iss") or provider.issuer,
                    "aud": record.get("aud") or provider.client_id,
                    "sub": record.get("sub") or "oidc-user-1",
                    "nonce": record.get("nonce") or "wrong-nonce",
                    "iat": int(now.timestamp()),
                    "exp": int((now + timedelta(seconds=provider.token_ttl)).timestamp()),
                }
                if record.get("email"):
                    claims["email"] = record["email"]
                if record.get("username"):
                    claims["preferred_username"] = record["username"]
                if record.get("expired"):
                    claims["exp"] = int((now - timedelta(minutes=5)).timestamp())
                sign_key = provider.other_key if record.get("bad_signature") else provider.key
                id_token = pyjwt.encode(
                    claims, sign_key, algorithm="RS256", headers={"kid": "test-key"}
                )
                payload = {
                    "access_token": "upstream-access-token",
                    "token_type": "Bearer",
                    "expires_in": provider.token_ttl,
                    "scope": "openid profile email",
                    "id_token": id_token,
                }
                # Like Authentik: refresh tokens require the offline_access scope.
                if "offline_access" in record["scope"].split():
                    refresh = secrets.token_urlsafe(16)
                    provider.refresh_tokens[refresh] = record
                    payload["refresh_token"] = refresh
                self._send_json(payload)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def issuer(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def issue_code(self, authorize_url: str, **overrides) -> str:
        query = parse_qs(urlparse(authorize_url).query)
        code = f"code-{len(self.codes) + 1}-{base64.urlsafe_b64encode(hashlib.sha256(authorize_url.encode()).digest()).decode()[:8]}"
        record = {
            "code_challenge": query["code_challenge"][0],
            "nonce": (query.get("nonce") or [None])[0],
            "scope": (query.get("scope") or [""])[0],
        }
        record.update(overrides)
        self.codes[code] = record
        return code

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


