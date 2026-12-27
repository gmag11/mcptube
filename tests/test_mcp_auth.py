"""Tests for MCP OAuth and personal access token authentication."""

from __future__ import annotations

import asyncio
import json
import stat
import time
from datetime import UTC, datetime, timedelta
from typing import ClassVar
from unittest.mock import MagicMock, patch

import fastmcp
import httpx
import pytest
from fastmcp.server.auth import AccessToken, MultiAuth
from fastmcp.server.auth.oauth_proxy import OAuthProxy
from fastmcp.server.auth.oauth_proxy.models import ClientCode
from key_value.aio.stores.memory import MemoryStore
from mcp.server.auth.provider import AuthorizationCode
from mcp.shared.auth import OAuthClientInformationFull
from oidc_fake import FakeOIDCServer
from starlette.testclient import TestClient

from mcptube.auth import AuthService, reset_login_throttle
from mcptube.config import Settings, settings
from mcptube.ingestion.youtube import YouTubeExtractor
from mcptube.llm import LLMClient
from mcptube.mcp_auth import (
    MCP_ACCESS_TOKEN_TTL_SECONDS,
    LinkedOIDCProxy,
    PersonalAccessTokenVerifier,
    build_auth_provider,
)
from mcptube.models import TranscriptSegment, Video
from mcptube.oidc import OIDCClient
from mcptube.report_store import ReportStore
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import VideoPage
from mcptube.wiki.storage import FileWikiRepository

MCP_ACCEPT = "application/json, text/event-stream"


def _parse_mcp_response(response) -> dict:
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type:
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data:"):
            data = line[5:].strip()
            if data:
                return json.loads(data)
    raise AssertionError(f"Could not parse MCP response: {response.text!r}")


def _mcp_headers(token: str | None = None, session_id: str | None = None) -> dict[str, str]:
    headers = {"Accept": MCP_ACCEPT, "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if session_id:
        headers["mcp-session-id"] = session_id
    return headers


def _initialize(client: TestClient, token: str | None) -> str:
    response = client.post(
        "/mcp",
        headers=_mcp_headers(token),
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "test-client", "version": "1.0"},
            },
        },
    )
    assert response.status_code == 200, response.text
    session_id = response.headers["mcp-session-id"]
    payload = _parse_mcp_response(response)
    assert "result" in payload
    client.post(
        "/mcp",
        headers=_mcp_headers(token, session_id),
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    return session_id


def _call_tool(client: TestClient, token: str | None, name: str, arguments: dict | None = None):
    session_id = _initialize(client, token)
    response = client.post(
        "/mcp",
        headers=_mcp_headers(token, session_id),
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )
    assert response.status_code == 200, response.text
    payload = _parse_mcp_response(response)
    assert "result" in payload, payload
    return payload["result"]


def _sample_video() -> Video:
    return Video(
        video_id="dQw4w9WgXcQ",
        title="Intro to Machine Learning",
        description="A beginner's guide.",
        channel="TechChannel",
        duration=25.0,
        tags=["AI"],
        transcript=[TranscriptSegment(start=0.0, duration=5.0, text="Hello and welcome.")],
    )


@pytest.fixture
def auth_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
    monkeypatch.setattr(settings, "embedding_cache_dir", tmp_path / "models")
    monkeypatch.setattr(settings, "embedding_enabled", False)
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "public_url", "https://mcptube.example.test")
    monkeypatch.setattr(settings, "auth_cookie_secure", None)
    monkeypatch.setattr(settings, "auth_session_ttl_hours", 168)
    monkeypatch.setattr(settings, "auth_allow_registration", True)
    monkeypatch.setattr(settings, "auth_local_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer_url", None)
    monkeypatch.setattr(settings, "oidc_client_id", None)
    monkeypatch.setattr(settings, "oidc_client_secret", None)
    monkeypatch.setattr(settings, "oidc_scopes", "openid profile email")
    monkeypatch.setattr(settings, "oidc_display_name", "Authentik")
    monkeypatch.setattr(settings, "oidc_mcp_redirect_path", "/auth/mcp/callback")
    monkeypatch.setattr(settings, "auth_session_secret", None)
    settings.ensure_dirs()
    reset_login_throttle()
    service = AuthService(settings)
    yield service
    reset_login_throttle()


@pytest.fixture
def mcp_service(tmp_path, auth_env):
    repo = SQLiteVideoRepository(str(tmp_path / "videos.db"))
    video = _sample_video()
    repo.save(video)
    llm = MagicMock(spec=LLMClient)
    llm.available = False
    wiki_repo = FileWikiRepository(wiki_dir=tmp_path / "wiki", db_path=tmp_path / "wiki.db")
    wiki_repo.save_page(VideoPage(
        slug="video-dQw4w9WgXcQ",
        title=video.title,
        video_id=video.video_id,
        channel=video.channel,
        summary="Energy-based models and machine learning basics.",
        tags=["AI"],
    ))
    extractor = YouTubeExtractor()
    with patch.object(extractor, "extract", return_value=video):
        return McpTubeService(
            repository=repo,
            extractor=extractor,
            wiki_engine=WikiEngine(repo=wiki_repo, llm=llm),
            llm_client=llm,
            scene_extractor=MagicMock(),
            vision_describer=MagicMock(),
            report_store=ReportStore(tmp_path / "reports"),
        )


@pytest.fixture
def oidc_env(auth_env, monkeypatch):
    provider = FakeOIDCServer()
    monkeypatch.setattr(settings, "oidc_issuer_url", provider.issuer)
    monkeypatch.setattr(settings, "oidc_client_id", provider.client_id)
    monkeypatch.setattr(settings, "oidc_client_secret", provider.client_secret)
    yield provider
    provider.stop()


def _mcp_client(mcp_service, provider):
    from mcptube import server

    app = server.mcp.http_app()
    return (
        patch.object(server, "_get_service", return_value=mcp_service),
        patch.object(server.mcp, "auth", provider),
        TestClient(app, base_url="https://testserver"),
    )


class TestProviderConstruction:
    def test_disabled_auth_returns_none(self):
        config = Settings(auth_enabled=False)
        assert build_auth_provider(config) is None

    def test_local_only_provider_is_multi_auth_with_pat_verifier(self, auth_env):
        provider = build_auth_provider(settings)
        assert isinstance(provider, MultiAuth)
        assert provider.server is None
        assert len(provider.verifiers) == 1
        assert isinstance(provider.verifiers[0], PersonalAccessTokenVerifier)

    def test_oidc_provider_uses_linked_proxy_and_pat(self, auth_env, oidc_env):
        provider = build_auth_provider(settings, client_storage=MemoryStore())
        assert isinstance(provider, MultiAuth)
        assert isinstance(provider.server, LinkedOIDCProxy)
        assert provider.server.provider_key == OIDCClient(settings).provider_key
        assert isinstance(provider.verifiers[0], PersonalAccessTokenVerifier)
        assert provider.verifiers[0].required_scopes == ["openid", "profile", "email"]

    def test_metadata_uses_public_url(self, mcp_service, auth_env, oidc_env):
        provider = build_auth_provider(settings, client_storage=MemoryStore())
        from mcptube import server

        with (
            patch.object(server, "_get_service", return_value=mcp_service),
            patch.object(server.mcp, "auth", provider),
            TestClient(server.mcp.http_app(), base_url="https://testserver") as client,
        ):
            metadata = client.get("/.well-known/oauth-protected-resource/mcp")
            assert metadata.status_code == 200
            body = metadata.json()
            assert body["resource"] == "https://mcptube.example.test/mcp"
            assert body["authorization_servers"] == ["https://mcptube.example.test/"]
            server_metadata = client.get("/.well-known/oauth-authorization-server")
            assert server_metadata.status_code == 200
            auth_body = server_metadata.json()
            assert auth_body["issuer"].startswith("https://mcptube.example.test")
            assert auth_body["authorization_endpoint"].startswith("https://mcptube.example.test")


class TestPatVerification:
    def test_valid_and_invalid_pat(self, auth_env):
        user = auth_env.create_user("alice", "password-123")
        raw, token = auth_env.create_token(user.id, "mcp")
        verifier = PersonalAccessTokenVerifier(auth_env.store, settings, required_scopes=["openid"])
        result = asyncio.run(verifier.verify_token(raw))
        assert result is not None
        assert result.client_id == f"user:{user.id}"
        assert result.claims["local_username"] == "alice"
        assert result.claims["auth_type"] == "token"
        assert result.scopes == ["openid"]
        assert asyncio.run(verifier.verify_token("mcpt_pat_unknown")) is None
        assert asyncio.run(verifier.verify_token("not-a-token")) is None
        auth_env.revoke_token(user.id, token.id)
        assert asyncio.run(verifier.verify_token(raw)) is None

    def test_expired_and_disabled_user_tokens_rejected(self, auth_env):
        user = auth_env.create_user("alice", "password-123")
        expired_raw, _ = auth_env.store.create_api_token(
            user.id, "expired", expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
        active_raw, _ = auth_env.create_token(user.id, "active")
        verifier = PersonalAccessTokenVerifier(auth_env.store, settings)
        assert asyncio.run(verifier.verify_token(expired_raw)) is None
        assert asyncio.run(verifier.verify_token(active_raw)) is not None
        auth_env.set_active("alice", False)
        assert asyncio.run(verifier.verify_token(active_raw)) is None


class TestMcpHttpAuth:
    def test_unauthenticated_mcp_rejected_with_401(self, mcp_service, auth_env):
        provider = build_auth_provider(settings)
        from mcptube import server

        with (
            patch.object(server, "_get_service", return_value=mcp_service),
            patch.object(server.mcp, "auth", provider),
            TestClient(server.mcp.http_app(), base_url="https://testserver") as client,
        ):
            response = client.post(
                "/mcp",
                headers=_mcp_headers(),
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert response.status_code == 401
            assert response.headers["www-authenticate"].startswith("Bearer")

    def test_pat_authenticates_mcp_tool_call(self, mcp_service, auth_env):
        user = auth_env.create_user("alice", "password-123")
        raw, token = auth_env.create_token(user.id, "mcp")
        provider = build_auth_provider(settings)
        from mcptube import server

        with (
            patch.object(server, "_get_service", return_value=mcp_service),
            patch.object(server.mcp, "auth", provider),
            TestClient(server.mcp.http_app(), base_url="https://testserver") as client,
        ):
            result = _call_tool(client, raw, "list_videos")
            assert not result.get("isError")
            text = result["content"][0]["text"]
            assert "dQw4w9WgXcQ" in text
            wiki_result = _call_tool(client, raw, "wiki_list")
            assert "dQw4w9WgXcQ" in wiki_result["content"][0]["text"]

            assert client.get("/api/overview").status_code == 401
            auth_env.revoke_token(user.id, token.id)
            rejected = client.post(
                "/mcp",
                headers=_mcp_headers(raw),
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert rejected.status_code == 401

    def test_disabled_user_pat_rejected_on_mcp(self, mcp_service, auth_env):
        user = auth_env.create_user("alice", "password-123")
        raw, _ = auth_env.create_token(user.id, "mcp")
        auth_env.set_active("alice", False)
        provider = build_auth_provider(settings)
        from mcptube import server

        with (
            patch.object(server, "_get_service", return_value=mcp_service),
            patch.object(server.mcp, "auth", provider),
            TestClient(server.mcp.http_app(), base_url="https://testserver") as client,
        ):
            response = client.post(
                "/mcp",
                headers=_mcp_headers(raw),
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert response.status_code == 401

    def test_auth_disabled_mcp_remains_open(self, mcp_service, auth_env, monkeypatch):
        monkeypatch.setattr(settings, "auth_enabled", False)
        provider = build_auth_provider(settings)
        assert provider is None
        from mcptube import server

        with (
            patch.object(server, "_get_service", return_value=mcp_service),
            patch.object(server.mcp, "auth", None),
            TestClient(server.mcp.http_app(), base_url="https://testserver") as client,
        ):
            result = _call_tool(client, None, "list_videos")
            assert "dQw4w9WgXcQ" in result["content"][0]["text"]


class TestOidcMcpAuth:
    def test_linked_identity_is_required_for_oauth_tokens(
        self, auth_env, oidc_env, monkeypatch
    ):
        user = auth_env.create_user("alice", "password-123")
        provider_key = OIDCClient(settings).provider_key
        auth_env.store.link_oidc_identity(user.id, provider_key, "sub-linked")
        provider = build_auth_provider(settings, client_storage=MemoryStore())

        async def fake_load_access_token(self, token: str):
            subjects = {
                "oauth-linked": "sub-linked",
                "oauth-unlinked": "sub-other",
            }
            subject = subjects.get(token)
            if not subject:
                return None
            return AccessToken(
                token=token,
                client_id="client",
                scopes=["openid", "profile", "email"],
                claims={"sub": subject},
            )

        monkeypatch.setattr(OAuthProxy, "load_access_token", fake_load_access_token)
        linked = asyncio.run(provider.verify_token("oauth-linked"))
        assert linked is not None
        assert linked.claims["local_user_id"] == user.id
        assert linked.claims["local_username"] == "alice"
        assert linked.claims["auth_type"] == "oidc"
        assert asyncio.run(provider.verify_token("oauth-unlinked")) is None

        auth_env.set_active("alice", False)
        assert asyncio.run(provider.verify_token("oauth-linked")) is None
        auth_env.set_active("alice", True)
        auth_env.store.unlink_oidc_identity(user.id, provider_key)
        assert asyncio.run(provider.verify_token("oauth-linked")) is None

    def test_oauth_authenticated_mcp_tool_call_and_rejection(
        self, mcp_service, auth_env, oidc_env, monkeypatch
    ):
        user = auth_env.create_user("alice", "password-123")
        provider_key = OIDCClient(settings).provider_key
        auth_env.store.link_oidc_identity(user.id, provider_key, "sub-linked")
        provider = build_auth_provider(settings, client_storage=MemoryStore())
        from mcptube import server

        async def fake_load_access_token(self, token: str):
            if token == "oauth-linked":
                return AccessToken(
                    token=token,
                    client_id="client",
                    scopes=["openid", "profile", "email"],
                    claims={"sub": "sub-linked"},
                )
            if token == "oauth-unlinked":
                return AccessToken(
                    token=token,
                    client_id="client",
                    scopes=["openid", "profile", "email"],
                    claims={"sub": "sub-unknown"},
                )
            return None

        monkeypatch.setattr(OAuthProxy, "load_access_token", fake_load_access_token)
        with (
            patch.object(server, "_get_service", return_value=mcp_service),
            patch.object(server.mcp, "auth", provider),
            TestClient(server.mcp.http_app(), base_url="https://testserver") as client,
        ):
            result = _call_tool(client, "oauth-linked", "list_videos")
            assert "dQw4w9WgXcQ" in result["content"][0]["text"]

            unlinked = client.post(
                "/mcp",
                headers=_mcp_headers("oauth-unlinked"),
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert unlinked.status_code == 401

            # Unlinking the identity blocks future access with the same token.
            auth_env.store.unlink_oidc_identity(user.id, provider_key)
            unlinked_after = client.post(
                "/mcp",
                headers=_mcp_headers("oauth-linked"),
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )
            assert unlinked_after.status_code == 401


class TestOidcMcpTokenLifetime:
    """Short upstream tokens (Authentik defaults to 5 minutes) must not log clients out."""

    SCOPES: ClassVar[list[str]] = ["openid", "profile", "email"]

    def _sign_in(self, provider):
        """Run the upstream leg over HTTP and exchange the code for MCP tokens."""
        proxy = provider.server
        client = OAuthClientInformationFull(
            client_id="mcp-client", redirect_uris=["http://localhost:1234/callback"]
        )
        verifier = "v" * 64
        url = proxy._build_upstream_authorize_url(
            "txn", {"scopes": self.SCOPES, "proxy_code_verifier": verifier}
        )
        upstream_code = httpx.URL(httpx.get(url).headers["location"]).params["code"]

        async def exchange():
            async with proxy._upstream_oauth_client() as oauth:
                idp_tokens = await oauth.fetch_token(
                    url=proxy._upstream_token_endpoint,
                    code=upstream_code,
                    code_verifier=verifier,
                )
            common = {
                "code": "mcp-code",
                "client_id": "mcp-client",
                "redirect_uri": "http://localhost:1234/callback",
                "code_challenge": "",
                "scopes": self.SCOPES,
                "expires_at": time.time() + 60,
            }
            await proxy._code_store.put(
                key="mcp-code",
                value=ClientCode(
                    **common,
                    code_challenge_method="S256",
                    idp_tokens=dict(idp_tokens),
                    created_at=time.time(),
                ),
            )
            return await proxy.exchange_authorization_code(
                client,
                AuthorizationCode(**common, redirect_uri_provided_explicitly=True),
            )

        return client, asyncio.run(exchange())

    def _linked_provider(self, auth_env, oidc_env):
        user = auth_env.create_user("alice", "password-123")
        auth_env.store.link_oidc_identity(
            user.id, OIDCClient(settings).provider_key, oidc_env.default_subject
        )
        provider = build_auth_provider(settings, client_storage=MemoryStore())
        provider.get_routes(mcp_path="/mcp")
        return user, provider

    def test_expired_upstream_token_is_refreshed_transparently(self, auth_env, oidc_env):
        oidc_env.token_ttl = -120  # already expired when issued
        user, provider = self._linked_provider(auth_env, oidc_env)
        _, tokens = self._sign_in(provider)
        assert tokens.refresh_token
        assert tokens.expires_in == MCP_ACCESS_TOKEN_TTL_SECONDS

        oidc_env.token_ttl = 300
        access = asyncio.run(provider.verify_token(tokens.access_token))
        assert access is not None
        assert access.claims["local_user_id"] == user.id
        assert oidc_env.refresh_count == 1

        auth_env.set_active("alice", False)
        assert asyncio.run(provider.verify_token(tokens.access_token)) is None

    def test_client_can_refresh_repeatedly(self, auth_env, oidc_env):
        oidc_env.token_ttl = 300
        _, provider = self._linked_provider(auth_env, oidc_env)
        client, tokens = self._sign_in(provider)

        async def refresh(raw):
            loaded = await provider.server.load_refresh_token(client, raw)
            assert loaded is not None
            return await provider.server.exchange_refresh_token(
                client, loaded, loaded.scopes
            )

        for expected in (1, 2):
            tokens = asyncio.run(refresh(tokens.refresh_token))
            assert tokens.expires_in == MCP_ACCESS_TOKEN_TTL_SECONDS
            assert oidc_env.refresh_count == expected
        assert asyncio.run(provider.verify_token(tokens.access_token)) is not None

    def test_without_offline_access_support_lifetime_stays_upstream(
        self, auth_env, oidc_env
    ):
        oidc_env.scopes_supported = ["openid", "profile", "email"]
        oidc_env.token_ttl = 300
        _, provider = self._linked_provider(auth_env, oidc_env)
        _, tokens = self._sign_in(provider)
        assert tokens.refresh_token is None
        assert tokens.expires_in == 300

    def test_configured_offline_access_is_requested_but_not_required(
        self, auth_env, oidc_env, monkeypatch
    ):
        oidc_env.scopes_supported = ["openid", "profile", "email"]
        monkeypatch.setattr(settings, "oidc_scopes", "openid profile email offline_access")
        _, provider = self._linked_provider(auth_env, oidc_env)
        assert provider.required_scopes == self.SCOPES
        _, tokens = self._sign_in(provider)
        assert tokens.refresh_token

    def test_session_survives_restart_with_persistent_fastmcp_home(
        self, auth_env, oidc_env, tmp_path, monkeypatch
    ):
        home = tmp_path / "fastmcp"
        monkeypatch.setattr(fastmcp.settings, "home", home)
        self._linked_provider(auth_env, oidc_env)

        def start():
            provider = build_auth_provider(settings)
            provider.get_routes(mcp_path="/mcp")
            return provider

        client, tokens = self._sign_in(start())
        assert any(path.is_file() for path in home.rglob("*"))

        for path in home.rglob("*"):
            path.chmod(0o755)  # as left by earlier versions
        restarted = start()
        for path in (home / "oauth-proxy", *(home / "oauth-proxy").rglob("*")):
            expected = 0o700 if path.is_dir() else 0o600
            assert stat.S_IMODE(path.stat().st_mode) == expected, path
        assert asyncio.run(restarted.verify_token(tokens.access_token)) is not None
        assert (
            asyncio.run(
                restarted.server.load_refresh_token(client, tokens.refresh_token)
            )
            is not None
        )
