"""
Purpose: SQLite WAL connection factory, full schema initialization, idempotent migrations, and crash-recovery helpers.
Role: repository
Patterns: repository-pattern
Depends on: sqlite3, pathlib, contextlib, datetime
Exposes: get_connection, init_db, reset_running_debates_to_paused
Tests: tests/test_debate_flow.py, tests/test_compaction.py, tests/test_auth_and_roles.py, tests/test_oidc_sso.py
Invariants: Every SQLite connection enables WAL journal mode and foreign key constraints; migrations are idempotent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',
    auth_provider TEXT NOT NULL DEFAULT 'local',
    oidc_issuer TEXT NULL,
    oidc_sub TEXT NULL,
    email TEXT NULL,
    oidc_groups TEXT NOT NULL DEFAULT '[]',
    oidc_last_synced_at TEXT NULL,
    theme TEXT NOT NULL DEFAULT 'obsidian',
    show_thinking_default INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    auth_provider TEXT NOT NULL DEFAULT 'local',
    oidc_access_token_encrypted TEXT NOT NULL DEFAULT '',
    oidc_refresh_token_encrypted TEXT NOT NULL DEFAULT '',
    oidc_id_token_encrypted TEXT NOT NULL DEFAULT '',
    oidc_access_expires_at TEXT NULL,
    oidc_scope TEXT NOT NULL DEFAULT '',
    oidc_sid TEXT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS oidc_auth_states (
    state TEXT PRIMARY KEY,
    nonce TEXT NOT NULL,
    code_verifier TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    next_url TEXT NOT NULL DEFAULT '/',
    prompt TEXT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oidc_auth_states_expires ON oidc_auth_states(expires_at);

CREATE TABLE IF NOT EXISTS app_settings (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    api_protocol TEXT NOT NULL DEFAULT 'http',
    api_host TEXT NOT NULL DEFAULT '127.0.0.1',
    api_port INTEGER NOT NULL DEFAULT 8442,
    api_key_encrypted TEXT NOT NULL DEFAULT '',
    open_registration INTEGER NOT NULL DEFAULT 1,
    suite_application TEXT NOT NULL DEFAULT 'ai-debate',
    default_priority TEXT NULL,
    default_sensitivity TEXT NULL,
    default_node TEXT NULL,
    log_off INTEGER NOT NULL DEFAULT 0,
    no_wake INTEGER NOT NULL DEFAULT 0,
    sso_enabled INTEGER NOT NULL DEFAULT 0,
    sso_issuer TEXT NOT NULL DEFAULT '',
    sso_client_id TEXT NOT NULL DEFAULT '',
    sso_client_secret_encrypted TEXT NOT NULL DEFAULT '',
    sso_redirect_uri TEXT NOT NULL DEFAULT '',
    sso_post_logout_redirect_uri TEXT NOT NULL DEFAULT '',
    sso_use_model_token INTEGER NOT NULL DEFAULT 1,
    sso_admin_groups TEXT NOT NULL DEFAULT '',
    sso_scopes TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS custom_prompts (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    name TEXT NOT NULL,
    style_category TEXT NOT NULL DEFAULT 'custom',
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_custom_prompts_user ON custom_prompts(user_id, updated_at);

CREATE TABLE IF NOT EXISTS debates (
    id TEXT PRIMARY KEY,
    user_id TEXT NULL,
    title TEXT NOT NULL,
    scene_prompt TEXT NOT NULL DEFAULT '',
    first_speaker TEXT NOT NULL DEFAULT 'A',
    resolved_first_speaker TEXT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    turn_limit INTEGER NULL,
    time_limit_seconds INTEGER NULL,
    elapsed_active_seconds REAL NOT NULL DEFAULT 0.0,
    auto_compact_threshold REAL NOT NULL DEFAULT 0.78,
    keep_recent_turns INTEGER NOT NULL DEFAULT 4,
    show_thinking INTEGER NOT NULL DEFAULT 1,
    model_a_config TEXT NOT NULL,
    model_b_config TEXT NOT NULL,
    model_a_ctx_loaded INTEGER NULL,
    model_a_ctx_guaranteed INTEGER NULL,
    model_a_ctx_max INTEGER NULL,
    model_b_ctx_loaded INTEGER NULL,
    model_b_ctx_guaranteed INTEGER NULL,
    model_b_ctx_max INTEGER NULL,
    narrator_enabled INTEGER NOT NULL DEFAULT 0,
    narrator_config TEXT NOT NULL DEFAULT '{}',
    narrator_cadence_mode TEXT NOT NULL DEFAULT 'every_turn',
    narrator_cadence_n INTEGER NOT NULL DEFAULT 1,
    narrator_turns_until_next INTEGER NULL,
    narrator_ctx_loaded INTEGER NULL,
    narrator_ctx_guaranteed INTEGER NULL,
    narrator_ctx_max INTEGER NULL,
    last_error TEXT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_debates_user_updated ON debates(user_id, updated_at);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    debate_id TEXT NOT NULL,
    turn_index INTEGER NOT NULL,
    sender TEXT NOT NULL,
    model_id TEXT NULL,
    answered_model_id TEXT NULL,
    answered_node TEXT NULL,
    content TEXT NOT NULL DEFAULT '',
    thinking TEXT NOT NULL DEFAULT '',
    prompt_tokens INTEGER NULL,
    completion_tokens INTEGER NULL,
    loaded_context_tokens INTEGER NULL,
    duration_ms INTEGER NULL,
    tokens_per_sec REAL NULL,
    request_id TEXT NULL,
    loadcoach_request_id TEXT NULL,
    finish_reason TEXT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (debate_id) REFERENCES debates(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_messages_debate_turn
    ON messages(debate_id, turn_index, created_at);

CREATE TABLE IF NOT EXISTS compactions (
    id TEXT PRIMARY KEY,
    debate_id TEXT NOT NULL,
    through_message_id TEXT NOT NULL,
    summary_text TEXT NOT NULL,
    summarizer_model_id TEXT NOT NULL,
    trigger_reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (debate_id) REFERENCES debates(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_compactions_debate_created
    ON compactions(debate_id, created_at);
"""


@contextmanager
def get_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    """Open a short-lived SQLite connection with WAL mode, Row factory, and transaction management.

    Parameters:
        db_path: Filesystem path to the SQLite database file.
    Returns:
        Context manager yielding an open sqlite3.Connection.
    Side effects:
        Creates parent directories if missing and commits/rolls back on exit.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate_users_columns(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)").fetchall()}
    migrations = [
        ("auth_provider", "TEXT NOT NULL DEFAULT 'local'"),
        ("oidc_issuer", "TEXT NULL"),
        ("oidc_sub", "TEXT NULL"),
        ("email", "TEXT NULL"),
        ("oidc_groups", "TEXT NOT NULL DEFAULT '[]'"),
        ("oidc_last_synced_at", "TEXT NULL"),
    ]
    for col_name, col_def in migrations:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_users_oidc_identity
        ON users(oidc_issuer, oidc_sub)
        WHERE oidc_sub IS NOT NULL
        """
    )


def _migrate_sessions_columns(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)").fetchall()}
    migrations = [
        ("auth_provider", "TEXT NOT NULL DEFAULT 'local'"),
        ("oidc_access_token_encrypted", "TEXT NOT NULL DEFAULT ''"),
        ("oidc_refresh_token_encrypted", "TEXT NOT NULL DEFAULT ''"),
        ("oidc_id_token_encrypted", "TEXT NOT NULL DEFAULT ''"),
        ("oidc_access_expires_at", "TEXT NULL"),
        ("oidc_scope", "TEXT NOT NULL DEFAULT ''"),
        ("oidc_sid", "TEXT NULL"),
    ]
    for col_name, col_def in migrations:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE sessions ADD COLUMN {col_name} {col_def}")


def _migrate_settings_columns(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(app_settings)").fetchall()}
    migrations = [
        ("sso_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("sso_issuer", "TEXT NOT NULL DEFAULT ''"),
        ("sso_client_id", "TEXT NOT NULL DEFAULT ''"),
        ("sso_client_secret_encrypted", "TEXT NOT NULL DEFAULT ''"),
        ("sso_redirect_uri", "TEXT NOT NULL DEFAULT ''"),
        ("sso_post_logout_redirect_uri", "TEXT NOT NULL DEFAULT ''"),
        ("sso_use_model_token", "INTEGER NOT NULL DEFAULT 1"),
        ("sso_admin_groups", "TEXT NOT NULL DEFAULT ''"),
        ("sso_scopes", "TEXT NOT NULL DEFAULT ''"),
    ]
    for col_name, col_def in migrations:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE app_settings ADD COLUMN {col_name} {col_def}")


def _migrate_debates_columns(conn: sqlite3.Connection) -> None:
    cols = {row["name"] for row in conn.execute("PRAGMA table_info(debates)").fetchall()}
    migrations = [
        ("auto_compact_threshold", "REAL NOT NULL DEFAULT 0.78"),
        ("keep_recent_turns", "INTEGER NOT NULL DEFAULT 4"),
        ("narrator_enabled", "INTEGER NOT NULL DEFAULT 0"),
        ("narrator_config", "TEXT NOT NULL DEFAULT '{}'"),
        ("narrator_cadence_mode", "TEXT NOT NULL DEFAULT 'every_turn'"),
        ("narrator_cadence_n", "INTEGER NOT NULL DEFAULT 1"),
        ("narrator_turns_until_next", "INTEGER NULL"),
        ("narrator_ctx_loaded", "INTEGER NULL"),
        ("narrator_ctx_guaranteed", "INTEGER NULL"),
        ("narrator_ctx_max", "INTEGER NULL"),
    ]
    for col_name, col_def in migrations:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE debates ADD COLUMN {col_name} {col_def}")


def init_db(db_path: Path) -> None:
    """Initialize SQLite schema tables, indexes, and idempotent column migrations.

    Parameters:
        db_path: Filesystem path to the SQLite database file.
    Returns:
        None.
    Side effects:
        Creates database file, tables, and missing columns on disk.
    """
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        _migrate_users_columns(conn)
        _migrate_sessions_columns(conn)
        _migrate_settings_columns(conn)
        _migrate_debates_columns(conn)


def reset_running_debates_to_paused(db_path: Path) -> int:
    """Transition any debates left in 'running' state after a crash/restart cleanly to 'paused'.

    Parameters:
        db_path: Filesystem path to the SQLite database file.
    Returns:
        Number of debate rows updated.
    Side effects:
        Updates debates table in SQLite.
    """
    now = datetime.now(UTC).isoformat()
    with get_connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE debates SET status = 'paused', updated_at = ? WHERE status = 'running'",
            (now,),
        )
        return cur.rowcount
