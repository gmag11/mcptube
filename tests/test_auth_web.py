"""End-to-end tests for dashboard/API auth, personal tokens and OIDC linking."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import pytest
from oidc_fake import FakeOIDCServer
from starlette.testclient import TestClient

from mcptube.auth import AuthService, reset_login_throttle
from mcptube.auth_store import API_TOKEN_PREFIX, SESSION_COOKIE_NAME, hash_token
from mcptube.config import settings
from mcptube.ingestion.youtube import YouTubeExtractor
from mcptube.llm import LLMClient
from mcptube.models import Chapter, TranscriptSegment, Video
from mcptube.report_store import ReportStore
from mcptube.service import McpTubeService
from mcptube.storage.sqlite import SQLiteVideoRepository
from mcptube.wiki.engine import WikiEngine
from mcptube.wiki.models import VideoPage
from mcptube.wiki.storage import FileWikiRepository


def _sample_video() -> Video:
    return Video(
        video_id="dQw4w9WgXcQ",
        title="Intro to Machine Learning",
        description="A beginner's guide.",
        channel="TechChannel",
        duration=25.0,
        tags=["AI"],
        chapters=[Chapter(title="Introduction", start=0.0)],
        transcript=[TranscriptSegment(start=0.0, duration=5.0, text="Hello and welcome.")],
    )


@pytest.fixture
def auth_service(tmp_path):
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
    monkeypatch.setattr(settings, "frames_dir", tmp_path / "frames")
    monkeypatch.setattr(settings, "embedding_cache_dir", tmp_path / "models")
    monkeypatch.setattr(settings, "embedding_enabled", False)
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(settings, "public_url", "https://mcptube.example.test")
    monkeypatch.setattr(settings, "auth_cookie_secure", None)
    monkeypatch.setattr(settings, "auth_session_ttl_hours", 168)
    monkeypatch.setattr(settings, "oidc_issuer_url", None)
    monkeypatch.setattr(settings, "oidc_client_id", None)
    monkeypatch.setattr(settings, "oidc_client_secret", None)
    monkeypatch.setattr(settings, "oidc_display_name", "Authentik")
    monkeypatch.setattr(settings, "oidc_scopes", "openid profile email")
    monkeypatch.setattr(settings, "oidc_redirect_path", "/auth/callback")
    settings.ensure_dirs()
    reset_login_throttle()
    service = AuthService(settings)
    yield service
    reset_login_throttle()
    monkeypatch.undo()


@pytest.fixture
def web_service(tmp_path, auth_service):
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
def client(web_service):
    from mcptube import server

    with (
        patch.object(server, "_get_service", return_value=web_service),
        patch.object(server.mcp, "auth", None),
        TestClient(server.mcp.http_app(), base_url="https://testserver") as test_client,
    ):
        yield test_client


def _login(client, username: str, password: str):
    return client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )


@pytest.fixture
def oidc_provider(auth_service):
    provider = FakeOIDCServer()
    settings.oidc_issuer_url = provider.issuer
    settings.oidc_client_id = provider.client_id
    settings.oidc_client_secret = provider.client_secret
    yield provider
    provider.stop()


def _authorize_params(client, path: str = "/auth/oidc/login", **params) -> str:
    response = client.get(path, params=params, follow_redirects=False)
    assert response.status_code == 302
    return response.headers["location"]


class TestWebAuth:
    def test_public_and_protected_routes(self, client):
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/api/health").status_code == 200
        status = client.get("/api/auth/status")
        assert status.status_code == 200
        assert status.json()["enabled"] is True
        assert status.json()["provider"] == "local"
        assert client.get("/api/overview").status_code == 401
        assert client.get("/api/videos").status_code == 401
        assert client.get("/api/auth/me").status_code == 401

    def test_login_sets_cookie_and_returns_safe_profile(self, client, auth_service):
        auth_service.create_user("alice", "password-123", display_name="Alice", email="a@example.test")
        wrong = _login(client, "alice", "wrong-password")
        assert wrong.status_code == 401
        assert wrong.json()["code"] == "invalid_credentials"
        unknown = _login(client, "nobody", "password-123")
        assert unknown.status_code == 401
        assert unknown.json()["error"] == wrong.json()["error"]

        response = _login(client, "ALICE", "password-123")
        assert response.status_code == 200
        body = response.json()
        assert body["user"]["username"] == "alice"
        assert body["user"]["display_name"] == "Alice"
        assert "password_hash" not in body["user"]
        assert body["csrf_token"]
        set_cookie = response.headers["set-cookie"]
        assert "HttpOnly" in set_cookie
        assert "SameSite=lax" in set_cookie
        assert "Secure" in set_cookie
        assert "Path=/" in set_cookie
        assert SESSION_COOKIE_NAME in set_cookie

        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["username"] == "alice"
        assert me.json()["csrf_token"] == body["csrf_token"]
        overview = client.get("/api/overview")
        assert overview.status_code == 200
        assert overview.json()["stats"]["videos"] == 1

    def test_login_throttling(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        for _ in range(5):
            assert _login(client, "alice", "wrong-password").status_code == 401
        blocked = _login(client, "alice", "password-123")
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "too_many_attempts"

    def test_logout_requires_csrf_and_invalidates_session(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        csrf = _login(client, "alice", "password-123").json()["csrf_token"]
        old_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        assert client.post("/api/auth/logout").status_code == 403
        response = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
        assert response.status_code == 200
        assert client.get("/api/auth/me").status_code == 401
        client.cookies.set(SESSION_COOKIE_NAME, old_cookie)
        assert client.get("/api/auth/me").status_code == 401

    def test_expired_session_rejected(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        _login(client, "alice", "password-123")
        raw_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        with sqlite3.connect(settings.data_dir / "auth.db") as conn:
            conn.execute(
                "UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                (past, hash_token(raw_cookie)),
            )
        assert client.get("/api/auth/me").status_code == 401

    def test_disabled_user_loses_access(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        _login(client, "alice", "password-123")
        assert client.get("/api/auth/me").status_code == 200
        auth_service.set_active("alice", False)
        assert client.get("/api/auth/me").status_code == 401
        assert _login(client, "alice", "password-123").status_code == 401

    def test_password_change_keeps_current_session_and_revokes_others(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        _login(client, "alice", "password-123")
        first_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        second = _login(client, "alice", "password-123").json()["csrf_token"]
        wrong = client.post(
            "/api/auth/password",
            json={"current_password": "bad", "new_password": "new-password-456"},
            headers={"X-CSRF-Token": second},
        )
        assert wrong.status_code == 400
        changed = client.post(
            "/api/auth/password",
            json={"current_password": "password-123", "new_password": "new-password-456"},
            headers={"X-CSRF-Token": second},
        )
        assert changed.status_code == 200
        assert client.get("/api/auth/me").status_code == 200
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE_NAME, first_cookie)
        assert client.get("/api/auth/me").status_code == 401
        assert _login(client, "alice", "password-123").status_code == 401
        assert _login(client, "alice", "new-password-456").status_code == 200

    def test_csrf_and_bearer_token_flow(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        csrf = _login(client, "alice", "password-123").json()["csrf_token"]
        missing = client.post("/api/auth/tokens", json={"name": "CLI"})
        assert missing.status_code == 403
        assert missing.json()["code"] == "csrf_failed"
        created = client.post(
            "/api/auth/tokens",
            json={"name": "CLI", "expires_in_days": 30},
            headers={"X-CSRF-Token": csrf},
        )
        assert created.status_code == 201
        raw = created.json()["token"]
        assert raw.startswith(API_TOKEN_PREFIX)
        token_id = created.json()["api_token"]["id"]
        listed = client.get("/api/auth/tokens")
        assert listed.status_code == 200
        serialized = json.dumps(listed.json())
        assert raw not in serialized
        assert listed.json()["items"][0]["prefix"] == raw[: len(API_TOKEN_PREFIX) + 4]

        client.cookies.clear()
        assert client.get("/api/overview").status_code == 401
        headers = {"Authorization": f"Bearer {raw}"}
        assert client.get("/api/overview", headers=headers).status_code == 200
        second = client.post("/api/auth/tokens", json={"name": "API"}, headers=headers)
        assert second.status_code == 201
        revoked = client.delete(f"/api/auth/tokens/{token_id}", headers=headers)
        assert revoked.status_code == 200
        assert client.get("/api/overview", headers=headers).status_code == 401



class TestOidcFlow:
    def test_oidc_unlinked_identity_is_denied(self, client, auth_service, oidc_provider):
        authorize_url = _authorize_params(client)
        code = oidc_provider.issue_code(authorize_url, sub="unlinked-sub")
        callback = client.get(
            "/auth/callback", params={"code": code, "state": parse_qs(urlparse(authorize_url).query)["state"][0]},
            follow_redirects=False,
        )
        assert callback.status_code == 302
        assert callback.headers["location"] == "/?auth_error=oidc_unlinked"
        assert client.get("/api/auth/me").status_code == 401

    def test_link_login_unlink_flow(self, client, auth_service, oidc_provider):
        user = auth_service.create_user("alice", "password-123")
        csrf = _login(client, "alice", "password-123").json()["csrf_token"]

        authorize_url = _authorize_params(client, "/auth/oidc/link")
        code = oidc_provider.issue_code(
            authorize_url, sub="authentik-sub-1", email="alice@example.test", username="alice-ak"
        )
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        linked = client.get(
            "/auth/callback", params={"code": code, "state": state}, follow_redirects=False
        )
        assert linked.status_code == 302
        assert linked.headers["location"] == "/?auth_notice=linked#/account"
        me = client.get("/api/auth/me").json()
        assert me["user"]["oidc_identity"]["subject"] == "authentik-sub-1"
        assert me["user"]["oidc_identity"]["email"] == "alice@example.test"
        assert "oidc" in me["user"]["auth_methods"]
        assert auth_service.store.get_linked_user(oidc_provider.issuer, "authentik-sub-1").id == user.id

        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        assert client.get("/api/auth/me").status_code == 401

        authorize_url = _authorize_params(client)
        code = oidc_provider.issue_code(authorize_url, sub="authentik-sub-1")
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        callback = client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert callback.status_code == 302
        assert callback.headers["location"] == "/"
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["username"] == "alice"
        csrf = me.json()["csrf_token"]

        assert client.post("/api/auth/oidc/unlink").status_code == 403
        unlinked = client.post("/api/auth/oidc/unlink", headers={"X-CSRF-Token": csrf})
        assert unlinked.status_code == 200
        assert unlinked.json()["unlinked"] is True
        assert client.get("/api/auth/me").json()["user"]["oidc_identity"] is None

        # Existing local session remains valid, and password login still works.
        relogin = _login(client, "alice", "password-123")
        assert relogin.status_code == 200
        csrf = relogin.json()["csrf_token"]

        # Unlinked identity can no longer log in via OIDC.
        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        client.cookies.clear()
        authorize_url = _authorize_params(client)
        code = oidc_provider.issue_code(authorize_url, sub="authentik-sub-1")
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        denied = client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert denied.headers["location"] == "/?auth_error=oidc_unlinked"
        assert client.get("/api/auth/me").status_code == 401

    def test_oidc_email_claim_does_not_auto_link(self, client, auth_service, oidc_provider):
        auth_service.create_user("alice", "password-123", email="alice@example.test")
        authorize_url = _authorize_params(client)
        code = oidc_provider.issue_code(
            authorize_url, sub="random-sub", email="alice@example.test", username="alice"
        )
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        callback = client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert callback.headers["location"] == "/?auth_error=oidc_unlinked"
        assert auth_service.store.get_linked_user(oidc_provider.issuer, "random-sub") is None

    def test_invalid_callback_state_and_provider_error(self, client, oidc_provider):
        bad = client.get("/auth/callback", params={"code": "x", "state": "nope"}, follow_redirects=False)
        assert bad.status_code == 302
        assert bad.headers["location"] == "/?auth_error=oidc_invalid_state"

        authorize_url = _authorize_params(client)
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        denied = client.get(
            "/auth/callback", params={"error": "access_denied", "state": state}, follow_redirects=False
        )
        assert denied.status_code == 302
        assert denied.headers["location"] == "/?auth_error=oidc_denied"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"nonce": "wrong-nonce"},
            {"aud": "wrong-audience"},
            {"bad_signature": True},
            {"expired": True},
            {"iss": "https://wrong.example.test"},
        ],
    )
    def test_invalid_id_token_rejected(self, client, auth_service, oidc_provider, overrides):
        auth_service.create_user("alice", "password-123")
        _login(client, "alice", "password-123")
        authorize_url = _authorize_params(client, "/auth/oidc/link")
        code = oidc_provider.issue_code(authorize_url, **overrides)
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        callback = client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert callback.headers["location"] == "/?auth_error=oidc_failed#/account"
        me = client.get("/api/auth/me").json()
        assert me["user"]["oidc_identity"] is None

    def test_link_requires_authenticated_session(self, client, auth_service, oidc_provider):
        no_session = client.get("/auth/oidc/link", follow_redirects=False)
        assert no_session.status_code == 302
        assert no_session.headers["location"] == "/?auth_error=login_required#/account"

        auth_service.create_user("alice", "password-123")
        _login(client, "alice", "password-123")
        authorize_url = _authorize_params(client, "/auth/oidc/link")
        code = oidc_provider.issue_code(authorize_url, sub="sub-1")
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        client.cookies.clear()
        callback = client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert callback.headers["location"] == "/?auth_error=login_required#/account"
        assert auth_service.store.get_linked_user(oidc_provider.issuer, "sub-1") is None

    def test_link_conflicts_and_idempotent_relink(self, client, auth_service, oidc_provider):
        auth_service.create_user("alice", "password-123")
        auth_service.create_user("bob", "password-123")
        _login(client, "alice", "password-123")

        def link_as_current_user(sub: str, **overrides):
            authorize_url = _authorize_params(client, "/auth/oidc/link")
            code = oidc_provider.issue_code(authorize_url, sub=sub, **overrides)
            state = parse_qs(urlparse(authorize_url).query)["state"][0]
            return client.get(
                "/auth/callback", params={"code": code, "state": state}, follow_redirects=False
            )

        first = link_as_current_user("shared-sub")
        assert first.headers["location"] == "/?auth_notice=linked#/account"
        again = link_as_current_user("shared-sub")
        assert again.headers["location"] == "/?auth_notice=linked#/account"

        conflict = link_as_current_user("different-sub")
        assert conflict.headers["location"] == "/?auth_error=oidc_conflict#/account"

        client.cookies.clear()
        bob_csrf = _login(client, "bob", "password-123").json()["csrf_token"]
        stolen = link_as_current_user("shared-sub")
        assert stolen.headers["location"] == "/?auth_error=oidc_already_linked#/account"
        assert bob_csrf

    def test_link_callback_rejects_different_session_user(self, client, auth_service, oidc_provider):
        auth_service.create_user("alice", "password-123")
        auth_service.create_user("bob", "password-123")
        _login(client, "alice", "password-123")
        authorize_url = _authorize_params(client, "/auth/oidc/link")
        code = oidc_provider.issue_code(authorize_url, sub="sub-swap")
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        alice_cookie = client.cookies.get(SESSION_COOKIE_NAME)
        _login(client, "bob", "password-123")
        callback = client.get("/auth/callback", params={"code": code, "state": state}, follow_redirects=False)
        assert callback.headers["location"] == "/?auth_error=login_required#/account"
        assert auth_service.store.get_linked_user(oidc_provider.issuer, "sub-swap") is None
        assert alice_cookie

    def test_provider_outage_keeps_local_login_working(self, client, auth_service):
        auth_service.create_user("alice", "password-123")
        settings.oidc_issuer_url = "http://127.0.0.1:1"
        settings.oidc_client_id = "client-id"
        settings.oidc_client_secret = "client-secret"
        outage = client.get("/auth/oidc/login", follow_redirects=False)
        assert outage.status_code == 302
        assert outage.headers["location"] == "/?auth_error=provider_unavailable"
        assert _login(client, "alice", "password-123").status_code == 200


class TestRegistrationAndAdmin:
    def test_registration_first_user_admin_and_second_regular(self, client, auth_service):
        status = client.get("/api/auth/status").json()
        assert status["local_enabled"] is True
        assert status["registration_enabled"] is True
        first = client.post(
            "/api/auth/register",
            json={"username": "founder", "password": "password-123", "display_name": "Founder"},
        )
        assert first.status_code == 201
        body = first.json()
        assert body["user"]["username"] == "founder"
        assert body["user"]["is_admin"] is True
        assert body["csrf_token"]
        assert SESSION_COOKIE_NAME in first.headers["set-cookie"]
        assert client.get("/api/auth/me").json()["user"]["username"] == "founder"

        duplicate = client.post(
            "/api/auth/register",
            json={"username": "FOUNDER", "password": "password-123"},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "username_exists"

        second = client.post(
            "/api/auth/register",
            json={"username": "member", "password": "password-123"},
        )
        assert second.status_code == 201
        assert second.json()["user"]["is_admin"] is False

        bad_password = client.post(
            "/api/auth/register",
            json={"username": "third", "password": "short"},
        )
        assert bad_password.status_code == 400
        bad_name = client.post(
            "/api/auth/register",
            json={"username": "bad name", "password": "password-123"},
        )
        assert bad_name.status_code == 400

    def test_admin_can_disable_and_enable_registration(self, client, auth_service):
        admin_login = _login(client, "admin", "password-123")
        assert admin_login.status_code == 401
        admin = auth_service.create_user("admin", "password-123")
        assert admin.is_admin is True
        auth_service.create_user("member", "password-123")
        csrf = _login(client, "admin", "password-123").json()["csrf_token"]

        assert client.post("/api/admin/registration").status_code == 403
        assert client.post(
            "/api/admin/registration",
            json={"enabled": False},
            headers={"X-CSRF-Token": csrf},
        ).status_code == 200
        assert client.get("/api/auth/status").json()["registration_enabled"] is False
        client.cookies.clear()
        rejected = client.post(
            "/api/auth/register",
            json={"username": "newbie", "password": "password-123"},
        )
        assert rejected.status_code == 403
        assert rejected.json()["code"] == "registration_disabled"
        assert auth_service.store.get_user_by_username("newbie") is None

        login_member = _login(client, "member", "password-123")
        member_csrf = login_member.json()["csrf_token"]
        forbidden = client.post(
            "/api/admin/registration",
            json={"enabled": True},
            headers={"X-CSRF-Token": member_csrf},
        )
        assert forbidden.status_code == 403

    def test_disable_local_login_blocks_password_and_registration(self, client, auth_service):
        admin = auth_service.create_user("admin", "password-123")
        assert admin.is_admin is True
        auth_service.create_user("member", "password-123")
        csrf = _login(client, "admin", "password-123").json()["csrf_token"]

        toggled = client.post(
            "/api/admin/local-login",
            json={"enabled": False},
            headers={"X-CSRF-Token": csrf},
        )
        assert toggled.status_code == 200
        status = client.get("/api/auth/status").json()
        assert status["local_enabled"] is False
        assert status["registration_enabled"] is False
        # Existing session still works.
        assert client.get("/api/auth/me").status_code == 200
        client.cookies.clear()
        assert _login(client, "member", "password-123").status_code == 403
        assert _login(client, "member", "password-123").json()["code"] == "local_login_disabled"
        blocked_reg = client.post(
            "/api/auth/register",
            json={"username": "blocked", "password": "password-123"},
        )
        assert blocked_reg.status_code == 403
        assert auth_service.store.get_user_by_username("blocked") is None

        # Admin session can restore it.
        _login(client, "admin", "password-123")
        assert _login(client, "admin", "password-123").status_code == 403
        # Use CLI/service setting directly as break-glass.
        auth_service.store.set_setting("local_login_enabled", "1")
        assert client.get("/api/auth/status").json()["local_enabled"] is True
        restored = _login(client, "member", "password-123")
        assert restored.status_code == 200

    def test_non_admin_cannot_toggle_local_login(self, client, auth_service):
        auth_service.create_user("admin", "password-123")
        auth_service.create_user("member", "password-123")
        csrf = _login(client, "member", "password-123").json()["csrf_token"]
        forbidden = client.post(
            "/api/admin/local-login",
            json={"enabled": False},
            headers={"X-CSRF-Token": csrf},
        )
        assert forbidden.status_code == 403
        assert auth_service.store.get_setting("local_login_enabled") is None

    def test_oidc_login_still_works_when_local_login_disabled(
        self, client, auth_service, oidc_provider
    ):
        admin = auth_service.create_user("admin", "password-123")
        assert admin.is_admin
        csrf = _login(client, "admin", "password-123").json()["csrf_token"]
        authorize_url = _authorize_params(client, "/auth/oidc/link")
        code = oidc_provider.issue_code(authorize_url, sub="oidc-only-sub")
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        linked = client.get(
            "/auth/callback", params={"code": code, "state": state}, follow_redirects=False
        )
        assert linked.status_code == 302
        assert linked.headers["location"] == "/?auth_notice=linked#/account"

        disabled = client.post(
            "/api/admin/local-login",
            json={"enabled": False},
            headers={"X-CSRF-Token": csrf},
        )
        assert disabled.status_code == 200
        assert _login(client, "admin", "password-123").status_code == 403

        client.cookies.clear()
        authorize_url = _authorize_params(client)
        code = oidc_provider.issue_code(authorize_url, sub="oidc-only-sub")
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        callback = client.get(
            "/auth/callback", params={"code": code, "state": state}, follow_redirects=False
        )
        assert callback.status_code == 302
        assert callback.headers["location"] == "/"
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["user"]["username"] == "admin"


class TestUnlinkLockoutProtection:
    def _link_current_user(self, client, oidc_provider, sub: str):
        authorize_url = _authorize_params(client, "/auth/oidc/link")
        code = oidc_provider.issue_code(authorize_url, sub=sub)
        state = parse_qs(urlparse(authorize_url).query)["state"][0]
        response = client.get(
            "/auth/callback", params={"code": code, "state": state}, follow_redirects=False
        )
        assert response.headers["location"] == "/?auth_notice=linked#/account"

    def test_admin_unlink_reenables_local_login(self, client, auth_service, oidc_provider):
        admin = auth_service.create_user("admin", "password-123")
        assert admin.is_admin
        csrf = _login(client, "admin", "password-123").json()["csrf_token"]
        self._link_current_user(client, oidc_provider, "admin-oidc-sub")
        disabled = client.post(
            "/api/admin/local-login",
            json={"enabled": False},
            headers={"X-CSRF-Token": csrf},
        )
        assert disabled.status_code == 200
        assert client.get("/api/auth/status").json()["local_enabled"] is False

        unlinked = client.post("/api/auth/oidc/unlink", headers={"X-CSRF-Token": csrf})
        assert unlinked.status_code == 200
        body = unlinked.json()
        assert body["unlinked"] is True
        assert body["auto_enabled_local_login"] is True
        assert body["local_enabled"] is True
        assert body["auth"]["local_enabled"] is True
        assert client.get("/api/auth/status").json()["local_enabled"] is True
        me = client.get("/api/auth/me").json()
        assert me["user"]["oidc_identity"] is None
        assert me["auth"]["local_enabled"] is True

        # Password login works again after signing out.
        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        client.cookies.clear()
        assert _login(client, "admin", "password-123").status_code == 200

    def test_non_admin_unlink_does_not_change_local_login_setting(
        self, client, auth_service, oidc_provider
    ):
        auth_service.create_user("admin", "password-123")
        member = auth_service.create_user("member", "password-123")
        assert member.is_admin is False
        csrf = _login(client, "member", "password-123").json()["csrf_token"]
        self._link_current_user(client, oidc_provider, "member-oidc-sub")
        auth_service.store.set_local_login_enabled(False)
        assert client.get("/api/auth/status").json()["local_enabled"] is False
        unlinked = client.post("/api/auth/oidc/unlink", headers={"X-CSRF-Token": csrf})
        assert unlinked.status_code == 200
        body = unlinked.json()
        assert body["unlinked"] is True
        assert body["auto_enabled_local_login"] is False
        assert body["local_enabled"] is False
        status = client.get("/api/auth/status").json()
        assert status["local_enabled"] is False
        assert status["registration_enabled"] is False
        assert auth_service.store.get_setting("local_login_enabled") == "0"
