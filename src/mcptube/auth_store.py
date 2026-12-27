"""SQLite persistence and credential primitives for MCPTube authentication."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PASSWORD_MIN_LENGTH = 8
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64
SCRYPT_MAXMEM = 64 * 1024 * 1024
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{1,63}$")
SESSION_COOKIE_NAME = "mcptube_session"
API_TOKEN_PREFIX = "mcpt_pat_"


class AuthError(Exception):
    """Base class for authentication errors."""


class UserExistsError(AuthError):
    """Raised when a username already exists."""


class UserNotFoundError(AuthError):
    """Raised when a local user does not exist."""


class InvalidPasswordError(AuthError):
    """Raised when a password does not satisfy policy or verification."""


class IdentityAlreadyLinkedError(AuthError):
    """Raised when an OIDC identity is linked to another local user."""


class IdentityLinkConflictError(AuthError):
    """Raised when a local user already has a different identity for a provider."""


def utcnow() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(UTC)


def to_iso(value: datetime) -> str:
    """Serialize a datetime to a stable UTC ISO-8601 string."""
    return value.astimezone(UTC).isoformat()


def from_iso(value: str) -> datetime:
    """Parse an ISO-8601 timestamp stored in the database."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def normalize_username(username: str) -> str:
    """Return the canonical lookup key for a username."""
    return username.strip().lower()


def validate_username(username: str) -> str:
    """Validate and return a trimmed username."""
    cleaned = username.strip()
    if not USERNAME_PATTERN.match(cleaned):
        raise ValueError(
            "Username must be 2-64 characters using letters, numbers, '.', '_', '-', '@'."
        )
    return cleaned


def validate_password(password: str) -> None:
    """Enforce the minimum local password policy."""
    if not isinstance(password, str) or len(password) < PASSWORD_MIN_LENGTH:
        raise InvalidPasswordError(
            f"Password must be at least {PASSWORD_MIN_LENGTH} characters long."
        )


def hash_password(password: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    """Hash a password with scrypt and a per-password random salt."""
    validate_password(password)
    salt = os.urandom(16)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        dklen=SCRYPT_DKLEN,
        maxmem=SCRYPT_MAXMEM,
    )
    return "$".join(
        (
            "scrypt",
            str(n),
            str(r),
            str(p),
            base64.urlsafe_b64encode(salt).decode("ascii"),
            base64.urlsafe_b64encode(derived).decode("ascii"),
        )
    )


def _parse_password_hash(encoded: str) -> tuple[int, int, int, bytes, bytes] | None:
    try:
        scheme, n_raw, r_raw, p_raw, salt_raw, hash_raw = encoded.split("$")
        if scheme != "scrypt":
            return None
        n, r, p = int(n_raw), int(r_raw), int(p_raw)
        if n <= 1 or n & (n - 1) or r <= 0 or p <= 0:
            return None
        if n > 2**20 or r > 32 or p > 16:
            return None
        salt = base64.urlsafe_b64decode(salt_raw.encode("ascii"))
        expected = base64.urlsafe_b64decode(hash_raw.encode("ascii"))
        if not salt or not expected:
            return None
        return n, r, p, salt, expected
    except (ValueError, TypeError):
        return None


def verify_password(password: str, encoded: str) -> bool:
    """Verify a password against a stored scrypt hash."""
    parsed = _parse_password_hash(encoded)
    if parsed is None or not isinstance(password, str):
        return False
    n, r, p, salt, expected = parsed
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=max(SCRYPT_MAXMEM, 256 * r * n),
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(derived, expected)


def password_needs_rehash(encoded: str) -> bool:
    """Return whether a stored hash uses outdated parameters."""
    parsed = _parse_password_hash(encoded)
    if parsed is None:
        return True
    n, r, p, _, _ = parsed
    return (n, r, p) != (SCRYPT_N, SCRYPT_R, SCRYPT_P)


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return hash_password("mcptube-dummy-password")


def hash_token(token: str) -> str:
    """Hash a high-entropy bearer/session token for storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class User:
    id: int
    username: str
    display_name: str | None
    email: str | None
    is_active: bool
    is_admin: bool
    created_at: str
    updated_at: str

    @property
    def label(self) -> str:
        return self.display_name or self.username


@dataclass(frozen=True)
class OidcIdentity:
    id: int
    user_id: int
    provider: str
    subject: str
    email: str | None
    username: str | None
    linked_at: str


@dataclass(frozen=True)
class Session:
    token_hash: str
    user_id: int
    csrf_token: str
    created_at: str
    expires_at: str
    last_seen_at: str


@dataclass(frozen=True)
class ApiToken:
    id: int
    user_id: int
    name: str
    token_prefix: str
    created_at: str
    last_used_at: str | None
    expires_at: str | None
    revoked_at: str | None

    @property
    def active(self) -> bool:
        return not (
            self.revoked_at
            or (self.expires_at and from_iso(self.expires_at) <= utcnow())
        )


@dataclass(frozen=True)
class OidcFlowState:
    state_hash: str
    nonce: str
    code_verifier: str
    provider: str
    mode: str
    link_user_id: int | None
    next_path: str
    created_at: str
    expires_at: str


class AuthStore:
    """SQLite-backed store for users, identities, sessions and API tokens."""

    SCHEMA_VERSION = 2

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._restrict_permissions()
        self._initialize()

    def _restrict_permissions(self) -> None:
        """Keep credentials readable by the owner only, also for existing files."""
        # SQLite gives its journal/WAL files the permissions of the database.
        try:
            self.db_path.touch(mode=0o600)
            self.db_path.chmod(0o600)
        except OSError as exc:
            logger.warning("Could not restrict permissions of %s: %s", self.db_path, exc)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _initialize(self) -> None:
        with self._connect() as conn:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if version >= self.SCHEMA_VERSION:
                return
            if version == 0:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        username TEXT NOT NULL,
                        username_normalized TEXT NOT NULL UNIQUE,
                        display_name TEXT,
                        email TEXT,
                        password_hash TEXT NOT NULL,
                        is_active INTEGER NOT NULL DEFAULT 1,
                        is_admin INTEGER NOT NULL DEFAULT 0,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS oidc_identities (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        provider TEXT NOT NULL,
                        subject TEXT NOT NULL,
                        email TEXT,
                        username TEXT,
                        linked_at TEXT NOT NULL,
                        UNIQUE(provider, subject),
                        UNIQUE(user_id, provider)
                    );

                    CREATE TABLE IF NOT EXISTS sessions (
                        token_hash TEXT PRIMARY KEY,
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        csrf_token TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS api_tokens (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                        name TEXT NOT NULL,
                        token_prefix TEXT NOT NULL,
                        token_hash TEXT NOT NULL UNIQUE,
                        created_at TEXT NOT NULL,
                        last_used_at TEXT,
                        expires_at TEXT,
                        revoked_at TEXT
                    );

                    CREATE TABLE IF NOT EXISTS oidc_states (
                        state_hash TEXT PRIMARY KEY,
                        nonce TEXT NOT NULL,
                        code_verifier TEXT NOT NULL,
                        provider TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        link_user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                        next_path TEXT NOT NULL,
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS auth_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );
                    """
                )
            elif version < 2:
                columns = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(users)").fetchall()
                }
                if "is_admin" not in columns:
                    conn.execute(
                        "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0"
                    )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS auth_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    UPDATE users SET is_admin = 1
                    WHERE id = (SELECT MIN(id) FROM users)
                      AND NOT EXISTS (SELECT 1 FROM users WHERE is_admin = 1)
                    """
                )
            conn.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")

    @staticmethod
    def _user_from_row(row: sqlite3.Row | None) -> User | None:
        if row is None:
            return None
        return User(
            id=row["id"],
            username=row["username"],
            display_name=row["display_name"],
            email=row["email"],
            is_active=bool(row["is_active"]),
            is_admin=bool(row["is_admin"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # --- Users ---

    def create_user(
        self,
        username: str,
        password: str,
        *,
        display_name: str | None = None,
        email: str | None = None,
        is_active: bool = True,
    ) -> User:
        cleaned = validate_username(username)
        normalized = normalize_username(cleaned)
        password_hash = hash_password(password)
        now = to_iso(utcnow())
        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS auth_settings (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    )
                    """
                )
                is_first = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
                cursor = conn.execute(
                    """
                    INSERT INTO users (
                        username, username_normalized, display_name, email,
                        password_hash, is_active, is_admin, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cleaned,
                        normalized,
                        display_name,
                        email,
                        password_hash,
                        1 if is_active else 0,
                        1 if is_first else 0,
                        now,
                        now,
                    ),
                )
                user_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise UserExistsError(f"User already exists: {cleaned}") from exc
        user = self.get_user(user_id)
        assert user is not None
        return user

    def get_user(self, user_id: int) -> User | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return self._user_from_row(row)

    def get_user_by_username(self, username: str) -> User | None:
        normalized = normalize_username(username)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username_normalized = ?", (normalized,)
            ).fetchone()
        return self._user_from_row(row)

    def get_user_auth_row(self, username: str) -> tuple[User, str] | None:
        normalized = normalize_username(username)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username_normalized = ?", (normalized,)
            ).fetchone()
        user = self._user_from_row(row)
        if user is None or row is None:
            return None
        return user, row["password_hash"]

    def list_users(self) -> list[User]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY username_normalized").fetchall()
        return [user for row in rows if (user := self._user_from_row(row)) is not None]

    def count_users(self, *, active_only: bool = False) -> int:
        query = "SELECT COUNT(*) FROM users"
        if active_only:
            query += " WHERE is_active = 1"
        with self._connect() as conn:
            return int(conn.execute(query).fetchone()[0])

    def update_password_hash(self, user_id: int, password_hash: str) -> None:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (password_hash, to_iso(utcnow()), user_id),
            )
            if cursor.rowcount == 0:
                raise UserNotFoundError(f"User not found: {user_id}")

    def set_password(
        self,
        user_id: int,
        password: str,
        *,
        keep_session_hash: str | None = None,
    ) -> None:
        validate_password(password)
        password_hash = hash_password(password)
        now = to_iso(utcnow())
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (password_hash, now, user_id),
            )
            if cursor.rowcount == 0:
                raise UserNotFoundError(f"User not found: {user_id}")
            if keep_session_hash:
                conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                    (user_id, keep_session_hash),
                )
            else:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            conn.execute(
                "UPDATE api_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                (now, user_id),
            )

    def set_active(self, user_id: int, active: bool) -> User:
        now = to_iso(utcnow())
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE users SET is_active = ?, updated_at = ? WHERE id = ?",
                (1 if active else 0, now, user_id),
            )
            if cursor.rowcount == 0:
                raise UserNotFoundError(f"User not found: {user_id}")
            if not active:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
                conn.execute(
                    "UPDATE api_tokens SET revoked_at = ? WHERE user_id = ? AND revoked_at IS NULL",
                    (now, user_id),
                )
        user = self.get_user(user_id)
        assert user is not None
        return user

    def authenticate_local(self, username: str, password: str) -> User | None:
        record = self.get_user_auth_row(username)
        if record is None:
            # Perform a dummy verification to keep response time roughly uniform.
            verify_password(password, _dummy_password_hash())
            return None
        user, password_hash = record
        if not verify_password(password, password_hash):
            return None
        if not user.is_active:
            return None
        if password_needs_rehash(password_hash):
            try:
                self.update_password_hash(user.id, hash_password(password))
            except (InvalidPasswordError, UserNotFoundError):
                pass
        return user

    # --- Sessions ---

    def create_session(self, user_id: int, ttl_hours: int) -> tuple[str, Session]:
        raw_token = secrets.token_urlsafe(32)
        token_hash = hash_token(raw_token)
        csrf_token = secrets.token_urlsafe(32)
        now = utcnow()
        session = Session(
            token_hash=token_hash,
            user_id=user_id,
            csrf_token=csrf_token,
            created_at=to_iso(now),
            expires_at=to_iso(now + timedelta(hours=ttl_hours)),
            last_seen_at=to_iso(now),
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, csrf_token, created_at, expires_at, last_seen_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    session.token_hash,
                    session.user_id,
                    session.csrf_token,
                    session.created_at,
                    session.expires_at,
                    session.last_seen_at,
                ),
            )
        return raw_token, session

    def get_session(self, raw_token: str) -> Session | None:
        if not raw_token:
            return None
        token_hash = hash_token(raw_token)
        now = utcnow()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE token_hash = ?", (token_hash,)
            ).fetchone()
            if row is None:
                return None
            if from_iso(row["expires_at"]) <= now:
                conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
                return None
            conn.execute(
                "UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?",
                (to_iso(now), token_hash),
            )
            return Session(
                token_hash=row["token_hash"],
                user_id=row["user_id"],
                csrf_token=row["csrf_token"],
                created_at=row["created_at"],
                expires_at=row["expires_at"],
                last_seen_at=to_iso(now),
            )

    def get_session_user(self, raw_token: str) -> tuple[Session, User] | None:
        session = self.get_session(raw_token)
        if session is None:
            return None
        user = self.get_user(session.user_id)
        if user is None or not user.is_active:
            self.delete_session(raw_token)
            return None
        return session, user

    def delete_session(self, raw_token: str) -> bool:
        token_hash = hash_token(raw_token)
        with self._connect() as conn:
            cursor = conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        return cursor.rowcount > 0

    def delete_user_sessions(self, user_id: int, *, except_hash: str | None = None) -> int:
        with self._connect() as conn:
            if except_hash:
                cursor = conn.execute(
                    "DELETE FROM sessions WHERE user_id = ? AND token_hash != ?",
                    (user_id, except_hash),
                )
            else:
                cursor = conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        return cursor.rowcount

    # --- API tokens ---

    @staticmethod
    def _token_from_row(row: sqlite3.Row) -> ApiToken:
        return ApiToken(
            id=row["id"],
            user_id=row["user_id"],
            name=row["name"],
            token_prefix=row["token_prefix"],
            created_at=row["created_at"],
            last_used_at=row["last_used_at"],
            expires_at=row["expires_at"],
            revoked_at=row["revoked_at"],
        )

    def create_api_token(
        self,
        user_id: int,
        name: str,
        *,
        expires_at: datetime | None = None,
    ) -> tuple[str, ApiToken]:
        cleaned = name.strip()
        if not cleaned or len(cleaned) > 100:
            raise ValueError("Token name must be between 1 and 100 characters.")
        raw_token = API_TOKEN_PREFIX + secrets.token_urlsafe(32)
        token_hash = hash_token(raw_token)
        token_prefix = raw_token[: len(API_TOKEN_PREFIX) + 4]
        now = to_iso(utcnow())
        try:
            with self._connect() as conn:
                cursor = conn.execute(
                    """
                    INSERT INTO api_tokens (
                        user_id, name, token_prefix, token_hash, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        user_id,
                        cleaned,
                        token_prefix,
                        token_hash,
                        now,
                        to_iso(expires_at) if expires_at else None,
                    ),
                )
                token_id = int(cursor.lastrowid)
        except sqlite3.IntegrityError as exc:
            raise AuthError("Could not create API token") from exc
        token = self._get_token_row(token_id)
        assert token is not None
        return raw_token, token

    def _get_token_row(self, token_id: int) -> ApiToken | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM api_tokens WHERE id = ?", (token_id,)).fetchone()
        return self._token_from_row(row) if row is not None else None

    def list_api_tokens(self, user_id: int) -> list[ApiToken]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM api_tokens WHERE user_id = ? ORDER BY id DESC", (user_id,)
            ).fetchall()
        return [self._token_from_row(row) for row in rows]

    def verify_api_token(self, raw_token: str) -> User | None:
        if not raw_token or not raw_token.startswith(API_TOKEN_PREFIX):
            return None
        token_hash = hash_token(raw_token)
        now = utcnow()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM api_tokens WHERE token_hash = ?", (token_hash,)
            ).fetchone()
            if row is None:
                return None
            token = self._token_from_row(row)
            if not token.active:
                return None
            user_row = conn.execute(
                "SELECT * FROM users WHERE id = ?", (token.user_id,)
            ).fetchone()
            user = self._user_from_row(user_row)
            if user is None or not user.is_active:
                return None
            conn.execute(
                "UPDATE api_tokens SET last_used_at = ? WHERE id = ?",
                (to_iso(now), token.id),
            )
        return user

    def revoke_api_token(self, user_id: int, token_id: int) -> bool:
        now = to_iso(utcnow())
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE api_tokens SET revoked_at = ?
                WHERE id = ? AND user_id = ? AND revoked_at IS NULL
                """,
                (now, token_id, user_id),
            )
        return cursor.rowcount > 0

    # --- OIDC identities ---

    @staticmethod
    def _identity_from_row(row: sqlite3.Row) -> OidcIdentity:
        return OidcIdentity(
            id=row["id"],
            user_id=row["user_id"],
            provider=row["provider"],
            subject=row["subject"],
            email=row["email"],
            username=row["username"],
            linked_at=row["linked_at"],
        )

    def get_identity(self, provider: str, subject: str) -> OidcIdentity | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM oidc_identities WHERE provider = ? AND subject = ?",
                (provider, subject),
            ).fetchone()
        return self._identity_from_row(row) if row is not None else None

    def get_user_identity(self, user_id: int, provider: str) -> OidcIdentity | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM oidc_identities WHERE user_id = ? AND provider = ?",
                (user_id, provider),
            ).fetchone()
        return self._identity_from_row(row) if row is not None else None

    def get_linked_user(self, provider: str, subject: str) -> User | None:
        identity = self.get_identity(provider, subject)
        if identity is None:
            return None
        return self.get_user(identity.user_id)

    def link_oidc_identity(
        self,
        user_id: int,
        provider: str,
        subject: str,
        *,
        email: str | None = None,
        username: str | None = None,
    ) -> OidcIdentity:
        now = to_iso(utcnow())
        with self._connect() as conn:
            user_row = conn.execute("SELECT id FROM users WHERE id = ?", (user_id,)).fetchone()
            if user_row is None:
                raise UserNotFoundError(f"User not found: {user_id}")
            existing_by_subject = conn.execute(
                "SELECT * FROM oidc_identities WHERE provider = ? AND subject = ?",
                (provider, subject),
            ).fetchone()
            if existing_by_subject is not None:
                if existing_by_subject["user_id"] == user_id:
                    return self._identity_from_row(existing_by_subject)
                raise IdentityAlreadyLinkedError(
                    "This OIDC identity is already linked to another local user."
                )
            existing_by_user = conn.execute(
                "SELECT * FROM oidc_identities WHERE user_id = ? AND provider = ?",
                (user_id, provider),
            ).fetchone()
            if existing_by_user is not None:
                if existing_by_user["subject"] == subject:
                    return self._identity_from_row(existing_by_user)
                raise IdentityLinkConflictError(
                    "This local user already has a different OIDC identity for this provider. "
                    "Unlink it first."
                )
            try:
                cursor = conn.execute(
                    """
                    INSERT INTO oidc_identities (
                        user_id, provider, subject, email, username, linked_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, provider, subject, email, username, now),
                )
            except sqlite3.IntegrityError as exc:
                row = conn.execute(
                    "SELECT * FROM oidc_identities WHERE provider = ? AND subject = ?",
                    (provider, subject),
                ).fetchone()
                if row is not None and row["user_id"] == user_id:
                    return self._identity_from_row(row)
                if row is not None:
                    raise IdentityAlreadyLinkedError(
                        "This OIDC identity is already linked to another local user."
                    ) from exc
                raise IdentityLinkConflictError(
                    "This local user already has a different OIDC identity for this provider."
                ) from exc
            identity_id = int(cursor.lastrowid)
            row = conn.execute(
                "SELECT * FROM oidc_identities WHERE id = ?", (identity_id,)
            ).fetchone()
        assert row is not None
        return self._identity_from_row(row)

    def unlink_oidc_identity(self, user_id: int, provider: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM oidc_identities WHERE user_id = ? AND provider = ?",
                (user_id, provider),
            )
        return cursor.rowcount > 0

    # --- Runtime settings ---

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM auth_settings WHERE key = ?", (key,)
            ).fetchone()
        return row["value"] if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO auth_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, to_iso(utcnow())),
            )

    def get_registration_enabled(self, default: bool) -> bool:
        value = self.get_setting("registration_enabled")
        if value is None:
            return bool(default)
        return value in {"1", "true", "yes", "on"}

    def set_registration_enabled(self, enabled: bool) -> None:
        self.set_setting("registration_enabled", "1" if enabled else "0")

    def set_local_login_enabled(self, enabled: bool) -> None:
        self.set_setting("local_login_enabled", "1" if enabled else "0")

    # --- OIDC flow state ---

    def save_oidc_state(
        self,
        *,
        state: str,
        nonce: str,
        code_verifier: str,
        provider: str,
        mode: str,
        link_user_id: int | None,
        next_path: str,
        ttl_seconds: int = 600,
    ) -> OidcFlowState:
        now = utcnow()
        row = OidcFlowState(
            state_hash=hash_token(state),
            nonce=nonce,
            code_verifier=code_verifier,
            provider=provider,
            mode=mode,
            link_user_id=link_user_id,
            next_path=next_path,
            created_at=to_iso(now),
            expires_at=to_iso(now + timedelta(seconds=ttl_seconds)),
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO oidc_states (
                    state_hash, nonce, code_verifier, provider, mode,
                    link_user_id, next_path, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row.state_hash,
                    row.nonce,
                    row.code_verifier,
                    row.provider,
                    row.mode,
                    row.link_user_id,
                    row.next_path,
                    row.created_at,
                    row.expires_at,
                ),
            )
        return row

    def consume_oidc_state(self, state: str) -> OidcFlowState | None:
        if not state:
            return None
        state_hash = hash_token(state)
        now = utcnow()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM oidc_states WHERE state_hash = ?", (state_hash,)
            ).fetchone()
            if row is None:
                return None
            conn.execute("DELETE FROM oidc_states WHERE state_hash = ?", (state_hash,))
            if from_iso(row["expires_at"]) <= now:
                return None
            return OidcFlowState(
                state_hash=row["state_hash"],
                nonce=row["nonce"],
                code_verifier=row["code_verifier"],
                provider=row["provider"],
                mode=row["mode"],
                link_user_id=row["link_user_id"],
                next_path=row["next_path"],
                created_at=row["created_at"],
                expires_at=row["expires_at"],
            )

    def purge_expired_oidc_states(self) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM oidc_states WHERE expires_at <= ?", (to_iso(utcnow()),)
            )
        return cursor.rowcount


def user_public(user: User, *, identity: OidcIdentity | None = None) -> dict[str, Any]:
    """Serialize a user without sensitive fields."""
    payload: dict[str, Any] = {
        "id": user.id,
        "username": user.username,
        "display_name": user.display_name,
        "label": user.label,
        "email": user.email,
        "is_active": user.is_active,
        "is_admin": user.is_admin,
        "created_at": user.created_at,
        "updated_at": user.updated_at,
    }
    payload["oidc_identity"] = (
        {
            "provider": identity.provider,
            "subject": identity.subject,
            "email": identity.email,
            "username": identity.username,
            "linked_at": identity.linked_at,
        }
        if identity is not None
        else None
    )
    return payload


def token_public(token: ApiToken) -> dict[str, Any]:
    """Serialize an API token without its secret hash."""
    return {
        "id": token.id,
        "name": token.name,
        "prefix": token.token_prefix,
        "created_at": token.created_at,
        "last_used_at": token.last_used_at,
        "expires_at": token.expires_at,
        "revoked_at": token.revoked_at,
        "active": token.active,
    }
