"""
Purpose: SQLite repository for local and OIDC SSO user accounts, first-user admin bootstrap, preferences, encrypted OIDC sessions, and single-use PKCE auth states.
Role: repository
Patterns: repository-pattern, structured-errors
Depends on: dataclasses, json, sqlite3, uuid, datetime, pathlib, app.errors, app.repositories.db, app.schemas, app.security
Exposes: SessionRecord, OIDCAuthState, UsersRepository
Tests: tests/test_auth_and_roles.py, tests/test_oidc_sso.py
Invariants: OIDC users are keyed permanently by (oidc_issuer, oidc_sub) rather than username; password hashes and raw session or OIDC tokens are never returned in UserRecord.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.errors import AppError, ResourceNotFoundError
from app.repositories.db import get_connection
from app.schemas import AdminUserUpdate, AuthProvider, UserPreferencesUpdate, UserRecord, UserRole
from app.security import (
    decrypt_secret,
    encrypt_secret,
    generate_session_token,
    hash_password,
    hash_session_token,
    verify_password,
)

SESSION_TTL_DAYS = 14
OIDC_STATE_TTL_MINUTES = 10
OIDC_PASSWORD_SENTINEL = "!oidc-managed!"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_groups(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(g) for g in parsed if str(g).strip()]
    except (ValueError, TypeError):
        pass
    return []


def _row_to_user(row: sqlite3.Row) -> UserRecord:
    keys = set(row.keys())
    provider: AuthProvider = (
        "oidc" if ("auth_provider" in keys and row["auth_provider"] == "oidc") else "local"
    )
    return UserRecord(
        id=row["id"],
        username=row["username"],
        role=row["role"],
        auth_provider=provider,
        email=row["email"] if "email" in keys else None,
        groups=_parse_groups(row["oidc_groups"] if "oidc_groups" in keys else None),
        theme=row["theme"],
        show_thinking_default=bool(row["show_thinking_default"]),
        is_active=bool(row["is_active"]),
        created_at=row["created_at"],
    )


@dataclass(frozen=True)
class SessionRecord:
    """Internal representation of an active session including optional decrypted OIDC tokens."""

    token_hash: str
    user: UserRecord
    auth_provider: AuthProvider = "local"
    oidc_access_token: str = field(default="", repr=False)
    oidc_refresh_token: str = field(default="", repr=False)
    oidc_id_token: str = field(default="", repr=False)
    oidc_access_expires_at: str | None = None
    oidc_scope: str = ""
    oidc_sid: str | None = None

    @property
    def scopes(self) -> set[str]:
        """Return the set of OAuth scopes granted to this session."""
        return {s for s in self.oidc_scope.split() if s}


@dataclass(frozen=True)
class OIDCAuthState:
    """Single-use pending OIDC authorization flow state."""

    state: str
    nonce: str
    code_verifier: str
    redirect_uri: str
    next_url: str
    prompt: str | None = None


class UsersRepository:
    """SQLite persistence repository for users, sessions, and OIDC auth states."""

    def __init__(self, db_path: Path, master_secret: str = "") -> None:
        self.db_path = db_path
        self._master_secret = master_secret

    def _enc(self, plaintext: str | None) -> str:
        if not plaintext:
            return ""
        if not self._master_secret:
            return plaintext
        return encrypt_secret(plaintext, self._master_secret)

    def _dec(self, ciphertext: str | None) -> str:
        if not ciphertext:
            return ""
        if not self._master_secret:
            return ciphertext
        return decrypt_secret(ciphertext, self._master_secret)

    def count_users(self) -> int:
        """Return total number of registered user accounts."""
        with get_connection(self.db_path) as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()
        return int(row["cnt"])

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: UserRole | None = None,
    ) -> UserRecord:
        """Create a new user account, promoting the very first account to admin automatically.

        Parameters:
            username: Unique username string.
            password: Plaintext password (hashed with scrypt before persistence).
            role: Explicit role override (`admin` or `user`); when None, first user gets `admin`.
        Returns:
            Public UserRecord without password hash.
        Side effects:
            Inserts a row into the `users` table.
        """
        cleaned_name = username.strip()
        user_id = f"usr_{uuid.uuid4().hex[:12]}"
        pw_hash = hash_password(password)
        now = _utc_now().isoformat()

        with get_connection(self.db_path) as conn:
            existing_count = int(conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"])
            assigned_role: UserRole = role if role is not None else ("admin" if existing_count == 0 else "user")
            try:
                conn.execute(
                    """
                    INSERT INTO users (id, username, password_hash, role, theme, show_thinking_default, is_active, created_at)
                    VALUES (?, ?, ?, ?, 'obsidian', 1, 1, ?)
                    """,
                    (user_id, cleaned_name, pw_hash, assigned_role, now),
                )
            except sqlite3.IntegrityError as exc:
                raise AppError(
                    code="username_taken",
                    message=f"Username '{cleaned_name}' is already registered.",
                    status_code=409,
                ) from exc
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row)

    def _resolve_unique_username(
        self,
        conn: sqlite3.Connection,
        desired: str,
        *,
        exclude_user_id: str | None = None,
    ) -> str:
        base = desired.strip()[:64] or "user"
        candidate = base
        suffix = 1
        while True:
            row = conn.execute(
                "SELECT id FROM users WHERE lower(username) = lower(?)",
                (candidate,),
            ).fetchone()
            if row is None or (exclude_user_id is not None and row["id"] == exclude_user_id):
                return candidate
            suffix += 1
            tag = f"_{suffix}"
            candidate = f"{base[: 64 - len(tag)]}{tag}"

    def upsert_oidc_user(
        self,
        *,
        issuer: str,
        sub: str,
        username: str,
        email: str | None = None,
        groups: list[str] | None = None,
        admin_groups: set[str] | None = None,
    ) -> UserRecord:
        """Create or update an OIDC user keyed permanently on `(issuer, sub)`.

        Parameters:
            issuer: Normalized OIDC issuer URL.
            sub: Immutable subject identifier from openWeightGym.
            username: Display account name (`preferred_username` / `name`); updated if renamed.
            email: Optional email address claim.
            groups: Current openWeightGym group memberships.
            admin_groups: Optional lowercase set of group names granted `admin` role.
        Returns:
            Public UserRecord for the authenticated account.
        Side effects:
            Inserts or updates a row in `users`.
        """
        norm_issuer = issuer.strip().rstrip("/")
        norm_sub = sub.strip()
        clean_groups = [str(g).strip() for g in (groups or []) if str(g).strip()]
        groups_json = json.dumps(clean_groups)
        clean_email = email.strip() if isinstance(email, str) and email.strip() else None
        now = _utc_now().isoformat()

        admin_set = {g.lower() for g in (admin_groups or set()) if g.strip()}
        has_group_role_mapping = bool(admin_set)
        is_group_admin = any(g.lower() in admin_set for g in clean_groups)

        with get_connection(self.db_path) as conn:
            existing = conn.execute(
                "SELECT * FROM users WHERE oidc_issuer = ? AND oidc_sub = ?",
                (norm_issuer, norm_sub),
            ).fetchone()

            if existing is not None:
                uid = existing["id"]
                new_username = self._resolve_unique_username(
                    conn,
                    username or existing["username"],
                    exclude_user_id=uid,
                )
                new_role: UserRole = (
                    ("admin" if is_group_admin else "user")
                    if has_group_role_mapping
                    else existing["role"]
                )
                conn.execute(
                    """
                    UPDATE users
                    SET username = ?, role = ?, email = ?, oidc_groups = ?, oidc_last_synced_at = ?
                    WHERE id = ?
                    """,
                    (new_username, new_role, clean_email, groups_json, now, uid),
                )
                row = conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
                return _row_to_user(row)

            existing_count = int(conn.execute("SELECT COUNT(*) AS cnt FROM users").fetchone()["cnt"])
            if has_group_role_mapping:
                assigned_role: UserRole = "admin" if is_group_admin else "user"
            else:
                assigned_role = "admin" if existing_count == 0 else "user"

            user_id = f"usr_{uuid.uuid4().hex[:12]}"
            resolved_username = self._resolve_unique_username(conn, username or f"user_{norm_sub[:8]}")
            conn.execute(
                """
                INSERT INTO users (
                    id, username, password_hash, role, auth_provider,
                    oidc_issuer, oidc_sub, email, oidc_groups, oidc_last_synced_at,
                    theme, show_thinking_default, is_active, created_at
                )
                VALUES (?, ?, ?, ?, 'oidc', ?, ?, ?, ?, ?, 'obsidian', 1, 1, ?)
                """,
                (
                    user_id,
                    resolved_username,
                    OIDC_PASSWORD_SENTINEL,
                    assigned_role,
                    norm_issuer,
                    norm_sub,
                    clean_email,
                    groups_json,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row)

    def authenticate(self, *, username: str, password: str) -> UserRecord | None:
        """Verify username and password for a local account; returns active UserRecord or None."""
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE lower(username) = lower(?)",
                (username.strip(),),
            ).fetchone()
        if row is None or not bool(row["is_active"]):
            return None
        if row["password_hash"] == OIDC_PASSWORD_SENTINEL:
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        return _row_to_user(row)

    def get_by_id(self, user_id: str) -> UserRecord | None:
        """Fetch one user by ID."""
        with get_connection(self.db_path) as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row) if row is not None else None

    def list_users(self) -> list[UserRecord]:
        """List all user accounts ordered by creation date."""
        with get_connection(self.db_path) as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY created_at ASC").fetchall()
        return [_row_to_user(r) for r in rows]

    def update_preferences(self, user_id: str, patch: UserPreferencesUpdate) -> UserRecord:
        """Update a user's theme and default thinking visibility preference."""
        current = self.get_by_id(user_id)
        if current is None:
            raise ResourceNotFoundError("User not found.")
        theme = patch.theme if patch.theme is not None else current.theme
        show_thinking = (
            patch.show_thinking_default
            if patch.show_thinking_default is not None
            else current.show_thinking_default
        )
        with get_connection(self.db_path) as conn:
            conn.execute(
                "UPDATE users SET theme = ?, show_thinking_default = ? WHERE id = ?",
                (theme, 1 if show_thinking else 0, user_id),
            )
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row)

    def admin_update_user(self, user_id: str, patch: AdminUserUpdate) -> UserRecord:
        """Update role, active flag, or password for a user account (admin operation)."""
        current = self.get_by_id(user_id)
        if current is None:
            raise ResourceNotFoundError("User not found.")

        new_role = patch.role if patch.role is not None else current.role
        new_active = patch.is_active if patch.is_active is not None else current.is_active

        with get_connection(self.db_path) as conn:
            if patch.password is not None:
                if current.auth_provider == "oidc":
                    raise AppError(
                        code="oidc_managed_user",
                        message="Passwords for SSO users are managed in openWeightGym.",
                        status_code=400,
                    )
                conn.execute(
                    "UPDATE users SET role = ?, is_active = ?, password_hash = ? WHERE id = ?",
                    (new_role, 1 if new_active else 0, hash_password(patch.password), user_id),
                )
            else:
                conn.execute(
                    "UPDATE users SET role = ?, is_active = ? WHERE id = ?",
                    (new_role, 1 if new_active else 0, user_id),
                )
            if not new_active:
                conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return _row_to_user(row)

    def create_session(self, user_id: str) -> str:
        """Create a persistent local login session and return the raw session token."""
        token = generate_session_token()
        token_hash = hash_session_token(token)
        now = _utc_now()
        expires = now + timedelta(days=SESSION_TTL_DAYS)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO sessions (token_hash, user_id, auth_provider, expires_at, created_at)
                VALUES (?, ?, 'local', ?, ?)
                """,
                (token_hash, user_id, expires.isoformat(), now.isoformat()),
            )
        return token

    def create_oidc_session(
        self,
        user_id: str,
        *,
        access_token: str,
        refresh_token: str | None = None,
        id_token: str | None = None,
        access_expires_at: str | None = None,
        scope: str = "",
        sid: str | None = None,
    ) -> str:
        """Create a persistent OIDC session storing Fernet-encrypted tokens at rest."""
        token = generate_session_token()
        token_hash = hash_session_token(token)
        now = _utc_now()
        expires = now + timedelta(days=SESSION_TTL_DAYS)
        with get_connection(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO sessions (
                    token_hash, user_id, auth_provider,
                    oidc_access_token_encrypted, oidc_refresh_token_encrypted,
                    oidc_id_token_encrypted, oidc_access_expires_at,
                    oidc_scope, oidc_sid, expires_at, created_at
                )
                VALUES (?, ?, 'oidc', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    token_hash,
                    user_id,
                    self._enc(access_token),
                    self._enc(refresh_token),
                    self._enc(id_token),
                    access_expires_at,
                    scope,
                    sid,
                    expires.isoformat(),
                    now.isoformat(),
                ),
            )
        return token

    def get_session_by_token(self, token: str) -> SessionRecord | None:
        """Resolve a raw session token to a SessionRecord (with decrypted OIDC tokens) if valid."""
        token_hash = hash_session_token(token)
        return self.get_session_by_hash(token_hash)

    def get_session_by_hash(self, token_hash: str) -> SessionRecord | None:
        """Resolve a hashed session token to a SessionRecord if valid and unexpired."""
        now_iso = _utc_now().isoformat()
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                """
                SELECT
                    u.*,
                    s.token_hash AS s_token_hash,
                    s.auth_provider AS s_auth_provider,
                    s.oidc_access_token_encrypted AS s_access_enc,
                    s.oidc_refresh_token_encrypted AS s_refresh_enc,
                    s.oidc_id_token_encrypted AS s_id_enc,
                    s.oidc_access_expires_at AS s_access_expires_at,
                    s.oidc_scope AS s_scope,
                    s.oidc_sid AS s_sid
                FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token_hash = ? AND s.expires_at > ? AND u.is_active = 1
                """,
                (token_hash, now_iso),
            ).fetchone()
        if row is None:
            return None
        user = _row_to_user(row)
        s_provider: AuthProvider = "oidc" if row["s_auth_provider"] == "oidc" else "local"
        return SessionRecord(
            token_hash=row["s_token_hash"],
            user=user,
            auth_provider=s_provider,
            oidc_access_token=self._dec(row["s_access_enc"]),
            oidc_refresh_token=self._dec(row["s_refresh_enc"]),
            oidc_id_token=self._dec(row["s_id_enc"]),
            oidc_access_expires_at=row["s_access_expires_at"],
            oidc_scope=row["s_scope"] or "",
            oidc_sid=row["s_sid"],
        )

    def update_session_oidc_tokens(
        self,
        token_hash: str,
        *,
        access_token: str,
        refresh_token: str | None,
        id_token: str | None,
        access_expires_at: str | None,
        scope: str | None = None,
    ) -> None:
        """Atomically persist rotated OIDC tokens onto an existing session row."""
        with get_connection(self.db_path) as conn:
            existing = conn.execute(
                "SELECT oidc_id_token_encrypted, oidc_scope FROM sessions WHERE token_hash = ?",
                (token_hash,),
            ).fetchone()
            if existing is None:
                return
            new_id_enc = (
                self._enc(id_token) if id_token else existing["oidc_id_token_encrypted"]
            )
            new_scope = scope if scope is not None and scope.strip() else existing["oidc_scope"]
            conn.execute(
                """
                UPDATE sessions
                SET oidc_access_token_encrypted = ?,
                    oidc_refresh_token_encrypted = ?,
                    oidc_id_token_encrypted = ?,
                    oidc_access_expires_at = ?,
                    oidc_scope = ?
                WHERE token_hash = ?
                """,
                (
                    self._enc(access_token),
                    self._enc(refresh_token),
                    new_id_enc,
                    access_expires_at,
                    new_scope,
                    token_hash,
                ),
            )

    def get_user_by_session_token(self, token: str) -> UserRecord | None:
        """Resolve a raw session token to an active UserRecord if valid and unexpired."""
        sess = self.get_session_by_token(token)
        return sess.user if sess is not None else None

    def delete_session(self, token: str) -> None:
        """Revoke one session by raw token."""
        self.delete_session_by_hash(hash_session_token(token))

    def delete_session_by_hash(self, token_hash: str) -> None:
        """Revoke one session by its SHA-256 token hash."""
        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))

    def save_oidc_auth_state(
        self,
        *,
        state: str,
        nonce: str,
        code_verifier: str,
        redirect_uri: str,
        next_url: str = "/",
        prompt: str | None = None,
    ) -> None:
        """Persist a short-lived single-use OIDC PKCE/state/nonce record and prune expired entries."""
        now = _utc_now()
        expires = now + timedelta(minutes=OIDC_STATE_TTL_MINUTES)
        with get_connection(self.db_path) as conn:
            conn.execute("DELETE FROM oidc_auth_states WHERE expires_at <= ?", (now.isoformat(),))
            conn.execute(
                """
                INSERT INTO oidc_auth_states (
                    state, nonce, code_verifier, redirect_uri, next_url, prompt, created_at, expires_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state,
                    nonce,
                    code_verifier,
                    redirect_uri,
                    next_url,
                    prompt,
                    now.isoformat(),
                    expires.isoformat(),
                ),
            )

    def consume_oidc_auth_state(self, state: str) -> OIDCAuthState | None:
        """Atomically fetch and delete an unexpired OIDC auth state (single-use)."""
        now_iso = _utc_now().isoformat()
        with get_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT * FROM oidc_auth_states WHERE state = ? AND expires_at > ?",
                (state, now_iso),
            ).fetchone()
            conn.execute("DELETE FROM oidc_auth_states WHERE state = ? OR expires_at <= ?", (state, now_iso))
        if row is None:
            return None
        return OIDCAuthState(
            state=row["state"],
            nonce=row["nonce"],
            code_verifier=row["code_verifier"],
            redirect_uri=row["redirect_uri"],
            next_url=row["next_url"] or "/",
            prompt=row["prompt"],
        )
