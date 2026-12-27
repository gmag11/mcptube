"""Tests for auth database, password hashing, sessions, tokens and identity links."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from typer.testing import CliRunner

from mcptube.auth_store import (
    API_TOKEN_PREFIX,
    AuthStore,
    IdentityAlreadyLinkedError,
    IdentityLinkConflictError,
    InvalidPasswordError,
    UserExistsError,
    UserNotFoundError,
    hash_password,
    hash_token,
    password_needs_rehash,
    verify_password,
)


@pytest.fixture
def store(tmp_path) -> AuthStore:
    return AuthStore(tmp_path / "auth.db")


class TestPasswordHashing:
    def test_hash_and_verify_roundtrip(self):
        encoded = hash_password("correct horse battery")
        assert encoded.startswith("scrypt$")
        assert "correct horse battery" not in encoded
        assert verify_password("correct horse battery", encoded) is True
        assert verify_password("wrong password", encoded) is False
        assert password_needs_rehash(encoded) is False

    def test_hash_uses_unique_salts(self):
        first = hash_password("same-password-123")
        second = hash_password("same-password-123")
        assert first != second
        assert verify_password("same-password-123", first) is True
        assert verify_password("same-password-123", second) is True

    def test_invalid_hash_formats_fail_verification(self):
        for encoded in ["", "not-a-hash", "scrypt$bad", "argon2$1$2$3$4$5", "scrypt$0$8$1$YQ==$YQ=="]:
            assert verify_password("whatever", encoded) is False
        assert password_needs_rehash("garbage") is True

    def test_short_password_rejected(self):
        with pytest.raises(InvalidPasswordError):
            hash_password("short")

    def test_outdated_parameters_detected(self):
        encoded = hash_password("long-enough-password", n=2**12)
        assert password_needs_rehash(encoded) is True

    def test_verify_supports_non_default_parameters(self):
        encoded = hash_password("long-enough-password", n=2**12, r=8, p=2)
        assert verify_password("long-enough-password", encoded) is True


class TestAuthStoreUsers:
    def test_create_get_list_and_duplicate_case_insensitive(self, store):
        user = store.create_user("Alice", "password-123", display_name="Alice A", email="a@example.test")
        assert user.username == "Alice"
        assert store.get_user(user.id).display_name == "Alice A"
        assert store.get_user_by_username("alice").id == user.id
        assert store.count_users() == 1
        assert [u.username for u in store.list_users()] == ["Alice"]
        with pytest.raises(UserExistsError):
            store.create_user("ALICE", "password-123")

    def test_invalid_username_rejected(self, store):
        for username in ["", "a", "bad name", "../etc", "x" * 70]:
            with pytest.raises(ValueError):
                store.create_user(username, "password-123")

    def test_authenticate_local_valid_invalid_and_disabled(self, store):
        user = store.create_user("bob", "password-123")
        assert store.authenticate_local("BOB", "password-123").id == user.id
        assert store.authenticate_local("bob", "wrong-password") is None
        assert store.authenticate_local("nobody", "password-123") is None
        store.set_active(user.id, False)
        assert store.authenticate_local("bob", "password-123") is None

    def test_password_rehash_on_login(self, store):
        user = store.create_user("carol", "password-123")
        old_hash = hash_password("password-123", n=2**12)
        store.update_password_hash(user.id, old_hash)
        assert store.authenticate_local("carol", "password-123").id == user.id
        row = store.get_user_auth_row("carol")
        assert row is not None
        assert password_needs_rehash(row[1]) is False

    def test_set_password_revokes_sessions_and_tokens(self, store):
        user = store.create_user("dave", "password-123")
        raw_session, _ = store.create_session(user.id, 24)
        raw_token, _ = store.create_api_token(user.id, "laptop")
        store.set_password(user.id, "new-password-456")
        assert store.authenticate_local("dave", "password-123") is None
        assert store.authenticate_local("dave", "new-password-456").id == user.id
        assert store.get_session(raw_session) is None
        assert store.verify_api_token(raw_token) is None

    def test_set_password_can_keep_one_session(self, store):
        user = store.create_user("erin", "password-123")
        keep_raw, _ = store.create_session(user.id, 24)
        drop_raw, _ = store.create_session(user.id, 24)
        keep_hash = hash_token(keep_raw)
        store.set_password(user.id, "new-password-456", keep_session_hash=keep_hash)
        assert store.get_session(keep_raw) is not None
        assert store.get_session(drop_raw) is None

    def test_set_password_unknown_user(self, store):
        with pytest.raises(UserNotFoundError):
            store.set_password(999, "password-123")


class TestSessionsAndTokens:
    def test_session_lifecycle_and_expiry(self, store):
        user = store.create_user("frank", "password-123")
        raw, session = store.create_session(user.id, 24)
        assert raw.encode() not in store.db_path.read_bytes()
        assert session.csrf_token
        record = store.get_session_user(raw)
        assert record is not None
        assert record[1].id == user.id
        assert store.delete_session(raw) is True
        assert store.get_session_user(raw) is None
        assert store.delete_session(raw) is False

        expired_raw, _ = store.create_session(user.id, 24)
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        with sqlite3.connect(store.db_path) as conn:
            conn.execute(
                "UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                (past, hash_token(expired_raw)),
            )
        assert store.get_session_user(expired_raw) is None

    def test_disabled_user_session_invalidated(self, store):
        user = store.create_user("grace", "password-123")
        raw, _ = store.create_session(user.id, 24)
        store.set_active(user.id, False)
        assert store.get_session_user(raw) is None
        store.set_active(user.id, True)
        raw2, _ = store.create_session(user.id, 24)
        assert store.get_session_user(raw2) is not None

    def test_api_token_created_hashed_and_verified(self, store):
        user = store.create_user("heidi", "password-123")
        raw, token = store.create_api_token(user.id, "automation")
        assert raw.startswith(API_TOKEN_PREFIX)
        assert token.token_prefix == raw[: len(API_TOKEN_PREFIX) + 4]
        assert raw.encode() not in store.db_path.read_bytes()
        assert store.verify_api_token(raw).id == user.id
        listed = store.list_api_tokens(user.id)
        assert len(listed) == 1
        assert listed[0].last_used_at is not None
        assert store.verify_api_token("mcpt_pat_unknown") is None
        assert store.verify_api_token(raw + "x") is None

    def test_api_token_revoke_expiry_and_disabled_user(self, store):
        user = store.create_user("ivan", "password-123")
        raw, token = store.create_api_token(user.id, "one")
        assert store.revoke_api_token(user.id, token.id) is True
        assert store.verify_api_token(raw) is None
        assert store.revoke_api_token(user.id, token.id) is False

        raw2, _ = store.create_api_token(
            user.id, "expired", expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
        assert store.verify_api_token(raw2) is None

        raw3, _ = store.create_api_token(user.id, "active")
        store.set_active(user.id, False)
        assert store.verify_api_token(raw3) is None
        store.set_active(user.id, True)
        assert store.verify_api_token(raw3) is None

    def test_revoke_token_scoped_to_owner(self, store):
        alice = store.create_user("alice", "password-123")
        bob = store.create_user("bob", "password-123")
        _, token = store.create_api_token(alice.id, "mine")
        assert store.revoke_api_token(bob.id, token.id) is False
        assert store.revoke_api_token(alice.id, token.id) is True

    def test_invalid_token_name(self, store):
        user = store.create_user("judy", "password-123")
        with pytest.raises(ValueError):
            store.create_api_token(user.id, "")


class TestOidcIdentities:
    def test_link_resolve_and_unlink(self, store):
        user = store.create_user("kate", "password-123")
        identity = store.link_oidc_identity(
            user.id, "https://id.example.test/app", "sub-1", email="k@example.test", username="kate"
        )
        assert identity.user_id == user.id
        assert store.get_linked_user("https://id.example.test/app", "sub-1").id == user.id
        assert store.get_user_identity(user.id, "https://id.example.test/app").subject == "sub-1"
        assert store.unlink_oidc_identity(user.id, "https://id.example.test/app") is True
        assert store.get_linked_user("https://id.example.test/app", "sub-1") is None
        assert store.unlink_oidc_identity(user.id, "https://id.example.test/app") is False

    def test_relink_same_identity_is_idempotent(self, store):
        user = store.create_user("liam", "password-123")
        first = store.link_oidc_identity(user.id, "prov", "sub-1")
        second = store.link_oidc_identity(user.id, "prov", "sub-1")
        assert first.id == second.id
        with sqlite3.connect(store.db_path) as conn:
            count = conn.execute("SELECT COUNT(*) FROM oidc_identities").fetchone()[0]
        assert count == 1

    def test_identity_linked_to_other_user_conflict(self, store):
        alice = store.create_user("alice", "password-123")
        bob = store.create_user("bob", "password-123")
        store.link_oidc_identity(alice.id, "prov", "sub-1")
        with pytest.raises(IdentityAlreadyLinkedError):
            store.link_oidc_identity(bob.id, "prov", "sub-1")

    def test_user_different_identity_conflict(self, store):
        user = store.create_user("mona", "password-123")
        store.link_oidc_identity(user.id, "prov", "sub-1")
        with pytest.raises(IdentityLinkConflictError):
            store.link_oidc_identity(user.id, "prov", "sub-2")

    def test_link_unknown_user(self, store):
        with pytest.raises(UserNotFoundError):
            store.link_oidc_identity(999, "prov", "sub")

    def test_oidc_state_is_single_use_and_expires(self, store):
        store.save_oidc_state(
            state="state-1",
            nonce="nonce-1",
            code_verifier="verifier",
            provider="prov",
            mode="login",
            link_user_id=None,
            next_path="/",
        )
        flow = store.consume_oidc_state("state-1")
        assert flow is not None and flow.nonce == "nonce-1"
        assert store.consume_oidc_state("state-1") is None
        assert store.consume_oidc_state("unknown") is None

        store.save_oidc_state(
            state="state-old",
            nonce="n",
            code_verifier="v",
            provider="prov",
            mode="login",
            link_user_id=None,
            next_path="/",
            ttl_seconds=-1,
        )
        assert store.consume_oidc_state("state-old") is None


class TestAuthCli:
    def test_cli_creates_user_and_token_without_password_flags(self, tmp_path, monkeypatch):
        from mcptube import cli
        from mcptube.config import settings

        monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
        runner = CliRunner()
        result = runner.invoke(
            cli.app,
            ["auth", "create-user", "zoe", "--email", "zoe@example.test"],
            input="password-123\npassword-123\n",
        )
        assert result.exit_code == 0, result.output
        assert "Created user: zoe" in result.output

        listed = runner.invoke(cli.app, ["auth", "list-users"])
        assert listed.exit_code == 0
        assert "zoe" in listed.output

        token = runner.invoke(cli.app, ["auth", "create-token", "zoe", "--name", "CI"])
        assert token.exit_code == 0, token.output
        assert API_TOKEN_PREFIX in token.output

        reset = runner.invoke(
            cli.app,
            ["auth", "set-password", "zoe"],
            input="new-password-456\nnew-password-456\n",
        )
        assert reset.exit_code == 0
        assert "sessions revoked" in reset.output

        disabled = runner.invoke(cli.app, ["auth", "disable-user", "zoe"])
        assert disabled.exit_code == 0
        assert "Disabled user: zoe" in disabled.output
        enabled = runner.invoke(cli.app, ["auth", "enable-user", "zoe"])
        assert enabled.exit_code == 0

    def test_cli_missing_user_returns_error(self, tmp_path, monkeypatch):
        from mcptube import cli
        from mcptube.config import settings

        monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
        runner = CliRunner()
        result = runner.invoke(cli.app, ["auth", "disable-user", "missing"])
        assert result.exit_code == 1
        result = runner.invoke(cli.app, ["auth", "create-token", "missing"])
        assert result.exit_code == 1


class TestAdminAndSettings:
    def test_first_user_is_admin_and_others_are_not(self, store):
        first = store.create_user("first", "password-123")
        second = store.create_user("second", "password-123")
        assert first.is_admin is True
        assert second.is_admin is False
        assert [u.is_admin for u in store.list_users()] == [True, False]

    def test_registration_setting_default_and_override(self, store):
        assert store.get_registration_enabled(True) is True
        store.set_registration_enabled(False)
        assert store.get_registration_enabled(True) is False
        store.set_registration_enabled(True)
        assert store.get_registration_enabled(False) is True

    def test_migrates_version_1_database_to_admin_support(self, tmp_path):
        db_path = tmp_path / "legacy.db"
        with sqlite3.connect(db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL,
                    username_normalized TEXT NOT NULL UNIQUE,
                    display_name TEXT,
                    email TEXT,
                    password_hash TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE oidc_identities (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    email TEXT,
                    username TEXT,
                    linked_at TEXT NOT NULL,
                    UNIQUE(provider, subject),
                    UNIQUE(user_id, provider)
                );
                CREATE TABLE sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    csrf_token TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                );
                CREATE TABLE api_tokens (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    token_prefix TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT,
                    expires_at TEXT,
                    revoked_at TEXT
                );
                CREATE TABLE oidc_states (
                    state_hash TEXT PRIMARY KEY,
                    nonce TEXT NOT NULL,
                    code_verifier TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    link_user_id INTEGER,
                    next_path TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                PRAGMA user_version = 1;
                """
            )
            now = "2026-01-01T00:00:00+00:00"
            conn.execute(
                """
                INSERT INTO users (username, username_normalized, password_hash, is_active, created_at, updated_at)
                VALUES ('legacy', 'legacy', ?, 1, ?, ?)
                """,
                (hash_password("password-123"), now, now),
            )
        migrated = AuthStore(db_path)
        user = migrated.get_user_by_username("legacy")
        assert user is not None
        assert user.is_admin is True
        assert migrated.get_registration_enabled(True) is True
        assert migrated.get_setting("missing") is None

    def test_cli_set_registration_and_local_login(self, tmp_path, monkeypatch):
        from mcptube import cli
        from mcptube.config import settings

        monkeypatch.setattr(settings, "data_dir", tmp_path / "data")
        runner = CliRunner()
        result = runner.invoke(cli.app, ["auth", "set-registration", "off"])
        assert result.exit_code == 0
        result = runner.invoke(cli.app, ["auth", "set-local-login", "off"])
        assert result.exit_code == 0
        service_store = AuthStore(tmp_path / "data" / "auth.db")
        assert service_store.get_registration_enabled(True) is False
        assert service_store.get_setting("local_login_enabled") == "0"
        bad = runner.invoke(cli.app, ["auth", "set-local-login", "maybe"])
        assert bad.exit_code == 1


def test_auth_database_is_private_even_if_created_by_older_version(tmp_path):
    path = tmp_path / "auth.db"
    AuthStore(path)
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    AuthStore(path).create_user("alice", "password-123")
    assert path.stat().st_mode & 0o777 == 0o600
